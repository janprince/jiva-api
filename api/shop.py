"""
JCF Organic in the app: browse, price a cart, order, pay, track.

- Anyone may browse and buy. The app keeps the cart; `POST /shop/quote`
  prices it here, and `POST /shop/orders` prices it again and holds the
  stock for 30 minutes. Send `expected_total_minor` (the total the person
  saw): a different price answers 409 `price_changed` with the new quote.
- `POST /shop/orders/{reference}/pay` opens checkout for the order's total
  (a payment order, apps/payments); `.../verify` asks the provider and
  confirms it exactly as the webhook does.
- Who may see an order: the signed-in person it belongs to (or whose email
  it was made with), or whoever holds its `access_key`, returned once when
  the order is made. Send it as `X-Shop-Order-Key`, or many as
  `X-Shop-Order-Keys: REF:key,REF:key` to list them.

Refusals answer `{"detail": "...", "code": "...", "quote": {...}?}`: 409 for
out_of_stock, price_changed, confirmed, expired, cancelled, too_late; 422
for the rest (bad_lines, empty_cart, bad_fulfilment, fresh_pickup_only,
no_delivery_zone, no_pickup_point, bad_name, bad_email, bad_phone,
bad_address, bad_gps).
"""

import re
from datetime import date, datetime
from uuid import UUID

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db.models import Count, Prefetch, Q
from django.http import JsonResponse
from django.utils import timezone
from ninja import Field, Router, Schema, Status
from ninja.errors import HttpError

from apps.community.models import CentreAffiliation
from apps.payments import services as payments
from apps.payments.services import PaymentUnavailable
from apps.people.normalize import normalize_email
from apps.shop import services
from apps.shop.models import (
    DeliveryZone, PickupPoint, Product, ProductStatus, ProductVariant, ShopCategory, ShopOrder, ShopOrderItem,
)
from apps.shop.services import OrderRefused

from .security import optional_bearer_auth, signed_in_account

router = Router(tags=["shop"], auth=optional_bearer_auth)
S = ShopOrder.Status
HOME_POPULAR = 4
MAX_RESULTS = 200
SORTS = ("popular", "newest", "price_asc", "price_desc")
CONFLICTS = {"out_of_stock", "price_changed", "confirmed", "expired", "cancelled", "too_late"}


# --- Schemas -----------------------------------------------------------------------------


class CategoryRefOut(Schema):
    slug: str
    name: str


class ProductOut(Schema):
    id: UUID
    slug: str
    title: str
    category: CategoryRefOut
    tone: str
    image: str | None
    price_minor: int = Field(description="Of the size shown (the first in stock).")
    size: str
    default_variant_id: UUID | None
    variants_count: int
    in_stock: bool
    is_fresh: bool = Field(description="Pickup only.")
    restock_note: str
    popularity: int
    created_at: datetime
    bought_at: datetime | None = None


class VariantOut(Schema):
    id: UUID
    label: str
    price_minor: int
    stock: int
    in_stock: bool


class ImageOut(Schema):
    url: str
    caption: str
    alt: str


class ProductDetailOut(ProductOut):
    description: str
    origin_note: str
    variants: list[VariantOut]
    images: list[ImageOut]


class ShopCategoryOut(Schema):
    id: UUID
    slug: str
    name: str
    description: str
    tone: str
    products_count: int
    pickup_only: bool


class ShopHomeOut(Schema):
    categories: list[ShopCategoryOut]
    popular: list[ProductOut]
    buy_again: list[ProductOut] = Field(description="Signed-in people: what they bought before.")


class ProductsOut(Schema):
    count: int
    results: list[ProductOut]


class ZoneOut(Schema):
    id: UUID
    name: str
    region: str
    fee_minor: int
    min_days: int
    max_days: int


class PickupOut(Schema):
    id: UUID
    centre_id: UUID
    name: str
    area: str
    address: str
    desk_hours: str
    ready_date: date
    latitude: float | None
    longitude: float | None
    is_mine: bool


