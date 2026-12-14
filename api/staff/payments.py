"""
Money, for the office: every order with its transactions and refunds, what
came in per currency, payments taken by the office (cash, Mobile Money, bank)
and correcting them, refunds, and the providers' webhook log (look at the
ones with an error).

Prices are edited at /staff/prices (see publishing.py).
"""

from datetime import datetime
from uuid import UUID

from django.db import transaction
from django.db.models import Count, OuterRef, Q, Subquery, Sum
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404
from ninja import Field, Query, Router, Schema, Status
from ninja.errors import HttpError

from apps.content.models import Campaign
from apps.payments import services
from apps.payments.models import Order, Price, Purpose, Refund, Transaction, WebhookEvent
from apps.payments.services import CheckoutRefused, Donor, PaymentMismatch, PaymentUnavailable
from apps.people.models import Person
from apps.staff import audit
from apps.staff.permissions import Perm

from .base import PageIn, PageOut, paginate, require

router = Router(tags=["staff: payments"])


class RefundOut(Schema):
    id: UUID
    amount_minor: int
    reason: str
    status: str
    provider_ref: str
    created_at: datetime


class TransactionOut(Schema):
    id: UUID
    provider: str
    provider_ref: str
    amount_minor: int
    currency: str
    fee_minor: int | None
    channel: str
    status: str
    verified_at: datetime
    recorded_by_id: UUID | None
    refunds: list[RefundOut]


class DonationDetailOut(Schema):
    donor_name: str
    donor_email: str
    donor_phone: str
    is_anonymous: bool
    message: str


class StaffOrderOut(Schema):
    id: UUID
    reference: str
    person_id: UUID | None
    person_name: str | None
    purpose: str
    recipient: str
    program: str | None
    campaign_id: UUID | None
    campaign_title: str | None
    payer_name: str = Field(..., description="The donor, the person or the buyer, whichever is known; may be empty.")
    donor_name: str = Field(..., description="As given with the gift; shown to staff also when anonymous.")
    is_anonymous: bool
    amount_minor: int
    refunded_minor: int
    currency: str
    provider: str
    email: str
    status: str
    paid_at: datetime | None
    created_by_id: UUID | None
    note: str
    created_at: datetime


class BuyerOut(Schema):
    name: str
    email: str
    phone: str


class StaffOrderDetailOut(StaffOrderOut):
    created_by_name: str | None
    donation: DonationDetailOut | None
    buyer: BuyerOut | None = Field(..., description="Who started buying a membership without signing in.")
    transactions: list[TransactionOut]


class OrderFilters(Schema):
    status: str | None = None
    purpose: str | None = None
    provider: str | None = None
    recipient: str | None = None
    currency: str | None = None
    campaign_id: UUID | None = None
    general: bool | None = Field(None, description="true: donations to no campaign in particular")
    person_id: UUID | None = None
    paid_from: datetime | None = None
    paid_to: datetime | None = None
    q: str | None = Field(None, description="Words from the reference, receipt, email, phone, donor or person name")


class ReceivedOut(Schema):
    currency: str
    amount_minor: int = Field(..., description="Less refunds.")
    count: int


class OrdersSummaryOut(Schema):
    by_status: dict[str, int]
    received: list[ReceivedOut]


class OfficePaymentIn(Schema):
    purpose: str = Field(..., description="MEMBERSHIP, DONATION or OFFERING")
    provider: str = Field(..., description="CASH, MOMO or BANK")
    amount_minor: int = Field(..., gt=0)
    currency: str = "GHS"
    person_id: UUID | None = None
    price_id: UUID | None = Field(None, description="For MEMBERSHIP: what was bought (the amount may differ).")
    campaign_id: UUID | None = None
    receipt_number: str = Field("", max_length=255, description="Office receipt, MoMo or bank reference.")
    paid_at: datetime | None = None
    note: str = ""
    donor_name: str = Field("", max_length=150)
    donor_email: str = Field("", max_length=254)
    donor_phone: str = Field("", max_length=40)
    is_anonymous: bool = False


class OrderPatch(Schema):
    """Only what is sent changes."""

    provider: str = Field("CASH", description="CASH, MOMO or BANK. This and the next four: office payments only.")
    amount_minor: int = Field(1, gt=0)
    currency: str = "GHS"
    receipt_number: str = Field("", max_length=255)
    paid_at: datetime | None = None
    campaign_id: UUID | None = Field(None, description="Donations only; null for no campaign in particular.")
    note: str = ""
    donor_name: str = Field("", max_length=150)
    donor_email: str = Field("", max_length=254)
    donor_phone: str = Field("", max_length=40)
    is_anonymous: bool = False


class RefundIn(Schema):
    amount_minor: int = Field(..., gt=0)
    reason: str = Field(..., min_length=1)
    provider_ref: str = ""


class WebhookEventOut(Schema):
    id: UUID
    provider: str
    event_id: str
    type: str
    outcome: str
    error: str
    processed_at: datetime | None
    created_at: datetime


