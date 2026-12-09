"""
Paystack: cedi payments (cards and Mobile Money). https://paystack.com/docs/api/

Paystack sends every event of the account to one webhook URL. Until the old
websites are switched over, that URL belongs to them, so payments here are
also confirmed on the return trip (`fetch`), which needs no webhook.
"""

import hashlib
import hmac
import json
import urllib.parse
from datetime import datetime

from django.conf import settings

from . import BadSignature, Checkout, ProviderError, ProviderPayment, WebhookNotice, request, status_code

API = "https://api.paystack.co"
NAME = "PAYSTACK"

STATUSES = {
    "success": "succeeded",
    "failed": "failed",
    "reversed": "failed",
    "abandoned": "pending",  # the customer can still finish on the same page
    "ongoing": "pending",
    "pending": "pending",
    "processing": "pending",
    "queued": "pending",
}


def is_configured() -> bool:
    return bool(settings.PAYSTACK_SECRET_KEY)


def _headers() -> dict:
    if not is_configured():
        raise ProviderError("Paystack is not set up (PAYSTACK_SECRET_KEY)")
    return {"Authorization": f"Bearer {settings.PAYSTACK_SECRET_KEY}"}


def start_checkout(order, email: str, return_url: str) -> Checkout:
    body = {
        "email": email,
        "amount": order.amount_minor,
        "currency": order.currency,
        "reference": order.reference,
        "callback_url": return_url,  # Paystack adds ?reference=<our reference>
        "metadata": {"order_id": str(order.id), "purpose": order.purpose, "recipient": order.recipient},
    }
    split_code = settings.PAYSTACK_SPLIT_CODES.get(order.recipient)
    if split_code:
        body["split_code"] = split_code
    data = request("POST", f"{API}/transaction/initialize", headers=_headers(), json_body=body).get("data") or {}
    url = data.get("authorization_url", "")
    if urllib.parse.urlsplit(url).hostname != "checkout.paystack.com" or data.get("reference") != order.reference:
        raise ProviderError("Paystack returned an unexpected checkout")
    return Checkout(
        url=url,
        checkout_id=data.get("access_code", ""),
        extra={"access_code": data.get("access_code"), "public_key": settings.PAYSTACK_PUBLIC_KEY or None},
    )


def _payment(data: dict) -> ProviderPayment:
    return ProviderPayment(
        provider=NAME,
        reference=data.get("reference", ""),
        status=STATUSES.get(data.get("status", ""), "pending"),
        provider_ref=str(data.get("id", "")),
        amount_minor=int(data.get("amount") or 0),
        currency=(data.get("currency") or "").upper(),
        paid_at=datetime.fromisoformat(data["paid_at"].replace("Z", "+00:00")) if data.get("paid_at") else None,
        channel=data.get("channel") or "",
        fee_minor=data.get("fees"),
        raw=data,
    )


def fetch(order) -> ProviderPayment:
    reference = urllib.parse.quote(order.reference, safe="")
    try:
        data = request("GET", f"{API}/transaction/verify/{reference}", headers=_headers()).get("data") or {}
    except ProviderError as e:
        if status_code(e) in (400, 404):  # not started yet
            return ProviderPayment(provider=NAME, reference=order.reference, status="pending")
        raise
    return _payment(data)


def parse_webhook(body: bytes, headers) -> WebhookNotice:
    signature = headers.get("X-Paystack-Signature", "")
    expected = hmac.new(settings.PAYSTACK_SECRET_KEY.encode(), body, hashlib.sha512).hexdigest()
    if not settings.PAYSTACK_SECRET_KEY or not hmac.compare_digest(expected, signature):
        raise BadSignature("Paystack signature does not match")
    payload = json.loads(body)
    event, data = payload.get("event", ""), payload.get("data") or {}
    payment = _payment(data) if event == "charge.success" else None
    return WebhookNotice(event_id=f"{event}:{data.get('id', '')}", type=event, payload=payload, payment=payment)
