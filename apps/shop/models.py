"""
JCF Organic: what the Aburi farm grows and makes, sold in the app.

- Prices are ours. The app keeps its cart on the device; every quote and
  every order is priced here from `product_variant.price_minor`.
- Fresh produce is pickup only. Delivery fees come from the zone of the
  address's region.
- Stock is held when the order is made and given back if it is not paid
  within the hold. Paid after the hold ran out and the stock had gone: the
  order is REFUND_DUE for the shop manager.
- Money moves only through apps/payments: each attempt to pay is a payment
  order (purpose SHOP), linked here by `shop_order_payment`. A shop purchase
  is never a gift.
- Tracking is the steps staff mark (`shop_order_event`), with times.

Amounts are whole minor units (pesewas).
"""

from django.db import models
from django.db.models import Q

from apps.community.models import Centre
from apps.core.models import Model, one_of
from apps.identity.models import Account
from apps.media.models import MediaAsset
from apps.payments.models import Currency, Order
from apps.people.models import Person


class Tone(models.TextChoices):
    """The tint of a tile until photos arrive."""

    FRESH = "FRESH", "Fresh green"
    HONEY = "HONEY", "Honey"
    GREEN = "GREEN", "Leaf green"
    LIME = "LIME", "Lime"
    GRAIN = "GRAIN", "Grain"
    SHEA = "SHEA", "Shea"
    ROSE = "ROSE", "Rose"
    GIFT = "GIFT", "Gift purple"


class ProductStatus(models.TextChoices):
    DRAFT = "DRAFT", "Draft"
    PUBLISHED = "PUBLISHED", "On sale"
    ARCHIVED = "ARCHIVED", "No longer sold"


class ShopCategory(Model):
    name = models.CharField(max_length=120)
    slug = models.SlugField(max_length=120, unique=True)
    description = models.CharField(max_length=255, blank=True)
    tone = models.CharField(max_length=10, choices=Tone.choices, default=Tone.GREEN)
    position = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "shop_category"
        ordering = ["position", "name"]
        constraints = [one_of("tone", Tone, table="shop_category")]

    def __str__(self) -> str:
        return self.name


class Product(Model):
    Status = ProductStatus

    category = models.ForeignKey(ShopCategory, on_delete=models.PROTECT, related_name="products")
    title = models.CharField(max_length=160)
    slug = models.SlugField(max_length=160, unique=True)
    description = models.TextField(blank=True)
    origin_note = models.CharField(max_length=160, blank=True, help_text="e.g. “Aburi farm · harvested November”.")
    tone = models.CharField(max_length=10, choices=Tone.choices, default=Tone.GREEN)
    is_fresh = models.BooleanField(default=False, help_text="Fresh produce: pickup only, so it arrives fresh.")
    status = models.CharField(max_length=10, choices=ProductStatus.choices, default=ProductStatus.DRAFT)
    restock_note = models.CharField(max_length=80, blank=True, help_text="Shown when sold out, e.g. “back in January”.")
    popularity = models.PositiveIntegerField(default=0, help_text="Higher shows first. Paid orders add to it.")

    class Meta:
        db_table = "product"
        ordering = ["-popularity", "title"]
        constraints = [
            one_of("tone", Tone, table="product"),
            one_of("status", ProductStatus, table="product"),
        ]

    def __str__(self) -> str:
        return self.title


class ProductImage(Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="images")
    image = models.ForeignKey(MediaAsset, on_delete=models.PROTECT, related_name="+")
    caption = models.CharField(max_length=200, blank=True)
    alt_text = models.CharField(max_length=200, blank=True)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "product_image"
        ordering = ["position", "created_at"]


class ProductVariant(Model):
    """A size or pack (250 g / 500 g) with its own price and stock. `stock` is
    what can still be sold: held stock is already taken off."""

    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="variants")
    label = models.CharField(max_length=60, help_text="e.g. “500 g”, “Tray of 30”.")
    price_minor = models.PositiveBigIntegerField()
    stock = models.PositiveIntegerField(default=0)
    sku = models.CharField(max_length=40, blank=True)
    position = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "product_variant"
        ordering = ["position", "price_minor", "created_at"]
        constraints = [models.CheckConstraint(condition=Q(price_minor__gt=0), name="product_variant_price_positive")]

    def __str__(self) -> str:
        return f"{self.product.title}, {self.label}"


