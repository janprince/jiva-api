"""Video metadata for the course and media editors."""

from typing import Literal
from uuid import UUID

from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from ninja import Field, Router, Schema
from ninja.errors import HttpError

from apps.learning.models import Course
from apps.media import metadata
from apps.media.models import MediaAsset
from apps.staff import audit
from apps.staff.permissions import Perm

from .base import require

router = Router(tags=["staff: video"])
BATCH_SIZE = 5


class VideoLookupIn(Schema):
    provider: Literal["YOUTUBE", "VIMEO"]
    provider_id: str = Field(..., min_length=1, max_length=40)


class VideoDetails(Schema):
    title: str
    duration_sec: int | None
    thumbnail: str | None


@router.post("/video-metadata", response=VideoDetails, summary="Look up video title, duration and thumbnail")
def video_details(request, body: VideoLookupIn):
    require(request, Perm.LEARNING, Perm.CONTENT)
    if not metadata.supports(body.provider, body.provider_id):
        raise HttpError(422, "Enter a valid YouTube or Vimeo video ID.")
    details = metadata.lookup(body.provider, body.provider_id)
    if details is None:
        raise HttpError(422, "The provider could not read this video. You can enter the details by hand.")
    return details


class DurationsIn(Schema):
    after: UUID | None = None


class DurationsOut(Schema):
    updated: int
    unavailable: int
    next_after: UUID | None


@router.post("/courses/{course_id}/video-durations", response=DurationsOut, summary="Fill missing lesson video runtimes")
def fill_durations(request, course_id: UUID, body: DurationsIn):
    require(request, Perm.LEARNING)
    course = get_object_or_404(Course, id=course_id)
    missing = Q(duration_sec__isnull=True) | Q(duration_sec=0)
    media_ids = course.lessons.values_list("media__media_asset_id", flat=True)
    qs = MediaAsset.objects.filter(missing, id__in=media_ids, kind=MediaAsset.Kind.VIDEO,
                                   provider__in=[MediaAsset.Provider.YOUTUBE, MediaAsset.Provider.VIMEO])
    if body.after:
        qs = qs.filter(id__gt=body.after)
    items = list(qs.order_by("id")[:BATCH_SIZE + 1])
    updated = unavailable = 0
    for item in items[:BATCH_SIZE]:
        result = metadata.lookup(item.provider, item.provider_id)
        if not result or not result["duration_sec"]:
            unavailable += 1
            continue
        with transaction.atomic():
            current = MediaAsset.objects.select_for_update().filter(
                missing, id=item.id, provider=item.provider, provider_id=item.provider_id,
            ).first()
            if current is None:
                continue
            before = audit.snapshot(current)
            current.duration_sec = result["duration_sec"]
            current.save(update_fields=["duration_sec", "updated_at"])
            audit.record(request, "media_asset.fill_duration", current, before=before, after=audit.snapshot(current))
            updated += 1
    return DurationsOut(updated=updated, unavailable=unavailable,
                        next_after=items[BATCH_SIZE - 1].id if len(items) > BATCH_SIZE else None)
