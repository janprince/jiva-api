"""Volunteering in the app (Perm.VOLUNTEERING): shifts of the volunteer
opportunities, who signed up, and service hours. Centre leaders reach only
the opportunities of their centre (and hours logged against them); the rest
is for staff who hold the permission everywhere. The opportunities
themselves are edited with the website's lists (/staff/volunteer-opportunities,
Perm.CONTENT). Every change is audited. The rules are in
apps/service/volunteering.py."""

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Field, Query, Router, Schema, Status
from ninja.errors import HttpError

from apps.office.models import VolunteerOpportunity
from apps.service import volunteering as svc
from apps.service.models import ServiceHours, VolunteerShift, VolunteerSignup
from apps.staff import audit
from apps.staff.permissions import Perm

from .base import PageIn, PageOut, paginate, require

router = Router(tags=["staff: volunteering"])
P = Perm.VOLUNTEERING


class StaffVolunteeringRef(Schema):
    id: UUID
    name: str


class OpportunityRow(Schema):
    id: UUID
    title: str
    category: str
    centre: StaffVolunteeringRef | None
    needs_approval: bool
    show_in_app: bool
    is_active: bool
    upcoming_shifts: int


class StaffShiftOut(Schema):
    id: UUID
    opportunity: StaffVolunteeringRef
    starts_at: datetime
    ends_at: datetime
    capacity: int | None
    taken: int = Field(description="Places held (confirmed and waiting).")
    note: str
    meeting_point: str
    transport_note: str
    is_cancelled: bool
    completed_at: datetime | None


class ShiftIn(Schema):
    opportunity_id: UUID
    starts_at: datetime
    ends_at: datetime
    capacity: int | None = Field(None, ge=1)
    note: str = Field("", max_length=300)
    meeting_point: str = Field("", max_length=200)
    transport_note: str = Field("", max_length=200)


class ShiftPatch(Schema):
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    capacity: int | None = Field(None, ge=1)
    note: str | None = Field(None, max_length=300)
    meeting_point: str | None = Field(None, max_length=200)
    transport_note: str | None = Field(None, max_length=200)


class SignupRow(Schema):
    id: UUID
    person: StaffVolunteeringRef
    status: str
    needs_transport: bool
    created_at: datetime
    decided_at: datetime | None
    decided_by: str | None
    hours: Decimal | None


class CompleteIn(Schema):
    absent: list[UUID] = Field(default_factory=list, description="Sign-ups of confirmed people who did not come.")


class StaffVolunteeringCountOut(Schema):
    count: int


class StaffHoursOut(Schema):
    id: UUID
    person: StaffVolunteeringRef
    opportunity: StaffVolunteeringRef | None
    title: str
    date: date
    hours: Decimal
    note: str
    source: str
    status: str
    decided_by: str | None
    decided_at: datetime | None
    created_at: datetime


class ShiftFilters(Schema):
    opportunity_id: UUID | None = None
    when: str | None = Field(None, description="upcoming or past")


class HoursFilters(Schema):
    status: str | None = Field(None, description="PENDING, CONFIRMED or DECLINED")
    person_id: UUID | None = None
    year: int | None = None


def _centres(request):
    return require(request, P).centres(P)


def _opportunities(request):
    centres = _centres(request)
    qs = VolunteerOpportunity.objects.select_related("centre")
    return qs if centres is None else qs.filter(centre_id__in=centres)


def _shifts(request):
    return svc.with_taken(VolunteerShift.objects.select_related("opportunity")
                          .filter(opportunity__in=_opportunities(request)))


def _shift_out(s: VolunteerShift) -> dict:
    return dict(id=s.id, opportunity=StaffVolunteeringRef(id=s.opportunity.id, name=s.opportunity.title), starts_at=s.starts_at,
                ends_at=s.ends_at, capacity=s.capacity, taken=s.taken, note=s.note, meeting_point=s.meeting_point,
                transport_note=s.transport_note, is_cancelled=s.is_cancelled, completed_at=s.completed_at)


