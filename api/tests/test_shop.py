"""The shop as the app uses it, and the shop manager's side. Prices and stock
are ours; money only moves through apps/payments (the fake provider)."""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.community.models import Centre
from apps.identity.models import Account
from apps.media.models import MediaAsset
from apps.payments.models import Order, Refund
from apps.payments.tests.fakes import paystack, stripe  # noqa: F401  (fixtures)
from apps.shop import services
from apps.shop.models import (
    DeliveryZone, PickupPoint, Product, ProductImage, ProductVariant, ShopCategory, ShopOrder,
)
from apps.staff.models import AuditLog

from .test_signup_and_me import sign_up
from .test_staff import h, staff  # noqa: F401 (fixture)

pytestmark = pytest.mark.django_db
URL = "/v1/shop"
JSON = {"content_type": "application/json"}
APP = "jiva://payments/return"
_emails = iter(f"buyer{n}@example.com" for n in range(1000, 2000))


@pytest.fixture
def member(client, sms_outbox):
    email = next(_emails)
    token = sign_up(client, sms_outbox, email=email, given_name="Ama")
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}, Account.objects.get(person__contact_points__value=email)


@pytest.fixture
def farm():
    honey = ShopCategory.objects.create(name="Honey", slug="honey", tone="HONEY")
    fresh = ShopCategory.objects.create(name="Fresh", slug="fresh", tone="FRESH")
    jar = Product.objects.create(category=honey, title="Wildflower honey", slug="honey", status="PUBLISHED",
                                 popularity=5)
    small = ProductVariant.objects.create(product=jar, label="250 g", price_minor=2_500, stock=3)
    big = ProductVariant.objects.create(product=jar, label="500 g", price_minor=4_500, stock=0, position=1)
    ProductImage.objects.create(product=jar, image=MediaAsset.objects.create(
        kind="IMAGE", provider="R2", storage_key="h", title="h", thumbnail="https://x.test/h.jpg"))
    eggs = Product.objects.create(category=fresh, title="Eggs", slug="eggs", status="PUBLISHED", is_fresh=True)
    tray = ProductVariant.objects.create(product=eggs, label="Tray of 30", price_minor=6_500, stock=10)
    Product.objects.create(category=honey, title="Hidden", slug="hidden")  # a draft
    zone = DeliveryZone.objects.create(name="Accra and Tema", region="Greater Accra", fee_minor=2_500)
    desk = PickupPoint.objects.create(centre=Centre.objects.create(name="Accra Centre", slug="accra", city="Accra"),
                                      desk_hours="Mon–Sat")
    return dict(small=small, big=big, tray=tray, zone=zone, desk=desk, jar=jar)


def post(client, path, body=None, headers=None):
    return client.post(f"{URL}{path}", body or {}, **JSON, **(headers or {}))


def line(variant, quantity=1):
    return {"variant_id": str(variant.id), "quantity": quantity}


def order_body(farm, **more):
    return {"lines": [line(farm["small"], 2)], "fulfilment": "DELIVERY", "region": "Greater Accra",
            "name": "Kofi Asante", "email": "kofi@example.com", "phone": "0244000000", "area": "Osu",
            "address_line": "12 Oxford Street", **more}


def test_browsing(client, farm):
    home = client.get(f"{URL}/home").json()
    assert [c["slug"] for c in home["categories"]] == ["fresh", "honey"] and home["buy_again"] == []
    assert home["categories"][0]["pickup_only"] and not home["categories"][1]["pickup_only"]
    honey = next(p for p in home["popular"] if p["slug"] == "honey")
    assert (honey["price_minor"], honey["size"], honey["image"]) == (2_500, "250 g", "https://x.test/h.jpg")
    assert [p["slug"] for p in client.get(f"{URL}/products?sort=price_desc").json()["results"]] == ["eggs", "honey"]
    assert [p["slug"] for p in client.get(f"{URL}/products?deliverable=true").json()["results"]] == ["honey"]
    assert client.get(f"{URL}/products?q=wildflower").json()["count"] == 1
    detail = client.get(f"{URL}/products/honey").json()
    assert [(v["label"], v["in_stock"]) for v in detail["variants"]] == [("250 g", True), ("500 g", False)]
    assert client.get(f"{URL}/products/hidden").status_code == 404
    options = client.get(f"{URL}/checkout-options").json()
    assert options["zones"][0]["fee_minor"] == 2_500 and options["pickup_centres"][0]["name"] == "Accra Centre"