class ShopOptionsOut(Schema):
    zones: list[ZoneOut]
    pickup_centres: list[PickupOut] = Field(description="The person's own centre first.")
    hold_minutes: int
    pickup_hold_days: int


class LineIn(Schema):
    variant_id: str
    quantity: int


class ShopQuoteIn(Schema):
    lines: list[LineIn]
    fulfilment: str = Field("", description="DELIVERY or PICKUP")
    region: str = ""
    pickup_centre_id: UUID | None = None


class ShopQuoteLineOut(Schema):
    variant_id: str
    product_id: UUID | None
    slug: str
    title: str
    variant_label: str
    tone: str
    is_fresh: bool
    unit_price_minor: int
    quantity: int
    line_total_minor: int
    available: int
    state: str = Field(description="OK, SHORT or UNAVAILABLE.")


class ShopQuoteOut(Schema):
    lines: list[ShopQuoteLineOut]
    subtotal_minor: int
    delivery_fee_minor: int
    total_minor: int
    currency: str
    has_fresh: bool
    fulfilment: str
    zone: ZoneOut | None
    pickup_centre_id: UUID | None
    problems: list[str] = Field(description="OUT_OF_STOCK, FRESH_PICKUP_ONLY, NO_DELIVERY_ZONE, NO_PICKUP_POINT…")


class ShopOrderIn(ShopQuoteIn):
    name: str = Field("", max_length=120)
    email: str = Field("", max_length=254)
    phone: str = Field("", max_length=40)
    area: str = Field("", max_length=120)
    address_line: str = Field("", max_length=200)
    landmark: str = Field("", max_length=200)
    ghanapost_gps: str = Field("", max_length=20)
    expected_total_minor: int | None = None


class OrderItemOut(Schema):
    title: str
    variant_label: str
    quantity: int
    unit_price_minor: int
    line_total_minor: int
    product_slug: str
    variant_id: UUID | None
    tone: str
    is_fresh: bool
    image: str | None


class AddressOut(Schema):
    region: str
    area: str
    address_line: str
    landmark: str
    ghanapost_gps: str


class ShopPaymentOut(Schema):
    channel: str
    last4: str


class RiderOut(Schema):
    name: str
    phone: str


class StepOut(Schema):
    key: str = Field(description="placed, paid, packed, out_for_delivery/ready_for_pickup, delivered/collected.")
    state: str = Field(description="done, now or todo.")
    at: datetime | None


class ShopOrderOut(Schema):
    reference: str
    status: str
    fulfilment: str
    created_at: datetime
    paid_at: datetime | None
    items: list[OrderItemOut]
    items_count: int
    subtotal_minor: int
    delivery_fee_minor: int
    total_minor: int
    currency: str
    name: str
    email: str
    phone: str
    address: AddressOut | None
    zone: ZoneOut | None
    pickup_centre: PickupOut | None
    expected_from: date | None
    expected_to: date | None
    pickup_code: str = Field(description="Once it is ready for pickup.")
    held_until: date | None
    receipt_number: str
    payment: ShopPaymentOut | None
    rider: RiderOut | None
    steps: list[StepOut]
    can_cancel: bool
    refund_reason: str
    refunded_at: datetime | None
    expires_at: datetime | None
    hold_active: bool
    access_key: str | None = Field(None, description="Only when the order is made; keep it on the device.")


class OrdersOut(Schema):
    results: list[ShopOrderOut]


class ShopPayIn(Schema):
    return_url: str = Field(..., max_length=500)


class ShopPayOut(Schema):
    reference: str = Field(description="The payment's reference (not the order's).")
    checkout_url: str
    callback_url: str
    amount_minor: int
    currency: str
    access_code: str | None
    expires_at: datetime | None


