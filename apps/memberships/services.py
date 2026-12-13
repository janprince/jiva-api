"""
Membership rules. The API and the staff portal both call these functions; no
other code changes a membership directly. Each change and its history row are
saved in one database transaction.
"""

import calendar
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.identity.models import Account
from apps.people.models import Person

from .models import Level, Membership, MembershipEvent, Program

Status, Source, Event = Membership.Status, Membership.Source, MembershipEvent.Type


class MembershipError(Exception):
    pass


def _snapshot(m: Membership | None) -> dict | None:
    if m is None or m.pk is None:
        return None
    return {
        "status": m.status,
        "level": m.level,
        "started_at": m.started_at.isoformat() if m.started_at else None,
        "expires_at": m.expires_at.isoformat() if m.expires_at else None,
        "source": m.source,
    }


def _locked(person: Person, program: Program) -> Membership | None:
    return Membership.objects.select_for_update().filter(person=person, program=program).first()


def _record(m: Membership, type_: str, before: dict | None, actor: Account | None, note: str, payment=None) -> None:
    MembershipEvent.objects.create(
        membership=m, type=type_, before=before, after=_snapshot(m), actor=actor, note=note, transaction=payment
    )


def add_months(moment: datetime, months: int) -> datetime:
    """Whole months later; 31 January plus one month is the last day of February."""
    years, month = divmod(moment.month - 1 + months, 12)
    year, month = moment.year + years, month + 1
    return moment.replace(year=year, month=month, day=min(moment.day, calendar.monthrange(year, month)[1]))


def current_memberships(qs):
    """Filter memberships by the same status and expiry rules as is_current."""
    return qs.filter(status=Status.ACTIVE).filter(Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now()))


def current_membership(person: Person, program_code: str) -> Membership | None:
    return current_memberships(Membership.objects.select_related("program").filter(
        person=person, program__code=program_code)).first()


@transaction.atomic
def join_foundation(person: Person, *, actor: Account | None = None, source: str = Source.APP) -> Membership:
    """Foundation membership needs no approval: joining makes it active at once.
    Joining again while active changes nothing."""
    program = Program.objects.get(code=Program.FOUNDATION)
    m = _locked(person, program)
    if m and m.is_current():
        return m
    before = _snapshot(m)
    m = m or Membership(person=person, program=program)
    m.status, m.source, m.started_at, m.expires_at = Status.ACTIVE, source, timezone.now(), None
    m.save()
    _record(m, Event.JOINED, before, actor, "")
    return m


@transaction.atomic
def grant(
    person: Person,
    program_code: str,
    *,
    source: str,
    actor: Account | None = None,
    level: str | None = None,
    expires_at: datetime | None = None,
    months: int | None = None,
    note: str = "",
    payment=None,
) -> Membership:
    """Start or renew a membership (an office grant or a confirmed payment).
    A renewal keeps the existing level unless a new one is given. `months`
    count from the current end while it is still running, otherwise from now
    (instead of `expires_at`). `payment` is the payment behind it, kept in
    the history."""
    program = Program.objects.get(code=program_code)
    if level and not program.has_levels:
        raise MembershipError(f"{program.code} has no levels")
    m = _locked(person, program)
    if months:
        running = m is not None and m.is_current()
        if running and m.expires_at is None:
            raise MembershipError("This membership never ends, so there is nothing to extend. "
                                  "To give it an end, choose a date.")
        expires_at = add_months(m.expires_at if running else timezone.now(), months)
    before = _snapshot(m)
    renewing = m is not None
    m = m or Membership(person=person, program=program)
    m.status, m.source, m.expires_at = Status.ACTIVE, source, expires_at
    if not renewing or before["status"] != Status.ACTIVE:
        m.started_at = timezone.now()
    if program.has_levels:
        m.level = level or m.level or Level.BEGINNER
    m.save()
    _record(m, Event.RENEWED if renewing else Event.GRANTED, before, actor, note, payment)
    return m


@transaction.atomic
def import_membership(
    person: Person,
    program_code: str,
    *,
    status: str,
    started_at: datetime,
    expires_at: datetime | None = None,
    level: str | None = None,
    note: str = "",
    payment=None,
) -> Membership:
    """A membership carried over from an earlier system, as it stood there
    (apps/legacy). Recorded as IMPORTED in its history."""
    program = Program.objects.get(code=program_code)
    m = _locked(person, program)
    before = _snapshot(m)
    m = m or Membership(person=person, program=program)
    m.status, m.source, m.started_at, m.expires_at = status, Source.IMPORT, started_at, expires_at
    if program.has_levels:
        m.level = level or m.level or Level.BEGINNER
    m.save()
    _record(m, Event.IMPORTED, before, None, note, payment)
    return m


@transaction.atomic
def revoke(person: Person, program_code: str, *, actor: Account | None = None, note: str = "") -> Membership:
    m = _locked(person, Program.objects.get(code=program_code))
    if m is None:
        raise MembershipError("No membership to revoke")
    if m.status == Status.CANCELLED:
        raise MembershipError("This membership has already ended.")
    before = _snapshot(m)
    m.status = Status.CANCELLED
    m.save()
    _record(m, Event.REVOKED, before, actor, note)
    return m


@transaction.atomic
def change_level(person: Person, program_code: str, level: str, *, actor: Account | None = None, note: str = "") -> Membership:
    m = _locked(person, Program.objects.get(code=program_code))
    if m is None or not m.program.has_levels:
        raise MembershipError("No membership with levels")
    if level not in Level.values:
        raise MembershipError(f"Unknown level {level!r}")
    if level == m.level:
        raise MembershipError(f"They are already at the {Level(level).label} level.")
    before = _snapshot(m)
    m.level = level
    m.save()
    _record(m, Event.LEVEL_CHANGED, before, actor, note)
    return m


def access_checker(person: Person | None) -> Callable[[str, str | None], bool]:
    """The one place that decides program access: a current membership, and a
    level at least `min_level` when one is required.

    Returns a check function so that many checks (a list of courses) cost one
    query. Nobody signed in (`person` is None) has access to nothing."""
    levels: dict[str, str] = {}
    if person is not None:
        for m in Membership.objects.select_related("program").filter(person=person):
            if m.is_current():
                levels[m.program.code] = m.level

    def check(program_code: str, min_level: str | None = None) -> bool:
        return program_code in levels and Level.rank(levels[program_code]) >= Level.rank(min_level or None)

    return check


def can_access(person: Person | None, program_code: str, min_level: str | None = None) -> bool:
    return access_checker(person)(program_code, min_level)


@dataclass(frozen=True)
class Viewer:
    """Whoever is asking: a signed-in account, or nobody (a guest). Loads the
    account's memberships once, so checking many courses or items is cheap."""

    account: Account | None
    can_access: Callable[[str, str | None], bool]

    @classmethod
    def of(cls, account: Account | None):
        person = account.person if account is not None else None
        return cls(account=account, can_access=access_checker(person))

    @property
    def is_signed_in(self) -> bool:
        return self.account is not None
