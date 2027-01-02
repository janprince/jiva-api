"""
/v1/me/consultations: a signed-in member's own consultations (design 11).

    GET  /options                    centres and video, rules, topics, phones
    GET  /availability               FREE / FULL / CLOSED days of a month
    GET  /slots                      the times of one day, taken ones included
    GET  ""                          mine, upcoming or past
    POST ""                          ask for a free time
    GET  /{id}
    POST /{id}/reschedule            ask for another time
    POST /{id}/cancel
    POST /{id}/accept                take the office's suggested time
    POST /{id}/join                  the video link, only in its window

Only the member's own consultations are read or changed; anyone else's is
404. The office's notes never leave the staff console. Refusals answer
`{"code", "detail"}` with a code the app acts on (see apps/office/bookings.py).

The public booking form (POST /v1/consultations) is separate: it asks for a
consultation without a time, and the office books a day.
"""

import re
from datetime import date, datetime, time

Day = date  # field names below are `date`
from uuid import UUID

from django.db.models import Prefetch
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Field, Query, Router, Schema, Status
from ninja.errors import HttpError

from apps.community.models import Centre, CentreAffiliation
from apps.office import bookings
from apps.office.bookings import BookingRefused
from apps.office.consultations import main_phone
from apps.office.models import (
    SLOT_MINUTES, CancelReason, Consultation, ConsultationEvent, ConsultationMode, ConsultationTopic,
)

router = Router(tags=["consultations"])
Status_ = Consultation.Status


class RefusedOut(Schema):
    code: str
    detail: str


REFUSALS = {403: RefusedOut, 409: RefusedOut, 422: RefusedOut, 429: RefusedOut}


def _refused(e: BookingRefused):
    return Status(e.status, {"code": e.code, "detail": e.message})


def mask_phone(phone: str | None) -> str:
    """'+233 24 ••• 5678': enough to recognise, not enough to read off."""
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) < 7:
        return ""
    return f"+{digits[:3]} {digits[3:5]} ••• {digits[-4:]}"


class ConsultationsCentreOut(Schema):
    id: UUID
    slug: str
    name: str
    city: str
    address: str
    phone: str
    latitude: float | None
    longitude: float | None
    weekdays: list[int] = Field(description="Days it holds consultations: 1 Monday … 7 Sunday.")


def _centre(c: Centre | None, weekdays: list[int] | None = None) -> ConsultationsCentreOut | None:
    if c is None:
        return None
    return ConsultationsCentreOut(id=c.id, slug=c.slug, name=c.name, city=c.city, address=c.address, phone=c.contact_phone,
                     latitude=float(c.latitude) if c.latitude is not None else None,
                     longitude=float(c.longitude) if c.longitude is not None else None,
                     weekdays=weekdays if weekdays is not None else [])


class ProposalOut(Schema):
    starts_at: datetime
    note: str
    answer_by: datetime | None


class JoinOut(Schema):
    opens_at: datetime | None
    closes_at: datetime | None
    allowed: bool
    reason: str = Field(description="not_remote, not_confirmed, not_open_yet, ended or no_link; empty when allowed.")


class HistoryOut(Schema):
    kind: str
    actor: str = Field(description="MEMBER or OFFICE (never a staff name).")
    at: datetime
    starts_at: datetime | None


class ConsultationsConsultationOut(Schema):
    id: UUID
    mode: str = Field(description="REMOTE or ONSITE.")
    status: str = Field(description="REQUESTED, PROPOSED, SCHEDULED (booked), DONE or CANCELLED.")
    date: Day | None = Field(description="The day: of the time held, else the booked day.")
    starts_at: datetime | None = Field(description="The time the member holds: booked, else asked for.")
    confirmed: bool = Field(description="starts_at is a booked time (not only asked for).")
    pending_start: datetime | None = Field(description="A move the member asked for, waiting for the office.")
    proposal: ProposalOut | None
    duration_minutes: int
    centre: ConsultationsCentreOut | None
    location_note: str
    topic: str
    note: str
    first_time: bool | None
    contact_phone: str = Field(description="Masked.")
    upcoming: bool
    can_change: bool
    change_deadline: datetime | None
    cancelled_by: str
    cancel_reason: str
    office_phone: str
    join: JoinOut | None = Field(description="Video consultations only.")
    follow_up_of: UUID | None
    history: list[HistoryOut]
    created_at: datetime