def _orders():
    refunded = (Refund.objects.filter(transaction__order=OuterRef("pk"), status=Refund.Status.DONE).order_by()
                .values("transaction__order").annotate(total=Sum("amount_minor")).values("total"))
    return (Order.objects.select_related("person", "program", "campaign", "donation_detail", "buyer")
            .annotate(refunded_minor=Coalesce(Subquery(refunded), 0)))


def _matching(filters: OrderFilters):
    """The orders a list asks for. Every word of `q` must be found somewhere."""
    qs = _orders()
    f = filters.dict(exclude_none=True)
    q, general = f.pop("q", ""), f.pop("general", None)
    paid_from, paid_to = f.pop("paid_from", None), f.pop("paid_to", None)
    qs = qs.filter(**f)
    if general:
        qs = qs.filter(purpose=Purpose.DONATION, campaign__isnull=True)
    if paid_from:
        qs = qs.filter(paid_at__gte=paid_from)
    if paid_to:
        qs = qs.filter(paid_at__lt=paid_to)
    for word in q.split()[:8]:
        qs = qs.filter(
            Q(reference__icontains=word) | Q(email__icontains=word) | Q(donation_detail__donor_name__icontains=word)
            | Q(donation_detail__donor_email__icontains=word) | Q(donation_detail__donor_phone__icontains=word)
            | Q(person__given_name__icontains=word) | Q(person__family_name__icontains=word)
            | Q(person__display_name__icontains=word) | Q(buyer__given_name__icontains=word)
            | Q(buyer__family_name__icontains=word)
            | Q(pk__in=Transaction.objects.filter(provider_ref__icontains=word).values("order_id"))
        )
    return qs


def _buyer_name(o: Order) -> str:
    buyer = getattr(o, "buyer", None)
    return f"{buyer.given_name} {buyer.family_name}".strip() if buyer else ""


def _order_out(o: Order) -> dict:
    gift = getattr(o, "donation_detail", None)
    donor = gift.donor_name if gift else ""
    return dict(
        id=o.id, reference=o.reference, person_id=o.person_id, person_name=o.person.name if o.person else None,
        purpose=o.purpose, recipient=o.recipient, program=o.program.code if o.program_id else None,
        campaign_id=o.campaign_id, campaign_title=o.campaign.title if o.campaign_id else None,
        payer_name=donor or (o.person.name if o.person else "") or _buyer_name(o), donor_name=donor,
        is_anonymous=bool(gift and gift.is_anonymous),
        amount_minor=o.amount_minor, refunded_minor=o.refunded_minor, currency=o.currency, provider=o.provider,
        email=o.email, status=o.status, paid_at=o.paid_at, created_by_id=o.created_by_id, note=o.note,
        created_at=o.created_at,
    )


def _order_detail(o: Order) -> dict:
    buyer = getattr(o, "buyer", None)
    return dict(
        _order_out(o), created_by_name=o.created_by.person.name if o.created_by else None,
        buyer=dict(name=_buyer_name(o), email=buyer.email, phone=buyer.phone) if buyer else None,
        donation=getattr(o, "donation_detail", None),
        transactions=list(o.transactions.prefetch_related("refunds").order_by("verified_at")),
    )


@router.get("/orders", response=PageOut[StaffOrderOut], summary="Orders and payments")
def list_orders(request, page: Query[PageIn], filters: Query[OrderFilters]):
    """Newest first: by when the money came, or when the order was made."""
    require(request, Perm.PAYMENTS)
    return paginate(_matching(filters).order_by(Coalesce("paid_at", "created_at").desc(), "-id"), page, _order_out)


# Before /orders/{order_id}, which would take "summary" for an id.
@router.get("/orders/summary", response=OrdersSummaryOut, summary="How many orders, and what came in")
def orders_summary(request, filters: Query[OrderFilters]):
    """For the same filters as the list. Amounts are per currency, never
    added together."""
    require(request, Perm.PAYMENTS)
    qs = _matching(filters)
    counts = Order.objects.filter(pk__in=qs.values("pk")).order_by().values_list("status").annotate(n=Count("id"))
    return {"by_status": dict(counts), "received": services.received(qs)}


@router.get("/orders/{order_id}", response=StaffOrderDetailOut, summary="One order, with its payments and refunds")
def get_order(request, order_id: UUID):
    require(request, Perm.PAYMENTS)
    return _order_detail(get_object_or_404(_orders(), id=order_id))


@router.post("/orders/{order_id}/check", response=StaffOrderDetailOut, summary="Ask the provider about a waiting order")
def check_order(request, order_id: UUID):
    """For an order still PENDING: confirms it if the provider has the money.
    503 when the provider could not be asked."""
    require(request, Perm.PAYMENTS)
    order = get_object_or_404(_orders(), id=order_id)
    before = audit.snapshot(order)
    try:
        order = services.refresh_order(order, must_answer=True)
    except PaymentMismatch as e:
        raise HttpError(409, str(e)) from None
    except PaymentUnavailable as e:
        raise HttpError(503, str(e)) from None
    if order.status != before["status"]:
        audit.record(request, "order.check", order, before=before, after=audit.snapshot(order))
    return _order_detail(get_object_or_404(_orders(), id=order_id))


