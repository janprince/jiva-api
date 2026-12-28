"""
Giving in the app: what the app shows about causes beyond what the websites
show, the monthly amounts it offers, and monthly partnerships.

A cause is a `campaign` (apps/content); its gifts are payment orders with
purpose DONATION (apps/payments). Nothing here holds money: totals, receipts
and history are read from orders and transactions.

- `cause_category` groups causes into the app's chips.
- `cause_detail` is a campaign's app-only settings: category, featured on
  Give, the amounts offered and what an amount does.
- `cause_update` is a short progress note ("The roof is on").
- `giving_plan` is a named monthly amount offered in the app.
- `monthly_gift` is a person's monthly partnership. Its first gift is an
  ordinary DONATION order paid through checkout; `monthly_gift_order` links
  the partnership to the orders that were its gifts.

Amounts are whole minor units (pesewas, cents).
"""

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q

from apps.content.models import Campaign
from apps.core.models import Model, one_of
from apps.payments.models import Currency, Order
from apps.people.models import Person


class CauseCategory(Model):
    name = models.CharField(max_length=100)
    slug = models.SlugField(max_length=100, unique=True)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "cause_category"
        ordering = ["position", "name"]
        verbose_name_plural = "cause categories"

    def __str__(self) -> str:
        return self.name


def _amounts(value) -> list[int]:
    if not isinstance(value, list) or not all(isinstance(a, int) and not isinstance(a, bool) and a > 0 for a in value):
        raise ValidationError("A list of amounts in minor units, e.g. [5000, 10000].")
    return value


def _impacts(value) -> list[dict]:
    ok = isinstance(value, list) and all(
        isinstance(i, dict) and isinstance(i.get("amount_minor"), int) and i["amount_minor"] > 0
        and isinstance(i.get("text"), str) and i["text"].strip() and len(i["text"]) <= 200
        for i in value
    )
    if not ok:
        raise ValidationError('A list like [{"amount_minor": 20000, "text": "covers one night\'s bedding"}].')
    return value


class CauseDetail(Model):
    """A campaign as the app's Give section shows it. A campaign without one
    is shown with the standard amounts and no category."""

    campaign = models.OneToOneField(Campaign, on_delete=models.CASCADE, related_name="giving_detail")
    category = models.ForeignKey(CauseCategory, on_delete=models.SET_NULL, null=True, blank=True,
                                 related_name="causes")
    is_featured = models.BooleanField(default=False, help_text="Shown large at the top of Give. The newest wins.")
    suggested_amounts_minor = models.JSONField(default=list, blank=True, validators=[_amounts],
                                               help_text="Amounts offered; empty means the standard amounts.")
    amount_impacts = models.JSONField(default=list, blank=True, validators=[_impacts],
                                      help_text='What an amount does: [{"amount_minor": 20000, "text": "…"}].')

    class Meta:
        db_table = "cause_detail"

    def __str__(self) -> str:
        return f"{self.campaign}"


class CauseUpdate(Model):
    """A short progress note on a cause (the app's "Latest update")."""

    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name="giving_updates")
    body = models.CharField(max_length=500)
    posted_at = models.DateTimeField()
    is_published = models.BooleanField(default=True)

    class Meta:
        db_table = "cause_update"
        ordering = ["-posted_at"]

    def __str__(self) -> str:
        return self.body[:40]


class GivingPlan(Model):
    """A named monthly amount offered in the app, so names, amounts and lines
    change without an app release."""

    name = models.CharField(max_length=60)
    amount_minor = models.PositiveBigIntegerField()
    currency = models.CharField(max_length=3, choices=Currency.choices, default=Currency.GHS)
    description = models.CharField(max_length=255, blank=True, help_text="What this amount does each month.")
    position = models.PositiveIntegerField(default=0)
    is_highlighted = models.BooleanField(default=False, help_text="Chosen first in the app.")
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "giving_plan"
        ordering = ["position", "amount_minor"]
        constraints = [
            one_of("currency", Currency, table="giving_plan"),
            models.CheckConstraint(condition=Q(amount_minor__gt=0), name="giving_plan_amount_positive"),
        ]

    def __str__(self) -> str:
        return f"{self.name} · {self.currency} {self.amount_minor / 100:,.2f}/month"


class MonthlyStatus(models.TextChoices):
    PENDING = "PENDING", "Waiting for the first gift"
    ACTIVE = "ACTIVE", "Active"
    PAUSED = "PAUSED", "Paused"
    CANCELLED = "CANCELLED", "Cancelled"


class CancelReason(models.TextChoices):
    MONEY_TIGHT = "MONEY_TIGHT", "Money is tight"
    GIVING_ANOTHER_WAY = "GIVING_ANOTHER_WAY", "Giving another way"
    CARD_CHANGED = "CARD_CHANGED", "Card changed"
    OTHER = "OTHER", "Other"
    NOT_STARTED = "NOT_STARTED", "The first gift was never paid"
    OFFICE = "OFFICE", "Stopped by the office"


class MonthlyGift(Model):
    """A monthly partnership. The first gift is paid through checkout and
    starts it; later months are not charged automatically yet (D-400)."""

    Status = MonthlyStatus
    CancelReason = CancelReason

    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="monthly_gifts")
    plan = models.ForeignKey(GivingPlan, on_delete=models.SET_NULL, null=True, blank=True, related_name="monthly_gifts")
    campaign = models.ForeignKey(Campaign, on_delete=models.SET_NULL, null=True, blank=True,
                                 related_name="monthly_gifts", help_text="Empty: where it is needed most.")
    amount_minor = models.PositiveBigIntegerField()
    currency = models.CharField(max_length=3, choices=Currency.choices, default=Currency.GHS)
    day_of_month = models.PositiveSmallIntegerField(help_text="1–28.")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    first_order = models.OneToOneField(Order, on_delete=models.PROTECT, related_name="monthly_setup",
                                       help_text="The first gift's order.")
    next_charge_date = models.DateField(null=True, blank=True)
    paused_until = models.DateField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancel_reason = models.CharField(max_length=20, choices=CancelReason.choices, blank=True)

    class Meta:
        db_table = "monthly_gift"
        ordering = ["-created_at"]
        constraints = [
            one_of("currency", Currency, table="monthly_gift"),
            one_of("status", MonthlyStatus, table="monthly_gift"),
            one_of("cancel_reason", CancelReason, table="monthly_gift", blank=True),
            models.CheckConstraint(condition=Q(amount_minor__gt=0), name="monthly_gift_amount_positive"),
            models.CheckConstraint(condition=Q(day_of_month__gte=1, day_of_month__lte=28),
                                   name="monthly_gift_day_1_to_28"),
            models.UniqueConstraint(fields=["person"], condition=Q(status__in=["ACTIVE", "PAUSED"]),
                                    name="monthly_gift_one_running_per_person"),
        ]

    def __str__(self) -> str:
        return f"{self.person} · {self.currency} {self.amount_minor / 100:,.2f}/month ({self.status})"

    @property
    def running(self) -> bool:
        return self.status in (MonthlyStatus.ACTIVE, MonthlyStatus.PAUSED)


class MonthlyGiftOrder(Model):
    """An order that was one of a partnership's monthly gifts."""

    monthly_gift = models.ForeignKey(MonthlyGift, on_delete=models.CASCADE, related_name="gift_links")
    order = models.OneToOneField(Order, on_delete=models.PROTECT, related_name="monthly_link")

    class Meta:
        db_table = "monthly_gift_order"
