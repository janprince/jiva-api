"""The payments API as the app, the websites and the staff portal use it."""

import json
import time

import pytest

from apps.content.models import Campaign
from apps.identity.models import Account
from apps.memberships.models import Membership
from apps.payments.models import Order, Price, Transaction, WebhookEvent
from apps.payments.tests.fakes import paystack, stripe  # noqa: F401  (fixtures)
from apps.staff.models import AuditLog, Role, RoleAssignment

from .test_signup_and_me import sign_up

pytestmark = pytest.mark.django_db
URL = "/v1/payments"
JSON = {"content_type": "application/json"}
RETURN = "https://drbaffourjan.com/inner-space/welcome"
_emails = iter(f"payer{n}@example.com" for n in range(1000, 2000))


@pytest.fixture
def member(client, sms_outbox):
    """A signed-in person's headers (and their account under "account")."""
    email = next(_emails)
    token = sign_up(client, sms_outbox, email=email, given_name="Ama")
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}, Account.objects.get(person__contact_points__value=email)


def checkout(client, body, headers=None):
    return client.post(f"{URL}/checkout", {"return_url": RETURN, "currency": "GHS", **body}, **JSON, **(headers or {}))


def test_prices_are_public(client):
    prices = client.get(f"{URL}/prices?program=INNER_SPACE").json()
    assert {(p["currency"], p["amount_minor"], p["level"], p["program"]) for p in prices} == {
        ("GHS", 300_000, "ADVANCED", "INNER_SPACE"), ("USD", 25_000, "ADVANCED", "INNER_SPACE")}


def test_buying_inner_space_end_to_end(client, paystack, member):
    headers, account = member
    assert checkout(client, {"purpose": "MEMBERSHIP", "program": "INNER_SPACE"}).status_code == 422  # guests can't

    r = checkout(client, {"purpose": "MEMBERSHIP", "program": "INNER_SPACE", "amount_minor": 1}, headers)
    assert r.status_code == 201, r.content
    body = r.json()
    assert body["amount_minor"] == 300_000  # the price list, not the request
    assert body["checkout_url"].startswith("https://checkout.paystack.com/")
    assert body["paystack"] == {"access_code": f"ac_{body['reference'].lower()}", "public_key": "pk_test_fake"}

    reference = body["reference"]
    assert client.post(f"{URL}/orders/{reference}/verify").json()["status"] == "PENDING"
    paystack.paid(Order.objects.get(reference=reference))
    assert client.post(f"{URL}/orders/{reference}/verify").json()["status"] == "PAID"

    m = Membership.objects.get(person=account.person, program__code="INNER_SPACE")
    assert (m.status, m.level) == ("ACTIVE", "ADVANCED")
    assert client.get("/v1/me", **headers).json()  # still signed in, nothing else changed
    mine = client.get(f"{URL}/me/orders", **headers).json()
    assert [(o["reference"], o["status"]) for o in mine] == [(reference, "PAID")]

    again = checkout(client, {"purpose": "MEMBERSHIP", "program": "INNER_SPACE"}, headers)
    assert again.status_code == 422 and "lifetime" in again.json()["detail"]


def test_order_status_shows_nothing_personal(client, paystack):
    r = checkout(client, {"purpose": "DONATION", "amount_minor": 5_000,
                          "donor": {"name": "Kofi", "email": "kofi@example.com", "phone": "+233244000000"}})
    status = client.get(f"{URL}/orders/{r.json()['reference']}").json()
    text = json.dumps(status).lower()
    assert "kofi" not in text and "244000000" not in text
    assert client.get(f"{URL}/orders/JIVA-NOPE").status_code == 404


def test_checkout_refuses_bad_requests(client, paystack):
    assert checkout(client, {"purpose": "DONATION", "amount_minor": 5_000, "return_url": "https://evil.example/"}).status_code == 422
    assert checkout(client, {"purpose": "EVENT", "amount_minor": 5_000}).status_code == 422
    assert checkout(client, {"purpose": "DONATION", "amount_minor": 5}).status_code == 422
    assert checkout(client, {"purpose": "DONATION", "amount_minor": 5_000, "currency": "EUR"}).status_code == 422
    r = checkout(client, {"purpose": "DONATION", "amount_minor": 5_000, "currency": "USD"})
    assert r.status_code == 503  # Stripe not set up in this test
    assert not Order.objects.filter(currency="USD").exists()


def test_paystack_webhook_confirms_once(client, paystack):
    r = checkout(client, {"purpose": "OFFERING", "amount_minor": 20_000})
    order = Order.objects.get(reference=r.json()["reference"])
    data = paystack.paid(order)
    assert paystack.webhook(client, data).status_code == 200
    assert paystack.webhook(client, data).status_code == 200  # Paystack retries
    assert Order.objects.get(pk=order.pk).status == "PAID"
    assert Transaction.objects.count() == 1 and WebhookEvent.objects.count() == 1
    # The return trip afterwards finds it already paid.
    assert client.post(f"{URL}/orders/{order.reference}/verify").json()["status"] == "PAID"


def test_unsigned_webhooks_are_refused(client, paystack, stripe):
    data = {"id": 1, "reference": "JIVA-X", "status": "success", "amount": 1, "currency": "GHS"}
    assert paystack.webhook(client, data, key="someone-else").status_code == 400
    session = {"id": "cs_test_x", "payment_status": "paid", "client_reference_id": "JIVA-X"}
    assert stripe.webhook(client, session, secret="whsec_wrong").status_code == 400
    assert stripe.webhook(client, session, at=time.time() - 3600).status_code == 400  # replayed
    assert not WebhookEvent.objects.exists()


