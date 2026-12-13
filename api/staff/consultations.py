"""Consultations with Dr. Baffour Jan (Perm.CONSULTATIONS): requests from the
booking form, booking a date (optionally texting it), marking done, closing,
reopening, and removing spam."""

from datetime import date, datetime
from uuid import UUID

from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Field, Query, Router, Schema, Status
from ninja.errors import HttpError

from apps.office import consultations as rules
from apps.office.consultations import ConsultationRefused
from apps.office.models import Consultation, ConsultationMode
from apps.people.models import Person
from apps.staff import audit
from apps.staff.permissions import Perm

from .base import PageIn, PageOut, paginate, require

router = Router(tags=["staff: consultations"])


class PersonRef(Schema):
    id: UUID
    name: str
    phone: str | None


class ConsultationOut(Schema):
    id: UUID
    person: PersonRef
    status: str
    mode: str
    scheduled_for: date | None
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


class DetailOut(ConsultationOut):
    removable: bool = Field(..., description="Spam: can be deleted with the person the form made.")


class ActionOut(ConsultationOut):
    sms_sent: bool | None = Field(None, description="Whether the date was texted, when a text was asked for.")
    sms_note: str | None = None


def _out(c: Consultation, **extra) -> dict:
    return dict(
        id=c.id, person=PersonRef(id=c.person.id, name=c.person.name, phone=rules.main_phone(c.person)),
        status=c.status, mode=c.mode, scheduled_for=c.scheduled_for, preferred_mode=c.preferred_mode,
        heard_from=c.heard_from, heard_detail=c.heard_detail, note=c.note, submitted=c.submitted,
        created_person=c.created_person, requested_at=c.requested_at, sms_sent_at=c.sms_sent_at, done_at=c.done_at,
        staff_note=c.staff_note, handled_by=c.handled_by.person.name if c.handled_by else None,
        created_at=c.created_at, **extra)


def _qs():
    return Consultation.objects.select_related("person", "handled_by__person")


def _get(request, consultation_id: UUID) -> Consultation:
    require(request, Perm.CONSULTATIONS)
    return get_object_or_404(_qs(), id=consultation_id)


class Filters(Schema):
    status: str | None = Field(None, description="REQUESTED, SCHEDULED, DONE or CANCELLED")
    scheduled_from: date | None = None
    scheduled_to: date | None = None
    person_id: UUID | None = None
    q: str | None = Field(None, max_length=100, description="The person's name.")


@router.get("/consultations", response=PageOut[ConsultationOut], summary="Consultations and booking requests")
def list_consultations(request, filters: Query[Filters], page: Query[PageIn]):
    """Requests oldest first (they wait in turn); booked ones by date, soonest
    first; done and closed ones latest first."""
    require(request, Perm.CONSULTATIONS)
    qs = _qs()
    if filters.status:
        qs = qs.filter(status=filters.status)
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
    if filters.status == "REQUESTED":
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
    today: int
    upcoming: int = Field(..., description="Booked from today on (today's included).")
    overdue: int = Field(..., description="Booked for a past date and not marked done.")
    done: int
    cancelled: int


@router.get("/consultations/counts", response=CountsOut, summary="How many consultations are in each state")
def consultation_counts(request):
    require(request, Perm.CONSULTATIONS)
    today, booked = timezone.localdate(), Q(status="SCHEDULED")
    return Consultation.objects.aggregate(
        requested=Count("id", filter=Q(status="REQUESTED")),
        today=Count("id", filter=booked & Q(scheduled_for=today)),
        upcoming=Count("id", filter=booked & Q(scheduled_for__gte=today)),
        overdue=Count("id", filter=booked & Q(scheduled_for__lt=today)),
        done=Count("id", filter=Q(status="DONE")),
        cancelled=Count("id", filter=Q(status="CANCELLED")))


@router.get("/consultations/{consultation_id}", response=DetailOut, summary="A consultation")
def get_consultation(request, consultation_id: UUID):
    c = _get(request, consultation_id)
    return _out(c, removable=rules.removable(c))


class BookIn(Schema):
    person_id: UUID
    mode: str = Field(..., description="ONSITE or REMOTE")
    scheduled_for: date
    staff_note: str = Field("", max_length=5000)
    send_sms: bool = Field(False, description="Text the date to the person (Ghana numbers only).")


class ScheduleIn(Schema):
    mode: str
    scheduled_for: date
    send_sms: bool = False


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
    try:
        c = rules.book(person, mode=body.mode, day=body.scheduled_for, staff=request.user, staff_note=body.staff_note)
    except ConsultationRefused as e:
        raise HttpError(422, str(e)) from None
    audit.record(request, "consultation.create", c, after=audit.snapshot(c))
    extra = _sms(c, body.send_sms)
    return Status(201, _out(_qs().get(pk=c.pk), **extra))


def _act(request, consultation_id, name: str, change) -> Consultation:
    c = _get(request, consultation_id)
    before = audit.snapshot(c)
    try:
        c = change(c)
    except ConsultationRefused as e:
        raise HttpError(409, str(e)) from None
    audit.record(request, name, c, before=before, after=audit.snapshot(c))
    return c


@router.post("/consultations/{consultation_id}/schedule", response=ActionOut,
             summary="Book or move a consultation's date")
def schedule(request, consultation_id: UUID, body: ScheduleIn):
    if body.mode not in ConsultationMode.values:
        raise HttpError(422, "Choose ONSITE or REMOTE.")
    moved = {}

    def change(c):
        c, moved["rescheduled"] = rules.schedule(c, mode=body.mode, day=body.scheduled_for, staff=request.user)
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
