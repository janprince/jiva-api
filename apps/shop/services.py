"""
The shop's rules. Every price, fee, stock change and payment goes through
here; the app endpoints, the staff portal and payment confirmation agree
because none of them does it on its own.

- `quote` prices a cart from our prices and stock.
- `create_order` prices it again and holds the stock, all or nothing.
- `start_payment` makes a payment order (apps/payments, purpose SHOP) for the
  order's total and opens checkout; the hold restarts.
- `order_paid` is called by `payments.services.confirm` (registered in
  apps.py) in its transaction: the order is PAID, or REFUND_DUE when the
  hold had run out and the stock is gone. A second payment is DUPLICATE.
- `expire_due_orders` gives back stock from holds that ran out (lazily, on
  reads).
- `set_status` moves an order through the steps staff mark.

Refusals are `OrderRefused(code)`; the API turns them into answers.
"""

import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass, field
from datetime import date, timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from apps.payments import services as payments
from apps.payments.models import Order, Purpose, Refund, Transaction

from .models import (
    DeliveryZone, PickupPoint, ProductVariant, RefundReason, ShopOrder, ShopOrderEvent, ShopOrderItem,
    ShopOrderPayment,
)

HOLD_MINUTES = 30
PICKUP_HOLD_DAYS = 7
MAX_QUANTITY = 50  # per line
MAX_LINES = 40
CURRENCY = "GHS"
S = ShopOrder.Status
F_ = ShopOrder.Fulfilment


class OrderRefused(Exception):
    def __init__(self, code: str, detail: str = "", quote=None):
        super().__init__(code)
        self.code, self.detail, self.quote = code, detail, quote


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def new_reference() -> str:
    return f"SHOP-{secrets.token_hex(5).upper()}"


def add_working_days(day: date, count: int) -> date:
    while count > 0:
        day += timedelta(days=1)
        if day.isoweekday() <= 5:
            count -= 1
    return day


# --- Quote -------------------------------------------------------------------------------


@dataclass
class QuoteLine:
    variant_id: str
    quantity: int
    variant: ProductVariant | None = None
    state: str = "OK"  # OK | SHORT | UNAVAILABLE
    available: int = 0

    @property
    def unit_price_minor(self) -> int:
        return self.variant.price_minor if self.variant else 0

    @property
    def line_total_minor(self) -> int:
        return self.unit_price_minor * self.quantity if self.state == "OK" else 0


@dataclass
class Quote:
    lines: list[QuoteLine] = field(default_factory=list)
    fulfilment: str = ""
    zone: DeliveryZone | None = None
    pickup_point: PickupPoint | None = None
    problems: list[str] = field(default_factory=list)

    @property
    def subtotal_minor(self) -> int:
        return sum(line.line_total_minor for line in self.lines)

    @property
    def has_fresh(self) -> bool:
        return any(line.variant and line.variant.product.is_fresh for line in self.lines)

    @property
    def delivery_fee_minor(self) -> int:
        return self.zone.fee_minor if self.fulfilment == F_.DELIVERY and self.zone else 0

    @property
    def total_minor(self) -> int:
        return self.subtotal_minor + self.delivery_fee_minor


def clean_lines(raw) -> dict[str, int]:
    """[{variant_id, quantity}] -> {variant_id: quantity}, merged, 1–50 each."""
    if not raw:
        raise OrderRefused("empty_cart", "Your cart is empty.")
    merged: dict[str, int] = {}
    for line in list(raw)[:MAX_LINES]:
        variant_id, quantity = str(line.get("variant_id") or ""), line.get("quantity")
        if not variant_id or not isinstance(quantity, int) or quantity < 1:
            raise OrderRefused("bad_lines", "Each line needs variant_id and quantity.")
        merged[variant_id] = min(merged.get(variant_id, 0) + quantity, MAX_QUANTITY)
    return merged


def _variants(ids):
    valid = []
    for i in ids:
        try:
            valid.append(uuid.UUID(i))
        except ValueError:
            continue
    return {str(v.id): v for v in ProductVariant.objects.filter(id__in=valid).select_related("product__category")}


