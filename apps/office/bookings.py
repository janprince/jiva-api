"""
Consultations asked for in the app (design 11): free times, asking for one,
moving, cancelling, accepting the office's suggestion, the video link, and the
office's answers (confirm, suggest another time, decline a move).

A member asks for a free time; the office confirms it, or suggests another
time the member must accept (a time never changes silently). A member may
move or cancel up to 24 hours before. Every step is written to
`consultation_event` with who took it, in the same transaction as the change.

Requests and suggestions that time has overtaken are settled lazily
(`release_stale`) whenever a member's consultations are read.
"""

import calendar
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.community.models import Centre
from apps.identity.models import Account
from apps.people.models import Person

from .models import (
    SLOT_MINUTES, CancelReason, Consultation, ConsultationActor, ConsultationEvent, ConsultationEventKind,
    ConsultationHours, ConsultationMode, ConsultationSource, ConsultationTopic,
)

Status = Consultation.Status
Kind = ConsultationEventKind
Actor = ConsultationActor

# A time can be asked for from this long ahead …
BOOKING_LEAD = timedelta(hours=24)
# … up to this many days ahead.
BOOKING_HORIZON_DAYS = 60
# Move or cancel in the app up to this long before.
CHANGE_CUTOFF = timedelta(hours=24)
# The video link is handed out from this long before the start.
JOIN_LEAD = timedelta(minutes=15)
# Open consultations one member may hold at once.
MAX_OPEN_PER_MEMBER = 3
# How soon the office usually confirms, in working days (shown in the app).
CONFIRM_DAYS = 2
NOTE_MAX_LENGTH = 1000
MEMBER_CANCEL_REASONS = (CancelReason.CANT_MAKE, CancelReason.NOT_NEEDED, CancelReason.OTHER)


class BookingRefused(Exception):
    """A rule said no. `code` is stable for the app; `status` is the HTTP
    status the API answers with."""

    def __init__(self, code: str, message: str, status: int = 409):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def office_phone(c: Consultation | None = None, centre: Centre | None = None) -> str:
    """Who to call: the centre's phone, else the consultation line."""
    centre = centre or (c.centre if c else None)
    if centre is not None and centre.contact_phone:
        return centre.contact_phone
    return getattr(settings, "CONSULTATION_OFFICE_PHONE", "")


def check_link(url: str) -> None:
    if url:
        try:
            URLValidator(schemes=["https"])(url)
        except ValidationError:
            raise ValidationError({"meeting_url": "Enter the full https:// link."}) from None


def record(c: Consultation, kind: str, actor: str, staff: Account | None = None, starts_at=None) -> ConsultationEvent:
    return ConsultationEvent.objects.create(consultation=c, kind=kind, actor=actor, staff=staff, starts_at=starts_at)


# --- Free times ------------------------------------------------------------------------


def pool_hours(centre: Centre | None):
    """The active hours of a centre, or of video consultations (None)."""
    rows = ConsultationHours.objects.filter(is_active=True)
    return rows.filter(centre=centre) if centre is not None else rows.filter(centre__isnull=True)


def pool_weekdays(centre: Centre | None) -> list[int]:
    """1 Monday … 7 Sunday."""
    return sorted(set(pool_hours(centre).values_list("weekday", flat=True)))


def centres_with_hours():
    ids = (ConsultationHours.objects.filter(is_active=True, centre__isnull=False, centre__is_active=True)
           .values_list("centre_id", flat=True).distinct())
    return Centre.objects.filter(pk__in=list(ids)).order_by("name")


def _aware(day: date, t) -> datetime:
    return timezone.make_aware(datetime.combine(day, t))


def _grid(centre: Centre | None, day: date) -> list[datetime]:
    """Every slot start on `day` for the pool, in order."""
    step, starts = timedelta(minutes=SLOT_MINUTES), set()
    for hours in pool_hours(centre).filter(weekday=day.isoweekday()):
        cursor, last = _aware(day, hours.starts), _aware(day, hours.ends)
        while cursor + step <= last:
            starts.add(cursor)
            cursor += step
    return sorted(starts)


def _pool_rows(centre: Centre | None):
    rows = Consultation.objects.filter(status__in=Consultation.ACTIVE)
    if centre is not None:
        return rows.filter(mode=ConsultationMode.ONSITE, centre=centre)
    return rows.filter(mode=ConsultationMode.REMOTE)


