"""
Payments: one record for every kind of money (design section 5.6).

- `order` is what we ask for, created before checkout, with our own reference
  and a purpose (membership, donation, offering, shop purchase).
- `transaction` is money a provider (or the office) has confirmed. It always
  points back to its order, and (provider, provider_ref) is unique, so the
  same payment can never be counted twice.
- `webhook_event` keeps every provider notification; a repeated delivery is
  recognised by its event id.
- `price` is what a membership costs, per currency. Staff change prices here,
  not in code.

Amounts are whole minor units (pesewas, cents), never decimals.
"""

from django.db import models
from django.db.models import Q

from apps.content.models import Campaign, Event
from apps.core.models import Model, one_of
from apps.identity.models import Account
from apps.memberships.models import Level, Program
from apps.people.models import Person


class Currency(models.TextChoices):
    GHS = "GHS", "Ghana cedi"
    USD = "USD", "US dollar"


class Recipient(models.TextChoices):
    """Whose money it is. Kept apart for accounting and settlement."""

    FOUNDATION = "FOUNDATION", "Jan Cosmic Foundation"
    DR_JAN = "DR_JAN", "Dr. Baffour Jan"


class Provider(models.TextChoices):
    PAYSTACK = "PAYSTACK", "Paystack"
    STRIPE = "STRIPE", "Stripe"
    APPLE = "APPLE", "Apple in-app purchase"
    GOOGLE = "GOOGLE", "Google Play purchase"
    CASH = "CASH", "Cash"
    MOMO = "MOMO", "Mobile Money (recorded by the office)"
    BANK = "BANK", "Bank transfer"


ONLINE_PROVIDERS = {Provider.PAYSTACK, Provider.STRIPE}
OFFICE_PROVIDERS = {Provider.CASH, Provider.MOMO, Provider.BANK}


# --- Prices ----------------------------------------------------------------------------


class Price(Model):
    """What a membership costs in one currency, and what paying it gives."""

    program = models.ForeignKey(Program, on_delete=models.PROTECT, related_name="prices")
    label = models.CharField(max_length=150, help_text='Shown at checkout, e.g. "Inner Space lifetime membership".')
    currency = models.CharField(max_length=3, choices=Currency.choices)
    amount_minor = models.PositiveBigIntegerField()
    duration_days = models.PositiveIntegerField(null=True, blank=True, help_text="Empty means lifetime.")
    level = models.CharField(max_length=12, choices=Level.choices, blank=True,
                             help_text="The level paying gives (never lowers a higher one).")
    recipient = models.CharField(max_length=10, choices=Recipient.choices)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "price"
        ordering = ["program", "currency"]
        constraints = [
            one_of("currency", Currency, table="price"),
            one_of("level", Level, table="price", blank=True),
            one_of("recipient", Recipient, table="price"),
            models.CheckConstraint(condition=Q(amount_minor__gt=0), name="price_amount_positive"),
            models.UniqueConstraint(fields=["program", "currency"], condition=Q(is_active=True),
                                    name="price_one_active_per_currency"),
        ]

    def __str__(self) -> str:
        return f"{self.label} · {self.currency} {self.amount_minor / 100:,.2f}"


# --- Orders ----------------------------------------------------------------------------


class Purpose(models.TextChoices):
    MEMBERSHIP = "MEMBERSHIP", "Membership"
    DONATION = "DONATION", "Donation to the foundation"
    OFFERING = "OFFERING", "Personal offering to Dr. Jan"
    EVENT = "EVENT", "Event"
    SHOP = "SHOP", "Shop purchase"  # apps/shop: priced by the shop, never a gift
    PROGRAMME = "PROGRAMME", "Programme registration"


class OrderStatus(models.TextChoices):
    PENDING = "PENDING", "Waiting for payment"
    PAID = "PAID", "Paid"
    FAILED = "FAILED", "Payment failed"
    CANCELLED = "CANCELLED", "Cancelled or expired"
    REFUNDED = "REFUNDED", "Refunded in full"


