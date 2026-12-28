"""
Content rules. The API and the staff portal both go through these functions.

Who may open an item:
- PUBLIC: everyone.
- SIGNED_IN: anyone signed in.
- PROGRAM_MEMBERS: current members of `visibility_program` (checked with the
  same access check as courses).

Feeds list items a viewer may not open, marked `locked`, with their title,
summary and cover but never their body or playable ids. `open_item` is the only
function that returns those, and it raises `ItemLocked` first.

An item is live when it is PUBLISHED, its `published_at` has come, and its
`ends_at` (announcements) has not passed.
"""

import uuid
from datetime import datetime

from django.db import transaction
from django.db.models import Count, F, OuterRef, Prefetch, Q, QuerySet, Subquery
from django.utils import timezone

from apps.memberships.services import Viewer

from .models import (
    Campaign, ContentItem, ContentMedia, ContentProgress, ContentTag, Dismissal, Event, EventRsvp, Inspiration,
    InspirationReflection, InspirationSave, SavedItem,
)

PUBLISHED = ContentItem.Status.PUBLISHED
Visibility = ContentItem.Visibility
FEED_MAX = 50


class ItemLocked(Exception):
    """The viewer may see the item exists but not open it."""


class RsvpRefused(Exception):
    """The event is full, cancelled or not open for answers."""


# --- Access ------------------------------------------------------------------------


def item_locked(viewer: Viewer, item: ContentItem) -> bool:
    if item.visibility == Visibility.PUBLIC:
        return False
    if item.visibility == Visibility.SIGNED_IN:
        return not viewer.is_signed_in
    return not viewer.can_access(item.visibility_program.code)


# --- Reading items -----------------------------------------------------------------


def live_items(now: datetime | None = None) -> QuerySet[ContentItem]:
    now = now or timezone.now()
    return (
        ContentItem.objects.filter(status=PUBLISHED, published_at__lte=now, channel__is_active=True)
        .filter(Q(ends_at__isnull=True) | Q(ends_at__gt=now))
        .select_related("channel", "cover", "visibility_program")
        .prefetch_related(
            Prefetch("media", queryset=ContentMedia.objects.select_related("media_asset")),
            Prefetch("content_tags", queryset=ContentTag.objects.select_related("tag")),
        )
    )


def encode_cursor(item: ContentItem) -> str:
    return f"{item.published_at.isoformat()}~{item.id}"


def _after_cursor(qs: QuerySet, cursor: str) -> QuerySet:
    """Raises ValueError for a cursor this API did not issue."""
    published_at, _, item_id = cursor.partition("~")
    at, item_id = datetime.fromisoformat(published_at), uuid.UUID(item_id)
    return qs.filter(Q(published_at__lt=at) | Q(published_at=at, id__lt=item_id))


def feed(*, channel: str | None = None, type: str | None = None, tag: str | None = None,
         query: str | None = None, cursor: str | None = None, limit: int = 20) -> tuple[list[ContentItem], str | None]:
    """Live items, newest first, a page at a time. Pass the returned cursor to
    get the next page; None means there is no more."""
    qs = live_items()
    if channel:
        qs = qs.filter(channel__code=channel)
    if type:
        qs = qs.filter(type=type)
    if tag:
        qs = qs.filter(content_tags__tag__slug=tag)
    if query:
        qs = qs.filter(Q(title__icontains=query) | Q(summary__icontains=query))
    if cursor:
        qs = _after_cursor(qs, cursor)
    limit = max(1, min(limit, FEED_MAX))
    items = list(qs.order_by("-published_at", "-id")[: limit + 1])
    more = len(items) > limit
    items = items[:limit]
    return items, (encode_cursor(items[-1]) if more else None)


# --- The library: filters, sorting and a total ------------------------------------

LIBRARY_KINDS = ("VIDEO", "AUDIO", "WRITTEN")  # WRITTEN: no main video or audio
LIBRARY_LENGTHS = {  # by the main media's length, in seconds
    "SHORT": (None, 600),
    "MEDIUM": (600, 1800),
    "LONG": (1800, None),
}
LIBRARY_SORTS = ("NEWEST", "OLDEST", "SHORTEST", "LONGEST")


