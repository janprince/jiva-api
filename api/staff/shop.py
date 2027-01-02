"""
JCF Organic, for the shop manager: categories, products, photos, sizes and
their stock, delivery zones and pickup desks (all editable), and orders:
the list, one order with its history and payments, moving it through the
steps (packed, ready, out for delivery, delivered, collected), and refunds.

Stock is edited on the size (`/staff/product-variants`, `stock`); every
change is audited. Money is never moved here: a refund is made in the
provider's dashboard (or in cash) first, then recorded, which records it in
apps/payments too.
"""

from datetime import date, datetime
from uuid import UUID

from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from ninja import Field, Query, Router, Schema
from ninja.errors import HttpError

from apps.shop import services
from apps.shop.models import (
    DeliveryZone, PickupPoint, Product, ProductImage, ProductVariant, ShopCategory, ShopOrder, ShopOrderPayment,
)
from apps.shop.services import OrderRefused
from apps.staff import audit
from apps.staff.permissions import Perm

from .base import PageIn, PageOut, paginate, require
from .publishing import editable

router = Router(tags=["staff: shop"])
SHOP = (Perm.SHOP,)

editable("/shop-categories", ShopCategory, perms=SHOP, filters={"is_active": "is_active"}, search=("name", "slug"),
         ordering=("position", "name"), drafts_only_delete=False)
editable("/products", Product, perms=SHOP, filters={"status": "status", "category_id": "category_id"},
         search=("title", "slug"), ordering=("title",), select=("category",))
editable("/product-images", ProductImage, perms=SHOP, filters={"product_id": "product_id"},
         ordering=("position", "created_at"), drafts_only_delete=False)
editable("/product-variants", ProductVariant, perms=SHOP, filters={"product_id": "product_id",
                                                                   "is_active": "is_active"},
         search=("label", "sku", "product__title"), ordering=("product__title", "position"), drafts_only_delete=False)
editable("/delivery-zones", DeliveryZone, perms=SHOP, filters={"is_active": "is_active"}, search=("name", "region"),
         ordering=("position", "name"), drafts_only_delete=False)
editable("/pickup-points", PickupPoint, perms=SHOP, filters={"is_active": "is_active"}, ordering=("position",),
         select=("centre",), drafts_only_delete=False)


class StaffShopItemOut(Schema):
    title: str
    variant_label: str
    quantity: int
    unit_price_minor: int
    line_total_minor: int


class StaffShopEventOut(Schema):
    status: str
    note: str
    by_name: str
    created_at: datetime


class AttemptOut(Schema):
    reference: str
    order_id: UUID = Field(description="The payment order (/staff/orders/{id}).")
    status: str = Field(description="STARTED, PAID or DUPLICATE (paid twice: refund it).")
    payment_status: str
    created_at: datetime


class ShopOrderRowOut(Schema):
    id: UUID
    reference: str
    status: str
    fulfilment: str
    person_id: UUID | None
    name: str
    email: str
    phone: str
    total_minor: int
    currency: str
    items_count: int
    pickup_point: str | None
    region: str
    paid_at: datetime | None
    refund_reason: str
    created_at: datetime


class ShopOrderDetailOut(ShopOrderRowOut):
    items: list[StaffShopItemOut]
    subtotal_minor: int
    delivery_fee_minor: int
    area: str
    address_line: str
    landmark: str
    ghanapost_gps: str
    expected_from: date | None
    expected_to: date | None
    pickup_code: str
    held_until: date | None
    rider_name: str
    rider_phone: str
    refund_note: str
    refunded_at: datetime | None
    payment_reference: str | None
    next: list[str] = Field(description="The steps it may move to now.")
    events: list[StaffShopEventOut]
    attempts: list[AttemptOut]


class StaffShopOrderFilters(Schema):
    status: str | None = None
    fulfilment: str | None = None
    refunds_due: bool | None = Field(None, description="REFUND_DUE orders and orders paid twice.")
    q: str | None = Field(None, description="Reference, name, email or phone")


class StepIn(Schema):
    status: str = Field(..., description="PACKED, READY_FOR_PICKUP, OUT_FOR_DELIVERY, DELIVERED, COLLECTED or REFUND_DUE")
    note: str = Field("", max_length=255)
    rider_name: str = Field("", max_length=80)
    rider_phone: str = Field("", max_length=40)
    pickup_code: str = Field("", max_length=4, description="COLLECTED: the code the customer shows.")


class StaffShopRefundIn(Schema):
    note: str = Field("", max_length=255)
    provider_ref: str = Field("", max_length=255, description="The refund's id in the provider's dashboard.")


