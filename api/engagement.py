"""
The app's announcements, inbox, notification preferences, push devices,
saved things, event reminders and search.

Announcements can be read without signing in (guests see those for
everyone); everything personal needs a token. Nothing here hands out a
locked item's body or a playable id: saved and search results are cards.
"""

from datetime import datetime, time
from typing import Literal
from uuid import UUID

from django.shortcuts import get_object_or_404
from ninja import Field, Query, Router, Schema, Status
from ninja.errors import HttpError

from apps.content import services as content
from apps.content.models import ContentItem, Event
from apps.engagement import services
from apps.music import services as music
from apps.engagement.models import Notification, NotificationPreference, PushDevice
from apps.learning.services import Viewer

from .content import (
    EventOut, InspirationCardOut, ItemCardOut, _cards, _event_lookup, _event_out, _image,
    _inspiration_card,
)
from .security import bearer_auth, optional_bearer_auth, signed_in_account

announcements_router = Router(tags=["announcements"], auth=optional_bearer_auth)
notifications_router = Router(tags=["notifications"], auth=bearer_auth)
devices_router = Router(tags=["notifications"], auth=optional_bearer_auth)
saved_router = Router(tags=["saved"], auth=bearer_auth)
event_extras_router = Router(tags=["events"], auth=bearer_auth)
reminders_router = Router(tags=["events"], auth=bearer_auth)
search_router = Router(tags=["search"], auth=optional_bearer_auth)


def _viewer(request) -> Viewer:
    return Viewer.of(signed_in_account(request))


# --- Announcements -------------------------------------------------------------------


class EngagementCentreOut(Schema):
    id: UUID
    slug: str
    name: str


class AnnouncementOut(Schema):
    id: UUID
    channel: str
    slug: str
    title: str
    summary: str = Field(description="The authored summary, else the start of the text.")
    body: str = Field(description="Markdown.")
    audience: str = Field(description="Who it is for, in the app's words: public, members or students.")
    visibility: str
    program: str | None
    centre: EngagementCentreOut | None = Field(description="Only people of this centre see it.")
    image: str | None
    link_url: str | None
    link_label: str | None
    pinned: bool = Field(description="Pinned now (a pin past its end date is not).")
    pinned_until: datetime | None
    is_read: bool = Field(description="Always true for a guest, who has no unread dots.")
    published_at: datetime


class AnnouncementPageOut(Schema):
    items: list[AnnouncementOut]
    count: int
    next_offset: int | None = Field(description="Pass as `offset` for the next page; null at the end.")


def _announcement_out(item: ContentItem, read: set | None) -> dict:
    setting = services.setting_of(item)
    pinned = bool(getattr(item, "pinned_now", False))
    centre = setting.centre if setting else None
    return dict(
        id=item.id, channel=item.channel.code, slug=item.slug, title=item.title, summary=services.summary_of(item),
        body=item.body, audience=services.audience_label(item), visibility=item.visibility,
        program=item.visibility_program.code if item.visibility_program else None,
        centre=EngagementCentreOut(id=centre.id, slug=centre.slug, name=centre.name) if centre else None,
        image=_image(item.cover), link_url=item.link_url or None, link_label=item.link_label or None,
        pinned=pinned, pinned_until=setting.pinned_until if pinned and setting else None,
        is_read=True if read is None else item.id in read, published_at=item.published_at,
    )


class AnnouncementFilters(Schema):
    audience: str | None = Field(None, description="The app's chips: everyone, members, students or centre. "
                                                   "Anything else lists them all.")
    pinned: bool = Field(False, description="Only those pinned now.")
    offset: int = Field(0, ge=0)
    limit: int = Field(20, ge=1, le=50)