class Order(Model):
    Status = OrderStatus
    Purpose = Purpose

    reference = models.CharField(max_length=40, unique=True, help_text="Ours; sent to the provider.")
    person = models.ForeignKey(Person, on_delete=models.PROTECT, null=True, blank=True, related_name="orders",
                               help_text="Empty for guest donors.")
    purpose = models.CharField(max_length=10, choices=Purpose.choices)
    recipient = models.CharField(max_length=10, choices=Recipient.choices)
    program = models.ForeignKey(Program, on_delete=models.PROTECT, null=True, blank=True, related_name="orders")
    price = models.ForeignKey(Price, on_delete=models.PROTECT, null=True, blank=True, related_name="orders")
    campaign = models.ForeignKey(Campaign, on_delete=models.PROTECT, null=True, blank=True, related_name="orders")
    event = models.ForeignKey(Event, on_delete=models.PROTECT, null=True, blank=True, related_name="orders")
    amount_minor = models.PositiveBigIntegerField()
    currency = models.CharField(max_length=3, choices=Currency.choices)
    provider = models.CharField(max_length=10, choices=Provider.choices)
    provider_checkout_id = models.CharField(max_length=255, blank=True,
                                            help_text="Stripe's checkout session id or Paystack's access code.")
    checkout_url = models.URLField(max_length=500, blank=True)
    email = models.CharField(max_length=254, blank=True, help_text="Where the provider sends its receipt.")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    paid_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                                   help_text="The staff member, for payments recorded by the office.")
    note = models.TextField(blank=True)
    # Guest membership checkout: the SHA-256 of the key handed to the browser
    # that started it. That browser (and only it) is signed in once the payment
    # creates the account. Cleared when used.
    checkout_key_hash = models.CharField(max_length=64, blank=True)

    class Meta:
        db_table = "order"
        ordering = ["-created_at"]
        constraints = [
            one_of("purpose", Purpose, table="order"),
            one_of("recipient", Recipient, table="order"),
            one_of("currency", Currency, table="order"),
            one_of("provider", Provider, table="order"),
            one_of("status", OrderStatus, table="order"),
            models.CheckConstraint(condition=Q(amount_minor__gt=0), name="order_amount_positive"),
            models.CheckConstraint(condition=~Q(purpose="MEMBERSHIP") | Q(program__isnull=False),
                                   name="order_membership_has_program"),
            models.CheckConstraint(condition=~Q(purpose="EVENT") | Q(event__isnull=False),
                                   name="order_event_has_event"),
            models.CheckConstraint(condition=Q(campaign__isnull=True) | Q(purpose="DONATION"),
                                   name="order_campaign_only_for_donations"),
            models.CheckConstraint(condition=~Q(status="PAID") | Q(paid_at__isnull=False),
                                   name="order_paid_has_time"),
        ]
        indexes = [
            models.Index(fields=["person", "-created_at"], name="order_by_person"),
            models.Index(fields=["status", "-created_at"], name="order_by_status"),
            models.Index(fields=["campaign", "status"], name="order_by_campaign"),
        ]

    def __str__(self) -> str:
        return f"{self.reference} · {self.purpose} · {self.status}"


class DonationDetail(Model):
    """Who gave, as they told us at checkout (guests have no person record)."""

    order = models.OneToOneField(Order, on_delete=models.CASCADE, related_name="donation_detail")
    donor_name = models.CharField(max_length=150, blank=True)
    donor_email = models.CharField(max_length=254, blank=True)
    donor_phone = models.CharField(max_length=40, blank=True)
    is_anonymous = models.BooleanField(default=False, help_text="Not to be named publicly.")
    message = models.TextField(blank=True)

    class Meta:
        db_table = "donation_detail"


