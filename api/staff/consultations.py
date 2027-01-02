"""Consultations with Dr. Baffour Jan (Perm.CONSULTATIONS): requests from the
booking form and the app, booking a day or a time (optionally texting it),
confirming the time a member asked for, suggesting another, declining a move,
the video link and where to go, marking done, closing, reopening, removing
spam, and the free times. The weekly hours the app books from are edited at
/staff/consultation-hours (publishing.py)."""

from datetime import date, datetime
from uuid import UUID

from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Field, Query, Router, Schema, Status
from ninja.errors import HttpError

from apps.community.models import Centre
from apps.office import bookings
from apps.office import consultations as rules
from apps.office.bookings import BookingRefused
from apps.office.consultations import ConsultationRefused
from apps.office.models import Consultation, ConsultationEvent, ConsultationMode
from apps.people.models import Person
from apps.staff import audit
from apps.staff.permissions import Perm

from .base import PageIn, PageOut, paginate, require

router = Router(tags=["staff: consultations"])


class PersonRef(Schema):
    id: UUID
    name: str
    phone: str | None


class StaffConsultationsCentreRef(Schema):
    id: UUID
    name: str


class ConsultationOut(Schema):
    id: UUID
    person: PersonRef
    status: str = Field(..., description="REQUESTED, PROPOSED, SCHEDULED, DONE or CANCELLED")
    source: str = Field(..., description="FORM (website), APP or OFFICE")
    mode: str
    centre: StaffConsultationsCentreRef | None
    scheduled_for: date | None
    starts_at: datetime | None = Field(..., description="The booked time; empty for a booking by day only.")
    requested_start: datetime | None = Field(..., description="The time the member asked for (a request, or a move "
                                                              "while booked).")
    needs_office: bool = Field(..., description="A time asked for in the app, or a move, waits for an answer.")
    proposed_start: datetime | None
    proposal_note: str
    answer_by: datetime | None
    duration_minutes: int
    location_note: str
    meeting_url: str
    topic: str
    first_time: bool | None
    contact_phone: str
    cancelled_by: str
    cancel_reason: str
    cancel_note: str
    cancelled_at: datetime | None
    follow_up_of: UUID | None
    preferred_mode: str
    heard_from: str
    heard_detail: str
    note: str
    submitted: dict
    created_person: bool
    requested_at: datetime | None
    sms_sent_at: datetime | None
    done_at: datetime | None
    staff_note: str
    handled_by: str | None
    created_at: datetime


class StaffConsultationsHistoryOut(Schema):
    kind: str
    actor: str
    staff: str | None
    at: datetime
    starts_at: datetime | None


class DetailOut(ConsultationOut):
    removable: bool = Field(..., description="Spam: can be deleted with the person the form made.")
    history: list[StaffConsultationsHistoryOut]


class ActionOut(ConsultationOut):
    sms_sent: bool | None = Field(None, description="Whether the date was texted, when a text was asked for.")
    sms_note: str | None = None


def _out(c: Consultation, **extra) -> dict:
    return dict(
        id=c.id, person=PersonRef(id=c.person.id, name=c.person.name, phone=rules.main_phone(c.person)),
        status=c.status, source=c.source, mode=c.mode,
        centre=StaffConsultationsCentreRef(id=c.centre.id, name=c.centre.name) if c.centre else None, scheduled_for=c.scheduled_for,
        starts_at=c.starts_at, requested_start=c.requested_start,
        needs_office=c.requested_start is not None and c.status in (Consultation.Status.REQUESTED,
                                                                      Consultation.Status.SCHEDULED),
        proposed_start=c.proposed_start, proposal_note=c.proposal_note, answer_by=c.answer_by,
        duration_minutes=c.duration_minutes, location_note=c.location_note, meeting_url=c.meeting_url,
        topic=c.topic, first_time=c.first_time, contact_phone=c.contact_phone, cancelled_by=c.cancelled_by,
        cancel_reason=c.cancel_reason, cancel_note=c.cancel_note, cancelled_at=c.cancelled_at,
        follow_up_of=c.follow_up_of_id, preferred_mode=c.preferred_mode,
        heard_from=c.heard_from, heard_detail=c.heard_detail, note=c.note, submitted=c.submitted,
        created_person=c.created_person, requested_at=c.requested_at, sms_sent_at=c.sms_sent_at, done_at=c.done_at,
        staff_note=c.staff_note, handled_by=c.handled_by.person.name if c.handled_by else None,
        created_at=c.created_at, **extra)


def _qs():
    return Consultation.objects.select_related("person", "handled_by__person", "centre")