def _signup_out(su: VolunteerSignup) -> dict:
    hours = getattr(su, "service_hours", None)
    return dict(id=su.id, person=StaffVolunteeringRef(id=su.person.id, name=su.person.name), status=su.status,
                needs_transport=su.needs_transport, created_at=su.created_at, decided_at=su.decided_at,
                decided_by=su.decided_by.person.name if su.decided_by_id else None,
                hours=hours.hours if hours else None)


def _hours_out(h: ServiceHours) -> dict:
    return dict(id=h.id, person=StaffVolunteeringRef(id=h.person.id, name=h.person.name),
                opportunity=StaffVolunteeringRef(id=h.opportunity.id, name=h.opportunity.title) if h.opportunity_id else None,
                title=h.title, date=h.date, hours=h.hours, note=h.note, source=h.source, status=h.status,
                decided_by=h.decided_by.person.name if h.decided_by_id else None, decided_at=h.decided_at,
                created_at=h.created_at)


@router.get("/volunteering/opportunities", response=list[OpportunityRow], summary="Opportunities I coordinate")
def opportunities(request):
    now = timezone.now()
    return [OpportunityRow(id=o.id, title=o.title, category=o.category,
                           centre=StaffVolunteeringRef(id=o.centre.id, name=o.centre.name) if o.centre_id else None,
                           needs_approval=o.needs_approval, show_in_app=o.show_in_app, is_active=o.is_active,
                           upcoming_shifts=o.shifts.filter(is_cancelled=False, starts_at__gt=now).count())
            for o in _opportunities(request).order_by("title")]


@router.get("/volunteering/shifts", response=PageOut[StaffShiftOut], summary="Shifts")
def list_shifts(request, filters: Query[ShiftFilters], page: Query[PageIn]):
    qs, now = _shifts(request), timezone.now()
    if filters.opportunity_id:
        qs = qs.filter(opportunity_id=filters.opportunity_id)
    if filters.when == "upcoming":
        qs = qs.filter(ends_at__gt=now).order_by("starts_at")
    elif filters.when == "past":
        qs = qs.filter(ends_at__lte=now).order_by("-starts_at")
    else:
        qs = qs.order_by("-starts_at")
    return paginate(qs, page, _shift_out)


def _save_shift(request, s: VolunteerShift, data: dict, action: str) -> dict:
    before = audit.snapshot(s)
    for name, value in data.items():
        if value is not None or name == "capacity":
            setattr(s, name, value)
    s.full_clean()
    with transaction.atomic():
        s.save()
        audit.record(request, action, s, before=before, after=audit.snapshot(s))
    return _shift_out(_shifts(request).get(pk=s.pk))


@router.post("/volunteering/shifts", response={201: StaffShiftOut}, summary="Add a shift")
def create_shift(request, body: ShiftIn):
    opportunity = get_object_or_404(_opportunities(request), pk=body.opportunity_id)
    data = body.dict(exclude={"opportunity_id"})
    if data["ends_at"] <= data["starts_at"]:
        raise HttpError(422, "A shift ends after it starts.")
    shift = VolunteerShift(opportunity=opportunity)
    return Status(201, _save_shift(request, shift, data, "volunteer_shift.create"))


@router.patch("/volunteering/shifts/{shift_id}", response=StaffShiftOut, summary="Change a shift")
def edit_shift(request, shift_id: UUID, body: ShiftPatch):
    s = get_object_or_404(_shifts(request), pk=shift_id)
    if s.completed_at or s.is_cancelled:
        raise HttpError(409, "This shift is done or called off.")
    data = body.dict(exclude_unset=True)
    if (data.get("ends_at") or s.ends_at) <= (data.get("starts_at") or s.starts_at):
        raise HttpError(422, "A shift ends after it starts.")
    return _save_shift(request, s, data, "volunteer_shift.edit")


@router.post("/volunteering/shifts/{shift_id}/cancel", response=StaffShiftOut, summary="Call a shift off")
def cancel_shift(request, shift_id: UUID):
    """Every place held is cancelled; the app shows it as called off."""
    s = get_object_or_404(_shifts(request), pk=shift_id)
    before = audit.snapshot(s)
    with transaction.atomic():
        svc.cancel_shift(s)
        s.refresh_from_db()
        audit.record(request, "volunteer_shift.cancel", s, before=before, after=audit.snapshot(s))
    return _shift_out(_shifts(request).get(pk=s.pk))