def _orders():
    return (ShopOrder.objects.select_related("pickup_point__centre", "payment")
            .prefetch_related("items", "events__by__person", "payments__order"))


def _row(o: ShopOrder) -> dict:
    return dict(
        id=o.id, reference=o.reference, status=o.status, fulfilment=o.fulfilment, person_id=o.person_id, name=o.name,
        email=o.email, phone=o.phone, total_minor=o.total_minor, currency=o.currency,
        items_count=sum(i.quantity for i in o.items.all()),
        pickup_point=o.pickup_point.centre.name if o.pickup_point_id else None, region=o.region, paid_at=o.paid_at,
        refund_reason=o.refund_reason, created_at=o.created_at,
    )


def _detail(o: ShopOrder) -> dict:
    return dict(
        _row(o), items=list(o.items.all()), subtotal_minor=o.subtotal_minor, delivery_fee_minor=o.delivery_fee_minor,
        area=o.area, address_line=o.address_line, landmark=o.landmark, ghanapost_gps=o.ghanapost_gps,
        expected_from=o.expected_from, expected_to=o.expected_to, pickup_code=o.pickup_code, held_until=o.held_until,
        rider_name=o.rider_name, rider_phone=o.rider_phone, refund_note=o.refund_note, refunded_at=o.refunded_at,
        payment_reference=o.payment.reference if o.payment_id else None, next=services.allowed_next(o),
        events=[dict(status=e.status, note=e.note, by_name=e.by.person.name if e.by_id else e.by_label,
                     created_at=e.created_at) for e in o.events.all()],
        attempts=[dict(reference=p.order.reference, order_id=p.order_id, status=p.status,
                       payment_status=p.order.status, created_at=p.created_at) for p in o.payments.all()],
    )


def _get(order_id: UUID) -> ShopOrder:
    return get_object_or_404(_orders(), id=order_id)


@router.get("/shop-orders", response=PageOut[ShopOrderRowOut], summary="Shop orders")
def list_orders(request, page: Query[PageIn], filters: Query[StaffShopOrderFilters]):
    """Newest first. Unpaid orders whose hold ran out are closed first."""
    require(request, *SHOP)
    services.expire_due_orders()
    qs = _orders()
    if filters.status:
        qs = qs.filter(status=filters.status)
    if filters.fulfilment:
        qs = qs.filter(fulfilment=filters.fulfilment)
    if filters.refunds_due:
        qs = qs.filter(Q(status=ShopOrder.Status.REFUND_DUE)
                       | Q(payments__status=ShopOrderPayment.Status.DUPLICATE)).distinct()
    for word in (filters.q or "").split()[:8]:
        qs = qs.filter(Q(reference__icontains=word) | Q(name__icontains=word) | Q(email__icontains=word)
                       | Q(phone__icontains=word))
    return paginate(qs.order_by("-created_at"), page, _row)


@router.get("/shop-orders/{order_id}", response=ShopOrderDetailOut, summary="One shop order")
def get_order(request, order_id: UUID):
    require(request, *SHOP)
    return _detail(_get(order_id))


@router.post("/shop-orders/{order_id}/status", response=ShopOrderDetailOut, summary="Move an order one step")
def move(request, order_id: UUID, body: StepIn):
    require(request, *SHOP)
    order = _get(order_id)
    before = audit.snapshot(order)
    try:
        with transaction.atomic():
            order = services.set_status(order, body.status, by=request.user, note=body.note,
                                        rider_name=body.rider_name, rider_phone=body.rider_phone,
                                        code=body.pickup_code)
            audit.record(request, "shop_order.status", order, before=before, after=audit.snapshot(order))
    except OrderRefused as e:
        raise HttpError(409, e.detail) from None
    return _detail(_get(order_id))


@router.post("/shop-orders/{order_id}/refund", response=ShopOrderDetailOut, summary="Record a refund")
def refund(request, order_id: UUID, body: StaffShopRefundIn):
    """For a REFUND_DUE order: make the refund in the provider's dashboard
    first, then record it here (the payment's refund is recorded too)."""
    require(request, *SHOP)
    order = _get(order_id)
    before = audit.snapshot(order)
    try:
        with transaction.atomic():
            order = services.refund(order, staff=request.user, note=body.note, provider_ref=body.provider_ref)
            audit.record(request, "shop_order.refund", order, before=before, after=audit.snapshot(order))
    except OrderRefused as e:
        raise HttpError(409, e.detail) from None
    return _detail(_get(order_id))