def _history(c: Consultation) -> list[StaffConsultationsHistoryOut]:
    return [StaffConsultationsHistoryOut(kind=e.kind, actor=e.actor, staff=e.staff.person.name if e.staff else None, at=e.created_at,
                       starts_at=e.starts_at)
            for e in ConsultationEvent.objects.filter(consultation=c).select_related("staff__person")]


def _get(request, consultation_id: UUID) -> Consultation:
    require(request, Perm.CONSULTATIONS)
    return get_object_or_404(_qs(), id=consultation_id)


class Filters(Schema):
    status: str | None = Field(None, description="REQUESTED, PROPOSED, SCHEDULED, DONE or CANCELLED")
    source: str | None = Field(None, description="FORM, APP or OFFICE")
    centre_id: UUID | None = None
    needs_office: bool | None = Field(None, description="Only those waiting for an answer to an asked-for time.")
    scheduled_from: date | None = None
    scheduled_to: date | None = None
    person_id: UUID | None = None
    q: str | None = Field(None, max_length=100, description="The person's name.")


@router.get("/consultations", response=PageOut[ConsultationOut], summary="Consultations and booking requests")
def list_consultations(request, filters: Query[Filters], page: Query[PageIn]):
    """Requests oldest first (they wait in turn); booked ones by date, soonest
    first; done and closed ones latest first."""
    require(request, Perm.CONSULTATIONS)
    bookings.release_stale()
    qs = _qs()
    if filters.status:
        qs = qs.filter(status=filters.status)
    if filters.source:
        qs = qs.filter(source=filters.source)
    if filters.centre_id:
        qs = qs.filter(centre_id=filters.centre_id)
    if filters.needs_office:
        qs = qs.filter(requested_start__isnull=False, status__in=["REQUESTED", "SCHEDULED"])
    if filters.scheduled_from:
        qs = qs.filter(scheduled_for__gte=filters.scheduled_from)
    if filters.scheduled_to:
        qs = qs.filter(scheduled_for__lte=filters.scheduled_to)
    if filters.person_id:
        qs = qs.filter(person_id=filters.person_id)
    if filters.q:
        q = filters.q.strip()
        qs = qs.filter(Q(person__display_name__icontains=q) | Q(person__given_name__icontains=q)
                       | Q(person__family_name__icontains=q))
    if filters.needs_office:
        order = ("requested_start",)
    elif filters.status == "REQUESTED":
        order = ("requested_at", "created_at")
    elif filters.status == "DONE":
        order = ("-scheduled_for", "-created_at")
    elif filters.status == "CANCELLED":
        order = ("-updated_at",)
    else:
        order = ("scheduled_for", "-created_at")
    return paginate(qs.order_by(*order), page, lambda c: _out(c))


class CountsOut(Schema):
    requested: int = Field(..., description="Waiting for a date.")
    needs_office: int = Field(..., description="A time asked for in the app, or a move, waiting for an answer.")
    proposed: int = Field(..., description="Another time suggested, waiting for the member.")
    today: int
    upcoming: int = Field(..., description="Booked from today on (today's included).")
    overdue: int = Field(..., description="Booked for a past date and not marked done.")
    done: int
    cancelled: int


@router.get("/consultations/counts", response=CountsOut, summary="How many consultations are in each state")
def consultation_counts(request):
    require(request, Perm.CONSULTATIONS)
    bookings.release_stale()
    today, booked = timezone.localdate(), Q(status="SCHEDULED")
    return Consultation.objects.aggregate(
        requested=Count("id", filter=Q(status="REQUESTED")),
        needs_office=Count("id", filter=Q(status__in=["REQUESTED", "SCHEDULED"], requested_start__isnull=False)),
        proposed=Count("id", filter=Q(status="PROPOSED")),
        today=Count("id", filter=booked & Q(scheduled_for=today)),
        upcoming=Count("id", filter=booked & Q(scheduled_for__gte=today)),
        overdue=Count("id", filter=booked & Q(scheduled_for__lt=today)),
        done=Count("id", filter=Q(status="DONE")),
        cancelled=Count("id", filter=Q(status="CANCELLED")))


@router.get("/consultations/{consultation_id}", response=DetailOut, summary="A consultation")
def get_consultation(request, consultation_id: UUID):
    c = _get(request, consultation_id)
    return _out(c, removable=rules.removable(c), history=_history(c))


