"""
Paying: membership prices, checkout, order status, one's own payments, and
the providers' webhooks.

How a client takes a payment:
1. `POST /payments/checkout` with what is being paid for and a `return_url`
   (one of our sites or the app). The answer has `checkout_url`: open it.
   Paystack answers also carry `paystack.access_code` and `public_key` for its
   in-page popup or mobile SDK instead.
2. The provider sends the person back to `return_url?reference=<reference>`.
3. `POST /payments/orders/{reference}/verify` asks the provider and, when the
   money is in, gives what was bought. Show the returned status. The webhook
   does the same on its own, so closing the page early loses nothing.

Guests may buy a membership too (drbaffourjan.com pays first): send `buyer`
instead of signing in. The checkout answer carries `checkout_key` once; keep
it (an httpOnly cookie) and send it to verify. When the payment made a new
account, verify answers with `sign_in` tokens for it, once. Either way the
buyer is emailed a one-time sign-in link (POST /v1/auth/sign-in-link).
"""

import json
from datetime import datetime
from uuid import UUID

from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from ninja import Field, Router, Schema, Status
from ninja.errors import HttpError

from apps.payments import providers, services
from apps.payments.models import Order, Purpose
from apps.identity.tokens import issue_tokens
from apps.payments.services import Buyer, CheckoutRefused, Donor, PaymentUnavailable

from .security import bearer_auth, optional_bearer_auth, signed_in_account

router = Router(tags=["payments"])


class PriceOut(Schema):
    id: UUID
    program: str = Field(..., alias="program.code")
    label: str
    currency: str
    amount_minor: int
    duration_days: int | None
    level: str


class DonorIn(Schema):
    name: str = Field("", max_length=150)
    email: str = Field("", max_length=254)
    phone: str = Field("", max_length=40)
    is_anonymous: bool = False
    message: str = Field("", max_length=2000)


class BuyerIn(Schema):
    email: str = Field(..., max_length=254)
    given_name: str = Field(..., max_length=150)
    family_name: str = Field("", max_length=150)
    phone: str = Field("", max_length=40)


class CheckoutIn(Schema):
    purpose: str = Field(..., description="MEMBERSHIP, DONATION or OFFERING")
    currency: str = Field(..., description="GHS (Paystack) or USD (Stripe)")
    return_url: str = Field(..., max_length=500, description="Where the provider sends the person back to.")
    program: str | None = Field(None, description="For MEMBERSHIP, e.g. INNER_SPACE. Sign in, or give `buyer`.")
    campaign: str | None = Field(None, description="For DONATION: a campaign slug; leave out for general giving.")
    amount_minor: int | None = Field(None, description="For DONATION and OFFERING, in pesewas or cents.")
    email: str = Field("", max_length=254, description="For the provider's receipt; defaults to the person's email.")
    donor: DonorIn | None = None
    buyer: BuyerIn | None = Field(None, description="A guest buying a membership: who they are.")


class PaystackCheckoutOut(Schema):
    access_code: str | None
    public_key: str | None


class OrderOut(Schema):
    reference: str
    purpose: str
    status: str
    amount_minor: int
    currency: str
    provider: str
    program: str | None
    campaign: str | None
    paid_at: datetime | None
    created_at: datetime


class CheckoutOut(OrderOut):
    checkout_url: str
    paystack: PaystackCheckoutOut | None
    checkout_key: str | None = Field(None, description="Guest memberships only; shown once. Send it to verify.")


class TokensOut(Schema):
    access_token: str
    refresh_token: str
    expires_in: int | None = None


class VerifyIn(Schema):
    checkout_key: str = ""


class VerifiedOut(OrderOut):
    sign_in: TokensOut | None = Field(None, description="Tokens for the new account a guest's payment made; once.")


def _order_out(o: Order, **extra) -> dict:
    return dict(
        reference=o.reference, purpose=o.purpose, status=o.status, amount_minor=o.amount_minor, currency=o.currency,
        provider=o.provider, program=o.program.code if o.program_id else None,
        campaign=o.campaign.slug if o.campaign_id else None, paid_at=o.paid_at, created_at=o.created_at, **extra,
    )