class DeliveryZone(Model):
    """Where the shop delivers, by region, and what it costs."""

    name = models.CharField(max_length=80, help_text="e.g. “Accra and Tema”.")
    region = models.CharField(max_length=80, unique=True, help_text="e.g. “Greater Accra”.")
    fee_minor = models.PositiveBigIntegerField()
    min_days = models.PositiveSmallIntegerField(default=2, help_text="Working days, at the soonest.")
    max_days = models.PositiveSmallIntegerField(default=3, help_text="Working days, at the latest.")
    position = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "delivery_zone"
        ordering = ["position", "fee_minor", "name"]

    def __str__(self) -> str:
        return self.name


class PickupPoint(Model):
    """A centre whose desk hands out orders. Pickup is free."""

    centre = models.OneToOneField(Centre, on_delete=models.CASCADE, related_name="shop_pickup")
    desk_hours = models.CharField(max_length=80, help_text="e.g. “Mon–Sat, 9 AM – 5 PM”.")
    ready_days = models.PositiveSmallIntegerField(default=1, help_text="Working days after payment until it is ready.")
    position = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "pickup_point"
        ordering = ["position"]

    def __str__(self) -> str:
        return self.centre.name


class Fulfilment(models.TextChoices):
    DELIVERY = "DELIVERY", "Delivery"
    PICKUP = "PICKUP", "Centre pickup"


class ShopOrderStatus(models.TextChoices):
    PENDING_PAYMENT = "PENDING_PAYMENT", "Waiting for payment"
    PAID = "PAID", "Paid"
    PACKED = "PACKED", "Packed"
    READY_FOR_PICKUP = "READY_FOR_PICKUP", "Ready for pickup"
    OUT_FOR_DELIVERY = "OUT_FOR_DELIVERY", "Out for delivery"
    DELIVERED = "DELIVERED", "Delivered"
    COLLECTED = "COLLECTED", "Collected"
    EXPIRED = "EXPIRED", "Payment window ran out"
    CANCELLED = "CANCELLED", "Cancelled"
    REFUND_DUE = "REFUND_DUE", "Refund due"
    REFUNDED = "REFUNDED", "Refunded"


class RefundReason(models.TextChoices):
    SOLD_OUT = "SOLD_OUT", "Sold out after payment"
    CANCELLED = "CANCELLED", "Cancelled after payment"
    RETURN = "RETURN", "Returned or not delivered"