class StatusOut(Schema):
    reference: str
    state: str = Field(description="PENDING, CONFIRMED, FAILED, EXPIRED, CANCELLED or PAID_NOT_CONFIRMED (sold out).")
    status: str
    reason: str
    amount_minor: int
    currency: str
    expires_at: datetime | None
    hold_active: bool
    receipt_number: str
    payment: ShopPaymentOut | None


# --- Errors ------------------------------------------------------------------------------


def _refused(e: OrderRefused):
    body = {"detail": e.detail or e.code, "code": e.code}
    if e.quote is not None:
        body["quote"] = ShopQuoteOut(**_quote(e.quote)).dict()
    return JsonResponse(body, status=409 if e.code in CONFLICTS else 422)


def _bad(code: str, detail: str):
    return JsonResponse({"detail": detail, "code": code}, status=422)


# --- Builders ------------------------------------------------------------------------------


def _image(asset) -> str | None:
    return (asset.thumbnail or None) if asset else None


def _products():
    return (Product.objects.filter(status=ProductStatus.PUBLISHED, category__is_active=True)
            .select_related("category")
            .prefetch_related(Prefetch("variants", queryset=ProductVariant.objects.filter(is_active=True)),
                              "images__image"))


def _default(p: Product):
    variants = list(p.variants.all())
    in_stock = [v for v in variants if v.stock > 0]
    return (in_stock or variants or [None])[0], variants, bool(in_stock)


def _card(p: Product, **extra) -> dict:
    default, variants, in_stock = _default(p)
    images = list(p.images.all())
    return dict(
        id=p.id, slug=p.slug, title=p.title, category=dict(slug=p.category.slug, name=p.category.name), tone=p.tone,
        image=_image(images[0].image) if images else None, price_minor=default.price_minor if default else 0,
        size=default.label if default else "", default_variant_id=default.id if default else None,
        variants_count=len(variants), in_stock=in_stock, is_fresh=p.is_fresh,
        restock_note="" if in_stock else p.restock_note, popularity=p.popularity, created_at=p.created_at, **extra,
    )


def _detail(p: Product) -> dict:
    _, variants, _ = _default(p)
    return dict(
        _card(p), description=p.description, origin_note=p.origin_note,
        variants=[dict(id=v.id, label=v.label, price_minor=v.price_minor, stock=v.stock, in_stock=v.stock > 0)
                  for v in variants],
        images=[dict(url=i.image.thumbnail, caption=i.caption, alt=i.alt_text) for i in p.images.all()
                if i.image.thumbnail],
    )


def _categories() -> list[dict]:
    rows = (Product.objects.filter(status=ProductStatus.PUBLISHED).values("category_id")
            .annotate(n=Count("id"), fresh=Count("id", filter=Q(is_fresh=True))))
    counts = {r["category_id"]: (r["n"], r["fresh"]) for r in rows}
    return [dict(id=c.id, slug=c.slug, name=c.name, description=c.description, tone=c.tone,
                 products_count=counts[c.id][0], pickup_only=counts[c.id][0] == counts[c.id][1])
            for c in ShopCategory.objects.filter(is_active=True) if counts.get(c.id, (0, 0))[0] > 0]


def filter_products(products, *, category="", q="", sort="popular", price="", in_stock=False, deliverable=False):
    """The shop's filters and sort, over the published catalogue (small), so
    price uses each product's shown size."""
    if category:
        products = products.filter(category__slug=category)
    for word in q.split()[:8]:
        products = products.filter(Q(title__icontains=word) | Q(description__icontains=word)
                                   | Q(category__name__icontains=word))
    bands = {"under_30": lambda p: p < 3000, "30_60": lambda p: 3000 <= p <= 6000, "over_60": lambda p: p > 6000}
    band = bands.get(price)
    rows = []
    for p in products:
        default, _, stocked = _default(p)
        amount = default.price_minor if default else 0
        if (band and not band(amount)) or (in_stock and not stocked) or (deliverable and p.is_fresh):
            continue
        rows.append((p, amount, stocked))
    if sort == "newest":
        rows.sort(key=lambda r: r[0].created_at, reverse=True)
    elif sort == "price_asc":
        rows.sort(key=lambda r: (r[1], r[0].title))
    elif sort == "price_desc":
        rows.sort(key=lambda r: (-r[1], r[0].title))
    else:  # popular: sold-out items stay visible, after those in stock
        rows.sort(key=lambda r: (not r[2], -r[0].popularity, r[0].title))
    return [r[0] for r in rows[:MAX_RESULTS]]


