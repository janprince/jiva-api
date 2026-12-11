"""
Service team rules.

- **Journey:** edits that change someone's commitment, units, status or
  allowance write a CHANGE entry automatically, so the history needs no
  discipline from staff.
- **Roles:** a unit lists the staff roles its members may hold. That is a
  guardrail when a role is given (`role_refusal`), never a grant. Members with
  no unit are unconstrained.
- **Concerns:** ended service with a staff role still held, or a role the
  units don't allow, is flagged for review, never removed automatically.
"""

from django.utils import timezone

from apps.identity.models import Account
from apps.people.models import Person
from apps.staff.models import RoleAssignment

from .models import EntryKind, ServiceEntry, ServiceMember, ServiceStatus, ServiceType

WATCHED = ("type", "status", "units", "allowance")


def _money(minor, currency) -> str:
    return f"{currency} {minor / 100:,.2f}" if minor is not None else "none"


def state(member: ServiceMember) -> dict:
    """What the journey watches, in words."""
    units = [member.unit.name] if member.unit else []
    units += sorted(u.unit.name for u in member.other_units.select_related("unit"))
    return {
        "type": ServiceType(member.type).label,
        "status": ServiceStatus(member.status).label,
        "units": ", ".join(units) or "none",
        "allowance": _money(member.allowance_minor, member.allowance_currency),
    }


def record_changes(member: ServiceMember, before: dict, *, staff: Account | None) -> ServiceEntry | None:
    after = state(member)
    lines = [f"{name.capitalize()}: {before[name]} → {after[name]}" for name in WATCHED if before[name] != after[name]]
    if not lines:
        return None
    return ServiceEntry.objects.create(member=member, kind=EntryKind.CHANGE, occurred_on=timezone.localdate(),
                                       text="\n".join(lines), recorded_by=staff)


def allowed_roles(member: ServiceMember) -> set[str] | None:
    """The roles a member's units allow; None when they have no unit."""
    units = ([member.unit] if member.unit else []) + [u.unit for u in member.other_units.select_related("unit")]
    if not units:
        return None
    return {role for unit in units for role in unit.allowed_roles}


def role_refusal(person: Person, role_code: str) -> str | None:
    """Why this person may not be given this role, or None."""
    member = ServiceMember.objects.filter(person=person).select_related("unit").first()
    if member is None:
        return None
    allowed = allowed_roles(member)
    if allowed is None or role_code in allowed:
        return None
    if not allowed:
        return "Their service units work outside the portal, so they cannot be given a staff role."
    return f"Their service units allow only these roles: {', '.join(sorted(allowed))}."


def concerns(member: ServiceMember) -> list[str]:
    roles = set(RoleAssignment.objects.filter(account__person=member.person).values_list("role__code", flat=True))
    if not roles:
        return []
    out = []
    if member.status == ServiceStatus.INACTIVE:
        out.append("Their service has ended but they still hold a staff role.")
    allowed = allowed_roles(member)
    if allowed is not None and (outside := roles - allowed):
        out.append(f"They hold {', '.join(sorted(outside))}, which their service units don't allow.")
    return out
