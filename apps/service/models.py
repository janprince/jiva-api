"""
The Foundation Service Team (design section 5.3): who serves, in which units,
on what terms, and their journey. Separate from portal roles: serving does not
grant portal access, and a portal role does not make someone a member here.
"""

from django.db import models
from django.db.models import F, Q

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


# --- Volunteering in the app (app design 16) -------------------------------------------------
# People sign up for dated shifts of a volunteer opportunity (apps/office).
# A sign-up holds a place whether it is confirmed or waiting, so a shift never
# has more people than places. Hours come from a shift the coordinator marks
# done (confirmed at once) or are logged by hand and confirmed by staff.


class VolunteerShift(Model):
    opportunity = models.ForeignKey("office.VolunteerOpportunity", on_delete=models.CASCADE, related_name="shifts")
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    capacity = models.PositiveIntegerField(null=True, blank=True, help_text="Blank for no limit.")
    note = models.CharField(max_length=300, blank=True, help_text="What this shift is about.")
    meeting_point = models.CharField(max_length=200, blank=True)
    transport_note = models.CharField(max_length=200, blank=True,
                                      help_text='e.g. "Bus leaves East Legon at 6:00". Offers transport when set.')
    is_cancelled = models.BooleanField(default=False)
    completed_at = models.DateTimeField(null=True, blank=True, help_text="Marked done; hours recorded.")

    class Meta:
        db_table = "volunteer_shift"
        ordering = ["starts_at"]
        constraints = [models.CheckConstraint(condition=Q(ends_at__gt=F("starts_at")),
                                              name="volunteer_shift_ends_after_start")]


class SignupStatus(models.TextChoices):
    PENDING = "PENDING", "Waiting for the coordinator"
    CONFIRMED = "CONFIRMED", "Confirmed"
    DECLINED = "DECLINED", "Declined"
    CANCELLED = "CANCELLED", "Cancelled"


class VolunteerSignup(Model):
    Status = SignupStatus
    HOLDING = (SignupStatus.PENDING, SignupStatus.CONFIRMED)

    shift = models.ForeignKey(VolunteerShift, on_delete=models.CASCADE, related_name="signups")
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="volunteer_signups")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.CONFIRMED)
    needs_transport = models.BooleanField(default=False)
    decided_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    cancelled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "volunteer_signup"
        constraints = [
            one_of("status", SignupStatus, table="volunteer_signup"),
            models.UniqueConstraint(fields=["shift", "person"], name="volunteer_signup_once"),
        ]


class HoursSource(models.TextChoices):
    SHIFT = "SHIFT", "From a shift"
    SELF = "SELF", "Logged by the volunteer"


class HoursStatus(models.TextChoices):
    PENDING = "PENDING", "Waiting for confirmation"
    CONFIRMED = "CONFIRMED", "Confirmed"
    DECLINED = "DECLINED", "Not confirmed"


class ServiceHours(Model):
    Source = HoursSource
    Status = HoursStatus

    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="service_hours")
    signup = models.OneToOneField(VolunteerSignup, on_delete=models.SET_NULL, null=True, blank=True,
                                  related_name="service_hours")
    opportunity = models.ForeignKey("office.VolunteerOpportunity", on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name="service_hours")
    title = models.CharField(max_length=120)
    date = models.DateField()
    hours = models.DecimalField(max_digits=4, decimal_places=1)
    note = models.CharField(max_length=300, blank=True)
    source = models.CharField(max_length=5, choices=Source.choices, default=Source.SELF)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    decided_by = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "service_hours"
        ordering = ["-date", "-created_at"]
        constraints = [
            one_of("source", HoursSource, table="service_hours"),
            one_of("status", HoursStatus, table="service_hours"),
            models.CheckConstraint(condition=Q(hours__gt=0), name="service_hours_positive"),
        ]