@announcements_router.get("", response=AnnouncementPageOut, summary="Announcements for me")
def list_announcements(request, filters: Query[AnnouncementFilters]):
    """Live announcements the reader may see: their audience, and their
    centre when one is named. Pinned now first, then newest first."""
    viewer = _viewer(request)
    qs = services.visible_announcements(viewer)
    if filters.audience in services.AUDIENCE_FILTERS:
        qs = qs.filter(services.AUDIENCE_FILTERS[filters.audience])
    if filters.pinned:
        qs = qs.filter(pinned_now=True)
    total = qs.count()
    page = list(qs[filters.offset:filters.offset + filters.limit])
    read = services.read_ids(viewer, page)
    end = filters.offset + len(page)
    return AnnouncementPageOut(items=[_announcement_out(i, read) for i in page], count=total,
                               next_offset=end if end < total else None)


class MarkedOut(Schema):
    marked: int


@announcements_router.post("/read-all", response=MarkedOut, auth=bearer_auth, summary="Mark all read")
def read_all_announcements(request):
    """Every announcement the reader can see now, and nothing else."""
    return MarkedOut(marked=services.mark_all_read(_viewer(request)))


def _visible(request, item_id: UUID) -> tuple[Viewer, ContentItem]:
    """404 for anything the reader may not see, never 403, so ids cannot be probed."""
    viewer = _viewer(request)
    return viewer, get_object_or_404(services.visible_announcements(viewer), id=item_id)


@announcements_router.get("/{uuid:item_id}", response=AnnouncementOut, summary="An announcement")
def get_announcement(request, item_id: UUID):
    viewer, item = _visible(request, item_id)
    return _announcement_out(item, services.read_ids(viewer, [item]))


@announcements_router.post("/{uuid:item_id}/read", response={204: None}, auth=bearer_auth, summary="Clear its unread dot")
def read_announcement(request, item_id: UUID):
    viewer, item = _visible(request, item_id)
    services.mark_read(viewer, item)
    return Status(204, None)


# --- The inbox ---------------------------------------------------------------------------


class NotificationOut(Schema):
    id: UUID
    title: str
    body: str
    data: dict = Field(description="type, the ids it needs and route (see docs/mobile-api.md).")
    is_read: bool
    created_at: datetime


class NotificationPageOut(Schema):
    items: list[NotificationOut]
    count: int
    next_offset: int | None


def _notification_out(n: Notification) -> dict:
    return dict(id=n.id, title=n.title, body=n.body, data=n.data, is_read=n.read_at is not None,
                created_at=n.created_at)


@notifications_router.get("", response=NotificationPageOut, summary="My inbox")
def list_notifications(request, unread: bool = False, offset: int = Query(0, ge=0),
                       limit: int = Query(20, ge=1, le=50)):
    qs = services.inbox(request.user, unread_only=unread)
    total = qs.count()
    page = list(qs[offset:offset + limit])
    end = offset + len(page)
    return NotificationPageOut(items=[_notification_out(n) for n in page], count=total,
                               next_offset=end if end < total else None)


class UnreadCountOut(Schema):
    unread_count: int


@notifications_router.get("/unread-count", response=UnreadCountOut, summary="How many are unread")
def unread_count(request):
    return UnreadCountOut(unread_count=services.inbox(request.user, unread_only=True).count())


class ReadAllOut(Schema):
    marked: int
    ids: list[UUID] = Field(description="What was marked, for Undo.")


@notifications_router.post("/read-all", response=ReadAllOut, summary="Mark all as read")
def read_all_notifications(request):
    ids = services.mark_all_notifications_read(request.user)
    return ReadAllOut(marked=len(ids), ids=ids)


class IdsIn(Schema):
    ids: list[UUID] = Field(max_length=500)


class UpdatedOut(Schema):
    updated: int


@notifications_router.post("/mark-unread", response=UpdatedOut, summary="Undo mark all as read")
def mark_unread(request, body: IdsIn):
    """Only my own; other ids are ignored."""
    return UpdatedOut(updated=services.mark_unread(request.user, body.ids))


class PreferencesOut(Schema):
    announcements: bool
    replies: bool
    reminders: bool
    daily_inspiration: bool
    giving: bool
    sms_bookings: bool
    email: bool
    quiet_hours_enabled: bool
    quiet_start: str = Field(description="HH:MM in the phone's time zone.")
    quiet_end: str


