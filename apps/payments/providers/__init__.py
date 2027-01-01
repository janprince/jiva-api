"""
Talking to payment providers. Each provider module offers the same three
functions, so the payment rules in `services.py` never depend on one provider:

- `start_checkout(order, email, return_url) -> Checkout`
- `fetch(order) -> ProviderPayment`: ask the provider how the order's payment went
- `parse_webhook(body, headers) -> WebhookNotice`: check the signature, read the event
"""

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from types import ModuleType

logger = logging.getLogger(__name__)


class ProviderError(Exception):
    """The provider could not be reached, refused the request, or is not set up."""


class BadSignature(Exception):
    """A webhook whose signature does not match: not from the provider."""


@dataclass
class Checkout:
    url: str
    checkout_id: str
    extra: dict = field(default_factory=dict)  # e.g. Paystack's access code, for its in-page popup


@dataclass
class ProviderPayment:
    """How a payment went, in the provider's own words translated to ours."""

    provider: str
    reference: str  # our order reference
    status: str  # "succeeded" | "pending" | "failed" | "cancelled"
    provider_ref: str = ""
    amount_minor: int = 0
    currency: str = ""
    paid_at: datetime | None = None
    channel: str = ""
    fee_minor: int | None = None
    raw: dict = field(default_factory=dict)


@dataclass
class WebhookNotice:
    event_id: str
    type: str
    payload: dict
    payment: ProviderPayment | None  # None for events we do not act on


def get(provider: str) -> ModuleType:
    from . import paystack, stripe

    modules = {"PAYSTACK": paystack, "STRIPE": stripe}
    if provider not in modules:
        raise ProviderError(f"{provider} has no online checkout")
    return modules[provider]


# --- HTTP ------------------------------------------------------------------------------

# Paystack's firewall refuses Python's default "Python-urllib" name (403, error 1010).
USER_AGENT = "payments-client/1.0"


def request(method: str, url: str, *, headers: dict, json_body=None, form=None, timeout=20) -> dict:
    """One HTTP call that returns the JSON body; any failure is a ProviderError
    (with the provider's own message when there is one)."""
    data = None
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT, **headers}
    if json_body is not None:
        data = json.dumps(json_body).encode()
        headers["Content-Type"] = "application/json"
    elif form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read() or b"{}")
        except ValueError:
            body = {}
        message = body.get("message") or (body.get("error") or {}).get("message") or str(e)
        raise ProviderError(message, e.code, body) from None
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        logger.warning("Payment provider call failed: %s %s: %s", method, url, e)
        raise ProviderError(f"Could not reach the payment provider: {e}") from None


def status_code(error: ProviderError) -> int | None:
    return error.args[1] if len(error.args) > 1 else None