def _taken(centre: Centre | None, first: datetime, last: datetime, exclude_id=None) -> set:
    """Slot starts held by open consultations of the pool: booked, asked for
    or suggested."""
    rows = _pool_rows(centre)
    if exclude_id:
        rows = rows.exclude(pk=exclude_id)
    window = (Q(starts_at__range=(first, last)) | Q(requested_start__range=(first, last))
              | Q(proposed_start__range=(first, last)))
    taken = set()
    for row in rows.filter(window).values_list("starts_at", "requested_start", "proposed_start"):
        taken.update(t for t in row if t is not None)
    return taken


def day_slots(centre: Centre | None, day: date, now: datetime | None = None, exclude_id=None) -> list[tuple]:
    """[(start, taken)] for one day. Times outside the booking window are
    left out; taken ones stay listed, so the day reads honestly."""
    now = now or timezone.now()
    if day > timezone.localdate(now) + timedelta(days=BOOKING_HORIZON_DAYS):
        return []
    grid = [s for s in _grid(centre, day) if s >= now + BOOKING_LEAD]
    if not grid:
        return []
    taken = _taken(centre, grid[0], grid[-1], exclude_id)
    return [(s, s in taken) for s in grid]


def month_days(centre: Centre | None, year: int, month: int, now: datetime | None = None,
               exclude_id=None) -> list[tuple]:
    """[(day, state)] for every day of a month: FREE (times left), FULL
    (every time taken) or CLOSED (no consultations, or outside the window)."""
    now = now or timezone.now()
    out = []
    for n in range(1, calendar.monthrange(year, month)[1] + 1):
        slots = day_slots(centre, date(year, month, n), now, exclude_id)
        state = "CLOSED" if not slots else ("FULL" if all(t for _, t in slots) else "FREE")
        out.append((date(year, month, n), state))
    return out


def _check_slot(centre: Centre | None, start: datetime, now: datetime, exclude_id=None) -> datetime:
    """Raises unless `start` is a free time of the pool. Locks the pool's
    hours for that weekday, so two people tapping the same time cannot both
    get it."""
    if timezone.is_naive(start):
        start = timezone.make_aware(start)
    day = timezone.localtime(start).date()
    list(pool_hours(centre).filter(weekday=day.isoweekday()).order_by("id").select_for_update(of=("self",)))
    slots = dict(day_slots(centre, day, now, exclude_id))
    if start not in slots:
        raise BookingRefused("not_a_slot", "That time is not open for consultations.", 422)
    if slots[start]:
        raise BookingRefused("slot_taken", "That time was just taken. Please pick another.")
    return start


# --- Reading ---------------------------------------------------------------------------


def is_upcoming(c: Consultation, now: datetime | None = None) -> bool:
    now = now or timezone.now()
    if c.status not in Consultation.ACTIVE:
        return False
    times = [t for t in (c.current_start, c.proposed_start) if t]
    if not times:
        return c.scheduled_for is None or c.scheduled_for >= timezone.localdate(now)
    return max(times) + timedelta(minutes=c.duration_minutes) > now


def can_change(c: Consultation, now: datetime | None = None) -> bool:
    """Whether the member may move or cancel in the app: up to 24 hours before
    the time they hold. A suggestion can always be answered with another time
    until it is released. Only consultations with app times can be moved."""
    now = now or timezone.now()
    if c.status not in Consultation.ACTIVE or c.current_start is None and c.proposed_start is None:
        return False
    if c.status == Status.PROPOSED:
        return True
    return now <= c.current_start - CHANGE_CUTOFF


def change_deadline(c: Consultation):
    start = c.current_start
    return start - CHANGE_CUTOFF if start else None


def join_window(c: Consultation) -> tuple:
    if c.starts_at is None:
        return None, None
    return c.starts_at - JOIN_LEAD, c.starts_at + timedelta(minutes=c.duration_minutes)


def join_refusal(c: Consultation, now: datetime | None = None) -> str:
    """Why the video link cannot be handed out now, or "" when it can."""
    now = now or timezone.now()
    if c.mode != ConsultationMode.REMOTE:
        return "not_remote"
    if c.status != Status.SCHEDULED or c.starts_at is None:
        return "not_confirmed"
    opens, closes = join_window(c)
    if now < opens:
        return "not_open_yet"
    if now >= closes:
        return "ended"
    if not c.meeting_url:
        return "no_link"
    return ""


def _cancel(c: Consultation, actor: str, reason: str, note: str = "", staff: Account | None = None,
            kind: str = Kind.CANCELLED, now: datetime | None = None) -> Consultation:
    c.status, c.cancelled_by, c.cancel_reason = Status.CANCELLED, actor, reason
    c.cancel_note, c.cancelled_at = note.strip()[:300], now or timezone.now()
    c.proposed_start, c.proposal_note, c.answer_by = None, "", None
    if staff is not None:
        c.handled_by = staff
    c.save()
    record(c, kind, actor, staff)
    return c