class PreferencesIn(Schema):
    announcements: bool | None = None
    replies: bool | None = None
    reminders: bool | None = None
    daily_inspiration: bool | None = None
    giving: bool | None = None
    sms_bookings: bool | None = None
    email: bool | None = None
    quiet_hours_enabled: bool | None = None
    quiet_start: time | None = None
    quiet_end: time | None = None


def _preferences_out(p: NotificationPreference) -> dict:
    out = {name: getattr(p, name) for name in PreferencesOut.model_fields if not name.startswith("quiet_s")}
    out["quiet_start"] = p.quiet_start.strftime("%H:%M") if hasattr(p.quiet_start, "strftime") else str(p.quiet_start)[:5]
    out["quiet_end"] = p.quiet_end.strftime("%H:%M") if hasattr(p.quiet_end, "strftime") else str(p.quiet_end)[:5]
    return out


@notifications_router.get("/preferences", response=PreferencesOut, summary="What I want pushed")
def get_preferences(request):
    return _preferences_out(services.preferences(request.user))


@notifications_router.patch("/preferences", response=PreferencesOut, summary="Change what I want pushed",
                            description="Only the fields sent change.")
def set_preferences(request, body: PreferencesIn):
    prefs = services.preferences(request.user)
    for name, value in body.model_dump(exclude_unset=True).items():
        if value is not None:
            setattr(prefs, name, value)
    prefs.full_clean()
    prefs.save()
    prefs.refresh_from_db()
    return _preferences_out(prefs)


@notifications_router.get("/{uuid:notification_id}", response=NotificationOut, summary="One notification")
def get_notification(request, notification_id: UUID):
    return _notification_out(get_object_or_404(Notification, id=notification_id, account=request.user))


@notifications_router.post("/{uuid:notification_id}/read", response=UpdatedOut, summary="Mark one read")
def read_notification(request, notification_id: UUID):
    from django.utils import timezone

    updated = Notification.objects.filter(id=notification_id, account=request.user, read_at__isnull=True).update(
        read_at=timezone.now())
    return UpdatedOut(updated=updated)


@notifications_router.delete("/{uuid:notification_id}", response={204: None}, summary="Delete one")
def delete_notification(request, notification_id: UUID):
    get_object_or_404(Notification, id=notification_id, account=request.user).delete()
    return Status(204, None)


# --- Push devices ------------------------------------------------------------------------


class DeviceIn(Schema):
    token: str = Field(min_length=1, max_length=512)
    platform: str = Field(description="IOS or ANDROID (any case).")
    registration_key: str | None = Field(None, max_length=64,
                                         description="The app's own random id for this install.")
    locale: str | None = None
    timezone: str | None = None
    app_version: str | None = None
    permission_status: str | None = None


class DeviceKeyIn(Schema):
    registration_key: str = Field(min_length=1, max_length=64)


class RegisteredOut(Schema):
    registered: bool


@devices_router.post("", response=RegisteredOut, summary="Register this phone for pushes",
                     description="Signed in: the phone gets this person's pushes. A guest's phone gets "
                                 "announcements for everyone. Sending the same token again refreshes it.")
def register_device(request, body: DeviceIn):
    platform = body.platform.strip().upper()
    if platform not in PushDevice.Platform.values:
        from django.core.exceptions import ValidationError

        raise ValidationError({"platform": "IOS or ANDROID."})
    details = body.model_dump(exclude={"token", "platform"})
    services.register_device(signed_in_account(request), token=body.token.strip(), platform=platform, **details)
    return RegisteredOut(registered=True)


@devices_router.post("/unregister", response={204: None}, summary="Stop pushes to this phone",
                     description="By the install's registration key; tokens never go in a URL.")
def unregister_device(request, body: DeviceKeyIn):
    services.unregister_device(body.registration_key.strip())
    return Status(204, None)


# --- Saved things ------------------------------------------------------------------------

SaveKind = Literal["teaching", "inspiration", "event", "course", "practice", "track", "playlist"]


class SavedCourseOut(Schema):
    id: UUID
    slug: str
    title: str
    subtitle: str
    program: str
    cover_image: str | None
    locked: bool