def zone_for_region(region: str) -> DeliveryZone | None:
    region = (region or "").strip()
    return DeliveryZone.objects.filter(is_active=True, region__iexact=region).first() if region else None


def pickup_point(point_id) -> PickupPoint | None:
    if not point_id:
        return None
    try:
        return PickupPoint.objects.filter(id=point_id, is_active=True, centre__is_active=True).select_related(
            "centre").first()
    except (ValueError, ValidationError):  # not a UUID
        return None


def quote(raw_lines, fulfilment: str = "", region: str = "", pickup_point_id=None) -> Quote:
    """A cart priced from our prices and stock, with what would stop it being
    ordered: OUT_OF_STOCK, FRESH_PICKUP_ONLY, NO_DELIVERY_ZONE,
    NO_PICKUP_POINT, BAD_FULFILMENT."""
    expire_due_orders()
    wanted = clean_lines(raw_lines)
    variants = _variants(wanted)
    q = Quote(fulfilment=fulfilment or "")
    for variant_id, quantity in wanted.items():
        v = variants.get(variant_id)
        live = (v is not None and v.is_active and v.product.status == v.product.Status.PUBLISHED
                and v.product.category.is_active)
        line = QuoteLine(variant_id=variant_id, quantity=quantity, variant=v if live else None)
        if not live:
            line.state = "UNAVAILABLE"
        else:
            line.available = v.stock
            if v.stock < quantity:
                line.state = "SHORT" if v.stock > 0 else "UNAVAILABLE"
        q.lines.append(line)
    if any(line.state != "OK" for line in q.lines):
        q.problems.append("OUT_OF_STOCK")
    if fulfilment == F_.DELIVERY:
        if q.has_fresh:
            q.problems.append("FRESH_PICKUP_ONLY")
        q.zone = zone_for_region(region)
        if q.zone is None and region:
            q.problems.append("NO_DELIVERY_ZONE")
    elif fulfilment == F_.PICKUP:
        if pickup_point_id:
            q.pickup_point = pickup_point(pickup_point_id)
            if q.pickup_point is None:
                q.problems.append("NO_PICKUP_POINT")
    elif fulfilment:
        q.problems.append("BAD_FULFILMENT")
    return q


# --- Orders ------------------------------------------------------------------------------


@dataclass
class Details:
    name: str = ""
    email: str = ""
    phone: str = ""
    region: str = ""
    area: str = ""
    address_line: str = ""
    landmark: str = ""
    ghanapost_gps: str = ""


class _SoldOut(Exception):
    pass


def _reserve(lines) -> None:
    """Take the stock for every line or raise _SoldOut (the caller's atomic
    block undoes lines already taken): each conditional UPDATE only succeeds
    while enough is left, so two buyers never both take the last jar."""
    for variant_id, quantity in lines:
        if not ProductVariant.objects.filter(id=variant_id, stock__gte=quantity).update(stock=F("stock") - quantity):
            raise _SoldOut


def _give_back(order: ShopOrder) -> None:
    for item in order.items.all():
        if item.variant_id:
            ProductVariant.objects.filter(id=item.variant_id).update(stock=F("stock") + item.quantity)


def log(order: ShopOrder, status: str, *, note: str = "", by=None, by_label: str = "") -> ShopOrderEvent:
    return ShopOrderEvent.objects.create(order=order, status=status, note=note[:255], by=by, by_label=by_label)


def expected_dates(order: ShopOrder, start: date | None = None):
    start = start or timezone.localdate()
    if order.fulfilment == F_.PICKUP and order.pickup_point_id:
        ready = add_working_days(start, order.pickup_point.ready_days)
        return ready, ready
    if order.delivery_zone_id:
        zone = order.delivery_zone
        return add_working_days(start, zone.min_days), add_working_days(start, zone.max_days)
    return None, None


