"""The internal video board. A stage change never publishes website content."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Router, Schema
from ninja.errors import HttpError
from pydantic import ConfigDict, StringConstraints

from apps.identity.models import Account
from apps.media.models import OptionKind, ProductionVideo, VideoOption, VideoStage
from apps.staff import audit
from apps.staff.permissions import Perm

from .base import require

router = Router(tags=["staff: production"])
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]


class VideoFields(Schema):
    model_config = ConfigDict(extra="forbid")

    title: Title
    stage: VideoStage = VideoStage.PLANNED
    video_type: str = ""
    languages: list[Name] = []
    editor_id: UUID | None = None
    notes: str = ""
    footage_url: str = ""
    cut_url: str = ""
    published_url: str = ""


class VideoUpdate(VideoFields):
    updated_at: str


class VideoCard(VideoFields):
    id: UUID
    updated_at: str
    archived: bool
    check_stage: bool
    editor_name: str
    reviewed_by: str
    reviewed_at: datetime | None


class Editor(Schema):
    id: UUID
    name: str


class Board(Schema):
    videos: list[VideoCard]
    editors: list[Editor]
    types: list[str]
    languages: list[str]


class NewOption(Schema):
    kind: OptionKind
    name: Name


def editors():
    return (Account.objects.filter(is_active=True, role_assignments__role__code__in=["ADMIN", "MEDIA_OPERATIONS"])
            .select_related("person").distinct().order_by("person__given_name", "person__family_name", "id"))


def card(video):
    return {
        **{field: getattr(video, field) for field in VideoFields.model_fields},
        "id": video.pk, "updated_at": video.updated_at.isoformat(), "archived": video.archived,
        "check_stage": video.check_stage, "reviewed_at": video.reviewed_at,
        "editor_name": str(video.editor.person) if video.editor else "",
        "reviewed_by": str(video.reviewed_by.person) if video.reviewed_by else "",
    }


@router.get("/production-videos", response=Board)
def board(request):
    require(request, Perm.CONTENT)
    options = list(VideoOption.objects.all())
    videos = ProductionVideo.objects.select_related("editor__person", "reviewed_by__person")
    return {
        "videos": [card(video) for video in videos],
        "editors": [{"id": a.pk, "name": str(a.person)} for a in editors()],
        "types": [o.name for o in options if o.kind == OptionKind.TYPE],
        "languages": [o.name for o in options if o.kind == OptionKind.LANGUAGE],
    }


@router.post("/video-options", response=NewOption)
@transaction.atomic
def add_option(request, body: NewOption):
    require(request, Perm.CONTENT)
    name = " ".join(body.name.split())
    option, created = VideoOption.objects.get_or_create(kind=body.kind, name__iexact=name, defaults={"name": name})
    if created:
        audit.record(request, "video_option.create", option, after=audit.snapshot(option))
    return option


def save_video(request, video, body):
    before = None if video._state.adding else audit.snapshot(video)
    fields = body.model_dump(exclude={"updated_at"})
    if body.video_type and not VideoOption.objects.filter(kind=OptionKind.TYPE, name=body.video_type).exists():
        raise ValidationError({"video_type": "Choose a video type from the list."})
    languages = list(dict.fromkeys(body.languages))
    if VideoOption.objects.filter(kind=OptionKind.LANGUAGE, name__in=languages).count() != len(languages):
        raise ValidationError({"languages": "Choose languages from the list."})
    fields["languages"] = languages
    if body.editor_id and body.editor_id != video.editor_id and not editors().filter(pk=body.editor_id).exists():
        raise ValidationError({"editor_id": "Choose an active member of the media team."})

    if body.stage == VideoStage.READY and video.stage != VideoStage.READY:
        video.reviewed_by = request.user
        video.reviewed_at = timezone.now()
    elif body.stage not in (VideoStage.READY, VideoStage.PUBLISHED):
        video.reviewed_by = None
        video.reviewed_at = None
    for key, value in fields.items():
        setattr(video, key, value)
    video.check_stage = False
    video.full_clean()
    video.save()
    action = "production_video.create" if before is None else "production_video.update"
    audit.record(request, action, video, before=before, after=audit.snapshot(video))
    return card(video)


@router.post("/production-videos", response=VideoCard)
@transaction.atomic
def create_video(request, body: VideoFields):
    require(request, Perm.CONTENT)
    return save_video(request, ProductionVideo(), body)


@router.put("/production-videos/{video_id}", response=VideoCard)
@transaction.atomic
def change_video(request, video_id: UUID, body: VideoUpdate):
    require(request, Perm.CONTENT)
    video = get_object_or_404(ProductionVideo.objects.select_for_update(), pk=video_id)
    if video.updated_at.isoformat() != body.updated_at:
        raise HttpError(409, "Someone updated this video. Reload to see their changes before saving.")
    return save_video(request, video, body)