class SavedPracticeOut(Schema):
    id: UUID
    slug: str
    title: str
    summary: str
    duration_sec: int | None
    locked: bool


class SavedTrackOut(Schema):
    id: UUID
    slug: str
    title: str
    kind: str
    credit: str
    duration_sec: int | None
    cover_image: str | None
    locked: bool = Field(description="Its audio comes only from `GET /v1/music/tracks/<id>`.")


class SavedPlaylistOut(Schema):
    id: UUID
    slug: str
    title: str
    description: str


class SavedEntryOut(Schema):
    kind: str
    id: UUID
    saved_at: datetime
    title: str
    image: str | None
    duration_sec: int | None
    item: ItemCardOut | None = Field(description="kind teaching: the item's card (never its body).")
    inspiration: InspirationCardOut | None
    event: EventOut | None
    course: SavedCourseOut | None
    practice: SavedPracticeOut | None
    track: SavedTrackOut | None = None
    playlist: SavedPlaylistOut | None = None


class SavedListOut(Schema):
    counts: dict[str, int] = Field(description="How many of each kind (the chips), whatever `kind` asks for.")
    total: int
    items: list[SavedEntryOut]


def _saved_entries(viewer: Viewer, rows) -> list[dict]:
    items = _cards(viewer, [t for k, t, _ in rows if k == "teaching"])
    cards = {c["id"]: c for c in items}
    events = [t for k, t, _ in rows if k == "event"]
    rsvps = content.rsvps_for(viewer, events)
    practices = [t for k, t, _ in rows if k == "practice"]
    programs = services.practice_programs(practices)
    out = []
    for kind, thing, saved_at in rows:
        entry = dict(kind=kind, id=thing.id, saved_at=saved_at, item=None, inspiration=None, event=None, course=None,
                     practice=None, duration_sec=None)
        if kind == "teaching":
            card = cards[thing.id]
            entry.update(title=card["title"], image=card["thumbnail"], duration_sec=card["duration_sec"], item=card)
        elif kind == "inspiration":
            card = _inspiration_card(thing, {thing.id})
            entry.update(title=card["title"], image=card["cover_image"], inspiration=card)
        elif kind == "event":
            entry.update(title=thing.title, image=_image(thing.cover), event=_event_out(thing, viewer, rsvps.get(thing.id)))
            if thing.ends_at:
                entry["duration_sec"] = int((thing.ends_at - thing.starts_at).total_seconds())
        elif kind == "course":
            entry.update(title=thing.title, image=_image(thing.cover), course=SavedCourseOut(
                id=thing.id, slug=thing.slug, title=thing.title, subtitle=thing.subtitle, program=thing.program.code,
                cover_image=_image(thing.cover), locked=viewer.course_locked(thing)))
        elif kind == "track":
            cover = _image(thing.cover)
            entry.update(title=thing.title, image=cover, duration_sec=thing.audio.duration_sec, track=SavedTrackOut(
                id=thing.id, slug=thing.slug, title=thing.title, kind=thing.kind, credit=thing.credit,
                duration_sec=thing.audio.duration_sec, cover_image=cover,
                locked=music.track_locked(viewer, thing)))
        elif kind == "playlist":
            entry.update(title=thing.title, image=None, playlist=SavedPlaylistOut(
                id=thing.id, slug=thing.slug, title=thing.title, description=thing.description))
        else:
            asset = thing.media_asset
            duration = asset.duration_sec if asset else None
            entry.update(title=thing.title, image=_image(asset), duration_sec=duration, practice=SavedPracticeOut(
                id=thing.id, slug=thing.slug, title=thing.title, summary=thing.summary, duration_sec=duration,
                locked=services.practice_locked(viewer, programs.get(thing.id))))
        out.append(entry)
    return out