def _with_primary(qs: QuerySet) -> QuerySet:
    primary = ContentMedia.objects.filter(content_item=OuterRef("pk"), role=ContentMedia.Role.PRIMARY)
    return qs.annotate(
        primary_kind=Subquery(primary.values("media_asset__kind")[:1]),
        primary_length=Subquery(primary.values("media_asset__duration_sec")[:1]),
    )


def library_items(*, channels=(), types=(), kinds=(), lengths=(), languages=(), tags=(), open_only=False,
                  query: str | None = None) -> QuerySet[ContentItem]:
    """Live items matching every filter given; within one filter, any value
    matches. Lists items the viewer may not open too (cards mark them locked).
    Unknown kinds or lengths raise ValueError."""
    qs = _with_primary(live_items())
    if channels:
        qs = qs.filter(channel__code__in=channels)
    if types:
        qs = qs.filter(type__in=types)
    if kinds:
        if unknown := set(kinds) - set(LIBRARY_KINDS):
            raise ValueError(f"Unknown kind: {', '.join(sorted(unknown))}")
        media = [k for k in kinds if k != "WRITTEN"]
        match = Q(primary_kind__in=media) if media else Q(pk__in=[])
        if "WRITTEN" in kinds:
            match |= Q(primary_kind__isnull=True)
        qs = qs.filter(match)
    if lengths:
        if unknown := set(lengths) - set(LIBRARY_LENGTHS):
            raise ValueError(f"Unknown length: {', '.join(sorted(unknown))}")
        match = Q(pk__in=[])
        for name in lengths:
            low, high = LIBRARY_LENGTHS[name]
            part = Q(primary_length__isnull=False)
            if low is not None:
                part &= Q(primary_length__gte=low)
            if high is not None:
                part &= Q(primary_length__lt=high)
            match |= part
        qs = qs.filter(match)
    if languages:
        qs = qs.filter(language__in=languages)
    if tags:
        qs = qs.filter(id__in=ContentTag.objects.filter(tag__slug__in=tags).values("content_item_id"))
    if open_only:
        qs = qs.filter(visibility=Visibility.PUBLIC)
    if query:
        qs = qs.filter(Q(title__icontains=query) | Q(summary__icontains=query))
    return qs


def sort_library(qs: QuerySet, sort: str) -> QuerySet:
    """Items without a length (written ones) come last when sorting by length."""
    return qs.order_by(*{
        "NEWEST": ("-published_at", "-id"),
        "OLDEST": ("published_at", "id"),
        "SHORTEST": (F("primary_length").asc(nulls_last=True), "-published_at", "-id"),
        "LONGEST": (F("primary_length").desc(nulls_last=True), "-published_at", "-id"),
    }[sort])


def library_facets(qs: QuerySet) -> dict:
    """How many of `qs` carry each tag and each language."""
    ids = qs.values("id")
    topics = (
        ContentTag.objects.filter(content_item_id__in=ids)
        .values("tag__slug", "tag__name").annotate(n=Count("content_item_id", distinct=True)).order_by("-n", "tag__name")
    )
    languages = (
        ContentItem.objects.filter(id__in=ids).values("language").annotate(n=Count("id")).order_by("-n", "language")
    )
    return {
        "total": qs.count(),
        "topics": [(t["tag__slug"], t["tag__name"], t["n"]) for t in topics],
        "languages": [(row["language"], row["n"]) for row in languages],
    }


def live_item(channel: str, slug: str) -> ContentItem | None:
    return live_items().filter(channel__code=channel, slug=slug).select_related("author").first()


def open_item(viewer: Viewer, item: ContentItem) -> ContentItem:
    """The item with its body and media for someone allowed to open it."""
    if item_locked(viewer, item):
        raise ItemLocked(item.pk)
    return item


def primary_media(item: ContentItem):
    """The main video or audio, whose thumbnail and duration describe the item
    in lists. Safe to show when locked; never send its ids."""
    for m in item.media.all():
        if m.role == ContentMedia.Role.PRIMARY:
            return m.media_asset
    return None