def _zone(z: DeliveryZone | None) -> dict | None:
    return dict(id=z.id, name=z.name, region=z.region, fee_minor=z.fee_minor, min_days=z.min_days,
                max_days=z.max_days) if z else None


def _my_centre_ids(person) -> set:
    if person is None:
        return set()
    return set(CentreAffiliation.objects.filter(person=person, is_primary=True).values_list("centre_id", flat=True))


def _pickup(p: PickupPoint | None, mine: set = frozenset()) -> dict | None:
    if p is None:
        return None
    c = p.centre
    return dict(id=p.id, centre_id=c.id, name=c.name, area=c.city, address=c.address, desk_hours=p.desk_hours,
                ready_date=services.add_working_days(timezone.localdate(), p.ready_days),
                latitude=float(c.latitude) if c.latitude is not None else None,
                longitude=float(c.longitude) if c.longitude is not None else None, is_mine=c.id in mine)


def _quote(q) -> dict:
    return dict(
        lines=[dict(
            variant_id=line.variant_id, product_id=line.variant.product_id if line.variant else None,
            slug=line.variant.product.slug if line.variant else "", title=line.variant.product.title if line.variant else "",
            variant_label=line.variant.label if line.variant else "",
            tone=line.variant.product.tone if line.variant else "GREEN",
            is_fresh=bool(line.variant and line.variant.product.is_fresh), unit_price_minor=line.unit_price_minor,
            quantity=line.quantity, line_total_minor=line.line_total_minor, available=line.available, state=line.state,
        ) for line in q.lines],
        subtotal_minor=q.subtotal_minor, delivery_fee_minor=q.delivery_fee_minor, total_minor=q.total_minor,
        currency=services.CURRENCY, has_fresh=q.has_fresh, fulfilment=q.fulfilment, zone=_zone(q.zone),
        pickup_centre_id=q.pickup_point.id if q.pickup_point else None, problems=q.problems,
    )


STEPS = {
    "DELIVERY": ["placed", "paid", "packed", "out_for_delivery", "delivered"],
    "PICKUP": ["placed", "paid", "packed", "ready_for_pickup", "collected"],
}


def _steps(order: ShopOrder) -> list[dict]:
    """The steps staff mark, each with its time; the first not done is `now`."""
    times = {}
    for event in order.events.all():
        times.setdefault(event.status, event.created_at)
    paid = order.is_paid and order.status not in (S.REFUND_DUE, S.REFUNDED, S.CANCELLED)
    steps, found_now = [], False
    for key in STEPS[order.fulfilment]:
        at = order.created_at if key == "placed" else times.get(key.upper())
        if at is not None and (key == "placed" or order.is_paid):
            state = "done"
        elif not found_now and paid:
            state, found_now = "now", True
        else:
            state = "todo"
        steps.append(dict(key=key, state=state, at=at))
    return steps


def _hold_active(o: ShopOrder) -> bool:
    return o.status == S.PENDING_PAYMENT and o.stock_reserved and bool(o.expires_at and o.expires_at > timezone.now())


def _card_of(o: ShopOrder) -> dict | None:
    if not o.is_paid or o.payment_id is None:
        return None
    card = payments.payment_card(o.payment)
    return dict(channel=card["channel"], last4=card["last4"])


