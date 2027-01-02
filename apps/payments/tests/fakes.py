"""
Stand-ins for Paystack and Stripe at the HTTP layer, so the real provider
modules (request building, answer reading, signatures) run in tests.

Use the fixtures: `paystack.paid(reference)` makes Paystack report that order
as paid; `paystack.webhook(client, reference)` delivers a signed charge.success.
"""

import hashlib
import hmac
import json
import time
from datetime import UTC, datetime

import pytest

from apps.payments.providers import ProviderError, paystack as paystack_module, stripe as stripe_module

PAYSTACK_KEY = "sk_test_fake"
STRIPE_KEY, STRIPE_WEBHOOK_SECRET = "sk_test_fake_stripe", "whsec_fake"


class FakePaystack:
    def __init__(self):
        self.calls = []
        self.transactions = {}  # reference -> verify data
        self.down = False
        self._ids = iter(range(5_000_000, 6_000_000))

    def request(self, method, url, *, headers, json_body=None, form=None, timeout=20):
        self.calls.append((method, url, json_body))
        assert headers["Authorization"] == f"Bearer {PAYSTACK_KEY}"
        if self.down:
            raise ProviderError("Could not reach the payment provider: down")
        if url.endswith("/transaction/initialize"):
            ref = json_body["reference"]
            return {"status": True, "data": {"authorization_url": f"https://checkout.paystack.com/{ref.lower()}",
                                             "access_code": f"ac_{ref.lower()}", "reference": ref}}
        if "/transaction/verify/" in url:
            ref = url.rsplit("/", 1)[1]
            if ref not in self.transactions:
                raise ProviderError("Transaction reference not found", 400, {})
            return {"status": True, "data": self.transactions[ref]}
        raise AssertionError(f"unexpected Paystack call {method} {url}")

    def paid(self, order, *, amount=None, currency=None, status="success", channel="mobile_money"):
        data = {
            "id": next(self._ids), "reference": order.reference, "status": status,
            "amount": order.amount_minor if amount is None else amount, "currency": currency or order.currency,
            # Paid just now: a fixed date made "this year's gifts" tests fail after New Year.
            "channel": channel, "fees": 150,
            "paid_at": datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        }
        self.transactions[order.reference] = data
        return data

    def webhook(self, client, data, *, event="charge.success", key=PAYSTACK_KEY):
        body = json.dumps({"event": event, "data": data}).encode()
        signature = hmac.new(key.encode(), body, hashlib.sha512).hexdigest()
        return client.post("/v1/payments/webhooks/paystack", body, content_type="application/json",
                           HTTP_X_PAYSTACK_SIGNATURE=signature)


class FakeStripe:
    def __init__(self):
        self.calls = []
        self.sessions = {}  # session id -> session
        self._ids = iter(range(1, 1_000_000))

    def request(self, method, url, *, headers, json_body=None, form=None, timeout=20):
        self.calls.append((method, url, form, headers))
        assert headers["Authorization"] == f"Bearer {STRIPE_KEY}"
        if url.endswith("/checkout/sessions") and method == "POST":
            session_id = f"cs_test_{next(self._ids):08d}"
            self.sessions[session_id] = {
                "id": session_id, "url": f"https://checkout.stripe.com/c/pay/{session_id}", "status": "open",
                "payment_status": "unpaid", "amount_total": form["line_items[0][price_data][unit_amount]"],
                "currency": form["line_items[0][price_data][currency]"], "client_reference_id": form["client_reference_id"],
                "metadata": {"reference": form["metadata[reference]"]}, "created": int(time.time()),
            }
            return self.sessions[session_id]
        if "/checkout/sessions/" in url:
            return self.sessions[url.rsplit("/", 1)[1]]
        raise AssertionError(f"unexpected Stripe call {method} {url}")

    def paid(self, order):
        session = self.sessions[order.provider_checkout_id]
        session.update(status="complete", payment_status="paid")
        return session

    def webhook(self, client, session, *, type="checkout.session.completed", event_id=None,
                secret=STRIPE_WEBHOOK_SECRET, at=None):
        body = json.dumps({"id": event_id or f"evt_{session['id']}_{type}", "type": type,
                           "data": {"object": session}}).encode()
        t = str(int(at or time.time()))
        signature = hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
        return client.post("/v1/payments/webhooks/stripe", body, content_type="application/json",
                           HTTP_STRIPE_SIGNATURE=f"t={t},v1={signature}")


@pytest.fixture
def paystack(settings, monkeypatch):
    settings.PAYSTACK_SECRET_KEY, settings.PAYSTACK_PUBLIC_KEY = PAYSTACK_KEY, "pk_test_fake"
    settings.PAYSTACK_SPLIT_CODES = {"DR_JAN": "SPL_drjan"}
    settings.PAYMENT_RETURN_ORIGINS = ["https://drbaffourjan.com", "https://jancosmicfoundation.org", "jiva://payments"]
    fake = FakePaystack()
    monkeypatch.setattr(paystack_module, "request", fake.request)
    return fake


@pytest.fixture
def stripe(settings, monkeypatch):
    settings.STRIPE_SECRET_KEY, settings.STRIPE_WEBHOOK_SECRET = STRIPE_KEY, STRIPE_WEBHOOK_SECRET
    settings.PAYMENT_RETURN_ORIGINS = ["https://drbaffourjan.com", "https://jancosmicfoundation.org", "jiva://payments"]
    fake = FakeStripe()
    monkeypatch.setattr(stripe_module, "request", fake.request)
    return fake