def test_stripe_end_to_end_with_webhook(client, stripe, member):
    headers, account = member
    r = checkout(client, {"purpose": "MEMBERSHIP", "program": "INNER_SPACE", "currency": "USD"}, headers)
    assert r.status_code == 201 and r.json()["paystack"] is None
    order = Order.objects.get(reference=r.json()["reference"])
    session = stripe.paid(order)
    assert stripe.webhook(client, session).status_code == 200
    assert Order.objects.get(pk=order.pk).status == "PAID"
    assert Membership.objects.get(person=account.person).source == "STRIPE"


def test_an_expired_stripe_checkout_cancels_the_order(client, stripe):
    r = checkout(client, {"purpose": "DONATION", "amount_minor": 1_000, "currency": "USD"})
    order = Order.objects.get(reference=r.json()["reference"])
    session = stripe.sessions[order.provider_checkout_id] | {"status": "expired"}
    stripe.webhook(client, session, type="checkout.session.expired")
    assert Order.objects.get(pk=order.pk).status == "CANCELLED"


def test_campaigns_show_what_was_raised(client, paystack):
    Campaign.objects.create(slug="water", title="Water", status="ACTIVE", goal_amount_minor=1_000_000)
    r = checkout(client, {"purpose": "DONATION", "amount_minor": 25_000, "campaign": "water"})
    paystack.paid(Order.objects.get(reference=r.json()["reference"]))
    client.post(f"{URL}/orders/{r.json()['reference']}/verify")
    campaign = client.get("/v1/campaigns/water").json()
    assert (campaign["raised_minor"], campaign["gift_count"]) == (25_000, 1)
    assert client.get("/v1/campaigns").json()[0]["raised_minor"] == 25_000


# --- Staff --------------------------------------------------------------------------------


@pytest.fixture
def admin(client, sms_outbox):
    def make(role="ADMINISTRATOR"):
        email = next(_emails)
        token = sign_up(client, sms_outbox, email=email, given_name="Esi")
        account = Account.objects.get(person__contact_points__value=email)
        RoleAssignment.objects.create(account=account, role=Role.objects.get(code=role))
        return {"HTTP_AUTHORIZATION": f"Bearer {token}"}
    return make


def test_staff_payments_need_the_payments_permission(client, admin):
    assert client.get("/v1/staff/orders", **admin("SECRETARY")).status_code == 403
    assert client.get("/v1/staff/orders", **admin("ADMINISTRATOR")).status_code == 200


def test_staff_record_an_office_payment_and_a_refund(client, admin, member):
    staff = admin()
    _, account = member
    price = Price.objects.get(currency="GHS")
    r = client.post("/v1/staff/payments", {
        "purpose": "MEMBERSHIP", "provider": "MOMO", "amount_minor": 300_000, "person_id": str(account.person.id),
        "price_id": str(price.id), "receipt_number": "MOMO-123",
    }, **JSON, **staff)
    assert r.status_code == 201, r.content
    order = r.json()
    assert order["status"] == "PAID" and order["transactions"][0]["provider_ref"] == "MOMO-123"
    assert Membership.objects.get(person=account.person).source == "OFFICE"

    txn_id = order["transactions"][0]["id"]
    refund = client.post(f"/v1/staff/transactions/{txn_id}/refunds", {"amount_minor": 300_001, "reason": "x"}, **JSON, **staff)
    assert refund.status_code == 409
    refund = client.post(f"/v1/staff/transactions/{txn_id}/refunds", {"amount_minor": 300_000, "reason": "Paid twice"},
                         **JSON, **staff)
    assert refund.status_code == 201
    detail = client.get(f"/v1/staff/orders/{order['id']}", **staff).json()
    assert detail["status"] == "REFUNDED" and detail["transactions"][0]["refunds"][0]["reason"] == "Paid twice"
    assert {a.action for a in AuditLog.objects.all()} >= {"order.record_payment", "refund.create"}

    found = client.get("/v1/staff/orders?q=MOMO-123", **staff).json()
    assert found["total"] == 1 and found["items"][0]["person_name"] == "Ama Mensah"


def test_staff_check_a_waiting_order_and_see_failed_webhooks(client, admin, paystack):
    staff = admin()
    r = checkout(client, {"purpose": "DONATION", "amount_minor": 5_000})
    order = Order.objects.get(reference=r.json()["reference"])
    check = f"/v1/staff/orders/{order.id}/check"
    assert client.post(check, **staff).json()["status"] == "PENDING"  # not paid yet
    paystack.down = True  # silence is not "not paid"
    silent = client.post(check, **staff)
    assert silent.status_code == 503 and "could not be asked" in silent.json()["detail"]
    paystack.down = False
    paystack.paid(order)
    assert client.post(check, **staff).json()["status"] == "PAID"

    paystack.webhook(client, paystack.paid(order, amount=1) | {"id": 99})
    failed = client.get("/v1/staff/webhook-events?failed=true", **staff).json()
    assert failed["total"] == 1 and "expected GHS 50.00" in failed["items"][0]["error"]


def test_staff_edit_prices(client, admin):
    staff = admin()
    gh = Price.objects.get(currency="GHS")
    r = client.post("/v1/staff/prices", {"program_id": str(gh.program_id), "label": "x", "currency": "GHS",
                                          "amount_minor": 1, "recipient": "DR_JAN"}, **JSON, **staff)
    assert r.status_code == 422  # one active price per currency
    assert client.patch(f"/v1/staff/prices/{gh.id}", {"amount_minor": 350_000}, **JSON, **staff).status_code == 200
    prices = {p["currency"]: p["amount_minor"] for p in client.get(f"{URL}/prices").json()}
    assert prices == {"GHS": 350_000, "USD": 25_000}
