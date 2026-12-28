"""
Programmes: retreats, courses, workshops and gatherings people register for
(the app's Programmes tab). Not the same thing as `memberships.Program`, which
is a membership (Foundation, Inner Space).

- `programme`: one edition, with its dates, place, who may register
  (audience), the registration window, places and the questions it asks
  (`form_schema`). Staff author a new one each year; no fees live in code.
- `programme_tier`: a room type (price per person, rooms, beds per room).
- `programme_cost`: a fee (flat or per person, by age group) or an optional
  add-on each participant may choose (e.g. the shuttle).
- `programme_session`: one item of the schedule.
- `programme_registration`: a booking for one or more people, holding its
  places and rooms for 24 hours until it is paid (or confirmed at once when
  free). `programme_participant` is each person, with their own QR code.
- `programme_order`: the payment orders started for a registration (every
  attempt, so a late payment of an older attempt still finds it).
- `programme_waitlist`: someone waiting for a room of a sold-out tier.
- `programme_counter`: the yearly sequences for references and receipts.

Amounts are whole minor units (pesewas, cents).
"""

import math
from datetime import timedelta

from django.db import models
from django.db.models import F, Q

from apps.community.models import Centre
from apps.core.models import Model, PublishStatus, one_of
from apps.identity.models import Account
from apps.media.models import MediaAsset
from apps.payments.models import Currency, Order
from apps.people.models import Person

# D-15: an unpaid registration holds its places and rooms for 24 hours.
HOLD_DURATION = timedelta(hours=24)


class Audience(models.TextChoices):
    PUBLIC = "PUBLIC", "Everyone"
    MEMBERS = "MEMBERS", "Anyone signed in"
    STUDENTS = "STUDENTS", "Inner Space students only"


class ProgrammeType(models.TextChoices):
    RETREAT = "RETREAT", "Retreat"
    COURSE = "COURSE", "Course"
    WORKSHOP = "WORKSHOP", "Workshop"
    GATHERING = "GATHERING", "Gathering"


class AgeGroup(models.TextChoices):
    ADULT = "ADULT", "Adult"
    TEEN = "TEEN", "Teen (13-17)"
    CHILD = "CHILD", "Child (under 13)"


