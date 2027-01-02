"""Volunteering in the app (design 16), for anyone signed in: ways to serve,
signing up for shifts, my shifts and my hours. Only the caller's own sign-ups
and hours exist for them. The rules are in apps/service/volunteering.py."""

from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import UUID

from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Field, Query, Router, Schema, Status

from apps.office.models import VolunteerCategory, VolunteerOpportunity
from apps.service import volunteering as svc
from apps.service.models import ServiceHours, SignupStatus, VolunteerShift, VolunteerSignup

from .security import signed_in_account

router = Router(tags=["volunteering"])

SOON_DAYS = 30
HOLDING = VolunteerSignup.HOLDING


class VolunteeringCentreRef(Schema):
    id: UUID
    name: str


class VolunteeringOpportunityOut(Schema):
    id: UUID
    title: str
    description: str
    category: str = Field(description=", ".join(VolunteerCategory.values))
    location: str
    commitment: str
    image: str | None
    centre: VolunteeringCentreRef | None
    needs_approval: bool = Field(description="A coordinator confirms each sign-up.")
    min_age: int | None
    bring: list[str]
    coordinator_name: str
    coordinator_role: str
    open_shifts: int = Field(description="Upcoming shifts with a place.")
    places_needed: int
    next_shift_at: datetime | None
    offers_transport: bool


class MySignupRef(Schema):
    id: UUID
    status: str


class ShiftOut(Schema):
    id: UUID
    starts_at: datetime
    ends_at: datetime
    capacity: int | None
    places_left: int | None
    is_full: bool
    note: str
    meeting_point: str
    transport_note: str = Field(description="Transport is offered when set.")
    my_signup: MySignupRef | None


class OpportunityDetailOut(VolunteeringOpportunityOut):
    shifts: list[ShiftOut] = Field(description="Upcoming shifts, soonest first (30 at most).")


class SignupOpportunityOut(Schema):
    id: UUID
    title: str
    category: str
    location: str
    needs_approval: bool
    bring: list[str]
    coordinator_name: str
    coordinator_role: str
    coordinator_phone: str = Field(description="Confirmed sign-ups only.")


class SignupOut(Schema):
    id: UUID
    status: str = Field(description="PENDING, CONFIRMED, DECLINED or CANCELLED (also when staff call it off).")
    needs_transport: bool
    created_at: datetime
    shift: ShiftOut
    opportunity: SignupOpportunityOut
    upcoming: bool
    can_cancel: bool
    hours: Decimal | None = Field(description="Recorded hours, once the shift is done.")


class VolunteeringHomeOut(Schema):
    year: int
    year_hours: Decimal = Field(description="Confirmed hours this year.")
    next_shift: SignupOut | None
    soon: list[VolunteeringOpportunityOut] = Field(description="Up to three needing help in the next 30 days.")


class HoursOut(Schema):
    id: UUID
    title: str
    date: date
    hours: Decimal
    source: str = Field(description="SHIFT or SELF.")
    status: str = Field(description="PENDING, CONFIRMED or DECLINED.")
    note: str
    area: str


class HoursYearOut(Schema):
    year: int
    years: list[int] = Field(description="Years with hours, newest first.")
    results: list[HoursOut] = Field(description="That year's entries, declined ones left out.")


class SignUpIn(Schema):
    shift_ids: list[UUID] = Field(default_factory=list)
    needs_transport: bool = False


class HoursIn(Schema):
    title: str = Field("", max_length=1000)
    date: str = Field("", description="YYYY-MM-DD, in the last 90 days.")
    hours: str = Field("", description="Half-hour steps, 0.5 to 12.")
    note: str = Field("", max_length=2000)
    opportunity_id: UUID | None = None


def _listed():
    return VolunteerOpportunity.objects.filter(is_active=True, show_in_app=True).select_related("centre", "image")


def _open_shifts(o: VolunteerOpportunity, now):
    return svc.with_taken(o.shifts.filter(is_cancelled=False, starts_at__gt=now)).order_by("starts_at")


