"""Small builders for content, shared by the content tests."""

from datetime import timedelta

from django.utils import timezone

from apps.content.models import Channel, ContentItem, ContentMedia, ContentTag, Event, Tag
from apps.media.models import MediaAsset
from apps.memberships.models import Program

Visibility = ContentItem.Visibility


def make_item(slug, *, channel=Channel.MASTER, type=ContentItem.Type.TEACHING, visibility=Visibility.PUBLIC,
              program=None, status=ContentItem.Status.PUBLISHED, published_at=None, ends_at=None,
              video=True, tags=(), minutes_ago=60, **fields) -> ContentItem:
    if visibility == Visibility.PROGRAM_MEMBERS and program is None:
        program = Program.INNER_SPACE
    item = ContentItem.objects.create(
        channel=Channel.objects.get(code=channel), type=type, slug=slug, title=slug.replace("-", " ").title(),
        summary=f"About {slug}", body=f"The full text of {slug}.", visibility=visibility,
        visibility_program=Program.objects.get(code=program) if program else None, status=status,
        published_at=published_at or (timezone.now() - timedelta(minutes=minutes_ago)) if status == "PUBLISHED" else published_at,
        ends_at=ends_at, **fields,
    )
    if video:
        asset = MediaAsset.objects.create(
            kind=MediaAsset.Kind.VIDEO, provider=MediaAsset.Provider.YOUTUBE, provider_id=video_id(slug),
            language="en", duration_sec=900, thumbnail=f"https://img.example/{slug}.jpg",
        )
        ContentMedia.objects.create(content_item=item, media_asset=asset)
    for t in tags:
        ContentTag.objects.create(content_item=item, tag=Tag.objects.get_or_create(slug=t, defaults={"name": t.title()})[0])
    return item


def video_id(slug) -> str:
    return f"yt-{slug}"


def make_event(slug, *, days=7, capacity=None, status=Event.Status.PUBLISHED, **fields) -> Event:
    starts = timezone.now() + timedelta(days=days)
    return Event.objects.create(slug=slug, title=slug.title(), starts_at=starts, capacity=capacity, status=status, **fields)
