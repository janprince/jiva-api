"""The signed-in staff member, form lookups, who has which role, and the audit log."""

from datetime import datetime
from uuid import UUID

from django.db import transaction
from django.shortcuts import get_object_or_404
from ninja import Query, Router, Schema, Status
from ninja.errors import HttpError

from apps.community.models import Centre
from apps.content.models import Channel
from apps.identity.models import Account
from apps.memberships.models import Level, Program
from apps.service import rules as service_rules
from apps.staff import audit
from apps.staff.models import AuditLog, Role, RoleAssignment
from apps.staff.permissions import CENTRE_ROLES, Perm

from apps.identity.sessions import end_all_sessions

from .base import PageIn, PageOut, paginate, require, staff_auth_pending_password

router = Router(tags=["staff: team"])


class CodeName(Schema):
    code: str
    name: str


class CentreRef(Schema):
    id: UUID
    name: str


class AssignmentOut(Schema):
    id: UUID
    role: str
    role_name: str
    centre: CentreRef | None


def _assignment_out(a: RoleAssignment) -> AssignmentOut:
    return AssignmentOut(id=a.id, role=a.role.code, role_name=a.role.name,
                         centre=CentreRef(id=a.centre.id, name=a.centre.name) if a.centre else None)


class StaffMeOut(Schema):
    account_id: UUID
    person_id: UUID
    name: str
    must_change_password: bool
    assignments: list[AssignmentOut]
    permissions: dict[str, list[UUID] | None]


@router.get("/me", response=StaffMeOut, auth=staff_auth_pending_password,
            summary="The signed-in staff member and what they may do")
def staff_me(request):
    """`permissions` maps each permission held to null (everywhere) or the
    centres it is limited to. The portal shows only what is allowed here; the
    API checks again on every call."""
    access = request.staff
    person = request.user.person
    return StaffMeOut(
        account_id=request.user.id, person_id=person.id, name=person.name,
        must_change_password=request.user.must_change_password,
        assignments=[_assignment_out(a) for a in access.assignments],
        permissions={str(p): (sorted(s) if s is not None else None) for p, s in access.scopes.items()},
    )


class ProgramRef(CodeName):
    id: UUID
    has_levels: bool


class ChannelRef(CodeName):
    id: UUID


class LookupsOut(Schema):
    programs: list[ProgramRef]
    levels: list[CodeName]
    roles: list[CodeName]
    channels: list[ChannelRef]
    centres: list[CentreRef]


@router.get("/lookups", response=LookupsOut, summary="Choices for the portal's forms")
def lookups(request):
    return LookupsOut(
        programs=[ProgramRef(id=p.id, code=p.code, name=p.name, has_levels=p.has_levels) for p in Program.objects.order_by("code")],
        levels=[CodeName(code=v, name=n) for v, n in Level.choices],
        roles=[CodeName(code=r.code, name=r.name) for r in Role.objects.all()],
        channels=[ChannelRef(id=c.id, code=c.code, name=c.name) for c in Channel.objects.all()],
        centres=[CentreRef(id=c.id, name=c.name) for c in Centre.objects.filter(is_active=True)],
    )


# --- Team ---------------------------------------------------------------------------


class TeamMemberOut(Schema):
    account_id: UUID
    person_id: UUID
    name: str
    email: str | None
    is_active: bool
    must_change_password: bool
    last_login: datetime | None
    assignments: list[AssignmentOut]


def _sign_in_email(account: Account) -> str | None:
    addresses = sorted(account.emailaddress_set.all(), key=lambda e: not e.primary)
    return addresses[0].email if addresses else None


@router.get("/team", response=list[TeamMemberOut], summary="Everyone with a staff role")
def team(request):
    require(request, Perm.TEAM)
    accounts = (
        Account.objects.filter(role_assignments__isnull=False).distinct()
        .select_related("person")
        .prefetch_related("role_assignments__role", "role_assignments__centre", "emailaddress_set")
    )
    members = [
        TeamMemberOut(account_id=a.id, person_id=a.person.id, name=a.person.name, email=_sign_in_email(a),
                      is_active=a.is_active, must_change_password=a.must_change_password, last_login=a.last_login,
                      assignments=[_assignment_out(r) for r in a.role_assignments.all()])
        for a in accounts
    ]
    return sorted(members, key=lambda m: m.name.lower())


class AssignmentIn(Schema):
    person_id: UUID
    role: str
    centre_id: UUID | None = None


@router.post("/role-assignments", response={201: AssignmentOut}, summary="Give someone a staff role")
def assign_role(request, body: AssignmentIn):
    """The person must already have an account (they sign up in the app or on a
    website first). Centre leaders must be given a centre; other roles cannot."""
    require(request, Perm.TEAM)
    account = Account.objects.filter(person_id=body.person_id).first()
    if account is None:
        raise HttpError(409, "This person has no account yet. They need to sign up first.")
    role = get_object_or_404(Role, code=body.role)
    if (role.code in CENTRE_ROLES) != (body.centre_id is not None):
        raise HttpError(422, "Centre leaders need a centre; other roles cannot have one.")
    centre = get_object_or_404(Centre, id=body.centre_id) if body.centre_id else None
    if refusal := service_rules.role_refusal(account.person, role.code):
        raise HttpError(409, refusal)
    assignment, created = RoleAssignment.objects.get_or_create(
        account=account, role=role, centre=centre, defaults={"granted_by": request.user},
    )
    if not created:
        raise HttpError(409, "They already have this role.")
    audit.record(request, "role_assignment.create", assignment, after=audit.snapshot(assignment))
    end_all_sessions(account)
    return Status(201, _assignment_out(assignment))


@router.delete("/role-assignments/{assignment_id}", response={204: None}, summary="Take a staff role away")
def remove_role(request, assignment_id: UUID):
    require(request, Perm.TEAM)
    with transaction.atomic():
        assignment = get_object_or_404(RoleAssignment.objects.select_for_update().select_related("role"), id=assignment_id)
        if assignment.role.code == "ADMIN":
            admins = RoleAssignment.objects.select_for_update().filter(role__code="ADMIN", account__is_active=True)
            if admins.count() <= 1:
                raise HttpError(409, "This is the last admin. Make someone else an admin first.")
        before = audit.snapshot(assignment)
        audit.record(request, "role_assignment.delete", assignment, before=before)
        assignment.delete()
        end_all_sessions(assignment.account)
    return Status(204, None)


# --- Audit log -------------------------------------------------------------------------


class AuditOut(Schema):
    id: UUID
    at: datetime
    actor_id: UUID | None
    actor_name: str | None
    action: str
    target_type: str
    target_id: UUID | None
    before: dict | None
    after: dict | None
    ip: str | None


class AuditFilters(Schema):
    target_type: str | None = None
    target_id: UUID | None = None
    actor_id: UUID | None = None
    action: str | None = None


@router.get("/audit", response=PageOut[AuditOut], summary="What staff changed, newest first")
def audit_log(request, filters: Query[AuditFilters], page: Query[PageIn]):
    require(request, Perm.AUDIT)
    qs = AuditLog.objects.select_related("actor__person").order_by("-created_at")
    for field, value in filters.dict().items():
        if value is not None:
            qs = qs.filter(**{field: value})
    return paginate(qs, page, lambda e: AuditOut(
        id=e.id, at=e.created_at, actor_id=e.actor_id, actor_name=e.actor.person.name if e.actor else None,
        action=e.action, target_type=e.target_type, target_id=e.target_id, before=e.before, after=e.after, ip=e.ip,
    ))