def opportunity_out(o: VolunteerOpportunity, now) -> dict:
    shifts = list(_open_shifts(o, now))
    open_ = [s for s in shifts if not svc.is_full(s)]
    return dict(id=o.id, title=o.title, description=o.description, category=o.category, location=o.location,
                commitment=o.commitment, image=(o.image.thumbnail or None) if o.image_id else None,
                centre=VolunteeringCentreRef(id=o.centre.id, name=o.centre.name) if o.centre_id else None,
                needs_approval=o.needs_approval, min_age=o.min_age, bring=list(o.bring or []),
                coordinator_name=o.coordinator_name, coordinator_role=o.coordinator_role, open_shifts=len(open_),
                places_needed=sum(svc.places_left(s) or 0 for s in open_),
                next_shift_at=shifts[0].starts_at if shifts else None,
                offers_transport=any(s.transport_note for s in shifts))


def shift_out(s: VolunteerShift, mine: VolunteerSignup | None = None) -> dict:
    return dict(id=s.id, starts_at=s.starts_at, ends_at=s.ends_at, capacity=s.capacity,
                places_left=svc.places_left(s), is_full=svc.is_full(s), note=s.note, meeting_point=s.meeting_point,
                transport_note=s.transport_note,
                my_signup=MySignupRef(id=mine.id, status=mine.status) if mine else None)


def signup_out(su: VolunteerSignup, now) -> dict:
    s, o = su.shift, su.shift.opportunity
    hours = getattr(su, "service_hours", None)
    status = SignupStatus.CANCELLED if s.is_cancelled and su.status in HOLDING else su.status
    return dict(
        id=su.id, status=status, needs_transport=su.needs_transport, created_at=su.created_at, shift=shift_out(s),
        opportunity=SignupOpportunityOut(
            id=o.id, title=o.title, category=o.category, location=o.location, needs_approval=o.needs_approval,
            bring=list(o.bring or []), coordinator_name=o.coordinator_name, coordinator_role=o.coordinator_role,
            coordinator_phone=o.coordinator_phone if su.status == SignupStatus.CONFIRMED else ""),
        upcoming=s.ends_at > now,
        can_cancel=su.status in HOLDING and s.starts_at > now and not s.is_cancelled,
        hours=hours.hours if hours else None)


def hours_out(h: ServiceHours) -> dict:
    area = ""
    if h.opportunity_id:
        o = h.opportunity
        area = o.centre.name if o.centre_id else (o.location or o.title)
    return dict(id=h.id, title=h.title, date=h.date, hours=h.hours, source=h.source, status=h.status, note=h.note,
                area=area or h.title)


def _person(request):
    return signed_in_account(request).person


def _my_signups(request):
    return (VolunteerSignup.objects.filter(person=_person(request))
            .select_related("shift__opportunity__centre", "service_hours"))


def _shift_qs():
    return svc.with_taken(VolunteerShift.objects.all())


def _with_shift_counts(signups) -> list:
    """Attach `taken` to each sign-up's shift (one query for all)."""
    signups = list(signups)
    counts = {s.id: s.taken for s in _shift_qs().filter(id__in={su.shift_id for su in signups})}
    for su in signups:
        su.shift.taken = counts.get(su.shift_id, 0)
    return signups


@router.get("", response=VolunteeringHomeOut, summary="Volunteering home")
def home(request):
    now, year = timezone.now(), timezone.localdate().year
    person = _person(request)
    confirmed = ServiceHours.objects.filter(person=person, status=ServiceHours.Status.CONFIRMED, date__year=year)
    total = sum((h.hours for h in confirmed), Decimal("0"))
    nxt = (_my_signups(request).filter(status__in=HOLDING, shift__is_cancelled=False, shift__starts_at__gt=now)
           .order_by("shift__starts_at").first())
    soon = []
    for o in (_listed().filter(shifts__starts_at__gt=now, shifts__starts_at__lte=now + timedelta(days=SOON_DAYS),
                               shifts__is_cancelled=False).distinct()[:20]):
        row = opportunity_out(o, now)
        if row["open_shifts"]:
            soon.append(row)
    soon.sort(key=lambda r: r["next_shift_at"])
    return VolunteeringHomeOut(year=year, year_hours=total, next_shift=signup_out(_with_shift_counts([nxt])[0], now) if nxt else None,
                   soon=soon[:3])