class BookIn(Schema):
    person_id: UUID
    mode: str = Field(..., description="ONSITE or REMOTE")
    scheduled_for: date | None = Field(None, description="The day; or give starts_at.")
    starts_at: datetime | None = Field(None, description="A time, when booking one (its day wins).")
    centre_id: UUID | None = Field(None, description="Where, for ONSITE.")
    staff_note: str = Field("", max_length=5000)
    send_sms: bool = Field(False, description="Text the date to the person (Ghana numbers only).")


class ScheduleIn(Schema):
    mode: str
    scheduled_for: date | None = None
    starts_at: datetime | None = None
    centre_id: UUID | None = None
    send_sms: bool = False


def _day_and_centre(body) -> tuple[date, Centre | None]:
    if body.starts_at is None and body.scheduled_for is None:
        raise HttpError(422, "Give the day (scheduled_for) or a time (starts_at).")
    centre = get_object_or_404(Centre, id=body.centre_id) if body.centre_id else None
    day = timezone.localdate(body.starts_at) if body.starts_at else body.scheduled_for
    return day, centre


class CloseIn(Schema):
    note: str = Field("", max_length=2000)


def _sms(c: Consultation, send: bool, rescheduled: bool = False) -> dict:
    if not send:
        return {}
    sent, note = rules.text_booking(c, rescheduled)
    return {"sms_sent": sent, "sms_note": note}


@router.post("/consultations", response={201: ActionOut}, summary="Book a consultation for someone")
def book(request, body: BookIn):
    require(request, Perm.CONSULTATIONS)
    person = get_object_or_404(Person, id=body.person_id)
    day, centre = _day_and_centre(body)
    try:
        with transaction.atomic():
            c = rules.book(person, mode=body.mode, day=day, staff=request.user, staff_note=body.staff_note,
                           start=body.starts_at, centre=centre)
            audit.record(request, "consultation.create", c, after=audit.snapshot(c))
    except ConsultationRefused as e:
        raise HttpError(422, str(e)) from None
    extra = _sms(c, body.send_sms)
    return Status(201, _out(_qs().get(pk=c.pk), **extra))


def _act(request, consultation_id, name: str, change) -> Consultation:
    c = _get(request, consultation_id)
    try:
        with transaction.atomic():
            before = audit.snapshot(c)
            c = change(c)
            audit.record(request, name, c, before=before, after=audit.snapshot(c))
    except ConsultationRefused as e:
        raise HttpError(409, str(e)) from None
    except BookingRefused as e:
        raise HttpError(422 if e.status == 422 else 409, e.message) from None
    return c


@router.post("/consultations/{consultation_id}/schedule", response=ActionOut,
             summary="Book or move a consultation's date")
def schedule(request, consultation_id: UUID, body: ScheduleIn):
    if body.mode not in ConsultationMode.values:
        raise HttpError(422, "Choose ONSITE or REMOTE.")
    day, centre = _day_and_centre(body)
    moved = {}

    def change(c):
        c, moved["rescheduled"] = rules.schedule(c, mode=body.mode, day=day, staff=request.user,
                                                 start=body.starts_at, centre=centre)
        return c

    c = _act(request, consultation_id, "consultation.schedule", change)
    return _out(_qs().get(pk=c.pk), **_sms(c, body.send_sms, moved["rescheduled"]))


@router.post("/consultations/{consultation_id}/text", response=ActionOut, summary="Text the date again")
def text_again(request, consultation_id: UUID):
    c = _get(request, consultation_id)
    extra = _sms(c, True)
    return _out(_qs().get(pk=c.pk), **extra)


@router.post("/consultations/{consultation_id}/done", response=ConsultationOut, summary="Mark a consultation done")
def done(request, consultation_id: UUID):
    c = _act(request, consultation_id, "consultation.done", lambda c: rules.mark_done(c, staff=request.user))
    return _out(_qs().get(pk=c.pk))


@router.post("/consultations/{consultation_id}/cancel", response=ConsultationOut,
             summary="Close a request or cancel a booking")
def cancel(request, consultation_id: UUID, body: CloseIn):
    c = _act(request, consultation_id, "consultation.cancel",
             lambda c: rules.cancel(c, staff=request.user, note=body.note))
    return _out(_qs().get(pk=c.pk))


@router.post("/consultations/{consultation_id}/reopen", response=ConsultationOut,
             summary="Put a closed request back in the queue")
def reopen(request, consultation_id: UUID):
    c = _act(request, consultation_id, "consultation.reopen", lambda c: rules.reopen(c, staff=request.user))
    return _out(_qs().get(pk=c.pk))


@router.delete("/consultations/{consultation_id}", response={204: None},
               summary="Remove a spam request and the person it made")
