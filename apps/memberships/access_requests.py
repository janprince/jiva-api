"""
Asking for a higher level. A student opens a locked course and asks; staff
approve (the level rises, through services.change_level) or decline. Either
way the student gets an email.

- Only someone with a current membership of the program can ask, and only
  for a level above the one they have.
- One request waits at a time per program; asking again returns it.
- Approving never lowers a level: if the level was already raised (or a
  higher one granted) the approval is refused. Lowering is a separate,
  deliberate staff action (PUT .../memberships/{program}/level).
- A request is decided once.
"""

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.core import mail
from apps.identity.models import Account
from apps.learning.models import Course
from apps.people.models import ContactPoint, Person

from . import services
from .models import AccessRequest, AccessRequestStatus, Level, Membership, Program

Status = AccessRequestStatus


class AccessRequestRefused(Exception):
    pass


def ask(person: Person, *, program: Program, level: str, course: Course | None = None,
        message: str = "") -> tuple[AccessRequest, bool]:
    """(request, created)."""
    if level not in Level.values:
        raise AccessRequestRefused("Unknown level.")
    membership = services.current_membership(person, program.code)
    if membership is None:
        raise AccessRequestRefused(f"Join {program.name} first; then you can ask for a higher level.")
    if Level.rank(level) <= Level.rank(membership.level):
        raise AccessRequestRefused("You already have this level.")
    waiting = AccessRequest.objects.filter(person=person, program=program, status=Status.PENDING).first()
    if waiting:
        return waiting, False
    try:
        with transaction.atomic():
            return AccessRequest.objects.create(person=person, program=program, requested_level=level,
                                                current_level=membership.level, course=course,
                                                message=message.strip()), True
    except IntegrityError:  # a second click raced the first
        return AccessRequest.objects.get(person=person, program=program, status=Status.PENDING), False


def _decide(req: AccessRequest, status: str, staff: Account, note: str) -> AccessRequest:
    req.status, req.decided_by, req.decided_at, req.decision_note = status, staff, timezone.now(), note.strip()
    req.save()
    transaction.on_commit(lambda: _email(req), robust=True)  # a failed email is logged; the decision stands
    return req


def approval_refusal(requested_level: str, active_level: str | None) -> str | None:
    if active_level is None:
        return "Their membership is no longer current. Renew or grant it first."
    if Level.rank(requested_level) <= Level.rank(active_level):
        return (f"They already have {Level(active_level).label}. Approving would not raise their level. "
                "You can decline the request.")
    return None


@transaction.atomic
def approve(req: AccessRequest, *, staff: Account, note: str = "") -> AccessRequest:
    req = AccessRequest.objects.select_for_update(of=("self",)).select_related("program", "person").get(pk=req.pk)
    if req.status != Status.PENDING:
        raise AccessRequestRefused("This request has already been decided.")
    # Lock through the level change so a concurrent grant or edit cannot make the check stale.
    membership = Membership.objects.select_for_update().filter(person=req.person, program=req.program).first()
    active_level = membership.level if membership and membership.is_current() else None
    if refusal := approval_refusal(req.requested_level, active_level):
        raise AccessRequestRefused(refusal)
    services.change_level(req.person, req.program.code, req.requested_level, actor=staff,
                          note=f"Access request approved{': ' + note.strip() if note.strip() else ''}")
    return _decide(req, Status.APPROVED, staff, note)


@transaction.atomic
def decline(req: AccessRequest, *, staff: Account, note: str = "") -> AccessRequest:
    req = AccessRequest.objects.select_for_update(of=("self",)).select_related("program", "person").get(pk=req.pk)
    if req.status != Status.PENDING:
        raise AccessRequestRefused("This request has already been decided.")
    return _decide(req, Status.DECLINED, staff, note)


def _email(req: AccessRequest) -> None:
    address = (req.person.contact_points.filter(kind=ContactPoint.Kind.EMAIL)
               .order_by("-is_primary", "-verified_at").values_list("value", flat=True).first())
    if not address:
        return
    kind = "approved" if req.status == Status.APPROVED else "declined"
    mail.send_templated(f"memberships/email/access_{kind}", address, {
        "name": req.person.given_name or req.person.name, "level": Level(req.requested_level).label,
        "program": req.program.name, "course": req.course.title if req.course else "", "note": req.decision_note})