@transaction.atomic
def release_stale(queryset=None, now: datetime | None = None) -> None:
    """A request whose asked-for time passed unconfirmed is released; so is a
    suggestion left unanswered past its answer-by (a booking it would have
    moved keeps its time)."""
    now = now or timezone.now()
    rows = queryset if queryset is not None else Consultation.objects.all()
    stale = rows.filter(status=Status.REQUESTED, starts_at__isnull=True, requested_start__lte=now)
    for c in stale.select_for_update(of=("self",)):
        _cancel(c, Actor.OFFICE, CancelReason.RELEASED, kind=Kind.RELEASED, now=now)
    proposals = rows.filter(status=Status.PROPOSED).filter(Q(answer_by__lte=now) | Q(proposed_start__lte=now))
    for c in proposals.select_for_update(of=("self",)):
        if c.starts_at and c.starts_at > now:
            c.status, c.proposed_start, c.proposal_note, c.answer_by = Status.SCHEDULED, None, "", None
            c.save()
            record(c, Kind.RELEASED, Actor.OFFICE)
        else:
            _cancel(c, Actor.OFFICE, CancelReason.RELEASED, kind=Kind.RELEASED, now=now)


# --- Member actions --------------------------------------------------------------------


@dataclass
class Ask:
    mode: str
    start: datetime
    centre: Centre | None = None
    topic: str = ""
    note: str = ""
    first_time: bool | None = None
    contact_phone: str = ""
    follow_up_of: Consultation | None = None


def _resolve_centre(mode: str, centre: Centre | None) -> Centre | None:
    if mode == ConsultationMode.ONSITE:
        if centre is None:
            raise BookingRefused("centre_required", "Choose a centre.", 422)
        if not pool_hours(centre).exists():
            raise BookingRefused("centre_closed", "This centre does not hold consultations.", 422)
        return centre
    if mode != ConsultationMode.REMOTE:
        raise BookingRefused("bad_mode", "Choose REMOTE or ONSITE.", 422)
    if not pool_hours(None).exists():
        raise BookingRefused("remote_closed", "Video consultations are not open.", 422)
    return None


@transaction.atomic
def ask(person: Person, form: Ask, now: datetime | None = None) -> Consultation:
    """A member asks for a free time (REQUESTED)."""
    now = now or timezone.now()
    if form.topic and form.topic not in ConsultationTopic.values:
        raise BookingRefused("bad_topic", "Unknown topic.", 422)
    if len(form.note.strip()) > NOTE_MAX_LENGTH:
        raise BookingRefused("note_too_long", "Your note is too long.", 422)
    centre = _resolve_centre(form.mode, form.centre)
    Person.objects.select_for_update().filter(pk=person.pk).first()  # one booking at a time per person
    open_now = [c for c in Consultation.objects.filter(person=person, status__in=Consultation.ACTIVE)
                if is_upcoming(c, now)]
    if len(open_now) >= MAX_OPEN_PER_MEMBER:
        raise BookingRefused("too_many", "You already have the most consultations you can book at once.", 429)
    start = _check_slot(centre, form.start, now)
    c = Consultation.objects.create(
        person=person, status=Status.REQUESTED, source=ConsultationSource.APP, mode=form.mode, centre=centre,
        requested_start=start, duration_minutes=SLOT_MINUTES, topic=form.topic, note=form.note.strip(),
        first_time=form.first_time, contact_phone=form.contact_phone.strip()[:40],
        follow_up_of=form.follow_up_of if form.follow_up_of and form.follow_up_of.person_id == person.pk else None,
    )
    record(c, Kind.REQUESTED, Actor.MEMBER, starts_at=start)
    return c


def _lock(c: Consultation) -> Consultation:
    return Consultation.objects.select_for_update(of=("self",)).select_related("centre").get(pk=c.pk)


@transaction.atomic
def move(c: Consultation, start: datetime, now: datetime | None = None) -> Consultation:
    """The member asks for another time. A booking keeps its time until the
    office confirms the new one; a request simply asks for the new time; a
    suggestion is answered with it."""
    now = now or timezone.now()
    c = _lock(c)
    if not can_change(c, now):
        raise BookingRefused("too_late", "It is too late to change this in the app. Please call the office.", 403)
    start = _check_slot(c.centre if c.mode == ConsultationMode.ONSITE else None, start, now, exclude_id=c.pk)
    if c.starts_at and start == c.starts_at:
        raise BookingRefused("same_time", "That is the time you already have.", 422)
    c.requested_start, c.proposed_start, c.proposal_note, c.answer_by = start, None, "", None
    if c.starts_at:
        c.status = Status.SCHEDULED
    else:
        c.status = Status.REQUESTED
    c.save()
    record(c, Kind.CHANGE_REQUESTED, Actor.MEMBER, starts_at=start)
    return c