def _order(o: ShopOrder, **extra) -> dict:
    items = list(o.items.all())
    images = {}
    for p in Product.objects.filter(id__in=[i.product_id for i in items if i.product_id]).prefetch_related("images__image"):
        first = next(iter(p.images.all()), None)
        images[p.id] = (p.slug, _image(first.image) if first else None)
    ready = o.status in (S.READY_FOR_PICKUP, S.COLLECTED)
    return dict(
        reference=o.reference, status=o.status, fulfilment=o.fulfilment, created_at=o.created_at, paid_at=o.paid_at,
        items=[dict(title=i.title, variant_label=i.variant_label, quantity=i.quantity,
                    unit_price_minor=i.unit_price_minor, line_total_minor=i.line_total_minor,
                    product_slug=images.get(i.product_id, ("", None))[0], variant_id=i.variant_id, tone=i.tone,
                    is_fresh=i.is_fresh, image=images.get(i.product_id, ("", None))[1]) for i in items],
        items_count=sum(i.quantity for i in items), subtotal_minor=o.subtotal_minor,
        delivery_fee_minor=o.delivery_fee_minor, total_minor=o.total_minor, currency=o.currency, name=o.name,
        email=o.email, phone=o.phone,
        address=dict(region=o.region, area=o.area, address_line=o.address_line, landmark=o.landmark,
                     ghanapost_gps=o.ghanapost_gps) if o.fulfilment == "DELIVERY" else None,
        zone=_zone(o.delivery_zone), pickup_centre=_pickup(o.pickup_point),
        expected_from=o.expected_from, expected_to=o.expected_to, pickup_code=o.pickup_code if ready else "",
        held_until=o.held_until if ready else None, receipt_number=o.payment.reference if o.payment_id else "",
        payment=_card_of(o),
        rider=dict(name=o.rider_name, phone=o.rider_phone) if o.status == S.OUT_FOR_DELIVERY and o.rider_name else None,
        steps=_steps(o), can_cancel=services.can_cancel(o), refund_reason=o.refund_reason, refunded_at=o.refunded_at,
        expires_at=o.expires_at if not o.is_paid else None, hold_active=_hold_active(o), **extra,
    )


def _status(o: ShopOrder) -> dict:
    payment = services.latest_payment(o)
    failed = payment is not None and payment.order.status in ("FAILED", "CANCELLED")
    if o.is_paid and o.status == S.REFUND_DUE and o.refund_reason == "SOLD_OUT":
        state, reason = "PAID_NOT_CONFIRMED", "sold_out"
    elif o.is_paid:
        state, reason = "CONFIRMED", ""
    elif o.status == S.EXPIRED:
        state, reason = "EXPIRED", "expired"
    elif o.status == S.CANCELLED:
        state, reason = "CANCELLED", "cancelled"
    elif failed:
        state, reason = "FAILED", payment.order.status.lower()
    else:
        state, reason = "PENDING", ""
    return dict(reference=o.reference, state=state, status=o.status, reason=reason, amount_minor=o.total_minor,
                currency=o.currency, expires_at=o.expires_at if not o.is_paid else None, hold_active=_hold_active(o),
                receipt_number=o.payment.reference if o.payment_id else "", payment=_card_of(o))


def _orders():
    return (ShopOrder.objects.select_related("pickup_point__centre", "delivery_zone", "payment")
            .prefetch_related("items", "events"))


def _person(request):
    account = signed_in_account(request)
    return account.person if account else None


def _their_emails(person) -> set[str]:
    from apps.people.models import ContactPoint

    return {normalize_email(v) for v in person.contact_points.filter(kind=ContactPoint.Kind.EMAIL)
            .values_list("value", flat=True)} if person else set()


def _owns(request, o: ShopOrder) -> bool:
    person = _person(request)
    if person is not None:
        if o.person_id == person.id:
            return True
        if o.person_id is None and normalize_email(o.email) in _their_emails(person):
            return True
    return services.holds_key(o, request.headers.get("X-Shop-Order-Key", "")[:100])


def _get(request, reference: str) -> ShopOrder:
    o = _orders().filter(reference=reference[:24]).first()
    if o is None or not _owns(request, o):
        raise HttpError(404, "Not found")
    return o