def test_quotes_are_priced_here(client, farm):
    q = post(client, "/quote", {"lines": [line(farm["small"], 2), line(farm["big"])], "fulfilment": "DELIVERY",
                                "region": "Greater Accra"}).json()
    assert [(l["state"], l["line_total_minor"]) for l in q["lines"]] == [("OK", 5_000), ("UNAVAILABLE", 0)]
    assert (q["subtotal_minor"], q["delivery_fee_minor"], q["total_minor"]) == (5_000, 2_500, 7_500)
    assert q["problems"] == ["OUT_OF_STOCK"]
    fresh = post(client, "/quote", {"lines": [line(farm["tray"])], "fulfilment": "DELIVERY"}).json()
    assert "FRESH_PICKUP_ONLY" in fresh["problems"]
    assert post(client, "/quote", {"lines": []}).json()["code"] == "empty_cart"


def test_a_guest_order_end_to_end(client, paystack, farm):
    r = post(client, "/orders", order_body(farm, expected_total_minor=7_500))
    assert r.status_code == 201, r.content
    order = r.json()
    key, reference = order["access_key"], order["reference"]
    assert key and order["total_minor"] == 7_500 and order["status"] == "PENDING_PAYMENT"
    farm["small"].refresh_from_db()
    assert farm["small"].stock == 1  # held
    assert client.get(f"{URL}/orders/{reference}").status_code == 404  # without the key
    mine = {"HTTP_X_SHOP_ORDER_KEY": key}
    assert client.get(f"{URL}/orders/{reference}", **mine).json()["access_key"] is None

    pay = post(client, f"/orders/{reference}/pay", {"return_url": APP}, mine).json()
    payment = Order.objects.get(reference=pay["reference"])
    assert (payment.purpose, payment.amount_minor, pay["amount_minor"]) == ("SHOP", 7_500, 7_500)
    assert post(client, f"/orders/{reference}/verify", headers=mine).json()["state"] == "PENDING"
    paystack.paid(payment)
    status = post(client, f"/orders/{reference}/verify", headers=mine).json()
    assert (status["state"], status["status"], status["receipt_number"]) == ("CONFIRMED", "PAID", pay["reference"])
    detail = client.get(f"{URL}/orders/{reference}", **mine).json()
    assert [s["state"] for s in detail["steps"]] == ["done", "done", "now", "todo", "todo"]
    assert detail["expected_from"] and detail["can_cancel"]
    listed = client.get(f"{URL}/orders", HTTP_X_SHOP_ORDER_KEYS=f"{reference}:{key},SHOP-X:nope").json()["results"]
    assert [o["reference"] for o in listed] == [reference]
    assert client.get(f"{URL}/orders", HTTP_X_SHOP_ORDER_KEYS=f"{reference}:wrong").json()["results"] == []
    farm["jar"].refresh_from_db()
    assert farm["jar"].popularity == 7


def test_price_changes_and_stock_are_checked_when_ordering(client, paystack, farm):
    r = post(client, "/orders", order_body(farm, expected_total_minor=1))
    assert (r.status_code, r.json()["code"], r.json()["quote"]["total_minor"]) == (409, "price_changed", 7_500)
    r = post(client, "/orders", order_body(farm, lines=[line(farm["small"], 4)]))
    assert (r.status_code, r.json()["code"]) == (409, "out_of_stock")
    assert post(client, "/orders", order_body(farm, phone="12")).json()["code"] == "bad_phone"
    r = post(client, "/orders", order_body(farm, lines=[line(farm["tray"])]))
    assert r.json()["code"] == "fresh_pickup_only"
    pickup = post(client, "/orders", order_body(farm, lines=[line(farm["tray"])], fulfilment="PICKUP",
                                                pickup_centre_id=str(farm["desk"].id)))
    assert pickup.status_code == 201 and pickup.json()["pickup_centre"]["name"] == "Accra Centre"