class Programme(Model):
    Status = PublishStatus
    Audience = Audience
    Type = ProgrammeType

    slug = models.SlugField(max_length=200, unique=True)
    title = models.CharField(max_length=255)
    year = models.PositiveIntegerField(help_text="The edition's year.")
    type = models.CharField(max_length=10, choices=ProgrammeType.choices, default=ProgrammeType.RETREAT)
    audience = models.CharField(max_length=10, choices=Audience.choices, default=Audience.PUBLIC)
    status = models.CharField(max_length=10, choices=PublishStatus.choices, default=PublishStatus.DRAFT)
    summary = models.CharField(max_length=300, blank=True, help_text="One or two sentences for cards and search.")
    description = models.TextField(blank=True)
    whats_included = models.JSONField(default=list, blank=True, help_text='One short line each, e.g. "Meals".')
    is_featured = models.BooleanField(default=False, help_text="Leads the app's Programmes tab (newest wins).")
    cover = models.ForeignKey(MediaAsset, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    centre = models.ForeignKey(Centre, on_delete=models.SET_NULL, null=True, blank=True, related_name="programmes",
                               help_text="The hosting centre. Empty: Foundation-wide.")
    is_online = models.BooleanField(default=False)
    online_link = models.URLField(max_length=500, blank=True,
                                  help_text="Given only to people with a confirmed registration.")
    starts_on = models.DateField(null=True, blank=True)
    ends_on = models.DateField(null=True, blank=True)
    venue = models.CharField(max_length=255, blank=True, help_text="The venue's name.")
    location = models.CharField(max_length=255, blank=True, help_text="Town or city.")
    venue_address = models.CharField(max_length=255, blank=True)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    registration_opens_at = models.DateTimeField(null=True, blank=True)
    registration_closes_at = models.DateTimeField(null=True, blank=True)
    capacity = models.PositiveIntegerField(null=True, blank=True,
                                           help_text="Most people (confirmed plus unpaid holds). Empty: no limit.")
    max_people_per_registration = models.PositiveSmallIntegerField(default=6)
    free_cancellation_until = models.DateTimeField(
        null=True, blank=True, help_text="A paid place may be cancelled in the app until then; after, through the centre.")
    requires_payment = models.BooleanField(default=False)
    currency = models.CharField(max_length=3, choices=Currency.choices, default=Currency.GHS)
    form_schema = models.JSONField(
        default=list, blank=True,
        help_text='Questions: [{"name", "label", "type", "required", "options", "per_person", "prefill", "help"}].')
    guidelines_text = models.TextField(blank=True)
    cancellation_policy_text = models.TextField(blank=True)
    before_you_go = models.TextField(blank=True, help_text="Shown once a place is confirmed.")
    legacy_id = models.CharField(max_length=64, null=True, blank=True, unique=True)

    class Meta:
        db_table = "programme"
        ordering = ["-year", "title"]
        constraints = [
            one_of("type", ProgrammeType, table="programme"),
            one_of("audience", Audience, table="programme"),
            one_of("status", PublishStatus, table="programme"),
            one_of("currency", Currency, table="programme"),
            models.CheckConstraint(condition=Q(ends_on__isnull=True) | Q(starts_on__isnull=True)
                                   | Q(ends_on__gte=F("starts_on")), name="programme_ends_after_start"),
            models.CheckConstraint(condition=Q(max_people_per_registration__gte=1),
                                   name="programme_max_people_positive"),
        ]
        indexes = [models.Index(fields=["status", "starts_on"], name="programme_by_status_start")]

    def __str__(self) -> str:
        return f"{self.title} ({self.year})"


class ProgrammeTier(Model):
    """A room type. A registration takes ceil(people / beds_per_room) rooms;
    staff assign the actual rooms at check-in."""

    programme = models.ForeignKey(Programme, on_delete=models.CASCADE, related_name="tiers")
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    photo = models.ForeignKey(MediaAsset, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    price_per_person_minor = models.PositiveBigIntegerField(default=0)
    total_rooms = models.PositiveIntegerField(default=0, help_text="0: no limit.")
    beds_per_room = models.PositiveSmallIntegerField(default=1)
    # Counted by the registration rules only (confirmed, and unpaid holds).
    rooms_confirmed = models.PositiveIntegerField(default=0)
    rooms_held = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "programme_tier"
        ordering = ["programme", "position", "created_at"]
        constraints = [models.CheckConstraint(condition=Q(beds_per_room__gte=1), name="programme_tier_beds_positive")]

    def __str__(self) -> str:
        return self.name

    def rooms_needed(self, people: int) -> int:
        return math.ceil(max(1, int(people or 1)) / max(1, self.beds_per_room))

    @property
    def rooms_available(self) -> int:
        return max(0, self.total_rooms - self.rooms_confirmed - self.rooms_held)

    @property
    def is_sold_out(self) -> bool:
        return self.total_rooms > 0 and self.rooms_confirmed + self.rooms_held >= self.total_rooms


class CostUnit(models.TextChoices):
    FLAT = "FLAT", "Once per registration"
    PER_PERSON = "PER_PERSON", "Per person"


class ProgrammeCost(Model):
    Unit = CostUnit

    programme = models.ForeignKey(Programme, on_delete=models.CASCADE, related_name="costs")
    label = models.CharField(max_length=255)
    amount_minor = models.PositiveBigIntegerField(default=0)
    unit = models.CharField(max_length=10, choices=CostUnit.choices, default=CostUnit.FLAT)
    is_optional = models.BooleanField(default=False, help_text="An add-on each participant may choose.")
    description = models.CharField(max_length=255, blank=True)
    age_groups = models.JSONField(default=list, blank=True, help_text="ADULT, TEEN, CHILD. Empty: everyone.")
    is_active = models.BooleanField(default=True)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "programme_cost"
        ordering = ["programme", "position", "created_at"]
        constraints = [one_of("unit", CostUnit, table="programme_cost")]

    def __str__(self) -> str:
        return self.label

    def applies_to(self, age_group: str) -> bool:
        return not self.age_groups or age_group in self.age_groups


class ProgrammeSession(Model):
    programme = models.ForeignKey(Programme, on_delete=models.CASCADE, related_name="sessions")
    date = models.DateField()
    start_time = models.TimeField()
    end_time = models.TimeField(null=True, blank=True)
    title = models.CharField(max_length=255)
    leader = models.CharField(max_length=255, blank=True)
    location = models.CharField(max_length=255, blank=True)
    position = models.PositiveIntegerField(default=0, help_text="Breaks ties at the same time.")

    class Meta:
        db_table = "programme_session"
        ordering = ["programme", "date", "start_time", "position"]


class RegistrationStatus(models.TextChoices):
    PENDING = "PENDING", "Waiting for payment"
    CONFIRMED = "CONFIRMED", "Confirmed"
    CANCELLED = "CANCELLED", "Cancelled"
    EXPIRED = "EXPIRED", "Not paid in time"


class PaymentIssue(models.TextChoices):
    PAID_AFTER_EXPIRY = "PAID_AFTER_EXPIRY", "Paid after the hold ran out; no place left"
    PAID_AFTER_CANCEL = "PAID_AFTER_CANCEL", "Paid after it was cancelled"
    REFUND_DUE = "REFUND_DUE", "Cancelled after paying; refund through the centre"


class ProgrammeRegistration(Model):
    Status = RegistrationStatus
    Issue = PaymentIssue

    programme = models.ForeignKey(Programme, on_delete=models.PROTECT, related_name="registrations")
    person = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="programme_registrations")
    reference = models.CharField(max_length=40, unique=True)
    status = models.CharField(max_length=10, choices=RegistrationStatus.choices, default=RegistrationStatus.PENDING)
    quantity = models.PositiveSmallIntegerField(default=1)
    tier = models.ForeignKey(ProgrammeTier, on_delete=models.PROTECT, null=True, blank=True,
                             related_name="registrations")
    answers = models.JSONField(default=dict, blank=True)
    amount_minor = models.PositiveBigIntegerField(default=0)
    currency = models.CharField(max_length=3, choices=Currency.choices)
    price_lines = models.JSONField(default=list, blank=True, help_text="The priced lines, as charged.")
    rooms_reserved = models.PositiveSmallIntegerField(default=0)
    expires_at = models.DateTimeField(null=True, blank=True, help_text="An unpaid registration is released then.")
    consented_at = models.DateTimeField(null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                                     help_text="Staff who cancelled it; empty when the person did.")
    paid_at = models.DateTimeField(null=True, blank=True)
    amount_paid_minor = models.PositiveBigIntegerField(null=True, blank=True)
    payment_channel = models.CharField(max_length=40, blank=True)
    receipt_number = models.CharField(max_length=20, unique=True, null=True, blank=True)
    payment_issue = models.CharField(max_length=20, choices=PaymentIssue.choices, blank=True)
    staff_note = models.TextField(blank=True)
    legacy_id = models.CharField(max_length=64, null=True, blank=True, unique=True)

    class Meta:
        db_table = "programme_registration"
        ordering = ["-created_at"]
        constraints = [
            one_of("status", RegistrationStatus, table="programme_registration"),
            one_of("currency", Currency, table="programme_registration"),
            one_of("payment_issue", PaymentIssue, table="programme_registration", blank=True),
            models.CheckConstraint(condition=~Q(status="CONFIRMED") | Q(confirmed_at__isnull=False),
                                   name="programme_registration_confirmed_has_time"),
        ]
        indexes = [
            models.Index(fields=["programme", "status"], name="programme_reg_by_programme"),
            models.Index(fields=["person", "-created_at"], name="programme_reg_by_person"),
        ]

    def __str__(self) -> str:
        return self.reference

    @property
    def is_paid(self) -> bool:
        return self.paid_at is not None


class ProgrammeParticipant(Model):
    """One person in a registration; the booker is position 1. `code` is
    what their QR card carries."""

    AgeGroup = AgeGroup

    registration = models.ForeignKey(ProgrammeRegistration, on_delete=models.CASCADE, related_name="participants")
    position = models.PositiveSmallIntegerField()
    full_name = models.CharField(max_length=255)
    age_group = models.CharField(max_length=5, choices=AgeGroup.choices, default=AgeGroup.ADULT)
    relationship = models.CharField(max_length=40, blank=True)
    phone = models.CharField(max_length=40, blank=True)
    email = models.CharField(max_length=254, blank=True)
    answers = models.JSONField(default=dict, blank=True)
    option_ids = models.JSONField(default=list, blank=True, help_text="The add-ons chosen (programme_cost ids).")
    addons = models.JSONField(default=list, blank=True, help_text="Their labels, for the cards.")
    code = models.CharField(max_length=50, unique=True)
    checked_in_at = models.DateTimeField(null=True, blank=True)
    checked_in_by = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        db_table = "programme_participant"
        ordering = ["registration", "position"]
        constraints = [
            one_of("age_group", AgeGroup, table="programme_participant"),
            models.UniqueConstraint(fields=["registration", "position"], name="programme_participant_position_once"),
        ]


class ProgrammeOrder(Model):
    """Every payment order started for a registration."""

    registration = models.ForeignKey(ProgrammeRegistration, on_delete=models.PROTECT, related_name="orders")
    order = models.OneToOneField(Order, on_delete=models.PROTECT, related_name="programme_link")

    class Meta:
        db_table = "programme_order"
        ordering = ["registration", "-created_at"]


class ProgrammeWaitlist(Model):
    tier = models.ForeignKey(ProgrammeTier, on_delete=models.CASCADE, related_name="waitlist")
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="programme_waitlists")
    people = models.PositiveSmallIntegerField(default=1)
    notified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "programme_waitlist"
        ordering = ["tier", "created_at"]
        constraints = [models.UniqueConstraint(fields=["tier", "person"], name="programme_waitlist_once")]


class CounterKind(models.TextChoices):
    REFERENCE = "REFERENCE", "Registration reference"
    RECEIPT = "RECEIPT", "Receipt number"


class ProgrammeCounter(Model):
    """The last number used in a year. Taken with an UPDATE inside the
    caller's transaction, so two never share a number."""

    kind = models.CharField(max_length=10, choices=CounterKind.choices)
    year = models.PositiveSmallIntegerField()
    last = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "programme_counter"
        constraints = [
            one_of("kind", CounterKind, table="programme_counter"),
            models.UniqueConstraint(fields=["kind", "year"], name="programme_counter_once"),
        ]