def out(c: Consultation, now: datetime | None = None) -> ConsultationsConsultationOut:
    now = now or timezone.now()
    opens, closes = bookings.join_window(c)
    refusal = bookings.join_refusal(c, now)
    held = c.current_start
    proposal = None
    if c.status == Status_.PROPOSED and c.proposed_start:
        proposal = ProposalOut(starts_at=c.proposed_start, note=c.proposal_note, answer_by=c.answer_by)
    return ConsultationsConsultationOut(
        id=c.id, mode=c.mode, status=c.status,
        date=timezone.localdate(held) if held else c.scheduled_for,
        starts_at=held, confirmed=c.starts_at is not None and c.status in (Status_.SCHEDULED, Status_.PROPOSED,
                                                                           Status_.DONE),
        pending_start=c.pending_start, proposal=proposal, duration_minutes=c.duration_minutes,
        centre=_centre(c.centre), location_note=c.location_note if c.status == Status_.SCHEDULED else "",
        topic=c.topic, note=c.note, first_time=c.first_time,
        contact_phone=mask_phone(c.contact_phone or main_phone(c.person)),
        upcoming=bookings.is_upcoming(c, now), can_change=bookings.can_change(c, now),
        change_deadline=bookings.change_deadline(c), cancelled_by=c.cancelled_by, cancel_reason=c.cancel_reason,
        office_phone=bookings.office_phone(c),
        join=JoinOut(opens_at=opens, closes_at=closes, allowed=refusal == "", reason=refusal)
        if c.mode == ConsultationMode.REMOTE else None,
        follow_up_of=c.follow_up_of_id,
        history=[HistoryOut(kind=e.kind, actor=e.actor, at=e.created_at, starts_at=e.starts_at) for e in c.events.all()],
        created_at=c.created_at,
    )


def _mine(request):
    """The member's consultations, with what time has overtaken settled. A
    website request still waiting for a day has no date to show, so it is
    left out until the office books it."""
    person = request.user.person
    bookings.release_stale(Consultation.objects.filter(person=person))
    return (Consultation.objects.filter(person=person).exclude(status=Status_.REQUESTED, requested_start__isnull=True)
            .exclude(status=Status_.CANCELLED, requested_start__isnull=True, starts_at__isnull=True,
                     scheduled_for__isnull=True)
            .select_related("centre", "person")
            .prefetch_related(Prefetch("events", queryset=ConsultationEvent.objects.order_by("created_at", "id"))))


def _own(request, consultation_id: UUID) -> Consultation:
    return get_object_or_404(_mine(request), id=consultation_id)


# --- Free times ------------------------------------------------------------------------


class OptionsOut(Schema):
    slot_minutes: int
    change_cutoff_hours: int
    confirm_days: int = Field(description="How soon the office usually confirms, in working days.")
    booking_horizon_days: int
    time_zone: str
    remote_available: bool
    remote_weekdays: list[int]
    centres: list[ConsultationsCentreOut] = Field(description="Centres that hold consultations.")
    preferred_centre_id: UUID | None = Field(description="The member's own centre, when it holds consultations.")
    topics: list[str]
    contact_phone: str = Field(description="The member's phone, masked.")
    office_phone: str


