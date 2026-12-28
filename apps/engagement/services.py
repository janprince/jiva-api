"""
Engagement rules. The API and the staff portal both go through these.

Announcements (content items of type ANNOUNCEMENT):
- A viewer sees a live announcement they may open (its visibility and
  program, as for any content item) and, when it names a centre, only if
  they currently belong to that centre. Anything else is "not found".
- Pinned now: pinned, and its `pinned_until` (if any) has not passed.
- Sending puts it in the inbox of everyone it reaches and pushes it to their
  phones (as their preferences allow). An announcement for everyone with no
  centre is pushed to every phone, guests' too, without inbox entries.
"""

import uuid
from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import BooleanField, Case, Q, QuerySet, Value, When
from django.utils import timezone

from apps.community.models import Centre, CentreAffiliation
from apps.content import services as content
from apps.content.models import ContentItem, Event, InspirationSave, SavedItem
from apps.identity.models import Account
from apps.learning.models import Course, LessonPractice, Practice, PublishStatus
from apps.memberships.models import Membership, Program
from apps.memberships.services import Viewer, current_memberships
from apps.music import services as music
from apps.music.models import PlaylistSave, TrackSave

from . import notify, push
from .models import (
    AnnouncementRead, AnnouncementSetting, Bookmark, EventReminder, Notification, NotificationPreference, PushDevice,
    SearchQuery,
)

Visibility = ContentItem.Visibility
SUMMARY_LENGTH = 140
REMINDER_LEAD = timedelta(minutes=30)


class SendRefused(Exception):
    """Not live yet, or already sent."""


# --- Announcements ---------------------------------------------------------------


def _program_codes(viewer: Viewer) -> list[str]:
    if viewer.account is None:
        return []
    return list(current_memberships(Membership.objects.filter(person_id=viewer.account.person_id))
                .values_list("program__code", flat=True))


def _centre_ids(viewer: Viewer) -> list:
    if viewer.account is None:
        return []
    return list(CentreAffiliation.objects.filter(person_id=viewer.account.person_id, left_at__isnull=True)
                .values_list("centre_id", flat=True))


def centre_rule(viewer: Viewer) -> Q:
    """Announcements with no centre, or one of the viewer's centres."""
    return Q(announcement_setting__centre__isnull=True) | Q(announcement_setting__centre_id__in=_centre_ids(viewer))


def visible_announcements(viewer: Viewer, now: datetime | None = None) -> QuerySet[ContentItem]:
    """Live announcements this viewer may open, pinned now first, newest first."""
    now = now or timezone.now()
    allowed = Q(visibility=Visibility.PUBLIC)
    if viewer.is_signed_in:
        allowed |= Q(visibility=Visibility.SIGNED_IN)
        allowed |= Q(visibility=Visibility.PROGRAM_MEMBERS, visibility_program__code__in=_program_codes(viewer))
    pinned_now = Q(announcement_setting__pinned=True) & (
        Q(announcement_setting__pinned_until__isnull=True) | Q(announcement_setting__pinned_until__gt=now))
    return (
        content.live_items(now).filter(type=ContentItem.Type.ANNOUNCEMENT).filter(allowed).filter(centre_rule(viewer))
        .select_related("announcement_setting__centre")
        .annotate(pinned_now=Case(When(pinned_now, then=Value(True)), default=Value(False), output_field=BooleanField()))
        .order_by("-pinned_now", "-published_at", "-id")
    )


# The app's filter chips. Students are Inner Space members (apps/memberships).
STUDENTS_PROGRAM = Program.INNER_SPACE
AUDIENCE_FILTERS = {
    "everyone": Q(visibility=Visibility.PUBLIC, announcement_setting__centre__isnull=True),
    "members": (Q(visibility=Visibility.SIGNED_IN) | (Q(visibility=Visibility.PROGRAM_MEMBERS)
                & ~Q(visibility_program__code=STUDENTS_PROGRAM))) & Q(announcement_setting__centre__isnull=True),
    "students": Q(visibility=Visibility.PROGRAM_MEMBERS, visibility_program__code=STUDENTS_PROGRAM,
                  announcement_setting__centre__isnull=True),
    "centre": Q(announcement_setting__centre__isnull=False),
}


def audience_label(item: ContentItem) -> str:
    """public, members or students: who it is for, in the app's words."""
    if item.visibility == Visibility.PUBLIC:
        return "public"
    if item.visibility == Visibility.PROGRAM_MEMBERS and item.visibility_program.code == STUDENTS_PROGRAM:
        return "students"
    return "members"


def setting_of(item: ContentItem) -> AnnouncementSetting | None:
    try:
        return item.announcement_setting
    except AnnouncementSetting.DoesNotExist:
        return None