def remove_spam(request, consultation_id: UUID):
    """Only a waiting request whose form made a new person nobody has used
    since (`removable`); otherwise 409. Cannot be undone."""
    c = _get(request, consultation_id)
    try:
        with transaction.atomic():
            audit.record(request, "consultation.remove_spam", c, before=audit.snapshot(c))
            rules.remove_spam(c)
    except ConsultationRefused as e:
        raise HttpError(409, str(e)) from None
    return Status(204, None)


# --- Times asked for in the app ------------------------------------------------------


class ConfirmIn(Schema):
    meeting_url: str | None = Field(None, max_length=500, description="The video link (https), for REMOTE.")
    location_note: str | None = Field(None, max_length=255, description='Where to go, e.g. "Ask at the front desk".')
    send_sms: bool = Field(False, description="Text the time to the person (Ghana numbers only).")


@router.post("/consultations/{consultation_id}/confirm", response=ActionOut,
             summary="Book the time the member asked for (a request or a move)")
def confirm(request, consultation_id: UUID, body: ConfirmIn):
    moved = {}

    def change(c):
        c, moved["moved"] = bookings.confirm(c, request.user, meeting_url=body.meeting_url,
                                             location_note=body.location_note)
        return c

    c = _act(request, consultation_id, "consultation.confirm", change)
    return _out(_qs().get(pk=c.pk), **_sms(c, body.send_sms, moved["moved"]))


class ProposeIn(Schema):
    starts_at: datetime
    note: str = Field("", max_length=300, description="Shown to the member with the new time.")
    answer_by: datetime | None = Field(None, description="By default a day before the time (at least 2 hours "
                                                         "from now).")


@router.post("/consultations/{consultation_id}/propose", response=ConsultationOut,
             summary="Suggest another time; the member must accept it")
def propose(request, consultation_id: UUID, body: ProposeIn):
    c = _act(request, consultation_id, "consultation.propose",
             lambda c: bookings.propose(c, request.user, body.starts_at, note=body.note, answer_by=body.answer_by))
    return _out(_qs().get(pk=c.pk))


@router.post("/consultations/{consultation_id}/decline-move", response=ConsultationOut,
             summary="Keep the booked time and turn down the member's move")
def decline_move(request, consultation_id: UUID):
    c = _act(request, consultation_id, "consultation.decline_move",
             lambda c: bookings.decline_move(c, request.user))
    return _out(_qs().get(pk=c.pk))


class DetailsIn(Schema):
    meeting_url: str | None = Field(None, max_length=500)
    location_note: str | None = Field(None, max_length=255)
    staff_note: str | None = Field(None, max_length=5000)
    duration_minutes: int | None = Field(None, ge=10, le=240)


@router.patch("/consultations/{consultation_id}", response=ConsultationOut,
              summary="The video link, where to go, the length, and the office's own notes")
def edit_details(request, consultation_id: UUID, body: DetailsIn):
    c = _get(request, consultation_id)
    data = body.model_dump(exclude_unset=True)
    with transaction.atomic():
        c = Consultation.objects.select_for_update(of=("self",)).get(pk=c.pk)
        before = audit.snapshot(c)
        for field, value in data.items():
            if value is None:
                continue
            setattr(c, field, value.strip() if isinstance(value, str) else value)
        bookings.check_link(c.meeting_url)
        c.save()
        after = audit.snapshot(c)
        if after != before:
            audit.record(request, "consultation.update", c, before=before, after=after)
    return _out(_qs().get(pk=c.pk))


class StaffSlotOut(Schema):
    starts_at: datetime
    taken: bool


class StaffSlotsIn(Schema):
    mode: str = Field(..., description="REMOTE or ONSITE")
    centre_id: UUID | None = None
    day: date


@router.get("/consultation-slots", response=list[StaffSlotOut],
            summary="The app's times on a day for video or a centre, taken or free")
def staff_slots(request, q: Query[StaffSlotsIn]):
    """What a member would see (from 24 hours ahead), to pick a time to suggest."""
    require(request, Perm.CONSULTATIONS)
    if q.mode not in ConsultationMode.values:
        raise HttpError(422, "Choose ONSITE or REMOTE.")
    centre = None
    if q.mode == ConsultationMode.ONSITE:
        centre = get_object_or_404(Centre, id=q.centre_id) if q.centre_id else None
        if centre is None:
            raise HttpError(422, "Choose a centre.")
    return [StaffSlotOut(starts_at=s, taken=t) for s, t in bookings.day_slots(centre, q.day)]
