"""
What is edited together with a lesson, a practice, a piece of content or a
campaign: its videos, the practices taught in it, its topics, its photos. The
portal sends them in the same request as the record, so everything is saved
or nothing is.

Each list replaces the one before it; leaving a field out changes nothing.
"""

from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import models
from ninja import Field, Schema

from apps.content.models import Campaign, CampaignImage, ContentItem, ContentMedia, ContentTag, Tag, Visibility
from apps.learning.models import Lesson, LessonMedia, LessonPractice, Practice
from apps.media import metadata
from apps.media.models import MediaAsset
from apps.staff import audit


@dataclass(frozen=True)
class Attached:
    """Extra fields for `editable(...)`: what may be sent, what comes back."""

    inputs: dict[str, tuple]
    outputs: dict[str, tuple]
    write: Callable[[object, models.Model, dict], None]
    read: Callable[[models.Model], dict]


# --- Videos -------------------------------------------------------------------------------


class VideoIn(Schema):
    provider: str = Field(..., description="YOUTUBE or VIMEO")
    provider_id: str = Field(..., min_length=1, max_length=200)
    duration_sec: int | None = Field(None, ge=0, le=2147483647)
    thumbnail: str = Field("", max_length=500)


class LessonVideoIn(VideoIn):
    language: str = Field("en", min_length=2, max_length=10)


class VideoOut(Schema):
    media_asset_id: UUID
    provider: str
    provider_id: str
    duration_sec: int | None
    thumbnail: str
    language: str


def video_out(asset: MediaAsset, language: str | None = None) -> dict:
    return dict(media_asset_id=asset.id, provider=asset.provider, provider_id=asset.provider_id,
                duration_sec=asset.duration_sec, thumbnail=asset.thumbnail, language=language or asset.language)


def _uses(asset: MediaAsset) -> int:
    """How many rows anywhere point at this video or image."""
    return sum(
        rel.related_model._base_manager.filter(**{rel.field.name: asset.pk}).count()
        for rel in MediaAsset._meta.get_fields(include_hidden=True)
        if rel.auto_created and not rel.concrete
    )


def put_video(request, current: MediaAsset | None, video: dict, *, field: str, title: str, language: str,
              private: bool) -> MediaAsset:
    """`current` changed to play `video`, or a new row when there is none or
    something else also shows it."""
    values = {"provider": video["provider"], "provider_id": video["provider_id"].strip(),
              "duration_sec": video["duration_sec"] or None, "thumbnail": video["thumbnail"].strip()}
    same = current is not None and (current.provider, current.provider_id) == (values["provider"], values["provider_id"])
    if same and all(getattr(current, k) == v for k, v in values.items()):
        return current
    if not same and not metadata.supports(values["provider"], values["provider_id"]):
        raise ValidationError({field: "That isn’t a YouTube or Vimeo video."})
    if current is not None and (same or _uses(current) == 1):
        before = audit.snapshot(current)
        for name, value in values.items():
            setattr(current, name, value)
        current.full_clean()
        current.save()
        audit.record(request, "media_asset.update", current, before=before, after=audit.snapshot(current))
        return current
    asset = MediaAsset(kind=MediaAsset.Kind.VIDEO, title=title[:200], language=language, is_private=private, **values)
    asset.full_clean()
    asset.save()
    audit.record(request, "media_asset.create", asset, after=audit.snapshot(asset))
    return asset


def drop_if_unused(request, asset: MediaAsset) -> None:
    """A video taken off the only thing that showed it goes too."""
    if asset.kind == MediaAsset.Kind.VIDEO and not _uses(asset):
        audit.record(request, "media_asset.delete", asset, before=audit.snapshot(asset))
        asset.delete()


def _once(ids: list, field: str) -> None:
    if len(set(ids)) != len(ids):
        raise ValidationError({field: "The same one is listed twice."})


def _found(rows, ids: list, field: str, one: str) -> None:
    if rows.filter(id__in=ids).count() != len(ids):
        raise ValidationError({field: f"One of those {one} no longer exists."})


# --- Lessons ------------------------------------------------------------------------------


class LessonPracticeIn(Schema):
    practice_id: UUID
    starts_at_sec: int | None = Field(None, ge=0, le=2147483647)


class LessonPracticeOut(LessonPracticeIn):
    title: str
    status: str


