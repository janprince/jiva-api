"""
Volunteering in the app (app design 16): signing up for shifts, cancelling,
staff decisions and service hours. Shared by api/volunteering.py and
api/staff/volunteering.py.

- A sign-up holds a place whether it is confirmed or waiting, so a shift
  never has more people than places. Signing up for several shifts is all or
  nothing.
- An opportunity that `needs_approval` starts each sign-up as PENDING; a
  coordinator confirms or declines it.
- Hours from a shift are recorded, already confirmed, when staff mark the
  shift done; hours logged by hand wait for staff.
- D-380: people are told of decisions once push exists.
- Refusals the app acts on are ValidationErrors with a `code` (422).
"""

from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from apps.identity.models import Account
from apps.office.models import VolunteerOpportunity
from apps.people.models import Person

from .models import ServiceHours, SignupStatus, VolunteerShift, VolunteerSignup

MAX_LOGGED_HOURS = Decimal("12")
LOG_WINDOW_DAYS = 90
HOLDING = VolunteerSignup.HOLDING


def refuse(code: str, message: str):
    raise ValidationError(message, code=code)


def with_taken(qs):
    """Shifts with `taken` (places held) counted in the same query."""
    return qs.annotate(taken=Count("signups", filter=Q(signups__status__in=HOLDING), distinct=True))


def taken(shift: VolunteerShift) -> int:
    if hasattr(shift, "taken"):
        return shift.taken
    return shift.signups.filter(status__in=HOLDING).count()


def places_left(shift: VolunteerShift) -> int | None:
    return None if shift.capacity is None else max(shift.capacity - taken(shift), 0)


def is_full(shift: VolunteerShift) -> bool:
    return shift.capacity is not None and taken(shift) >= shift.capacity


def shift_hours(shift: VolunteerShift) -> Decimal:
    seconds = max((shift.ends_at - shift.starts_at).total_seconds(), 0)
    return (Decimal(seconds) / Decimal(3600)).quantize(Decimal("0.1"))


def age_on(born: date, day: date) -> int:
    return day.year - born.year - ((day.month, day.day) < (born.month, born.day))


@transaction.atomic
def sign_up(person: Person, opportunity: VolunteerOpportunity, shift_ids: list, *, needs_transport: bool = False,
            now: datetime | None = None) -> list[VolunteerSignup]:
    now = now or timezone.now()
    ids = list(dict.fromkeys(shift_ids or []))
    if not ids:
        refuse("no_shift", "Choose at least one day.")
    if opportunity.min_age and person.date_of_birth and age_on(person.date_of_birth, now.date()) < opportunity.min_age:
        refuse("too_young", f"This role is for ages {opportunity.min_age} and up.")
    shifts = list(VolunteerShift.objects.select_for_update().filter(opportunity=opportunity, id__in=ids))
    if len(shifts) != len(ids):
        refuse("bad_shift", "One of those days is no longer offered.")
    status = SignupStatus.PENDING if opportunity.needs_approval else SignupStatus.CONFIRMED
    made = []
    for shift in shifts:
        if shift.is_cancelled or shift.starts_at <= now:
            refuse("closed", "One of those days is no longer open.")
        existing = VolunteerSignup.objects.select_for_update().filter(shift=shift, person=person).first()
        if existing and existing.status in HOLDING:
            refuse("already", "You are already down for one of those days.")
        if is_full(shift):
            refuse("full", "One of those days has just filled up.")
        transport = bool(needs_transport and shift.transport_note)
        if existing:
            existing.status, existing.needs_transport = status, transport
            existing.cancelled_at = existing.decided_at = existing.decided_by = None
            existing.save()
            made.append(existing)
        else:
            made.append(VolunteerSignup.objects.create(shift=shift, person=person, status=status,
                                                       needs_transport=transport))
    return made


def _locked(signup: VolunteerSignup) -> VolunteerSignup:
    return VolunteerSignup.objects.select_for_update(of=("self",)).select_related("shift").get(pk=signup.pk)


@transaction.atomic
def cancel(signup: VolunteerSignup, now: datetime | None = None) -> VolunteerSignup:
    """"I can't come": frees the place. Not once the shift began."""
    now = now or timezone.now()
    signup = _locked(signup)
    if signup.status not in HOLDING:
        refuse("not_active", "This sign-up is not active.")
    if signup.shift.starts_at <= now:
        refuse("started", "This shift has already started.")
    signup.status, signup.cancelled_at = SignupStatus.CANCELLED, now
    signup.save()
    return signup