@saved_router.get("", response=SavedListOut, summary="What I saved")
def list_saved(request, kind: SaveKind | None = None):
    """Newest first. Things that were taken down are left out, not shown broken."""
    viewer = _viewer(request)
    rows = services.saved_rows(viewer)
    counts = {k: 0 for k in services.SAVE_KINDS}
    for k, _, _ in rows:
        counts[k] += 1
    if kind:
        rows = [r for r in rows if r[0] == kind]
    return SavedListOut(counts=counts, total=sum(counts.values()), items=_saved_entries(viewer, rows))


class SavedOut(Schema):
    kind: str
    id: UUID
    saved: bool


def _set_saved(request, kind: str, identifier: str, saved: bool) -> SavedOut:
    target = services.find_target(kind, identifier)
    if target is None:
        raise HttpError(404, "Not found.")
    services.set_saved(_viewer(request), kind, target, saved)
    return SavedOut(kind=kind, id=target.id, saved=saved)


@saved_router.put("/{kind}/{identifier}", response=SavedOut, summary="Save something",
                  description="A teaching by id; an inspiration, event, course or practice by id or slug. "
                              "Saving twice is fine.")
def save(request, kind: SaveKind, identifier: str):
    return _set_saved(request, kind, identifier, True)


@saved_router.delete("/{kind}/{identifier}", response=SavedOut, summary="Unsave something")
def unsave(request, kind: SaveKind, identifier: str):
    return _set_saved(request, kind, identifier, False)


# --- Event reminders and my state on an event ----------------------------------------------


class EventMineOut(Schema):
    saved: bool
    reminder: bool = Field(description="A push comes shortly before it starts.")


def _event(identifier: str) -> Event:
    return get_object_or_404(content.published_events(), **_event_lookup(identifier))


def _mine(account, event: Event) -> EventMineOut:
    return EventMineOut(saved=event.id in services.saved_ids(account, "event", [event]),
                        reminder=event.id in services.reminder_event_ids(account))


@event_extras_router.get("/{identifier}/mine", response=EventMineOut, summary="Have I saved it or asked to be reminded")
def event_mine(request, identifier: str):
    return _mine(request.user, _event(identifier))


@event_extras_router.put("/{identifier}/reminder", response=EventMineOut, summary="Remind me before it starts",
                         description="By id or slug. 409 for a cancelled event.")
def remind_me(request, identifier: str):
    event = _event(identifier)
    if event.status != Event.Status.PUBLISHED:
        raise HttpError(409, "This event is cancelled.")
    services.set_reminder(request.user, event, True)
    return _mine(request.user, event)


@event_extras_router.delete("/{identifier}/reminder", response=EventMineOut, summary="No reminder")
def no_reminder(request, identifier: str):
    event = _event(identifier)
    services.set_reminder(request.user, event, False)
    return _mine(request.user, event)


class ReminderOut(Schema):
    event_id: UUID
    starts_at: datetime
    title: str


@reminders_router.get("", response=list[ReminderOut], summary="Events I asked to be reminded of",
                         description="Upcoming ones, soonest first.")
def my_reminders(request):
    ids = services.reminder_event_ids(request.user)
    events = content.upcoming_events().filter(id__in=ids).exclude(status=Event.Status.CANCELLED)
    return [ReminderOut(event_id=e.id, starts_at=e.starts_at, title=e.title) for e in events]


# --- Search ------------------------------------------------------------------------------

SearchKind = Literal["teachings", "practices", "events", "centres", "announcements"]
PER_KIND = 10
CATEGORY_LIMIT = 30


class SearchResultOut(Schema):
    kind: str = Field(description="video, audio, written, course, practice, event, centre or announcement.")
    id: UUID
    slug: str | None
    channel: str | None = Field(description="Items only: the section it is in.")
    title: str
    subtitle: str
    description: str = Field(description="A summary only; never a locked text.")
    thumbnail: str | None
    duration_sec: int | None
    date: str | None = Field(description="Events: the start (date and time); others: a day.")
    audience: str
    locked: bool


class SearchOut(Schema):
    query: str
    total: int
    results: list[SearchResultOut]


