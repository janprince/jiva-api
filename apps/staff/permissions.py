"""
What each staff role may do. Roles are rows (`role`); their permissions are
decided here, next to the code that checks them.

A role assignment limited to a centre (a centre leader) only grants the
people permissions (for people currently affiliated with that centre) and
the groups and volunteering permissions (for that centre's groups and
volunteer opportunities).
"""

from dataclasses import dataclass, field
from enum import StrEnum

from apps.identity.models import Account
from apps.people.models import Person

from .models import RoleAssignment


class Perm(StrEnum):
    PEOPLE_VIEW = "people.view"
    PEOPLE_EDIT = "people.edit"
    PEOPLE_PRIVATE = "people.private"  # care records
    MEMBERSHIPS = "memberships.manage"
    LEARNING = "learning.manage"  # courses, lessons, practices
    CONTENT = "content.manage"  # content items, tags, website blocks
    EVENTS = "events.manage"
    CAMPAIGNS = "campaigns.manage"
    CENTRES = "centres.manage"
    PAYMENTS = "payments.manage"  # orders, office payments, refunds, prices
    TEAM = "team.manage"  # who has which role
    AUDIT = "audit.view"
    SMS = "sms.send"  # bulk SMS
    INBOX = "inbox.manage"  # website forms: messages, volunteers, centre and Foundation sign-ups
    CONSULTATIONS = "consultations.manage"  # booking requests and consultations
    SERVICE_TEAM = "service.manage"  # service team, units, allowances, representatives
    SHOP = "shop.manage"  # JCF Organic: products, stock, delivery, orders
    GROUPS = "groups.manage"  # app groups: requests, members, leader notes
    VOLUNTEERING = "volunteering.manage"  # app volunteering: shifts, sign-ups, hours
    GUIDANCE = "guidance.manage"  # reading and answering guidance requests (private letters)


ROLE_PERMISSIONS: dict[str, set[Perm]] = {
    "ADMIN": set(Perm),
    "ADMINISTRATOR": {
        Perm.PEOPLE_VIEW, Perm.PEOPLE_EDIT, Perm.PEOPLE_PRIVATE, Perm.MEMBERSHIPS,
        Perm.EVENTS, Perm.CAMPAIGNS, Perm.CENTRES, Perm.AUDIT, Perm.PAYMENTS, Perm.SMS,
        Perm.INBOX, Perm.CONSULTATIONS, Perm.SERVICE_TEAM, Perm.SHOP, Perm.GROUPS, Perm.VOLUNTEERING,
    },
    "SECRETARY": {Perm.PEOPLE_VIEW, Perm.PEOPLE_EDIT, Perm.PEOPLE_PRIVATE, Perm.INBOX, Perm.CONSULTATIONS},
    "MEDIA_OPERATIONS": {Perm.LEARNING, Perm.CONTENT, Perm.EVENTS},
    "CENTRE_LEADER": {Perm.PEOPLE_VIEW, Perm.PEOPLE_EDIT, Perm.GROUPS, Perm.VOLUNTEERING},
}

# The only permissions a centre-limited assignment can grant.
# Groups and volunteering are limited to those with the leader's centre.
CENTRE_SCOPED = {Perm.PEOPLE_VIEW, Perm.PEOPLE_EDIT, Perm.GROUPS, Perm.VOLUNTEERING}
# Roles that must be limited to a centre, and the only ones that may be.
CENTRE_ROLES = {"CENTRE_LEADER"}


@dataclass
class StaffAccess:
    account: Account
    assignments: list[RoleAssignment]
    # For each permission held: None means everywhere, otherwise the centre ids.
    scopes: dict[Perm, set | None] = field(default_factory=dict)

    @classmethod
    def for_account(cls, account: Account) -> "StaffAccess":
        assignments = list(account.role_assignments.select_related("role", "centre"))
        scopes: dict[Perm, set | None] = {}
        for a in assignments:
            for perm in ROLE_PERMISSIONS.get(a.role.code, set()):
                if a.centre_id is None:
                    scopes[perm] = None
                elif perm in CENTRE_SCOPED and scopes.get(perm, set()) is not None:
                    scopes.setdefault(perm, set()).add(a.centre_id)
        return cls(account=account, assignments=assignments, scopes=scopes)

    @property
    def is_staff(self) -> bool:
        return bool(self.assignments)

    def has(self, perm: Perm) -> bool:
        return perm in self.scopes

    def centres(self, perm: Perm) -> set | None:
        """None: everywhere. Otherwise the centres the permission covers."""
        return self.scopes[perm]

    def people(self, perm: Perm = Perm.PEOPLE_VIEW):
        """The people this staff member may see (or edit) with `perm`."""
        qs = Person.objects.all()
        centres = self.centres(perm)
        if centres is None:
            return qs
        return qs.filter(centre_affiliations__centre_id__in=centres,
                         centre_affiliations__left_at__isnull=True).distinct()