def log_hours(person: Person, *, title: str, day, hours, note: str = "",
              opportunity: VolunteerOpportunity | None = None, today: date | None = None) -> ServiceHours:
    today = today or timezone.localdate()
    title = (title or "").strip()[:120]
    if not title:
        refuse("no_title", "Say what you did.")
    if not isinstance(day, date):
        try:
            day = date.fromisoformat(str(day))
        except ValueError:
            refuse("bad_date", "Choose the day you served.")
    if day > today or day < today - timedelta(days=LOG_WINDOW_DAYS):
        refuse("bad_date", f"Choose a day in the last {LOG_WINDOW_DAYS} days.")
    try:
        value = Decimal(str(hours)).quantize(Decimal("0.1"))
    except (InvalidOperation, ValueError):
        refuse("bad_hours", "Enter the hours you served.")
    if value <= 0 or value > MAX_LOGGED_HOURS or (value * 2) % 1 != 0:
        refuse("bad_hours", "Enter between ½ and 12 hours, in half hours.")
    return ServiceHours.objects.create(person=person, title=title, date=day, hours=value,
                                       note=(note or "").strip()[:300], opportunity=opportunity,
                                       source=ServiceHours.Source.SELF, status=ServiceHours.Status.PENDING)


# --- Staff -----------------------------------------------------------------------------------


@transaction.atomic
def confirm(signup: VolunteerSignup, staff: Account) -> VolunteerSignup:
    signup = _locked(signup)
    if signup.status == SignupStatus.CONFIRMED:
        return signup
    if signup.status != SignupStatus.PENDING:
        refuse("not_pending", "Only a waiting sign-up can be confirmed.")
    signup.status, signup.decided_at, signup.decided_by = SignupStatus.CONFIRMED, timezone.now(), staff
    signup.save()
    return signup


@transaction.atomic
def decline(signup: VolunteerSignup, staff: Account) -> VolunteerSignup:
    signup = _locked(signup)
    if signup.status not in HOLDING:
        refuse("not_active", "This sign-up is not active.")
    signup.status, signup.decided_at, signup.decided_by = SignupStatus.DECLINED, timezone.now(), staff
    signup.save()
    return signup


@transaction.atomic
def cancel_shift(shift: VolunteerShift) -> int:
    """Staff call a shift off: every place held is cancelled. Returns how many."""
    shift = VolunteerShift.objects.select_for_update().get(pk=shift.pk)
    if shift.completed_at:
        refuse("completed", "This shift is already done.")
    shift.is_cancelled = True
    shift.save()
    return shift.signups.filter(status__in=HOLDING).update(status=SignupStatus.CANCELLED, cancelled_at=timezone.now())


@transaction.atomic
def complete_shift(shift: VolunteerShift, staff: Account, absent: set | None = None) -> list[ServiceHours]:
    """Marks a shift done and records confirmed hours for everyone confirmed
    who came (`absent` holds the sign-up ids of those who did not)."""
    shift = VolunteerShift.objects.select_for_update().select_related("opportunity").get(pk=shift.pk)
    if shift.is_cancelled:
        refuse("cancelled", "This shift was called off.")
    if shift.completed_at:
        refuse("completed", "This shift is already done.")
    absent = {str(i) for i in (absent or ())}
    now = timezone.now()
    shift.completed_at = now
    shift.save()
    made = []
    for signup in shift.signups.filter(status=SignupStatus.CONFIRMED, service_hours__isnull=True):
        if str(signup.id) in absent:
            continue
        made.append(ServiceHours.objects.create(
            person_id=signup.person_id, signup=signup, opportunity=shift.opportunity, title=shift.opportunity.title,
            date=timezone.localtime(shift.starts_at).date(), hours=shift_hours(shift),
            source=ServiceHours.Source.SHIFT, status=ServiceHours.Status.CONFIRMED, decided_by=staff, decided_at=now))
    return made


@transaction.atomic
def decide_hours(entry: ServiceHours, staff: Account, approve: bool) -> ServiceHours:
    entry = ServiceHours.objects.select_for_update().get(pk=entry.pk)
    if entry.status != ServiceHours.Status.PENDING:
        refuse("decided", "These hours have already been decided.")
    entry.status = ServiceHours.Status.CONFIRMED if approve else ServiceHours.Status.DECLINED
    entry.decided_by, entry.decided_at = staff, timezone.now()
    entry.save()
    return entry