def create_order(raw_lines, fulfilment: str, details: Details, *, person=None, pickup_point_id=None,
                 expected_total_minor: int | None = None) -> ShopOrder:
    """An order from a cart, priced and with its stock held for HOLD_MINUTES.
    Read the guest's one-time key from `order.access_key` straight after."""
    if fulfilment not in F_.values:
        raise OrderRefused("bad_fulfilment", "Choose delivery or pickup.")
    q = quote(raw_lines, fulfilment, details.region, pickup_point_id)
    if fulfilment == F_.DELIVERY and q.zone is None and "NO_DELIVERY_ZONE" not in q.problems:
        q.problems.append("NO_DELIVERY_ZONE")
    if fulfilment == F_.PICKUP and q.pickup_point is None and "NO_PICKUP_POINT" not in q.problems:
        q.problems.append("NO_PICKUP_POINT")
    if q.problems:
        raise OrderRefused(q.problems[0].lower(), quote=q)
    if expected_total_minor is not None and expected_total_minor != q.total_minor:
        raise OrderRefused("price_changed", "Prices have changed. Check the new total.", quote=q)
    delivery = fulfilment == F_.DELIVERY
    key = secrets.token_urlsafe(32)
    try:
        with transaction.atomic():
            _reserve([(line.variant_id, line.quantity) for line in q.lines])
            order = ShopOrder.objects.create(
                reference=new_reference(), person=person, name=details.name[:120], email=details.email[:254],
                phone=details.phone[:40], access_key_hash=_hash(key), fulfilment=fulfilment,
                pickup_point=None if delivery else q.pickup_point, delivery_zone=q.zone if delivery else None,
                region=details.region[:80] if delivery else "", area=details.area[:120] if delivery else "",
                address_line=details.address_line[:200] if delivery else "",
                landmark=details.landmark[:200] if delivery else "",
                ghanapost_gps=details.ghanapost_gps[:20] if delivery else "",
                currency=CURRENCY, subtotal_minor=q.subtotal_minor, delivery_fee_minor=q.delivery_fee_minor,
                total_minor=q.total_minor, stock_reserved=True,
                expires_at=timezone.now() + timedelta(minutes=HOLD_MINUTES),
            )
            ShopOrderItem.objects.bulk_create([
                ShopOrderItem(order=order, product=line.variant.product, variant=line.variant,
                              title=line.variant.product.title, variant_label=line.variant.label,
                              unit_price_minor=line.unit_price_minor, quantity=line.quantity,
                              line_total_minor=line.line_total_minor, is_fresh=line.variant.product.is_fresh,
                              tone=line.variant.product.tone)
                for line in q.lines
            ])
            log(order, S.PENDING_PAYMENT, by_label="Customer")
    except _SoldOut:
        raise OrderRefused("out_of_stock", quote=quote(raw_lines, fulfilment, details.region, pickup_point_id)) from None
    order.access_key = key
    return order


def holds_key(order: ShopOrder, key: str) -> bool:
    return bool(key) and hmac.compare_digest(order.access_key_hash, _hash(key))


def release_hold(order: ShopOrder, status: str, *, note: str = "", by=None, by_label: str = "System") -> ShopOrder:
    """Give an unpaid order's stock back, once, and close it."""
    with transaction.atomic():
        locked = ShopOrder.objects.select_for_update().get(pk=order.pk)
        if locked.status != S.PENDING_PAYMENT:
            return locked
        if locked.stock_reserved:
            _give_back(locked)
        locked.stock_reserved, locked.status = False, status
        locked.save(update_fields=["stock_reserved", "status", "updated_at"])
        log(locked, status, note=note, by=by, by_label=by_label)
    return locked


def expire_due_orders(now=None) -> int:
    now = now or timezone.now()
    count = 0
    for pk in list(ShopOrder.objects.filter(status=S.PENDING_PAYMENT, expires_at__lt=now).values_list("pk", flat=True)):
        if release_hold(ShopOrder(pk=pk), S.EXPIRED, note="The hold ran out.").status == S.EXPIRED:
            count += 1
    return count


def latest_payment(order: ShopOrder) -> ShopOrderPayment | None:
    return order.payments.select_related("order").first()