# --- Catalogue -----------------------------------------------------------------------------


@router.get("/home", response=ShopHomeOut, summary="The shop's front: categories, popular, buy again")
def home(request):
    popular = [p for p in filter_products(_products()) if _default(p)[2]][:HOME_POPULAR]
    person = _person(request)
    again, seen = [], set()
    if person is not None:
        items = (ShopOrderItem.objects.filter(order__person=person, order__paid_at__isnull=False,
                                              product__status=ProductStatus.PUBLISHED)
                 .select_related("order").order_by("-order__paid_at")[:40])
        for item in items:
            if item.product_id not in seen:
                seen.add(item.product_id)
                again.append((item.product_id, item.order.paid_at))
            if len(again) == 4:
                break
    by_id = {p.id: p for p in _products().filter(id__in=[pid for pid, _ in again])}
    return dict(categories=_categories(), popular=[_card(p) for p in popular],
                buy_again=[_card(by_id[pid], bought_at=at) for pid, at in again if pid in by_id])


@router.get("/categories", response=list[ShopCategoryOut], auth=None, summary="Categories with products")
def categories(request):
    return _categories()


@router.get("/products", response=ProductsOut, auth=None, summary="Products: filters, sort, search")
def products(request, category: str = "", q: str = "", sort: str = "popular", price: str = "",
             in_stock: bool = False, deliverable: bool = False):
    """`sort`: popular, newest, price_asc, price_desc. `price`: under_30, 30_60, over_60 (cedis)."""
    rows = filter_products(_products(), category=category, q=q[:80], sort=sort if sort in SORTS else "popular",
                           price=price, in_stock=in_stock, deliverable=deliverable)
    return dict(count=len(rows), results=[_card(p) for p in rows])


@router.get("/products/{slug}", response=ProductDetailOut, auth=None, summary="A product")
def product(request, slug: str):
    p = _products().filter(slug=slug).first()
    if p is None:
        raise HttpError(404, "Not found")
    return _detail(p)


# --- Checkout ------------------------------------------------------------------------------


@router.get("/checkout-options", response=ShopOptionsOut, summary="Delivery zones and pickup centres")
def checkout_options(request):
    mine = _my_centre_ids(_person(request))
    points = [_pickup(p, mine) for p in PickupPoint.objects.filter(is_active=True, centre__is_active=True)
              .select_related("centre")]
    points.sort(key=lambda c: not c["is_mine"])
    return dict(zones=[_zone(z) for z in DeliveryZone.objects.filter(is_active=True)], pickup_centres=points,
                hold_minutes=services.HOLD_MINUTES, pickup_hold_days=services.PICKUP_HOLD_DAYS)


@router.post("/quote", response=ShopQuoteOut, auth=None, summary="Price a cart")
def quote(request, body: ShopQuoteIn):
    try:
        q = services.quote([line.dict() for line in body.lines], body.fulfilment, body.region, body.pickup_centre_id)
    except OrderRefused as e:
        return _refused(e)
    return _quote(q)


def _phone(value: str) -> str | None:
    import phonenumbers

    try:
        number = phonenumbers.parse(value, "GH")
    except phonenumbers.NumberParseException:
        return None
    if not phonenumbers.is_valid_number(number):
        return None
    return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)