@transaction.atomic
def cancel_by_member(c: Consultation, reason: str = "", note: str = "", now: datetime | None = None) -> Consultation:
    now = now or timezone.now()
    c = _lock(c)
    if not can_change(c, now):
        raise BookingRefused("too_late", "It is too late to cancel in the app. Please call the office.", 403)
    if reason and reason not in MEMBER_CANCEL_REASONS:
        raise BookingRefused("bad_reason", "Unknown reason.", 422)
    return _cancel(c, Actor.MEMBER, reason, note, now=now)


@transaction.atomic
def accept(c: Consultation, now: datetime | None = None) -> Consultation:
    """The member takes the office's suggested time: booked."""
    now = now or timezone.now()
    c = _lock(c)
    if c.status != Status.PROPOSED or not c.proposed_start:
        raise BookingRefused("no_proposal", "There is no new time to accept.")
    if (c.answer_by and c.answer_by <= now) or c.proposed_start <= now:
        raise BookingRefused("proposal_expired", "This suggestion has expired.")
    start = c.proposed_start
    c.starts_at, c.requested_start, c.proposed_start, c.proposal_note, c.answer_by = start, None, None, "", None
    c.scheduled_for, c.status = timezone.localdate(start), Status.SCHEDULED
    c.save()
    record(c, Kind.ACCEPTED, Actor.MEMBER, starts_at=start)
    return c


# --- The office's answers --------------------------------------------------------------


@transaction.atomic
def confirm(c: Consultation, staff: Account, *, meeting_url: str | None = None,
            location_note: str | None = None) -> tuple[Consultation, bool]:
    """Book the time the member asked for: a new request, or a move.
    (c, moved)."""
    c = _lock(c)
    if not c.requested_start or c.status not in (Status.REQUESTED, Status.SCHEDULED):
        raise BookingRefused("nothing_to_confirm", "There is no asked-for time to confirm.")
    moved = c.starts_at is not None
    start = c.requested_start
    c.starts_at, c.requested_start = start, None
    c.scheduled_for, c.status, c.handled_by = timezone.localdate(start), Status.SCHEDULED, staff
    if meeting_url is not None:
        c.meeting_url = meeting_url.strip()
    if location_note is not None:
        c.location_note = location_note.strip()[:255]
    check_link(c.meeting_url)
    c.save()
    record(c, Kind.RESCHEDULED if moved else Kind.CONFIRMED, Actor.OFFICE, staff, start)
    return c, moved


@transaction.atomic
def decline_move(c: Consultation, staff: Account) -> Consultation:
    """Keep the booked time and drop the member's asked-for move."""
    c = _lock(c)
    if c.pending_start is None:
        raise BookingRefused("nothing_to_decline", "There is no move to decline.")
    asked = c.requested_start
    c.requested_start, c.handled_by = None, staff
    c.save()
    record(c, Kind.CHANGE_DECLINED, Actor.OFFICE, staff, asked)
    return c


@transaction.atomic
def propose(c: Consultation, staff: Account, start: datetime, *, note: str = "", answer_by: datetime | None = None,
            now: datetime | None = None) -> Consultation:
    """Suggest another time; the member must accept it."""
    now = now or timezone.now()
    c = _lock(c)
    if c.status not in Consultation.ACTIVE:
        raise BookingRefused("closed", "This consultation is closed.")
    if not c.mode:
        raise BookingRefused("no_mode", "Book it in person or by video first.", 422)
    if timezone.is_naive(start):
        start = timezone.make_aware(start)
    if start <= now:
        raise BookingRefused("past", "Pick a time in the future.", 422)
    if answer_by is None:
        answer_by = max(start - timedelta(days=1), now + timedelta(hours=2))
    elif timezone.is_naive(answer_by):
        answer_by = timezone.make_aware(answer_by)
    c.proposed_start, c.proposal_note, c.answer_by = start, note.strip()[:300], min(answer_by, start)
    c.status, c.handled_by = Status.PROPOSED, staff
    c.save()
    record(c, Kind.PROPOSED, Actor.OFFICE, staff, start)
    return c
