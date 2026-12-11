"""
The Foundation Service Team (design section 5.3): who serves, in which units,
on what terms, and their journey. Separate from portal roles: serving does not
grant portal access, and a portal role does not make someone a member here.
"""

from django.db import models
from django.db.models import Q

from apps.core.models import Model, one_of
from apps.identity.models import Account
from apps.people.models import Person


class ServiceUnit(Model):
    """A team within the Service Team, e.g. Media & Communications."""

    name = models.CharField(max_length=120, unique=True)
    description = models.CharField(max_length=255, blank=True)
    icon = models.CharField(max_length=30, blank=True, help_text="A Phosphor icon name, e.g. megaphone.")
    lead = models.ForeignKey("ServiceMember", on_delete=models.SET_NULL, null=True, blank=True, related_name="units_led")
    # The staff roles a member of this unit may hold (a guardrail checked when
    # roles are given, never a grant). Empty: the unit works outside the portal.
    allowed_roles = models.JSONField(default=list, blank=True)
    is_active = models.BooleanField(default=True)
    legacy_id = models.CharField(max_length=64, null=True, blank=True, unique=True)

    class Meta:
        db_table = "service_unit"
        ordering = ["name"]


class ServiceType(models.TextChoices):
    FULL_TIME = "FULL_TIME", "Full-time"
    PART_TIME = "PART_TIME", "Part-time"
    VOLUNTEER = "VOLUNTEER", "Volunteer"


class ServiceStatus(models.TextChoices):
    ACTIVE = "ACTIVE", "Active"
    ON_LEAVE = "ON_LEAVE", "On leave"
    INACTIVE = "INACTIVE", "Service ended"


class ServiceMember(Model):
    Type = ServiceType
    Status = ServiceStatus

    person = models.OneToOneField(Person, on_delete=models.PROTECT, related_name="service_member")
    title = models.CharField(max_length=255, blank=True, help_text="Their service role.")
    type = models.CharField(max_length=10, choices=Type.choices, default=Type.VOLUNTEER)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    unit = models.ForeignKey(ServiceUnit, on_delete=models.PROTECT, null=True, blank=True, related_name="members",
                             help_text="Their main unit; others are in service_member_unit.")
    started_on = models.DateField(null=True, blank=True)
    ended_on = models.DateField(null=True, blank=True)
    duties = models.TextField(blank=True)
    availability = models.CharField(max_length=255, blank=True)
    skills = models.CharField(max_length=255, blank=True)
    allowance_minor = models.PositiveBigIntegerField(null=True, blank=True, help_text="Monthly, in minor units.")
    allowance_currency = models.CharField(max_length=3, blank=True)
    emergency_name = models.CharField(max_length=255, blank=True)
    emergency_phone = models.CharField(max_length=20, blank=True)
    notes = models.TextField(blank=True)
    legacy_id = models.CharField(max_length=64, null=True, blank=True, unique=True)

    class Meta:
        db_table = "service_member"
        constraints = [
            one_of("type", ServiceType, table="service_member"),
            one_of("status", ServiceStatus, table="service_member"),
            models.CheckConstraint(condition=Q(allowance_minor__isnull=True) | ~Q(allowance_currency=""),
                                   name="service_member_allowance_has_currency"),
        ]


class ServiceMemberUnit(Model):
    """Other units a member supports, besides their main one."""

    member = models.ForeignKey(ServiceMember, on_delete=models.CASCADE, related_name="other_units")
    unit = models.ForeignKey(ServiceUnit, on_delete=models.CASCADE, related_name="supporting_members")

    class Meta:
        db_table = "service_member_unit"
        constraints = [models.UniqueConstraint(fields=["member", "unit"], name="service_member_unit_once")]


class EntryKind(models.TextChoices):
    CHANGE = "CHANGE", "Change (recorded automatically)"
    MILESTONE = "MILESTONE", "Milestone"
    APPRECIATION = "APPRECIATION", "Appreciation"
    CHECK_IN = "CHECK_IN", "Check-in"
    TRAINING = "TRAINING", "Training or retreat"
    NOTE = "NOTE", "Note"


class ServiceEntry(Model):
    """One moment in a member's journey."""

    Kind = EntryKind

    member = models.ForeignKey(ServiceMember, on_delete=models.CASCADE, related_name="journey")
    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.NOTE)
    occurred_on = models.DateField()
    text = models.TextField()
    recorded_by = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    legacy_id = models.CharField(max_length=64, null=True, blank=True, unique=True)

    class Meta:
        db_table = "service_entry"
        ordering = ["-occurred_on", "-created_at"]
        constraints = [one_of("kind", EntryKind, table="service_entry")]


class Representative(Model):
    """Someone who represents the Foundation in a country or region."""

    person = models.OneToOneField(Person, on_delete=models.PROTECT, related_name="representative")
    country = models.CharField(max_length=2, blank=True, help_text="ISO 3166-1 alpha-2 code.")
    region = models.CharField(max_length=255, blank=True)
    legacy_id = models.CharField(max_length=64, null=True, blank=True, unique=True)

    class Meta:
        db_table = "representative"
