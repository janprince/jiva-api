"""
Stripe: dollar card payments through hosted Checkout. https://docs.stripe.com/api

The order's checkout session id is kept on the order (`provider_checkout_id`),
and the session id is the transaction's provider reference.
"""

import hashlib
import hmac
import json
import time
import urllib.parse
from django.conf import settings

from . import BadSignature, Checkout, ProviderError, ProviderPayment, WebhookNotice, request

API = "https://api.stripe.com/v1"
NAME = "STRIPE"
SIGNATURE_TOLERANCE_SEC = 300

SESSION_EVENTS = {
    "checkout.session.completed",
    "checkout.session.async_payment_succeeded",
    "checkout.session.async_payment_failed",
    "checkout.session.expired",
}


def is_configured() -> bool:
    return bool(settings.STRIPE_SECRET_KEY and settings.STRIPE_WEBHOOK_SECRET)


def _headers(**extra) -> dict:
    if not is_configured():
        raise ProviderError("Stripe is not set up (STRIPE_SECRET_KEY, STRIPE_WEBHOOK_SECRET)")
    return {"Authorization": f"Bearer {settings.STRIPE_SECRET_KEY}", **extra}


def _with_query(url: str, **params) -> str:
    parts = urllib.parse.urlsplit(url)
    query = urllib.parse.parse_qsl(parts.query) + list(params.items())
    # Stripe fills in {CHECKOUT_SESSION_ID} itself, so keep the braces readable.
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query, safe="{}")))


def start_checkout(order, email: str, return_url: str) -> Checkout:
    label = order.price.label if order.price_id else order.get_purpose_display()
    form = {
        "mode": "payment",
        "client_reference_id": order.reference,
        "line_items[0][quantity]": 1,
        "line_items[0][price_data][currency]": order.currency.lower(),
        "line_items[0][price_data][unit_amount]": order.amount_minor,
        "line_items[0][price_data][product_data][name]": label,
        "metadata[reference]": order.reference,
        "metadata[purpose]": order.purpose,
        "payment_intent_data[metadata][reference]": order.reference,
        "success_url": _with_query(return_url, reference=order.reference),
        "cancel_url": _with_query(return_url, reference=order.reference, cancelled=1),
    }
    if email:
        form["customer_email"] = email
    session = request("POST", f"{API}/checkout/sessions", form=form,
                      headers=_headers(**{"Idempotency-Key": f"checkout-{order.reference}"}))
    url = session.get("url", "")
    if urllib.parse.urlsplit(url).hostname != "checkout.stripe.com":
        raise ProviderError("Stripe returned an unexpected checkout")
    return Checkout(url=url, checkout_id=session["id"])


def _payment(session: dict) -> ProviderPayment:
    if session.get("payment_status") == "paid":
        status = "succeeded"
    elif session.get("status") == "expired":
        status = "cancelled"
    else:
        status = "pending"
    return ProviderPayment(
        provider=NAME,
        reference=session.get("client_reference_id") or (session.get("metadata") or {}).get("reference", ""),
        status=status,
        provider_ref=session.get("id", ""),
        amount_minor=int(session.get("amount_total") or 0),
        currency=(session.get("currency") or "").upper(),
        paid_at=None,  # a session does not say when it was paid; confirming uses the time it is seen
        channel="card",
        raw=session,
    )


def fetch(order) -> ProviderPayment:
    if not order.provider_checkout_id:
        return ProviderPayment(provider=NAME, reference=order.reference, status="pending")
    session_id = urllib.parse.quote(order.provider_checkout_id, safe="")
    return _payment(request("GET", f"{API}/checkout/sessions/{session_id}", headers=_headers()))


def parse_webhook(body: bytes, headers) -> WebhookNotice:
    secret = settings.STRIPE_WEBHOOK_SECRET
    parts = [p.split("=", 1) for p in headers.get("Stripe-Signature", "").split(",") if "=" in p]
    timestamp = next((v for k, v in parts if k == "t"), "")
    signatures = [v for k, v in parts if k == "v1"]
    expected = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest() if secret else ""
    if not (secret and timestamp.isdigit() and any(hmac.compare_digest(expected, s) for s in signatures)):
        raise BadSignature("Stripe signature does not match")
    if abs(time.time() - int(timestamp)) > SIGNATURE_TOLERANCE_SEC:
        raise BadSignature("Stripe signature is too old")
    payload = json.loads(body)
    event_type = payload.get("type", "")
    payment = None
    if event_type in SESSION_EVENTS:
        payment = _payment(payload["data"]["object"])
        if event_type == "checkout.session.async_payment_failed":
            payment.status = "failed"
    return WebhookNotice(event_id=payload.get("id", ""), type=event_type, payload=payload, payment=payment)