def summary_of(item: ContentItem) -> str:
    """The authored summary, else the start of the text cut at a word."""
    if item.summary.strip():
        return item.summary.strip()
    text = " ".join(item.body.split())
    if len(text) <= SUMMARY_LENGTH:
        return text
    cut = text[:SUMMARY_LENGTH].rsplit(" ", 1)[0] or text[:SUMMARY_LENGTH]
    return cut.rstrip(" ,.;:") + "…"


def read_ids(viewer: Viewer, items) -> set | None:
    """Which of `items` the viewer has read; None for a guest (no dots)."""
    if viewer.account is None:
        return None
    return set(AnnouncementRead.objects.filter(account=viewer.account, content_item__in=list(items))
               .values_list("content_item_id", flat=True))


def mark_read(viewer: Viewer, item: ContentItem) -> None:
    AnnouncementRead.objects.get_or_create(account=viewer.account, content_item=item)


def mark_all_read(viewer: Viewer) -> int:
    already = AnnouncementRead.objects.filter(account=viewer.account).values("content_item_id")
    unread = list(visible_announcements(viewer).exclude(id__in=already).values_list("id", flat=True))
    AnnouncementRead.objects.bulk_create(
        [AnnouncementRead(account=viewer.account, content_item_id=i) for i in unread], ignore_conflicts=True)
    return len(unread)


def _audience_accounts(item: ContentItem, centre: Centre | None) -> QuerySet[Account]:
    accounts = Account.objects.filter(is_active=True)
    if item.visibility == Visibility.PROGRAM_MEMBERS:
        members = current_memberships(Membership.objects.filter(program=item.visibility_program))
        accounts = accounts.filter(person_id__in=members.values("person_id"))
    if centre is not None:
        accounts = accounts.filter(person__centre_affiliations__centre=centre,
                                   person__centre_affiliations__left_at__isnull=True)
    return accounts.distinct()


@transaction.atomic
def send_announcement(item: ContentItem, now: datetime | None = None) -> int:
    """Send a live announcement once: inbox entries and pushes. Answers how
    many people (or, for everyone, phones) it went to."""
    now = now or timezone.now()
    item = ContentItem.objects.select_for_update(of=("self",)).select_related("visibility_program").get(pk=item.pk)
    if not content.live_items(now).filter(pk=item.pk, type=ContentItem.Type.ANNOUNCEMENT).exists():
        raise SendRefused("Publish the announcement before sending it.")
    setting, _ = AnnouncementSetting.objects.select_for_update().get_or_create(content_item=item)
    if setting.sent_at is not None:
        raise SendRefused("This announcement was already sent.")
    data = notify.notification_data("announcement", id=item.id)
    body = summary_of(item)
    if item.visibility == Visibility.PUBLIC and setting.centre_id is None:
        unwilling = NotificationPreference.objects.filter(announcements=False).values("account_id")
        tokens = list(PushDevice.objects.filter(is_active=True).exclude(account_id__in=unwilling)
                      .values_list("token", flat=True))
        transaction.on_commit(lambda: push.send(tokens, item.title, body, data))
        reached = len(tokens)
    else:
        ids = list(_audience_accounts(item, setting.centre).values_list("id", flat=True))
        notify.deliver_many(ids, item.title, body, data)
        reached = len(ids)
    setting.sent_at = now
    setting.save(update_fields=["sent_at", "updated_at"])
    return reached


# --- The inbox --------------------------------------------------------------------


def inbox(account: Account, *, unread_only: bool = False) -> QuerySet[Notification]:
    rows = Notification.objects.filter(account=account)
    if unread_only:
        rows = rows.filter(read_at__isnull=True)
    return rows.order_by("-created_at", "-id")


def mark_all_notifications_read(account: Account) -> list:
    ids = list(inbox(account, unread_only=True).values_list("id", flat=True))
    Notification.objects.filter(id__in=ids).update(read_at=timezone.now())
    return ids


def mark_unread(account: Account, ids) -> int:
    return Notification.objects.filter(account=account, id__in=list(ids)[:500]).update(read_at=None)


def preferences(account: Account) -> NotificationPreference:
    prefs, _ = NotificationPreference.objects.get_or_create(account=account)
    return prefs


# --- Devices ----------------------------------------------------------------------


@transaction.atomic
def register_device(account: Account | None, *, token: str, platform: str, **details) -> PushDevice:
    """Register or refresh a token. The same install (registration key)
    reporting a new token retires the old one, so a phone gets each push once."""
    fields = {"platform": platform, "account": account, "is_active": True}
    for name, value in details.items():
        if value is not None:
            fields[name] = str(value).strip()[:PushDevice._meta.get_field(name).max_length]
    device, _ = PushDevice.objects.update_or_create(token=token, defaults=fields)
    if key := fields.get("registration_key"):
        PushDevice.objects.filter(registration_key=key, is_active=True).exclude(pk=device.pk).update(is_active=False)
    return device