class OrderBuyer(Model):
    """Who is buying a membership without being signed in, as they told us at
    checkout. On payment they become (or are matched to) a person and account."""

    order = models.OneToOneField(Order, on_delete=models.CASCADE, related_name="buyer")
    email = models.CharField(max_length=254)
    given_name = models.CharField(max_length=150)
    family_name = models.CharField(max_length=150, blank=True)
    phone = models.CharField(max_length=40, blank=True)
    # True when this payment made a new person and account (so the browser that
    # paid may be signed in); False when the email was already someone's.
    created_account = models.BooleanField(default=False)

    class Meta:
        db_table = "order_buyer"


# --- Transactions ----------------------------------------------------------------------


class TransactionStatus(models.TextChoices):
    SUCCEEDED = "SUCCEEDED", "Succeeded"
    PARTLY_REFUNDED = "PARTLY_REFUNDED", "Partly refunded"
    REFUNDED = "REFUNDED", "Refunded in full"


class Transaction(Model):
    Status = TransactionStatus

    order = models.ForeignKey(Order, on_delete=models.PROTECT, related_name="transactions")
    provider = models.CharField(max_length=10, choices=Provider.choices)
    provider_ref = models.CharField(max_length=255, help_text="The provider's id, or the office's receipt number.")
    amount_minor = models.PositiveBigIntegerField()
    currency = models.CharField(max_length=3, choices=Currency.choices)
    fee_minor = models.PositiveBigIntegerField(null=True, blank=True, help_text="The provider's fee, when it says.")
    channel = models.CharField(max_length=40, blank=True, help_text="card, mobile_money, bank … as the provider says.")
    status = models.CharField(max_length=15, choices=Status.choices, default=Status.SUCCEEDED)
    verified_at = models.DateTimeField()
    recorded_by = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    raw = models.JSONField(default=dict, blank=True, help_text="What the provider sent.")

    class Meta:
        db_table = "transaction"
        ordering = ["-verified_at"]
        constraints = [
            one_of("provider", Provider, table="transaction"),
            one_of("currency", Currency, table="transaction"),
            one_of("status", TransactionStatus, table="transaction"),
            models.CheckConstraint(condition=Q(amount_minor__gt=0), name="transaction_amount_positive"),
            models.UniqueConstraint(fields=["provider", "provider_ref"], name="transaction_once_per_provider_ref"),
        ]

    def __str__(self) -> str:
        return f"{self.provider} {self.provider_ref}"


class RefundStatus(models.TextChoices):
    PENDING = "PENDING", "Asked for"
    DONE = "DONE", "Money returned"
    FAILED = "FAILED", "Failed"


class Refund(Model):
    """Money given back. Refunds are made in the provider's dashboard (or in
    cash) and recorded here by staff."""

    Status = RefundStatus

    transaction = models.ForeignKey(Transaction, on_delete=models.PROTECT, related_name="refunds")
    amount_minor = models.PositiveBigIntegerField()
    reason = models.TextField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DONE)
    provider_ref = models.CharField(max_length=255, blank=True)
    recorded_by = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        db_table = "refund"
        ordering = ["created_at"]
        constraints = [
            one_of("status", RefundStatus, table="refund"),
            models.CheckConstraint(condition=Q(amount_minor__gt=0), name="refund_amount_positive"),
        ]


# --- Webhooks --------------------------------------------------------------------------


class WebhookEvent(Model):
    provider = models.CharField(max_length=10, choices=Provider.choices)
    event_id = models.CharField(max_length=255)
    type = models.CharField(max_length=100)
    payload = models.JSONField()
    processed_at = models.DateTimeField(null=True, blank=True)
    outcome = models.CharField(max_length=255, blank=True, help_text="What we did with it.")
    error = models.TextField(blank=True, help_text="Why it could not be used; staff should look at these.")

    class Meta:
        db_table = "webhook_event"
        ordering = ["-created_at"]
        constraints = [
            one_of("provider", Provider, table="webhook_event"),
            models.UniqueConstraint(fields=["provider", "event_id"], name="webhook_event_once"),
        ]
