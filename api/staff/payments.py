"""
Money, for the office: every order with its transactions and refunds,
payments taken by the office (cash, Mobile Money, bank), refunds, and the
providers' webhook log (look at the ones with an error).

Prices are edited at /staff/prices (see publishing.py).
"""

from datetime import datetime
from uuid import UUID

from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from ninja import Field, Query, Router, Schema, Status
from ninja.errors import HttpError

from apps.content.models import Campaign
from apps.payments import services
from apps.payments.models import Order, Price, Transaction, WebhookEvent
from apps.payments.services import CheckoutRefused, Donor, PaymentMismatch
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
    amount_minor: int
    currency: str
    provider: str
    email: str
    status: str
    paid_at: datetime | None
    created_by_id: UUID | None
    note: str
    created_at: datetime


class StaffOrderDetailOut(StaffOrderOut):
    donation: DonationDetailOut | None
    transactions: list[TransactionOut]


class OrderFilters(Schema):
    status: str | None = None
    purpose: str | None = None
    provider: str | None = None
    recipient: str | None = None
    currency: str | None = None
    campaign_id: UUID | None = None
    person_id: UUID | None = None
    paid_from: datetime | None = None
    paid_to: datetime | None = None
    q: str | None = Field(None, description="Reference, email, donor or person name")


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
    donor_name: str = ""
    donor_phone: str = ""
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
    return Order.objects.select_related("person", "program", "donation_detail")


def _order_out(o: Order) -> dict:
    return dict(
        id=o.id, reference=o.reference, person_id=o.person_id, person_name=o.person.name if o.person else None,
        purpose=o.purpose, recipient=o.recipient, program=o.program.code if o.program_id else None,
        campaign_id=o.campaign_id, amount_minor=o.amount_minor, currency=o.currency, provider=o.provider,
        email=o.email, status=o.status, paid_at=o.paid_at, created_by_id=o.created_by_id, note=o.note,
        created_at=o.created_at,
    )


def _order_detail(o: Order) -> dict:
    return dict(
        _order_out(o),
        donation=getattr(o, "donation_detail", None),
        transactions=list(o.transactions.prefetch_related("refunds").order_by("verified_at")),
    )


@router.get("/orders", response=PageOut[StaffOrderOut], summary="Orders and payments")
def list_orders(request, page: Query[PageIn], filters: Query[OrderFilters]):
    require(request, Perm.PAYMENTS)
    qs = _orders().order_by("-created_at")
    f = filters.dict(exclude_none=True)
    q = f.pop("q", None)
    paid_from, paid_to = f.pop("paid_from", None), f.pop("paid_to", None)
    qs = qs.filter(**f)
    if paid_from:
        qs = qs.filter(paid_at__gte=paid_from)
    if paid_to:
        qs = qs.filter(paid_at__lt=paid_to)
    if q:
        qs = qs.filter(
            Q(reference__icontains=q) | Q(email__icontains=q) | Q(donation_detail__donor_name__icontains=q)
            | Q(person__given_name__icontains=q) | Q(person__family_name__icontains=q)
            | Q(person__display_name__icontains=q) | Q(transactions__provider_ref__icontains=q)
        ).distinct()
    return paginate(qs, page, _order_out)


@router.get("/orders/{order_id}", response=StaffOrderDetailOut, summary="One order, with its payments and refunds")
def get_order(request, order_id: UUID):
    require(request, Perm.PAYMENTS)
    return _order_detail(get_object_or_404(_orders(), id=order_id))


@router.post("/orders/{order_id}/check", response=StaffOrderDetailOut, summary="Ask the provider about a waiting order")
def check_order(request, order_id: UUID):
    """For an order still PENDING: confirms it if the provider has the money."""
    require(request, Perm.PAYMENTS)
    order = get_object_or_404(_orders(), id=order_id)
    before = audit.snapshot(order)
    try:
        order = services.refresh_order(order)
    except PaymentMismatch as e:
        raise HttpError(409, str(e)) from None
    if order.status != before["status"]:
        audit.record(request, "order.check", order, before=before, after=audit.snapshot(order))
    return _order_detail(order)


@router.post("/payments", response={201: StaffOrderDetailOut}, summary="Record a payment the office took")
def record_payment(request, body: OfficePaymentIn):
    """Cash, Mobile Money to the office line, or a bank transfer. A membership
    payment gives the membership, exactly as an online one does."""
    require(request, Perm.PAYMENTS)
    person = get_object_or_404(Person, id=body.person_id) if body.person_id else None
    price = get_object_or_404(Price, id=body.price_id) if body.price_id else None
    campaign = get_object_or_404(Campaign, id=body.campaign_id) if body.campaign_id else None
    donor = Donor(name=body.donor_name, phone=body.donor_phone, is_anonymous=body.is_anonymous) \
        if (body.donor_name or body.donor_phone or body.is_anonymous) else None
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