def _lesson_write(request, lesson: Lesson, data: dict) -> None:
    if data.get("videos") is not None:
        videos = {v["language"]: v for v in data["videos"]}
        _once([v["language"] for v in data["videos"]], "videos")
        rows = {m.language: m for m in lesson.media.select_related("media_asset")}
        for language, video in videos.items():
            row = rows.get(language)
            asset = put_video(request, row.media_asset if row else None, video, field="videos", title=lesson.title,
                              language=language, private=True)
            if row is None:
                row = LessonMedia.objects.create(lesson=lesson, media_asset=asset, language=language)
                audit.record(request, "lesson_media.create", row, after=audit.snapshot(row))
            elif row.media_asset_id != asset.id:
                before = audit.snapshot(row)
                row.media_asset = asset
                row.save()
                audit.record(request, "lesson_media.update", row, before=before, after=audit.snapshot(row))
        for language in rows.keys() - videos.keys():
            row = rows[language]
            audit.record(request, "lesson_media.delete", row, before=audit.snapshot(row))
            asset = row.media_asset
            row.delete()
            drop_if_unused(request, asset)
    if data.get("practices") is not None:
        links = data["practices"]
        ids = [link["practice_id"] for link in links]
        _once(ids, "practices")
        _found(Practice.objects, ids, "practices", "practices")
        _replace_links(request, lesson, [
            LessonPractice(lesson=lesson, practice_id=link["practice_id"], starts_at_sec=link["starts_at_sec"], position=n)
            for n, link in enumerate(links)
        ])


def _links(owner: Lesson | Practice) -> list[dict]:
    rows = owner.lesson_practices.order_by("lesson_id", "practice_id")
    return [{"lesson_id": str(r.lesson_id), "practice_id": str(r.practice_id), "starts_at_sec": r.starts_at_sec,
             "position": r.position} for r in rows]


def _replace_links(request, owner: Lesson | Practice, wanted: list[LessonPractice]) -> None:
    before = _links(owner)
    keep = {(w.lesson_id, w.practice_id): w for w in wanted}
    for row in owner.lesson_practices.all():
        new = keep.pop((row.lesson_id, row.practice_id), None)
        if new is None:
            row.delete()
        elif (row.starts_at_sec, row.position) != (new.starts_at_sec, new.position):
            row.starts_at_sec, row.position = new.starts_at_sec, new.position
            row.save()
    for new in keep.values():
        new.save()
    after = _links(owner)
    if before != after:
        audit.record(request, f"{owner._meta.db_table}.link", owner, before={"links": before}, after={"links": after})


def _lesson_read(lesson: Lesson) -> dict:
    media = sorted(lesson.media.select_related("media_asset"), key=lambda m: (m.language != "en", m.language))
    return {
        "videos": [video_out(m.media_asset, m.language) for m in media],
        "practices": [
            dict(practice_id=p.practice_id, starts_at_sec=p.starts_at_sec, title=p.practice.title, status=p.practice.status)
            for p in lesson.lesson_practices.select_related("practice").order_by("position", "created_at")
        ],
        "learners": lesson.progress.count(),
    }


LESSON = Attached(
    inputs={"videos": (list[LessonVideoIn] | None, None), "practices": (list[LessonPracticeIn] | None, None)},
    outputs={"videos": (list[VideoOut], ...), "practices": (list[LessonPracticeOut], ...), "learners": (int, ...)},
    write=_lesson_write, read=_lesson_read,
)


# --- Practices ----------------------------------------------------------------------------


class PracticeLessonIn(Schema):
    lesson_id: UUID
    starts_at_sec: int | None = Field(None, ge=0, le=2147483647)


class PracticeLessonOut(PracticeLessonIn):
    title: str
    course: str
    course_id: UUID


def _practice_write(request, practice: Practice, data: dict) -> None:
    if "video" in data:
        current, video = practice.media_asset, data["video"]
        asset = put_video(request, current, video, field="video", title=practice.title, language="en",
                          private=True) if video else None
        if practice.media_asset_id != (asset.id if asset else None):
            practice.media_asset = asset
            practice.save(update_fields=["media_asset", "updated_at"])
            if current and not asset:
                drop_if_unused(request, current)
    if data.get("lessons") is not None:
        ids = [link["lesson_id"] for link in data["lessons"]]
        _once(ids, "lessons")
        _found(Lesson.objects, ids, "lessons", "lessons")
        # Each lesson keeps its own order; a new practice goes to its end.
        order = dict(practice.lesson_practices.values_list("lesson_id", "position"))
        last = dict(LessonPractice.objects.filter(lesson_id__in=ids).values_list("lesson_id")
                    .annotate(n=models.Max("position")))
        _replace_links(request, practice, [
            LessonPractice(practice=practice, lesson_id=link["lesson_id"], starts_at_sec=link["starts_at_sec"],
                           position=order.get(link["lesson_id"], last.get(link["lesson_id"], -1) + 1))
            for link in data["lessons"]
        ])