@router.get("/opportunities", response=list[VolunteeringOpportunityOut], summary="Ways to serve")
def opportunities(request, category: str | None = Query(None, description=", ".join(VolunteerCategory.values))):
    rows = _listed()
    if category:
        rows = rows.filter(category=category.upper())
    now = timezone.now()
    return [opportunity_out(o, now) for o in rows]


@router.get("/opportunities/{opportunity_id}", response=OpportunityDetailOut, summary="A way to serve")
def opportunity(request, opportunity_id: UUID):
    o = get_object_or_404(_listed(), pk=opportunity_id)
    now = timezone.now()
    mine = {su.shift_id: su for su in VolunteerSignup.objects.filter(
        person=_person(request), shift__opportunity=o, status__in=HOLDING)}
    data = opportunity_out(o, now)
    data["shifts"] = [shift_out(s, mine.get(s.id)) for s in _open_shifts(o, now)[:30]]
    return data


@router.post("/opportunities/{opportunity_id}/signup", response={201: list[SignupOut]}, summary="Sign up for shifts")
def sign_up(request, opportunity_id: UUID, body: SignUpIn):
    """All or nothing. 422 codes: `no_shift`, `bad_shift`, `too_young`, `closed`,
    `already`, `full`."""
    o = get_object_or_404(_listed(), pk=opportunity_id)
    made = svc.sign_up(_person(request), o, body.shift_ids, needs_transport=body.needs_transport)
    now = timezone.now()
    rows = _with_shift_counts(_my_signups(request).filter(id__in=[su.id for su in made]).order_by("shift__starts_at"))
    return Status(201, [signup_out(su, now) for su in rows])


@router.get("/shifts", response=list[SignupOut], summary="My shifts")
def my_shifts(request, when: str | None = Query(None, description="upcoming or past")):
    now = timezone.now()
    rows = _my_signups(request).exclude(status=SignupStatus.CANCELLED, shift__starts_at__lt=now)
    if when == "past":
        rows = rows.filter(shift__ends_at__lte=now).order_by("-shift__starts_at")
    elif when == "upcoming":
        rows = rows.filter(shift__ends_at__gt=now).exclude(status=SignupStatus.CANCELLED).order_by("shift__starts_at")
    else:
        rows = rows.order_by("shift__starts_at")
    return [signup_out(su, now) for su in _with_shift_counts(rows[:100])]


@router.get("/shifts/{signup_id}", response=SignupOut, summary="One of my shifts")
def my_shift(request, signup_id: UUID):
    su = get_object_or_404(_my_signups(request), pk=signup_id)
    return signup_out(_with_shift_counts([su])[0], timezone.now())


@router.post("/shifts/{signup_id}/cancel", response=SignupOut, summary="I can't come")
def cancel(request, signup_id: UUID):
    """Frees the place. 422 codes: `not_active`, `started`."""
    svc.cancel(get_object_or_404(_my_signups(request), pk=signup_id))
    return my_shift(request, signup_id)


@router.get("/hours", response=HoursYearOut, summary="My hours for a year")
def my_hours(request, year: int | None = Query(None, ge=2000, le=2100)):
    mine = ServiceHours.objects.filter(person=_person(request)).select_related("opportunity__centre")
    this_year = timezone.localdate().year
    year = year or this_year
    years = sorted({d.year for d in mine.dates("date", "year")}, reverse=True) or [year]
    rows = mine.filter(date__year=year).exclude(status=ServiceHours.Status.DECLINED)
    return HoursYearOut(year=year, years=years, results=[hours_out(h) for h in rows])


@router.post("/hours", response={201: HoursOut}, summary="Log hours")
def log_hours(request, body: HoursIn):
    """Waits for a coordinator before it counts. 422 codes: `no_title`,
    `bad_date`, `bad_hours`."""
    opportunity = _listed().filter(pk=body.opportunity_id).first() if body.opportunity_id else None
    entry = svc.log_hours(_person(request), title=body.title, day=body.date, hours=body.hours, note=body.note,
                          opportunity=opportunity)
    return Status(201, hours_out(ServiceHours.objects.select_related("opportunity__centre").get(pk=entry.pk)))