def announcements(viewer: Viewer) -> list[ContentItem]:
    """Live announcements the viewer may open and has not dismissed. One
    meant for a centre (apps/engagement) shows only to people of that centre."""
    from apps.engagement.services import centre_rule  # engagement builds on content

    qs = live_items().filter(type=ContentItem.Type.ANNOUNCEMENT).filter(centre_rule(viewer)).order_by("-published_at")
    if viewer.account is not None:
        dismissed = Dismissal.objects.filter(account=viewer.account).values("content_item_id")
        qs = qs.exclude(id__in=dismissed)
    return [item for item in qs if not item_locked(viewer, item)]


# --- Per-account state ---------------------------------------------------------------


def state_for(viewer: Viewer, items) -> tuple[set, dict]:
    """Which of `items` the viewer saved, and their progress: two queries."""
    if viewer.account is None or not items:
        return set(), {}
    saved = set(SavedItem.objects.filter(account=viewer.account, content_item__in=items)
                .values_list("content_item_id", flat=True))
    progress = {p.content_item_id: p for p in ContentProgress.objects.filter(account=viewer.account, content_item__in=items)}
    return saved, progress


def set_saved(viewer: Viewer, item: ContentItem, saved: bool) -> None:
    """Saving is allowed for locked items too: it is a bookmark, not access."""
    if saved:
        SavedItem.objects.get_or_create(account=viewer.account, content_item=item)
    else:
        SavedItem.objects.filter(account=viewer.account, content_item=item).delete()


def saved_items(viewer: Viewer, limit: int = 100) -> list[ContentItem]:
    ids = list(SavedItem.objects.filter(account=viewer.account).order_by("-created_at")
               .values_list("content_item_id", flat=True)[:limit])
    by_id = {i.id: i for i in live_items().filter(id__in=ids)}
    return [by_id[i] for i in ids if i in by_id]


@transaction.atomic
def save_progress(viewer: Viewer, item: ContentItem, *, position_sec: int, completed: bool = False) -> ContentProgress:
    """Same rules as lesson progress: one row per item, completion kept."""
    if item_locked(viewer, item):
        raise ItemLocked(item.pk)
    progress, _ = ContentProgress.objects.select_for_update().get_or_create(account=viewer.account, content_item=item)
    progress.position_sec = max(0, position_sec)
    if completed and progress.completed_at is None:
        progress.completed_at = timezone.now()
    progress.save()
    return progress


def continue_watching(viewer: Viewer, limit: int = 10) -> list[tuple[ContentItem, ContentProgress]]:
    rows = list(
        ContentProgress.objects.filter(account=viewer.account, completed_at__isnull=True, position_sec__gt=0)
        .order_by("-updated_at")[:limit]
    )
    by_id = {i.id: i for i in live_items().filter(id__in=[r.content_item_id for r in rows])}
    return [(by_id[r.content_item_id], r) for r in rows if r.content_item_id in by_id]


def dismiss(viewer: Viewer, item: ContentItem) -> None:
    Dismissal.objects.get_or_create(account=viewer.account, content_item=item)


# --- Events ----------------------------------------------------------------------------


def published_events() -> QuerySet[Event]:
    """Published and cancelled events (a cancelled event stays visible, marked
    as cancelled), with the number of people going."""
    return (
        Event.objects.exclude(status=Event.Status.DRAFT)
        .select_related("cover", "centre")
        .annotate(going_count=Count("rsvps", filter=Q(rsvps__status=EventRsvp.Status.GOING)))
    )


def upcoming_events(now: datetime | None = None) -> QuerySet[Event]:
    now = now or timezone.now()
    return published_events().filter(Q(ends_at__gte=now) | Q(ends_at__isnull=True, starts_at__gte=now)).order_by("starts_at")


def past_events(now: datetime | None = None) -> QuerySet[Event]:
    now = now or timezone.now()
    return published_events().filter(Q(ends_at__lt=now) | Q(ends_at__isnull=True, starts_at__lt=now)).order_by("-starts_at")