@router.post("/volunteering/shifts/{shift_id}/complete", response=StaffVolunteeringCountOut, summary="Mark a shift done")
def complete_shift(request, shift_id: UUID, body: CompleteIn):
    """Records confirmed hours for everyone confirmed who came. Returns how
    many entries were recorded."""
    s = get_object_or_404(_shifts(request), pk=shift_id)
    before = audit.snapshot(s)
    with transaction.atomic():
        made = svc.complete_shift(s, request.user, set(body.absent))
        s.refresh_from_db()
        audit.record(request, "volunteer_shift.complete", s, before=before, after=audit.snapshot(s))
    return StaffVolunteeringCountOut(count=len(made))


@router.get("/volunteering/shifts/{shift_id}/signups", response=list[SignupRow], summary="Who signed up")
def shift_signups(request, shift_id: UUID):
    s = get_object_or_404(_shifts(request), pk=shift_id)
    return [_signup_out(su) for su in s.signups.select_related("person", "decided_by__person", "service_hours")
            .order_by("created_at")]


def _decide_signup(request, signup_id: UUID, action: str, change) -> dict:
    su = get_object_or_404(VolunteerSignup.objects.select_related("person"), pk=signup_id,
                           shift__opportunity__in=_opportunities(request))
    before = audit.snapshot(su)
    with transaction.atomic():
        su = change(su)
        audit.record(request, f"volunteer_signup.{action}", su, before=before, after=audit.snapshot(su))
    return _signup_out(VolunteerSignup.objects.select_related("person", "decided_by__person").get(pk=su.pk))


@router.post("/volunteering/signups/{signup_id}/confirm", response=SignupRow, summary="Confirm a sign-up")
def confirm_signup(request, signup_id: UUID):
    return _decide_signup(request, signup_id, "confirm", lambda su: svc.confirm(su, request.user))


@router.post("/volunteering/signups/{signup_id}/decline", response=SignupRow, summary="Decline a sign-up")
def decline_signup(request, signup_id: UUID):
    return _decide_signup(request, signup_id, "decline", lambda su: svc.decline(su, request.user))


def _hours(request):
    centres = _centres(request)
    qs = ServiceHours.objects.select_related("person", "opportunity", "decided_by__person")
    # Hours without an opportunity have no centre: staff who work everywhere decide them.
    return qs if centres is None else qs.filter(opportunity__centre_id__in=centres)


@router.get("/volunteering/hours", response=PageOut[StaffHoursOut], summary="Service hours")
def list_hours(request, filters: Query[HoursFilters], page: Query[PageIn]):
    qs = _hours(request)
    if filters.status:
        qs = qs.filter(status=filters.status.upper())
    if filters.person_id:
        qs = qs.filter(person_id=filters.person_id)
    if filters.year:
        qs = qs.filter(date__year=filters.year)
    return paginate(qs.order_by("-date", "-created_at"), page, _hours_out)


def _decide_hours(request, hours_id: UUID, approve: bool) -> dict:
    h = get_object_or_404(_hours(request), pk=hours_id)
    before = audit.snapshot(h)
    with transaction.atomic():
        h = svc.decide_hours(h, request.user, approve)
        audit.record(request, f"service_hours.{'confirm' if approve else 'decline'}", h, before=before,
                     after=audit.snapshot(h))
    return _hours_out(_hours(request).get(pk=h.pk))


@router.post("/volunteering/hours/{hours_id}/confirm", response=StaffHoursOut, summary="Confirm logged hours")
def confirm_hours(request, hours_id: UUID):
    """422 code `decided` once decided."""
    return _decide_hours(request, hours_id, True)


@router.post("/volunteering/hours/{hours_id}/decline", response=StaffHoursOut, summary="Decline logged hours")
def decline_hours(request, hours_id: UUID):
    return _decide_hours(request, hours_id, False)