def _teaching_results(viewer: Viewer, q: str, n: int) -> list[dict]:
    rows = []
    for card in _cards(viewer, list(services.matching_items(q)[:n])):
        kind = {"VIDEO": "video", "AUDIO": "audio"}.get(card["media_kind"] or "", "written")
        rows.append(dict(kind=kind, id=card["id"], slug=card["slug"], channel=card["channel"], title=card["title"],
                         subtitle="", description=card["summary"], thumbnail=card["thumbnail"],
                         duration_sec=card["duration_sec"], date=card["published_at"].date().isoformat(),
                         audience="students" if card["locked"] else "public", locked=card["locked"]))
    for c in services.matching_courses(q)[:n]:
        locked = viewer.course_locked(c)
        rows.append(dict(kind="course", id=c.id, slug=c.slug, channel=None, title=c.title, subtitle=c.subtitle,
                         description=c.description, thumbnail=_image(c.cover), duration_sec=None, date=None,
                         audience="students" if locked else "public", locked=locked))
    return rows


def _practice_results(viewer: Viewer, q: str, n: int) -> list[dict]:
    practices = list(services.matching_practices(q)[:n])
    programs = services.practice_programs(practices)
    rows = []
    for p in practices:
        locked = services.practice_locked(viewer, programs.get(p.id))
        rows.append(dict(kind="practice", id=p.id, slug=p.slug, channel=None, title=p.title, subtitle="",
                         description=p.summary, thumbnail=_image(p.media_asset),
                         duration_sec=p.media_asset.duration_sec if p.media_asset else None, date=None,
                         audience="students" if locked else "public", locked=locked))
    return rows


def _event_results(q: str, n: int) -> list[dict]:
    return [dict(kind="event", id=e.id, slug=e.slug, channel=None, title=e.title,
                 subtitle=e.location or (e.centre.name if e.centre else ""), description=e.summary,
                 thumbnail=_image(e.cover), duration_sec=None, date=e.starts_at.isoformat(), audience="public",
                 locked=False) for e in services.matching_events(q)[:n]]


def _centre_results(q: str, n: int) -> list[dict]:
    return [dict(kind="centre", id=c.id, slug=c.slug, channel=None, title=c.name, subtitle=c.city,
                 description=c.description, thumbnail=_image(c.image), duration_sec=None, date=None,
                 audience="public", locked=False) for c in services.matching_centres(q)[:n]]


def _announcement_results(viewer: Viewer, q: str, n: int) -> list[dict]:
    return [dict(kind="announcement", id=a.id, slug=a.slug, channel=a.channel.code, title=a.title, subtitle="",
                 description=services.summary_of(a), thumbnail=_image(a.cover), duration_sec=None,
                 date=a.published_at.date().isoformat(), audience=services.audience_label(a), locked=False)
            for a in services.matching_announcements(viewer, q)[:n]]


@search_router.get("", response=SearchOut, summary="Search everything")
def search(request, q: str = "", kind: SearchKind | None = None):
    """`q` (two characters or more) searches teachings and courses, practices,
    upcoming events, centres and announcements. `kind` narrows to one; with no
    `q` it lists that kind ("Browse by category"). Locked things are listed,
    marked `locked`, with their summary only."""
    q = q.strip()
    if len(q) < 2:
        if not kind:
            return SearchOut(query=q, total=0, results=[])
        q = ""
    viewer = _viewer(request)
    kinds = {
        "teachings": lambda n: _teaching_results(viewer, q, n),
        "practices": lambda n: _practice_results(viewer, q, n),
        "events": lambda n: _event_results(q, n),
        "centres": lambda n: _centre_results(q, n),
        "announcements": lambda n: _announcement_results(viewer, q, n),
    }
    if kind:
        results = kinds[kind](PER_KIND if q else CATEGORY_LIMIT)
    else:
        results = [row for name in services.SEARCH_KINDS for row in kinds[name](PER_KIND)]
    if q:
        services.log_search(q)
    return SearchOut(query=q, total=len(results), results=results)


class PopularOut(Schema):
    results: list[str]


@search_router.get("/popular", response=PopularOut, auth=None, summary="Popular searches",
                   description="The five most searched words of the last 60 days.")
def popular(request):
    return PopularOut(results=services.popular_searches())