def unregister_device(registration_key: str) -> int:
    return PushDevice.objects.filter(registration_key=registration_key, is_active=True).update(is_active=False)


# --- Event reminders --------------------------------------------------------------


def set_reminder(account: Account, event: Event, on: bool) -> bool:
    if on:
        EventReminder.objects.get_or_create(account=account, event=event)
    else:
        EventReminder.objects.filter(account=account, event=event).delete()
    return on


def reminder_event_ids(account: Account) -> set:
    return set(EventReminder.objects.filter(account=account).values_list("event_id", flat=True))


def send_due_reminders(now: datetime | None = None, lead: timedelta = REMINDER_LEAD) -> int:
    """Remind everyone whose event starts within `lead`. Each reminder is
    claimed (sent_at set) in the same transaction as its inbox entry, so a
    second run, or two at once, sends nothing twice."""
    now = now or timezone.now()
    sent = 0
    with transaction.atomic():
        due = list(
            EventReminder.objects.select_for_update(skip_locked=True, of=("self",))
            .filter(sent_at__isnull=True, event__status=Event.Status.PUBLISHED,
                    event__starts_at__gt=now, event__starts_at__lte=now + lead)
            .select_related("event")
        )
        for reminder in due:
            event = reminder.event
            data = notify.notification_data("event_reminder", event_id=event.id)
            at = timezone.localtime(event.starts_at).strftime("%H:%M")
            notify.deliver_many([reminder.account_id], event.title, f"Starts at {at}.", data)
            reminder.sent_at = now
            reminder.save(update_fields=["sent_at", "updated_at"])
            sent += 1
    return sent


# --- Saved things -----------------------------------------------------------------

SAVE_KINDS = ("teaching", "inspiration", "event", "course", "practice", "track", "playlist")


def published_practices() -> QuerySet[Practice]:
    return Practice.objects.filter(status=PublishStatus.PUBLISHED).select_related("media_asset")


def practice_programs(practices) -> dict:
    """Each practice's programs and levels (from the published courses that
    teach it), to tell whether it is locked."""
    rows = LessonPractice.objects.filter(
        practice__in=list(practices), lesson__status=PublishStatus.PUBLISHED,
        lesson__course__status=PublishStatus.PUBLISHED,
    ).values_list("practice_id", "lesson__course__program__code", "lesson__course__min_level")
    out: dict = {}
    for practice_id, code, level in rows:
        out.setdefault(practice_id, set()).add((code, level or None))
    return out


def practice_locked(viewer: Viewer, programs: set | None) -> bool:
    """Open when a course teaching it is open to the viewer, or no course
    teaches it yet (then only its title and summary exist to show)."""
    if not programs:
        return False
    return not any(viewer.can_access(code, level) for code, level in programs)


def find_target(kind: str, identifier: str):
    """The live thing a save points at, or None. By id, or by slug where it has one."""
    try:
        by = {"pk": uuid.UUID(identifier)}
    except ValueError:
        by = {"slug": identifier}
    if kind == "teaching":
        return content.live_items().exclude(type=ContentItem.Type.ANNOUNCEMENT).filter(**by).first() \
            if "pk" in by else None
    if kind == "inspiration":
        return content.shown_inspiration(identifier)
    if kind == "event":
        return content.published_events().filter(**by).first()
    if kind == "course":
        return Course.objects.filter(status=PublishStatus.PUBLISHED, **by).select_related("program", "cover").first()
    if kind == "practice":
        return published_practices().filter(**by).first()
    if kind == "track":
        return music.live_tracks().filter(**by).first()
    if kind == "playlist":
        return music.curated_playlists().filter(**by).first()
    return None


def set_saved(viewer: Viewer, kind: str, target, saved: bool) -> bool:
    """Saving is a bookmark, not access: locked things can be saved too."""
    account = viewer.account
    if kind == "teaching":
        content.set_saved(viewer, target, saved)
    elif kind == "inspiration":
        content.set_inspiration_saved(viewer, target, saved)
    elif kind == "track":
        music.set_track_saved(viewer, target, saved)
    elif kind == "playlist":
        music.set_playlist_saved(viewer, target, saved)
    else:
        column = kind  # event, course or practice
        if saved:
            Bookmark.objects.get_or_create(account=account, kind=kind.upper(), **{column: target})
        else:
            Bookmark.objects.filter(account=account, **{column: target}).delete()
    return saved