@router.post("/payments", response={201: StaffOrderDetailOut}, summary="Record a payment the office took")
def record_payment(request, body: OfficePaymentIn):
    """Cash, Mobile Money to the office line, or a bank transfer. A membership
    payment gives the membership, exactly as an online one does."""
    require(request, Perm.PAYMENTS)
    person = get_object_or_404(Person, id=body.person_id) if body.person_id else None
    price = get_object_or_404(Price, id=body.price_id) if body.price_id else None
    campaign = get_object_or_404(Campaign, id=body.campaign_id) if body.campaign_id else None
    donor = Donor(name=body.donor_name.strip(), email=body.donor_email.strip(), phone=body.donor_phone.strip(),
                  is_anonymous=body.is_anonymous)
    if donor == Donor():
        donor = None
    try:
        with transaction.atomic():
            order = services.record_office_payment(
                staff=request.user, purpose=body.purpose, provider=body.provider, amount_minor=body.amount_minor,
                currency=body.currency, person=person, price=price, campaign=campaign,
                receipt_number=body.receipt_number, paid_at=body.paid_at, note=body.note, donor=donor,
            )
            audit.record(request, "order.record_payment", order, after=audit.snapshot(order))
    except CheckoutRefused as e:
        raise HttpError(422, str(e)) from None
    except PaymentMismatch as e:
        raise HttpError(409, str(e)) from None
    return Status(201, _order_detail(get_object_or_404(_orders(), id=order.id)))


def _with_payment(order: Order) -> dict:
    """Everything staff typed about an office payment, for the audit log."""
    txn = order.transactions.first()
    return {"order": audit.snapshot(order), "transaction": audit.snapshot(txn),
            "donation_detail": audit.snapshot(getattr(order, "donation_detail", None))}


@router.patch("/orders/{order_id}", response=StaffOrderDetailOut, summary="Correct what was recorded")
def correct_order(request, order_id: UUID, body: OrderPatch):
    """The campaign, note and donor of any payment; also the amount, date,
    method and receipt of one the office recorded, until it is refunded. It
    never changes a membership."""
    require(request, Perm.PAYMENTS)
    order = get_object_or_404(_orders(), id=order_id)
    changes = body.dict(exclude_unset=True)
    if "campaign_id" in changes:
        campaign_id = changes.pop("campaign_id")
        changes["campaign"] = get_object_or_404(Campaign, id=campaign_id) if campaign_id else None
    changes["donor"] = {name: changes.pop(name) for name in ("donor_name", "donor_email", "donor_phone", "is_anonymous")
                        if name in changes}
    before = _with_payment(order)
    try:
        with transaction.atomic():
            services.correct_order(order, changes)
            order = get_object_or_404(_orders(), id=order_id)
            after = _with_payment(order)
            if after != before:
                audit.record(request, "order.correct", order, before=before, after=after)
    except CheckoutRefused as e:
        raise HttpError(422, str(e)) from None
    return _order_detail(order)


@router.delete("/orders/{order_id}", response={204: None}, summary="Remove a payment recorded by mistake")
def remove_payment(request, order_id: UUID):
    """Only for payments the office recorded, before any refund, that gave no
    membership. The audit log keeps what it said."""
    require(request, Perm.PAYMENTS)
    order = get_object_or_404(_orders(), id=order_id)
    try:
        with transaction.atomic():
            audit.record(request, "order.remove", order, before=_with_payment(order))
            services.remove_office_payment(order)
    except CheckoutRefused as e:
        raise HttpError(409, str(e)) from None
    return Status(204, None)


@router.post("/transactions/{transaction_id}/refunds", response={201: RefundOut}, summary="Record a refund")
def record_refund(request, transaction_id: UUID, body: RefundIn):
    """Make the refund in the provider's dashboard (or in cash) first, then
    record it here. A membership is not ended by a refund; revoke it separately."""
    require(request, Perm.PAYMENTS)
    txn = get_object_or_404(Transaction, id=transaction_id)
    try:
        with transaction.atomic():
            refund = services.record_refund(txn, amount_minor=body.amount_minor, reason=body.reason,
                                            staff=request.user, provider_ref=body.provider_ref)
            audit.record(request, "refund.create", refund, after=audit.snapshot(refund))
    except CheckoutRefused as e:
        raise HttpError(409, str(e)) from None
    return Status(201, refund)


@router.get("/webhook-events", response=PageOut[WebhookEventOut], summary="Notifications from payment providers")
def list_webhook_events(request, page: Query[PageIn], provider: str | None = None, failed: bool = False):
    require(request, Perm.PAYMENTS)
    qs = WebhookEvent.objects.order_by("-created_at")
    if provider:
        qs = qs.filter(provider=provider)
    if failed:
        qs = qs.exclude(error="") | qs.filter(processed_at__isnull=True)
    return paginate(qs, page)