def _practice_read(practice: Practice) -> dict:
    rows = practice.lesson_practices.select_related("lesson__course").order_by("lesson__course__title", "lesson__position")
    return {
        "video": video_out(practice.media_asset) if practice.media_asset else None,
        "lessons": [dict(lesson_id=r.lesson_id, starts_at_sec=r.starts_at_sec, title=r.lesson.title,
                         course=r.lesson.course.title, course_id=r.lesson.course_id) for r in rows],
    }


PRACTICE = Attached(
    inputs={"video": (VideoIn | None, None), "lessons": (list[PracticeLessonIn] | None, None)},
    outputs={"video": (VideoOut | None, ...), "lessons": (list[PracticeLessonOut], ...)},
    write=_practice_write, read=_practice_read,
)


# --- Content ------------------------------------------------------------------------------


class TagRef(Schema):
    id: UUID
    name: str


def _content_write(request, item: ContentItem, data: dict) -> None:
    if "video" in data:
        row = item.media.filter(role=ContentMedia.Role.PRIMARY).select_related("media_asset").first()
        video = data["video"]
        if video:
            asset = put_video(request, row.media_asset if row else None, video, field="video", title=item.title,
                              language=item.language, private=item.visibility != Visibility.PUBLIC)
            if row is None:
                row = ContentMedia.objects.create(content_item=item, media_asset=asset)
                audit.record(request, "content_media.create", row, after=audit.snapshot(row))
            elif row.media_asset_id != asset.id:
                before = audit.snapshot(row)
                row.media_asset = asset
                row.save()
                audit.record(request, "content_media.update", row, before=before, after=audit.snapshot(row))
        elif row and row.media_asset.kind == MediaAsset.Kind.VIDEO:
            audit.record(request, "content_media.delete", row, before=audit.snapshot(row))
            asset = row.media_asset
            row.delete()
            drop_if_unused(request, asset)
    if data.get("tag_ids") is not None:
        wanted = data["tag_ids"]
        _once(wanted, "tag_ids")
        _found(Tag.objects, wanted, "tag_ids", "topics")
        had = set(item.content_tags.values_list("tag_id", flat=True))
        if had != set(wanted):
            item.content_tags.exclude(tag_id__in=wanted).delete()
            ContentTag.objects.bulk_create(ContentTag(content_item=item, tag_id=t) for t in wanted if t not in had)
            audit.record(request, "content_item.tag", item, before={"tags": sorted(map(str, had))},
                         after={"tags": sorted(map(str, wanted))})


def _content_read(item: ContentItem) -> dict:
    row = item.media.filter(role=ContentMedia.Role.PRIMARY).select_related("media_asset").first()
    return {
        "video": video_out(row.media_asset) if row and row.media_asset.kind == MediaAsset.Kind.VIDEO else None,
        "tags": [dict(id=ct.tag_id, name=ct.tag.name) for ct in item.content_tags.select_related("tag").order_by("tag__name")],
    }


CONTENT_ITEM = Attached(
    inputs={"video": (VideoIn | None, None), "tag_ids": (list[UUID] | None, None)},
    outputs={"video": (VideoOut | None, ...), "tags": (list[TagRef], ...)},
    write=_content_write, read=_content_read,
)


# --- Campaigns ----------------------------------------------------------------------------


class GalleryImageOut(Schema):
    id: UUID = Field(..., description="The photo's media id.")
    title: str
    thumbnail: str


def _campaign_write(request, campaign: Campaign, data: dict) -> None:
    wanted = data.get("image_ids")
    if wanted is None:
        return
    _once(wanted, "image_ids")
    _found(MediaAsset.objects.filter(kind=MediaAsset.Kind.IMAGE), wanted, "image_ids", "photos")
    had = list(campaign.images.values_list("image_id", flat=True))
    if had == wanted:
        return
    campaign.images.all().delete()
    CampaignImage.objects.bulk_create(CampaignImage(campaign=campaign, image_id=i, position=n) for n, i in enumerate(wanted))
    audit.record(request, "campaign.gallery", campaign, before={"images": list(map(str, had))},
                 after={"images": list(map(str, wanted))})


def _campaign_read(campaign: Campaign) -> dict:
    return {"gallery": [dict(id=i.image_id, title=i.image.title, thumbnail=i.image.thumbnail)
                        for i in campaign.images.select_related("image")]}


CAMPAIGN = Attached(
    inputs={"image_ids": (list[UUID] | None, Field(None, description="The photo gallery, first to last."))},
    outputs={"gallery": (list[GalleryImageOut], ...)},
    write=_campaign_write, read=_campaign_read,
)