def saved_rows(viewer: Viewer, limit: int = 200) -> list[tuple[str, object, datetime]]:
    """Everything the viewer saved that still exists and is shown, newest
    first, as (kind, thing, saved_at)."""
    account = viewer.account
    rows: list[tuple[str, object, datetime]] = []
    saves = list(SavedItem.objects.filter(account=account).order_by("-created_at")[:limit])
    items = {i.id: i for i in content.live_items().filter(id__in=[s.content_item_id for s in saves])}
    rows += [("teaching", items[s.content_item_id], s.created_at) for s in saves if s.content_item_id in items]

    shown = content.shown_inspirations()
    for s in (InspirationSave.objects.filter(account=account, inspiration__in=shown)
              .select_related("inspiration__cover").order_by("-created_at")[:limit]):
        rows.append(("inspiration", s.inspiration, s.created_at))

    marks = list(Bookmark.objects.filter(account=account).order_by("-created_at")[:limit])
    events = {e.id: e for e in content.published_events().filter(id__in=[m.event_id for m in marks if m.event_id])}
    courses = {c.id: c for c in Course.objects.filter(status=PublishStatus.PUBLISHED, id__in=[
        m.course_id for m in marks if m.course_id]).select_related("program", "cover")}
    practices = {p.id: p for p in published_practices().filter(id__in=[m.practice_id for m in marks if m.practice_id])}
    for m in marks:
        thing = events.get(m.event_id) or courses.get(m.course_id) or practices.get(m.practice_id)
        if thing is not None:
            rows.append((m.kind.lower(), thing, m.created_at))

    # Music saves live in apps/music; shown only while the track or JCF playlist is.
    for s in (TrackSave.objects.filter(account=account, track__in=music.live_tracks())
              .select_related("track__audio", "track__cover").order_by("-created_at")[:limit]):
        rows.append(("track", s.track, s.created_at))
    for s in (PlaylistSave.objects.filter(account=account, playlist__in=music.curated_playlists())
              .select_related("playlist").order_by("-created_at")[:limit]):
        rows.append(("playlist", s.playlist, s.created_at))
    rows.sort(key=lambda r: r[2], reverse=True)
    return rows[:limit]


def saved_ids(account: Account | None, kind: str, things) -> set:
    """Which of these events, courses or practices the account saved."""
    if account is None or not things:
        return set()
    column = f"{kind}_id"
    return set(Bookmark.objects.filter(account=account, **{f"{kind}__in": list(things)}).values_list(column, flat=True))


# --- Search -----------------------------------------------------------------------

SEARCH_KINDS = ("teachings", "practices", "events", "centres", "announcements")
POPULAR_WINDOW = timedelta(days=60)


def log_search(term: str) -> None:
    SearchQuery.objects.create(term=term.lower()[:120])


def popular_searches(limit: int = 5) -> list[str]:
    from django.db.models import Count

    since = timezone.now() - POPULAR_WINDOW
    rows = (SearchQuery.objects.filter(created_at__gte=since).values("term").annotate(hits=Count("id"))
            .order_by("-hits", "term")[:limit])
    return [r["term"] for r in rows]


def matching_centres(q: str) -> QuerySet[Centre]:
    qs = Centre.objects.filter(is_active=True).select_related("image")
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(city__icontains=q) | Q(description__icontains=q))
    return qs.order_by("name")


def matching_courses(q: str) -> QuerySet[Course]:
    qs = Course.objects.filter(status=PublishStatus.PUBLISHED).select_related("program", "cover")
    if q:
        qs = qs.filter(Q(title__icontains=q) | Q(subtitle__icontains=q) | Q(description__icontains=q))
    return qs.order_by("position", "title")


def matching_practices(q: str) -> QuerySet[Practice]:
    qs = published_practices()
    if q:  # never the instructions: they are what membership opens
        qs = qs.filter(Q(title__icontains=q) | Q(summary__icontains=q))
    return qs.order_by("title")


def matching_events(q: str) -> QuerySet[Event]:
    qs = content.upcoming_events().exclude(status=Event.Status.CANCELLED)
    if q:
        qs = qs.filter(Q(title__icontains=q) | Q(summary__icontains=q) | Q(location__icontains=q))
    return qs


def matching_items(q: str) -> QuerySet[ContentItem]:
    """Items to read, watch or listen to (not announcements or quotes),
    matched on title and summary only, so a locked text is never searched."""
    return content.sort_library(
        content.library_items(query=q or None).exclude(type__in=[ContentItem.Type.ANNOUNCEMENT, ContentItem.Type.QUOTE]),
        "NEWEST")


def matching_announcements(viewer: Viewer, q: str) -> QuerySet[ContentItem]:
    qs = visible_announcements(viewer)
    if q:
        qs = qs.filter(Q(title__icontains=q) | Q(summary__icontains=q) | Q(body__icontains=q))
    return qs