@router.post("/orders", response={201: ShopOrderOut}, summary="Order the cart")
def create_order(request, body: ShopOrderIn):
    person = _person(request)
    name = body.name.strip() or (person.name if person else "")
    email = body.email.strip() or payments.receipt_email(person)
    try:
        validate_email(email)
    except ValidationError:
        return _bad("bad_email", "Enter an email for the receipt.")
    if len(name) < 2:
        return _bad("bad_name", "Enter your name.")
    phone = _phone(body.phone.strip())
    if not phone:
        return _bad("bad_phone", "Enter a phone number we can call.")
    details = services.Details(name=name, email=email, phone=phone, region=body.region.strip(), area=body.area.strip(),
                               address_line=body.address_line.strip(), landmark=body.landmark.strip(),
                               ghanapost_gps=body.ghanapost_gps.strip().upper())
    if body.fulfilment == "DELIVERY":
        if len(details.area) < 2 or len(details.address_line) < 3:
            return _bad("bad_address", "Enter the area and house and street.")
        if details.ghanapost_gps and not re.fullmatch(r"[A-Z]{2}-?\d{3,4}-?\d{3,4}", details.ghanapost_gps):
            return _bad("bad_gps", "Enter a GhanaPost GPS address like GA-123-4567.")
    try:
        order = services.create_order([line.dict() for line in body.lines], body.fulfilment, details, person=person,
                                      pickup_point_id=body.pickup_centre_id,
                                      expected_total_minor=body.expected_total_minor)
    except OrderRefused as e:
        return _refused(e)
    return Status(201, _order(_orders().get(pk=order.pk), access_key=order.access_key))


@router.get("/orders", response=OrdersOut, summary="My orders")
def my_orders(request):
    """The signed-in person's orders, and any whose key is sent in
    `X-Shop-Order-Keys`. Unpaid ones are left out."""
    services.expire_due_orders()
    person = _person(request)
    q = Q(pk__in=[])
    if person is not None:
        q |= Q(person=person)
        emails = _their_emails(person)
        if emails:
            q |= Q(person__isnull=True, email__in=emails)
    keyed = {}
    for part in request.headers.get("X-Shop-Order-Keys", "")[:4000].split(","):
        ref, _, key = part.strip().partition(":")
        if ref and key:
            keyed[ref.strip()[:24]] = key.strip()[:100]
    rows = [o for o in _orders().filter(q | Q(reference__in=keyed)).exclude(status__in=[S.PENDING_PAYMENT, S.EXPIRED])
            .order_by("-created_at")[:100]
            if (person is not None and (o.person_id == person.id or (o.person_id is None and normalize_email(o.email)
                                                                     in _their_emails(person))))
            or services.holds_key(o, keyed.get(o.reference, ""))]
    return dict(results=[_order(o) for o in rows])


@router.get("/orders/{reference}", response=ShopOrderOut, summary="An order, with its tracking steps")
def get_order(request, reference: str):
    return _order(_get(request, reference))


@router.post("/orders/{reference}/pay", response=ShopPayOut, summary="Open checkout for an order")
def pay(request, reference: str, body: ShopPayIn):
    order = _get(request, reference)
    if not payments.is_allowed_return_url(body.return_url):
        return _bad("refused", "return_url is not one of our sites or apps")
    try:
        payment, checkout = services.start_payment(order, body.return_url)
    except OrderRefused as e:
        return _refused(e)
    except payments.CheckoutRefused as e:
        return _bad("refused", str(e))
    except PaymentUnavailable as e:
        raise HttpError(503, str(e)) from None
    order.refresh_from_db()
    return dict(reference=payment.reference, checkout_url=checkout.url, callback_url=body.return_url,
                amount_minor=payment.amount_minor, currency=payment.currency,
                access_code=checkout.extra.get("access_code"), expires_at=order.expires_at)


@router.post("/orders/{reference}/verify", response=StatusOut, summary="Check the order's payment")
def verify(request, reference: str):
    """Asks the provider about the latest attempt and confirms it exactly as
    the webhook does. Poll while processing."""
    order = services.refresh(_get(request, reference))
    return _status(_orders().get(pk=order.pk))


@router.post("/orders/{reference}/cancel", response=ShopOrderOut, summary="Cancel before packing")
def cancel(request, reference: str):
    """A paid order cancelled is refunded in full by the shop."""
    try:
        order = services.cancel_by_customer(_get(request, reference))
    except OrderRefused as e:
        return _refused(e)
    return _order(_orders().get(pk=order.pk))