@router.get("/options", response=OptionsOut, summary="What booking a consultation offers")
def options(request):
    person = request.user.person
    centres = [_centre(c, bookings.pool_weekdays(c)) for c in bookings.centres_with_hours()]
    mine = set(CentreAffiliation.objects.filter(person=person, is_primary=True, left_at__isnull=True)
               .values_list("centre_id", flat=True))
    remote = bookings.pool_weekdays(None)
    return OptionsOut(
        slot_minutes=SLOT_MINUTES, change_cutoff_hours=int(bookings.CHANGE_CUTOFF.total_seconds() // 3600),
        confirm_days=bookings.CONFIRM_DAYS, booking_horizon_days=bookings.BOOKING_HORIZON_DAYS,
        time_zone=timezone.get_current_timezone_name(), remote_available=bool(remote), remote_weekdays=remote,
        centres=centres, preferred_centre_id=next((c.id for c in centres if c.id in mine), None),
        topics=list(ConsultationTopic.values), contact_phone=mask_phone(main_phone(person)),
        office_phone=bookings.office_phone(),
    )


class PoolIn(Schema):
    mode: str = Field(..., description="REMOTE or ONSITE.")
    centre: UUID | None = Field(None, description="For ONSITE: the centre's id.")
    consultation: UUID | None = Field(None, description="Moving one of mine: its own time counts as free.")


def _pool(request, q: PoolIn) -> tuple[Centre | None, UUID | None]:
    mode = q.mode.upper()
    if mode not in ConsultationMode.values:
        raise HttpError(422, "mode must be REMOTE or ONSITE.")
    centre = None
    if mode == ConsultationMode.ONSITE:
        centre = Centre.objects.filter(pk=q.centre, is_active=True).first() if q.centre else None
        if centre is None:
            raise HttpError(422, "Choose a centre.")
    exclude = None
    if q.consultation and Consultation.objects.filter(pk=q.consultation, person=request.user.person).exists():
        exclude = q.consultation  # only the caller's own time can be left out of "taken"
    return centre, exclude


class DayOut(Schema):
    date: Day
    state: str = Field(description="FREE, FULL or CLOSED.")


class MonthOut(Schema):
    month: str
    weekdays: list[int]
    days: list[DayOut]


@router.get("/availability", response=MonthOut, summary="Which days of a month have free times")
def availability(request, q: Query[PoolIn], month: str = Query("", description="YYYY-MM; this month by default.")):
    centre, exclude = _pool(request, q)
    try:
        year, number = (int(p) for p in month.split("-"))
        date(year, number, 1)
    except (ValueError, TypeError):
        today = timezone.localdate()
        year, number = today.year, today.month
    days = bookings.month_days(centre, year, number, exclude_id=exclude)
    return MonthOut(month=f"{year:04d}-{number:02d}", weekdays=bookings.pool_weekdays(centre),
                    days=[DayOut(date=d, state=s) for d, s in days])


class SlotOut(Schema):
    starts_at: datetime
    taken: bool


class SlotsOut(Schema):
    date: Day
    slot_minutes: int
    slots: list[SlotOut]


@router.get("/slots", response=SlotsOut, summary="The times of one day")
def slots(request, q: Query[PoolIn], day: date = Query(..., alias="date")):
    centre, exclude = _pool(request, q)
    return SlotsOut(date=day, slot_minutes=SLOT_MINUTES,
                    slots=[SlotOut(starts_at=s, taken=t) for s, t in bookings.day_slots(centre, day, exclude_id=exclude)])


# --- Mine ------------------------------------------------------------------------------


class ListOut(Schema):
    results: list[ConsultationsConsultationOut]


@router.get("", response=ListOut, summary="My consultations")
def my_consultations(request, when: str = Query("upcoming", description="upcoming or past")):
    if when not in ("upcoming", "past"):
        raise HttpError(422, "when must be upcoming or past")
    now = timezone.now()
    rows = list(_mine(request))

    def key(c):
        return c.current_start or c.proposed_start or timezone.make_aware(
            datetime.combine(c.scheduled_for or timezone.localdate(c.created_at), time.min))

    if when == "past":
        shown = sorted((c for c in rows if not bookings.is_upcoming(c, now)), key=key, reverse=True)
    else:
        shown = sorted((c for c in rows if bookings.is_upcoming(c, now)), key=key)
    return ListOut(results=[out(c, now) for c in shown[:50]])


class AskIn(Schema):
    mode: str = Field(..., description="REMOTE or ONSITE.")
    centre_id: UUID | None = None
    starts_at: datetime = Field(..., description="One of the free times from /slots.")
    topic: str = Field("", description=", ".join(ConsultationTopic.values))
    note: str = Field("", max_length=5000)
    first_time: bool | None = None
    contact_phone: str = Field("", max_length=40, description="Only when not the member's own phone.")
    follow_up_of: UUID | None = None


@router.post("", response={201: ConsultationsConsultationOut, **REFUSALS}, summary="Ask for a consultation at a free time")
def ask(request, body: AskIn):
    person = request.user.person
    centre = None
    if body.centre_id:
        centre = Centre.objects.filter(pk=body.centre_id, is_active=True).first()
    follow_up = Consultation.objects.filter(pk=body.follow_up_of, person=person).first() if body.follow_up_of else None
    form = bookings.Ask(mode=body.mode.upper(), start=body.starts_at, centre=centre, topic=body.topic.upper(),
                        note=body.note, first_time=body.first_time,
                        contact_phone=re.sub(r"[^\d+ ]", "", body.contact_phone), follow_up_of=follow_up)
    try:
        c = bookings.ask(person, form)
    except BookingRefused as e:
        return _refused(e)
    return Status(201, out(_own(request, c.id)))


@router.get("/{consultation_id}", response=ConsultationsConsultationOut, summary="One of my consultations")
def my_consultation(request, consultation_id: UUID):
    return out(_own(request, consultation_id))


class MoveIn(Schema):
    starts_at: datetime


@router.post("/{consultation_id}/reschedule", response={200: ConsultationsConsultationOut, **REFUSALS},
             summary="Ask for another time")
def reschedule(request, consultation_id: UUID, body: MoveIn):
    c = _own(request, consultation_id)
    try:
        bookings.move(c, body.starts_at)
    except BookingRefused as e:
        return _refused(e)
    return out(_own(request, consultation_id))


class CancelIn(Schema):
    reason: str = Field("", description="CANT_MAKE, NOT_NEEDED or OTHER.")
    note: str = Field("", max_length=300)


@router.post("/{consultation_id}/cancel", response={200: ConsultationsConsultationOut, **REFUSALS}, summary="Cancel")
def cancel(request, consultation_id: UUID, body: CancelIn):
    c = _own(request, consultation_id)
    reason = body.reason.upper()
    try:
        if reason and reason not in bookings.MEMBER_CANCEL_REASONS:
            raise BookingRefused("bad_reason", "Unknown reason.", 422)
        bookings.cancel_by_member(c, reason=CancelReason(reason) if reason else "", note=body.note)
    except BookingRefused as e:
        return _refused(e)
    return out(_own(request, consultation_id))


@router.post("/{consultation_id}/accept", response={200: ConsultationsConsultationOut, **REFUSALS},
             summary="Take the office's suggested time")
def accept(request, consultation_id: UUID):
    c = _own(request, consultation_id)
    try:
        bookings.accept(c)
    except BookingRefused as e:
        return _refused(e)
    return out(_own(request, consultation_id))


class JoinTicketOut(Schema):
    url: str
    office_phone: str


class JoinRefusedOut(Schema):
    code: str = "not_allowed"
    reason: str
    office_phone: str


@router.post("/{consultation_id}/join", response={200: JoinTicketOut, 403: JoinRefusedOut},
             summary="The video link, from 15 minutes before to the end")
def join(request, consultation_id: UUID):
    c = _own(request, consultation_id)
    reason = bookings.join_refusal(c)
    if reason:
        return Status(403, JoinRefusedOut(reason=reason, office_phone=bookings.office_phone(c)))
    return JoinTicketOut(url=c.meeting_url, office_phone=bookings.office_phone(c))