class ShopOrder(Model):
    Status = ShopOrderStatus
    Fulfilment = Fulfilment

    reference = models.CharField(max_length=24, unique=True)
    person = models.ForeignKey(Person, on_delete=models.SET_NULL, null=True, blank=True, related_name="shop_orders")
    name = models.CharField(max_length=120)
    email = models.CharField(max_length=254)
    phone = models.CharField(max_length=40)
    # A guest's key to their own order: only its SHA-256; the key itself is
    # handed once to the device that made the order.
    access_key_hash = models.CharField(max_length=64)

    fulfilment = models.CharField(max_length=10, choices=Fulfilment.choices)
    pickup_point = models.ForeignKey(PickupPoint, on_delete=models.PROTECT, null=True, blank=True, related_name="orders")
    delivery_zone = models.ForeignKey(DeliveryZone, on_delete=models.PROTECT, null=True, blank=True, related_name="orders")
    region = models.CharField(max_length=80, blank=True)
    area = models.CharField(max_length=120, blank=True)
    address_line = models.CharField(max_length=200, blank=True)
    landmark = models.CharField(max_length=200, blank=True)
    ghanapost_gps = models.CharField(max_length=20, blank=True)

    currency = models.CharField(max_length=3, choices=Currency.choices, default=Currency.GHS)
    subtotal_minor = models.PositiveBigIntegerField()
    delivery_fee_minor = models.PositiveBigIntegerField(default=0)
    total_minor = models.PositiveBigIntegerField()

    status = models.CharField(max_length=20, choices=ShopOrderStatus.choices, default=ShopOrderStatus.PENDING_PAYMENT)
    expires_at = models.DateTimeField(null=True, blank=True, help_text="When unpaid stock is given back.")
    stock_reserved = models.BooleanField(default=False)
    expected_from = models.DateField(null=True, blank=True)
    expected_to = models.DateField(null=True, blank=True)
    pickup_code = models.CharField(max_length=4, blank=True)
    held_until = models.DateField(null=True, blank=True)

    paid_at = models.DateTimeField(null=True, blank=True)
    payment = models.ForeignKey(Order, on_delete=models.PROTECT, null=True, blank=True, related_name="+",
                                help_text="The payment order that paid it.")
    rider_name = models.CharField(max_length=80, blank=True)
    rider_phone = models.CharField(max_length=40, blank=True)
    refund_reason = models.CharField(max_length=10, choices=RefundReason.choices, blank=True)
    refund_note = models.CharField(max_length=255, blank=True)
    refunded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "shop_order"
        ordering = ["-created_at"]
        constraints = [
            one_of("fulfilment", Fulfilment, table="shop_order"),
            one_of("status", ShopOrderStatus, table="shop_order"),
            one_of("currency", Currency, table="shop_order"),
            one_of("refund_reason", RefundReason, table="shop_order", blank=True),
            models.CheckConstraint(condition=Q(total_minor__gt=0), name="shop_order_total_positive"),
        ]
        indexes = [models.Index(fields=["status", "expires_at"], name="shop_order_by_status_expiry")]

    def __str__(self) -> str:
        return self.reference

    @property
    def is_paid(self) -> bool:
        return self.paid_at is not None


class ShopOrderItem(Model):
    """A line as it was sold: title, size and price are copied, so a later
    change never rewrites a receipt."""

    order = models.ForeignKey(ShopOrder, on_delete=models.CASCADE, related_name="items")
    product = models.ForeignKey(Product, on_delete=models.SET_NULL, null=True, blank=True, related_name="order_items")
    variant = models.ForeignKey(ProductVariant, on_delete=models.SET_NULL, null=True, blank=True, related_name="order_items")
    title = models.CharField(max_length=160)
    variant_label = models.CharField(max_length=60, blank=True)
    unit_price_minor = models.PositiveBigIntegerField()
    quantity = models.PositiveIntegerField()
    line_total_minor = models.PositiveBigIntegerField()
    is_fresh = models.BooleanField(default=False)
    tone = models.CharField(max_length=10, default=Tone.GREEN)

    class Meta:
        db_table = "shop_order_item"
        ordering = ["created_at"]


class ShopPaymentStatus(models.TextChoices):
    STARTED = "STARTED", "Started"
    PAID = "PAID", "Paid this order"
    DUPLICATE = "DUPLICATE", "Paid twice: refund due"


class ShopOrderPayment(Model):
    """One attempt to pay: a payment order of purpose SHOP."""

    Status = ShopPaymentStatus

    shop_order = models.ForeignKey(ShopOrder, on_delete=models.CASCADE, related_name="payments")
    order = models.OneToOneField(Order, on_delete=models.PROTECT, related_name="shop_payment")
    status = models.CharField(max_length=10, choices=ShopPaymentStatus.choices, default=ShopPaymentStatus.STARTED)

    class Meta:
        db_table = "shop_order_payment"
        ordering = ["-created_at"]
        constraints = [one_of("status", ShopPaymentStatus, table="shop_order_payment")]


class ShopOrderEvent(Model):
    """The order's history: each status, when and who (staff, or a label:
    Customer, Payment, System)."""

    order = models.ForeignKey(ShopOrder, on_delete=models.CASCADE, related_name="events")
    status = models.CharField(max_length=20, choices=ShopOrderStatus.choices)
    note = models.CharField(max_length=255, blank=True)
    by = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    by_label = models.CharField(max_length=40, blank=True)

    class Meta:
        db_table = "shop_order_event"
        ordering = ["created_at", "id"]