def start_payment(order: ShopOrder, return_url: str):
    """A new payment order for the order's total, and its checkout. The hold
    restarts from now. Returns (payment order, checkout)."""
    expire_due_orders()
    order.refresh_from_db()
    if order.is_paid:
        raise OrderRefused("confirmed", "This order is already paid.")
    if order.status != S.PENDING_PAYMENT or not order.stock_reserved:
        raise OrderRefused("cancelled" if order.status == S.CANCELLED else "expired",
                           "This order can no longer be paid. Start again from your cart.")
    with transaction.atomic():
        payment = payments.create_priced_order(purpose=Purpose.SHOP, currency=order.currency,
                                               amount_minor=order.total_minor, person=order.person, email=order.email)
        ShopOrderPayment.objects.create(shop_order=order, order=payment)
    checkout = payments.start_checkout(payment, return_url)
    ShopOrder.objects.filter(pk=order.pk, status=S.PENDING_PAYMENT).update(
        expires_at=timezone.now() + timedelta(minutes=HOLD_MINUTES), updated_at=timezone.now())
    return payment, checkout


def refresh(order: ShopOrder) -> ShopOrder:
    """Ask the provider about the latest attempt (the app's status check);
    a payment is confirmed exactly as the webhook would."""
    payment = latest_payment(order)
    if payment is not None and not order.is_paid:
        try:
            payments.refresh_order(payment.order)
        except payments.PaymentMismatch:
            pass  # kept for staff on the order; nothing is given
    expire_due_orders()
    order.refresh_from_db()
    return order


def order_paid(payment_order: Order, txn: Transaction) -> None:
    """payments.confirm calls this for a confirmed SHOP payment, inside its
    transaction."""
    link = ShopOrderPayment.objects.select_for_update().filter(order=payment_order).first()
    if link is None or link.status != ShopOrderPayment.Status.STARTED:
        return
    order = ShopOrder.objects.select_for_update().get(pk=link.shop_order_id)
    if order.is_paid:
        link.status = ShopOrderPayment.Status.DUPLICATE
        link.save(update_fields=["status", "updated_at"])
        log(order, order.status, note=f"Paid again ({payment_order.reference}); refund the second payment.",
            by_label="Payment")
        return
    link.status = ShopOrderPayment.Status.PAID
    link.save(update_fields=["status", "updated_at"])
    order.paid_at, order.payment = payment_order.paid_at or timezone.now(), payment_order
    if order.status == S.CANCELLED:  # the person cancelled, then the money came
        order.status, order.refund_reason = S.REFUND_DUE, RefundReason.CANCELLED
        order.save()
        log(order, S.REFUND_DUE, note="Paid after it was cancelled: refund the full amount.", by_label="Payment")
        return
    honoured = order.stock_reserved
    if not honoured:
        try:
            with transaction.atomic():
                _reserve([(i.variant_id, i.quantity) for i in order.items.all() if i.variant_id])
            honoured = order.stock_reserved = True
        except _SoldOut:
            pass
    if honoured:
        order.status = S.PAID
        order.expected_from, order.expected_to = expected_dates(order)
    else:
        order.status, order.refund_reason = S.REFUND_DUE, RefundReason.SOLD_OUT
    order.save()
    log(order, S.PAID, by_label="Payment")
    if honoured:
        from .models import Product

        for item in order.items.all():
            if item.product_id:
                Product.objects.filter(pk=item.product_id).update(popularity=F("popularity") + item.quantity)
    else:
        log(order, S.REFUND_DUE, note="Sold out after payment: refund the full amount.", by_label="System")


# --- Customer cancel -----------------------------------------------------------------------


def can_cancel(order: ShopOrder) -> bool:
    """Before packing only."""
    return order.status in (S.PENDING_PAYMENT, S.PAID)


def cancel_by_customer(order: ShopOrder) -> ShopOrder:
    if not can_cancel(order):
        raise OrderRefused("too_late", "This order is already being packed.")
    if order.status == S.PENDING_PAYMENT:
        return release_hold(order, S.CANCELLED, by_label="Customer")
    with transaction.atomic():
        locked = ShopOrder.objects.select_for_update().get(pk=order.pk)
        if locked.status != S.PAID:
            raise OrderRefused("too_late", "This order is already being packed.")
        if locked.stock_reserved:
            _give_back(locked)
        locked.stock_reserved, locked.status, locked.refund_reason = False, S.REFUND_DUE, RefundReason.CANCELLED
        locked.save(update_fields=["stock_reserved", "status", "refund_reason", "updated_at"])
        log(locked, S.CANCELLED, by_label="Customer")
        log(locked, S.REFUND_DUE, note="Cancelled before packing: refund the full amount.", by_label="System")
    return locked


