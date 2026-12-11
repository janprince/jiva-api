"""
Memberships: what a person belongs to. A program is a row (FOUNDATION,
INNER_SPACE, …), so a new program is new data, not a schema change.

- A student is anyone with a current INNER_SPACE membership.
- A foundation member is anyone with a current FOUNDATION membership.
- A casual user has an account and no membership.

One row per person per program; renewals update the row (so the Inner Space
level is kept), and every change is recorded in membership_event.
"""

from django.db import models
from django.utils import timezone

from apps.core.models import Model, one_of
from apps.identity.models import Account
from apps.people.models import Person


class Program(Model):
    FOUNDATION = "FOUNDATION"
    INNER_SPACE = "INNER_SPACE"

    code = models.CharField(max_length=40, unique=True)
    name = models.CharField(max_length=100)
    requires_payment = models.BooleanField(default=False)
    has_levels = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "program"

    def __str__(self) -> str:
        return self.name


class Level(models.TextChoices):
    BEGINNER = "BEGINNER", "Beginner"
    INTERMEDIATE = "INTERMEDIATE", "Intermediate"
    ADVANCED = "ADVANCED", "Advanced"

    @classmethod
    def rank(cls, level: str | None) -> int:
        return [None, cls.BEGINNER, cls.INTERMEDIATE, cls.ADVANCED].index(level) if level else 0


class MembershipStatus(models.TextChoices):
    PENDING = "PENDING", "Pending"
    ACTIVE = "ACTIVE", "Active"
    PAUSED = "PAUSED", "Paused"
    EXPIRED = "EXPIRED", "Expired"
    CANCELLED = "CANCELLED", "Cancelled"


class MembershipSource(models.TextChoices):
    APP = "APP", "Joined in the app or on a website"
    OFFICE = "OFFICE", "Recorded by staff"
    PAYSTACK = "PAYSTACK", "Paystack payment"
    STRIPE = "STRIPE", "Stripe payment"
    IMPORT = "IMPORT", "Imported from an earlier system"


class Membership(Model):
    Status = MembershipStatus

    Source = MembershipSource

    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="memberships")
    program = models.ForeignKey(Program, on_delete=models.PROTECT, related_name="memberships")
    status = models.CharField(max_length=10, choices=Status.choices)
    level = models.CharField(max_length=12, choices=Level.choices, blank=True, help_text="Programs with levels only.")
    member_number = models.CharField(max_length=40, blank=True)
    started_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField(null=True, blank=True, help_text="Empty means it never expires.")
    source = models.CharField(max_length=10, choices=Source.choices)

    class Meta:
        db_table = "membership"
        constraints = [
            one_of("status", MembershipStatus, table="membership"),
            one_of("level", Level, table="membership", blank=True),
            one_of("source", MembershipSource, table="membership"),
            models.UniqueConstraint(fields=["person", "program"], name="membership_once_per_program"),
        ]
        indexes = [models.Index(fields=["program", "status"], name="membership_by_program_status")]

    def __str__(self) -> str:
        return f"{self.person} · {self.program.code} · {self.status}"

    def is_current(self, at=None) -> bool:
        at = at or timezone.now()
        return self.status == self.Status.ACTIVE and (self.expires_at is None or self.expires_at > at)


class EventType(models.TextChoices):
    JOINED = "JOINED", "Joined"
    GRANTED = "GRANTED", "Granted"
    RENEWED = "RENEWED", "Renewed"
    EXTENDED = "EXTENDED", "Extended"
    LEVEL_CHANGED = "LEVEL_CHANGED", "Level changed"
    REVOKED = "REVOKED", "Revoked"
    EXPIRED = "EXPIRED", "Expired"
    IMPORTED = "IMPORTED", "Imported"


class MembershipEvent(Model):
    """Append-only history of a membership: who changed what, when, and why."""

    Type = EventType

    membership = models.ForeignKey(Membership, on_delete=models.CASCADE, related_name="events")
    type = models.CharField(max_length=15, choices=Type.choices)
    before = models.JSONField(null=True, blank=True)
    after = models.JSONField(null=True, blank=True)
    actor = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    note = models.TextField(blank=True)
    transaction = models.ForeignKey("payments.Transaction", on_delete=models.PROTECT, null=True, blank=True,
                                    related_name="membership_events", help_text="The payment behind this change.")

    class Meta:
        db_table = "membership_event"
        ordering = ["created_at"]
        constraints = [one_of("type", EventType, table="membership_event")]


class AccessRequestStatus(models.TextChoices):
    PENDING = "PENDING", "Waiting for staff"
    APPROVED = "APPROVED", "Approved"
    DECLINED = "DECLINED", "Declined"


class AccessRequest(Model):
    """A student asks for a higher level (a locked course's "request access").
    Approving raises their membership level, never lowers it."""

    Status = AccessRequestStatus

    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="access_requests")
    program = models.ForeignKey(Program, on_delete=models.PROTECT, related_name="access_requests")
    requested_level = models.CharField(max_length=12, choices=Level.choices)
    current_level = models.CharField(max_length=12, choices=Level.choices, blank=True)
    course = models.ForeignKey("learning.Course", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    message = models.TextField(blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    decided_by = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.TextField(blank=True, help_text="Shown to the student in the decision email.")
    legacy_id = models.CharField(max_length=64, null=True, blank=True, unique=True)

    class Meta:
        db_table = "access_request"
        ordering = ["-created_at"]
        constraints = [
            one_of("status", AccessRequestStatus, table="access_request"),
            one_of("requested_level", Level, table="access_request"),
            one_of("current_level", Level, table="access_request", blank=True),
            # One open request per person and program at a time.
            models.UniqueConstraint(fields=["person", "program"], condition=models.Q(status="PENDING"),
                                    name="access_request_one_pending"),
        ]
        indexes = [models.Index(fields=["status", "-created_at"], name="access_request_by_status")]