def _orders():
    return Order.objects.select_related("program", "campaign")


@router.get("/prices", response=list[PriceOut], auth=None, summary="Membership prices")
def list_prices(request, program: str | None = None):
    return services.active_prices(program)


@router.post("/checkout", response={201: CheckoutOut}, auth=optional_bearer_auth, summary="Start a payment")
def checkout(request, body: CheckoutIn):
    """Guests may give (DONATION, OFFERING); buying a membership needs sign-in.
    Amounts for memberships come from the price list, not from the request."""
    if body.purpose not in (Purpose.MEMBERSHIP, Purpose.DONATION, Purpose.OFFERING):
        raise HttpError(422, "purpose must be MEMBERSHIP, DONATION or OFFERING")
    account = signed_in_account(request)
    if not services.is_allowed_return_url(body.return_url):
        raise HttpError(422, "return_url is not one of our sites or apps")
    try:
        order = services.create_order(
            purpose=body.purpose, currency=body.currency.upper(), person=account.person if account else None,
            program_code=body.program, campaign_slug=body.campaign, amount_minor=body.amount_minor, email=body.email,
            donor=Donor(**body.donor.dict()) if body.donor else None,
            buyer=Buyer(**body.buyer.dict()) if body.buyer and not account else None,
        )
        checkout = services.start_checkout(order, body.return_url)
    except CheckoutRefused as e:
        raise HttpError(422, str(e)) from None
    except PaymentUnavailable as e:
        raise HttpError(503, str(e)) from None
    paystack = PaystackCheckoutOut(**checkout.extra) if order.provider == "PAYSTACK" else None
    return Status(201, _order_out(order, checkout_url=checkout.url, paystack=paystack,
                                  checkout_key=getattr(order, "checkout_key", "") or None))


@router.get("/orders/{reference}", response=OrderOut, auth=None, summary="An order's status")
def get_order(request, reference: str):
    """Anyone holding the reference may see its status; it shows nothing personal."""
    return _order_out(get_object_or_404(_orders(), reference=reference))


def _checkout_key(request) -> str:
    """The optional JSON body {"checkout_key": "..."}; anything else (no body,
    an empty form) means no key."""
    if not request.body or request.content_type != "application/json":
        return ""
    try:
        return str(VerifyIn(**json.loads(request.body)).checkout_key)
    except (ValueError, TypeError):
        raise HttpError(400, "Send {\"checkout_key\": \"...\"} or no body.") from None


@router.post("/orders/{reference}/verify", response=VerifiedOut, auth=None,
             summary="Check a payment with the provider",
             openapi_extra={"requestBody": {"required": False, "content": {"application/json": {
                 "schema": {"type": "object", "properties": {"checkout_key": {"type": "string"}}}}}}})
def verify_order(request, reference: str):
    """Call this on the return page. Confirms the payment if the provider has
    it; otherwise the order stays PENDING (try again shortly). A guest's
    browser sends its `checkout_key` to be signed in to the account the
    payment made."""
    order = services.refresh_order(get_object_or_404(_orders(), reference=reference))
    sign_in = None
    if key := _checkout_key(request):
        account = services.take_checkout_key(order, key)
        if account is not None:
            sign_in = issue_tokens(request, account)
    return _order_out(order, sign_in=sign_in)


@router.get("/me/orders", response=list[OrderOut], auth=bearer_auth, summary="My payments")
def my_orders(request):
    person = signed_in_account(request).person
    return [_order_out(o) for o in _orders().filter(person=person).exclude(status=Order.Status.PENDING)[:100]]


# --- Webhooks ----------------------------------------------------------------------------


def _webhook(request, provider: str):
    try:
        services.handle_webhook(provider, request.body, request.headers)
    except providers.BadSignature:
        return HttpResponse(status=400)
    return HttpResponse(status=200)


@router.post("/webhooks/paystack", auth=None, include_in_schema=False)
def paystack_webhook(request):
    return _webhook(request, "PAYSTACK")


@router.post("/webhooks/stripe", auth=None, include_in_schema=False)
def stripe_webhook(request):
    return _webhook(request, "STRIPE")