# --- Staff steps -------------------------------------------------------------------------

TRANSITIONS = {
    S.PAID: {S.PACKED, S.REFUND_DUE},
    S.PACKED: {S.READY_FOR_PICKUP, S.OUT_FOR_DELIVERY, S.REFUND_DUE},
    S.READY_FOR_PICKUP: {S.COLLECTED, S.REFUND_DUE},
    S.OUT_FOR_DELIVERY: {S.DELIVERED, S.PACKED},
    S.DELIVERED: {S.REFUND_DUE},
    S.COLLECTED: {S.REFUND_DUE},
}


def allowed_next(order: ShopOrder) -> list[str]:
    nxt = set(TRANSITIONS.get(order.status, set()))
    nxt -= {S.OUT_FOR_DELIVERY, S.DELIVERED} if order.fulfilment == F_.PICKUP else {S.READY_FOR_PICKUP, S.COLLECTED}
    return [s for s in S.values if s in nxt]


def set_status(order: ShopOrder, status: str, *, by=None, note: str = "", rider_name: str = "",
               rider_phone: str = "", code: str | None = None) -> ShopOrder:
    """Move an order one step (staff). COLLECTED needs the pickup code.
    Refunds go through `refund`."""
    with transaction.atomic():
        order = ShopOrder.objects.select_for_update().get(pk=order.pk)
        if status not in allowed_next(order):
            raise OrderRefused("not_allowed", f"Cannot go from {order.status} to {status}.")
        if status == S.COLLECTED and not (order.pickup_code and hmac.compare_digest(str(code or "").strip(),
                                                                                     order.pickup_code)):
            raise OrderRefused("bad_code", "That pickup code does not match.")
        if status == S.READY_FOR_PICKUP:
            order.pickup_code = order.pickup_code or f"{secrets.randbelow(10000):04d}"
            order.held_until = timezone.localdate() + timedelta(days=PICKUP_HOLD_DAYS)
        if status == S.OUT_FOR_DELIVERY:
            order.rider_name, order.rider_phone = rider_name[:80], rider_phone[:40]
        if status == S.REFUND_DUE:
            order.refund_reason = order.refund_reason or RefundReason.RETURN
            order.refund_note = note[:255]
            if order.stock_reserved and order.status in (S.PAID, S.PACKED):
                _give_back(order)
                order.stock_reserved = False
        order.status = status
        order.save()
        log(order, status, note=note, by=by, by_label="" if by else "System")
    return order


def refund(order: ShopOrder, *, staff, note: str = "", provider_ref: str = "") -> ShopOrder:
    """Record that the money for a REFUND_DUE order was given back (made in
    the provider's dashboard first): a payments refund of the full amount,
    then REFUNDED."""
    with transaction.atomic():
        order = ShopOrder.objects.select_for_update().get(pk=order.pk)
        if order.status != S.REFUND_DUE or order.payment_id is None:
            raise OrderRefused("not_allowed", "Only an order with a refund due can be refunded.")
        txn = Transaction.objects.filter(order_id=order.payment_id).first()
        if txn is None:
            raise OrderRefused("not_allowed", "No payment was recorded for this order.")
        done = sum(r.amount_minor for r in txn.refunds.filter(status=Refund.Status.DONE))
        if txn.amount_minor > done:
            try:
                payments.record_refund(txn, amount_minor=txn.amount_minor - done, staff=staff,
                                       reason=f"Shop order {order.reference}: {order.get_refund_reason_display()}",
                                       provider_ref=provider_ref)
            except payments.CheckoutRefused as e:
                raise OrderRefused("not_allowed", str(e)) from None
        order.status, order.refunded_at = S.REFUNDED, timezone.now()
        order.refund_note = (note or order.refund_note)[:255]
        order.save()
        log(order, S.REFUNDED, note=note, by=staff)
    return order