def test_an_expired_hold_gives_stock_back_and_late_money_is_a_refund_due(client, paystack, farm):
    order = post(client, "/orders", order_body(farm, lines=[line(farm["small"], 3)])).json()
    mine = {"HTTP_X_SHOP_ORDER_KEY": order["access_key"]}
    pay = post(client, f"/orders/{order['reference']}/pay", {"return_url": APP}, mine).json()
    ShopOrder.objects.filter(reference=order["reference"]).update(expires_at=timezone.now() - timedelta(minutes=1))
    services.expire_due_orders()
    farm["small"].refresh_from_db()
    assert farm["small"].stock == 3
    ProductVariant.objects.filter(pk=farm["small"].pk).update(stock=0)  # someone else bought it
    paystack.paid(Order.objects.get(reference=pay["reference"]))
    status = post(client, f"/orders/{order['reference']}/verify", headers=mine).json()
    assert (status["state"], status["status"]) == ("PAID_NOT_CONFIRMED", "REFUND_DUE")
    assert post(client, f"/orders/{order['reference']}/pay", {"return_url": APP}, mine).json()["code"] == "confirmed"


def test_a_member_sees_their_orders_and_buys_again(client, paystack, farm, member):
    headers, account = member
    order = post(client, "/orders", order_body(farm, name="", email=""), headers).json()
    assert order["name"] == "Ama Mensah" and order["email"] == account.person.contact_points.get().value
    pay = post(client, f"/orders/{order['reference']}/pay", {"return_url": APP}, headers).json()
    paystack.paid(Order.objects.get(reference=pay["reference"]))
    post(client, f"/orders/{order['reference']}/verify", headers=headers)
    assert [o["reference"] for o in client.get(f"{URL}/orders", **headers).json()["results"]] == [order["reference"]]
    assert [p["slug"] for p in client.get(f"{URL}/home", **headers).json()["buy_again"]] == ["honey"]
    cancelled = post(client, f"/orders/{order['reference']}/cancel", headers=headers).json()
    assert (cancelled["status"], cancelled["refund_reason"]) == ("REFUND_DUE", "CANCELLED")


# --- Staff ---------------------------------------------------------------------------------


def test_the_shop_manager_runs_orders_and_records_refunds(client, staff, paystack, farm):  # noqa: F811
    office = h(staff("ADMINISTRATOR"))
    r = client.patch(f"/v1/staff/product-variants/{farm['big'].id}", {"stock": 12}, **JSON, **office)
    assert r.status_code == 200 and r.json()["stock"] == 12
    assert AuditLog.objects.filter(action="product_variant.update").count() == 1

    order = post(client, "/orders", order_body(farm, lines=[line(farm["tray"])], fulfilment="PICKUP",
                                               pickup_centre_id=str(farm["desk"].id))).json()
    mine = {"HTTP_X_SHOP_ORDER_KEY": order["access_key"]}
    pay = post(client, f"/orders/{order['reference']}/pay", {"return_url": APP}, mine).json()
    paystack.paid(Order.objects.get(reference=pay["reference"]))
    post(client, f"/orders/{order['reference']}/verify", headers=mine)
    row = client.get("/v1/staff/shop-orders?status=PAID", **office).json()["items"][0]

    def step(status, **more):
        return client.post(f"/v1/staff/shop-orders/{row['id']}/status", {"status": status, **more}, **JSON, **office)

    assert step("DELIVERED").status_code == 409  # not a pickup step, and not next
    assert step("PACKED").json()["next"] == ["READY_FOR_PICKUP", "REFUND_DUE"]
    ready = step("READY_FOR_PICKUP").json()
    code = ready["pickup_code"]
    assert client.get(f"{URL}/orders/{order['reference']}", **mine).json()["pickup_code"] == code
    assert step("COLLECTED", pickup_code="0000" if code != "0000" else "1111").status_code == 409
    assert step("COLLECTED", pickup_code=code).json()["status"] == "COLLECTED"
    assert step("REFUND_DUE", note="Eggs were broken").json()["refund_reason"] == "RETURN"
    refunded = client.post(f"/v1/staff/shop-orders/{row['id']}/refund", {"provider_ref": "RF-1"}, **JSON, **office)
    assert refunded.json()["status"] == "REFUNDED"
    payment = Order.objects.get(reference=pay["reference"])
    assert payment.status == "REFUNDED" and Refund.objects.get().amount_minor == 6_500
    assert AuditLog.objects.filter(action__startswith="shop_order.").count() == 5
    media = h(staff("MEDIA_OPERATIONS"))
    assert client.get("/v1/staff/shop-orders", **media).status_code == 403