def rsvps_for(viewer: Viewer, events) -> dict:
    if viewer.account is None or not events:
        return {}
    rows = EventRsvp.objects.filter(person=viewer.account.person, event__in=events)
    return {r.event_id: r.status for r in rows}


@transaction.atomic
def rsvp(viewer: Viewer, event: Event, status: str) -> EventRsvp:
    """Answer an invitation. The event row is locked so two last-seat answers
    cannot both get in when there is a capacity."""
    event = Event.objects.select_for_update().get(pk=event.pk)
    if event.status != Event.Status.PUBLISHED:
        raise RsvpRefused("This event is not taking answers.")
    person = viewer.account.person
    current = EventRsvp.objects.filter(event=event, person=person).first()
    if status == EventRsvp.Status.GOING and event.capacity is not None and (current is None or current.status != status):
        going = EventRsvp.objects.filter(event=event, status=EventRsvp.Status.GOING).count()
        if going >= event.capacity:
            raise RsvpRefused("This event is full.")
    answer, _ = EventRsvp.objects.update_or_create(event=event, person=person, defaults={"status": status})
    return answer


# --- Campaigns --------------------------------------------------------------------------


def active_campaigns() -> QuerySet[Campaign]:
    return Campaign.objects.filter(status=Campaign.Status.ACTIVE).select_related("cover")


def visible_campaigns() -> QuerySet[Campaign]:
    """Active and closed campaigns can be opened by link; drafts cannot."""
    return Campaign.objects.exclude(status=Campaign.Status.DRAFT).select_related("cover")



# --- Daily inspiration ---------------------------------------------------------------


def shown_inspirations(today=None) -> QuerySet[Inspiration]:
    """Published inspirations whose day has come, newest first. A day ahead
    stays hidden until it arrives, even when published."""
    today = today or timezone.localdate()
    return (
        Inspiration.objects.filter(status=Inspiration.Status.PUBLISHED, date__lte=today)
        .select_related("cover", "audio", "related_item__channel")
        .order_by("-date")
    )


def todays_inspiration(today=None) -> Inspiration | None:
    """Today's, or the most recent earlier one when today has none."""
    return shown_inspirations(today).first()


def shown_inspiration(identifier: str) -> Inspiration | None:
    """One shown inspiration by id or slug, so links work either way."""
    shown = shown_inspirations()
    try:
        return shown.filter(pk=uuid.UUID(identifier)).first()
    except ValueError:
        return shown.filter(slug=identifier).first()


def inspiration_neighbours(inspiration: Inspiration) -> tuple[Inspiration | None, Inspiration | None]:
    """The shown inspirations just before and just after it, by day."""
    shown = shown_inspirations()
    previous = shown.filter(date__lt=inspiration.date).first()
    following = shown.filter(date__gt=inspiration.date).order_by("date").first()
    return previous, following


def related_inspirations(inspiration: Inspiration, limit: int = 4) -> list[Inspiration]:
    return list(shown_inspirations().exclude(pk=inspiration.pk)[:limit])


def saved_inspiration_ids(viewer: Viewer, inspirations) -> set:
    if viewer.account is None:
        return set()
    return set(InspirationSave.objects.filter(account=viewer.account, inspiration__in=inspirations)
               .values_list("inspiration_id", flat=True))


def has_reflected(viewer: Viewer, inspiration: Inspiration) -> bool:
    return viewer.account is not None and InspirationReflection.objects.filter(
        account=viewer.account, inspiration=inspiration).exists()


def set_inspiration_saved(viewer: Viewer, inspiration: Inspiration, saved: bool) -> None:
    if saved:
        InspirationSave.objects.get_or_create(account=viewer.account, inspiration=inspiration)
    else:
        InspirationSave.objects.filter(account=viewer.account, inspiration=inspiration).delete()


def set_reflected(viewer: Viewer, inspiration: Inspiration, reflected: bool) -> None:
    if reflected:
        InspirationReflection.objects.get_or_create(account=viewer.account, inspiration=inspiration)
    else:
        InspirationReflection.objects.filter(account=viewer.account, inspiration=inspiration).delete()
