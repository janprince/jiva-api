"""
Payment rules. The checkout API, the return trip, webhooks and the staff
portal all go through these functions; nothing else creates a transaction.

The flow:
1. `create_order` decides what is being paid for and how much (prices come
   from `price`, never from the client).
2. `start_checkout` asks the provider for a checkout page.
3. The person pays. Their return trip calls `refresh_order`, and the provider's
   webhook calls `handle_webhook`; both end in `confirm`, in either order or
   at the same moment.
4. `confirm`, in one database transaction: checks the payment against the
   order, records the transaction, marks the order paid and gives what was
   bought (a membership), writing its history. The unique (provider,
   provider_ref) and the lock on the order make a second call harmless.
"""

import hashlib
import hmac
import logging
import secrets
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import CharField, Count, Q, Sum, Value
from django.db.models.functions import Cast, Coalesce, Lower, NullIf
from django.utils import timezone

from apps.content.models import Campaign
from apps.core import mail
from apps.identity import accounts, links
from apps.identity.models import Account, SignInLinkPurpose
from apps.memberships import services as memberships
from apps.memberships.models import Level, Membership, Program
from apps.people.models import ContactPoint, Person
from apps.people.normalize import normalize_email

from . import providers
from .models import (
    OFFICE_PROVIDERS, ONLINE_PROVIDERS, DonationDetail, Order, OrderBuyer, Price, Provider, Purpose, Recipient,
    Refund, Transaction, WebhookEvent,
)
from .providers import ProviderPayment

logger = logging.getLogger(__name__)
Status = Order.Status


class CheckoutRefused(Exception):
    """The request cannot become an order (wrong amount, no price, already a member…)."""


class PaymentUnavailable(Exception):
    """No provider is set up for this currency, or the provider is down."""


class PaymentMismatch(Exception):
    """A provider reports a payment that does not match its order. Nothing is
    given; staff must look at it (and probably refund)."""


@dataclass
class Buyer:
    """A guest buying a membership (drbaffourjan.com's pay-first checkout)."""

    email: str
    given_name: str
    family_name: str = ""
    phone: str = ""


@dataclass
class Terms:
    """What the office gives for a membership payment when staff choose it
    themselves, instead of what the price says."""

    level: str | None = None
    expires_at: datetime | None = None
    months: int | None = None
    note: str = ""


@dataclass
class Donor:
    name: str = ""
    email: str = ""
    phone: str = ""
    is_anonymous: bool = False
    message: str = ""


def new_reference() -> str:
    """Ours, unguessable, and unlike the old websites' references (IS-, DON-,
    JCF-), whose webhooks ignore anything else."""
    return f"JIVA-{secrets.token_hex(8).upper()}"


def provider_for(currency: str) -> str:
    provider = settings.PAYMENT_PROVIDER_FOR_CURRENCY.get(currency)
    if not provider:
        raise CheckoutRefused(f"Payments in {currency} are not accepted")
    if not providers.get(provider).is_configured():
        raise PaymentUnavailable(f"Payments in {currency} are not available right now")
    return provider


def active_prices(program_code: str | None = None):
    qs = Price.objects.filter(is_active=True, program__is_active=True).select_related("program")
    return qs.filter(program__code=program_code) if program_code else qs


def receipt_email(person: Person | None, given: str = "") -> str:
    if given:
        return given.strip()
    if person:
        point = (person.contact_points.filter(kind=ContactPoint.Kind.EMAIL)
                 .order_by("-is_primary", "-verified_at", "created_at").first())
        if point:
            return point.value
    return ""


def is_allowed_return_url(url: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    if not parts.scheme or not parts.netloc:
        return False
    return f"{parts.scheme}://{parts.netloc}".lower() in {o.lower().rstrip("/") for o in settings.PAYMENT_RETURN_ORIGINS}


# --- Orders ----------------------------------------------------------------------------


def _check_gift_amount(purpose: str, amount_minor: int | None, currency: str) -> int:
    low, high = settings.GIFT_LIMITS_MINOR[purpose].get(currency, (None, None))
    if low is None:
        raise CheckoutRefused(f"Gifts in {currency} are not accepted")
    if amount_minor is None or not low <= amount_minor <= high:
        raise CheckoutRefused(f"Give between {currency} {low / 100:,.2f} and {currency} {high / 100:,.2f}")
    return amount_minor


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _check_buyer(buyer: Buyer) -> Buyer:
    try:
        validate_email(buyer.email.strip())
    except ValidationError:
        raise CheckoutRefused("Give a valid email address") from None
    given = buyer.given_name.strip()
    if len(given) < 2:
        raise CheckoutRefused("Give your first name")
    return Buyer(email=normalize_email(buyer.email), given_name=given[:150],
                 family_name=buyer.family_name.strip()[:150], phone=buyer.phone.strip()[:40])


def _lifetime_member(person: Person, program: Program) -> bool:
    m = memberships.current_membership(person, program.code)
    return bool(m and m.expires_at is None)


@transaction.atomic
def create_order(
    *,
    purpose: str,
    currency: str,
    person: Person | None = None,
    program_code: str | None = None,
    campaign_slug: str | None = None,
    amount_minor: int | None = None,
    email: str = "",
    donor: Donor | None = None,
    buyer: Buyer | None = None,
    registration=None,
) -> Order:
    """An online order, waiting for checkout. Membership prices come from
    `price`; gift amounts from the giver, within limits. A guest buying a
    membership gives `buyer`; read the one-time checkout key from
    `order.checkout_key` straight after (only its hash is stored). A
    programme registration (`registration`) is charged the total its rules
    priced on the server (apps.programmes.services.quote)."""
    provider = provider_for(currency)
    order = Order(reference=new_reference(), person=person, purpose=purpose, currency=currency, provider=provider)

    if purpose == Purpose.MEMBERSHIP:
        if person is None and buyer is None:
            raise CheckoutRefused("Sign in, or give your name and email, to buy a membership")
        price = active_prices(program_code).filter(currency=currency).first()
        if price is None:
            raise CheckoutRefused(f"No {program_code} price in {currency}")
        if person is not None and _lifetime_member(person, price.program):
            raise CheckoutRefused("You already have lifetime access")
        if person is None:
            buyer = _check_buyer(buyer)
            existing = accounts.account_for_email(buyer.email)
            if existing is not None and _lifetime_member(existing.person, price.program):
                raise CheckoutRefused("This email already has lifetime access. Sign in instead.")
        order.program, order.price = price.program, price
        order.amount_minor, order.recipient = price.amount_minor, price.recipient
    elif purpose == Purpose.DONATION:
        if campaign_slug:
            order.campaign = Campaign.objects.filter(slug=campaign_slug, status=Campaign.Status.ACTIVE).first()
            if order.campaign is None:
                raise CheckoutRefused("This campaign is not taking donations")
        order.amount_minor, order.recipient = _check_gift_amount(purpose, amount_minor, currency), Recipient.FOUNDATION
    elif purpose == Purpose.OFFERING:
        order.amount_minor, order.recipient = _check_gift_amount(purpose, amount_minor, currency), Recipient.DR_JAN
    elif purpose == Purpose.PROGRAMME and registration is not None:
        if registration.person_id != getattr(person, "pk", None) or registration.currency != currency:
            raise CheckoutRefused("This registration is not yours to pay")
        if registration.amount_minor <= 0:
            raise CheckoutRefused("There is nothing to pay")
        order.amount_minor, order.recipient = registration.amount_minor, Recipient.FOUNDATION
    else:
        raise CheckoutRefused(f"{purpose} payments are not offered online")

    order.email = receipt_email(person, email or (donor.email if donor else "") or (buyer.email if buyer else ""))
    checkout_key = ""
    if purpose == Purpose.MEMBERSHIP and person is None:
        checkout_key = secrets.token_urlsafe(32)
        order.checkout_key_hash = _hash(checkout_key)
    order.full_clean()
    order.save()
    order.checkout_key = checkout_key
    if purpose == Purpose.MEMBERSHIP and person is None:
        OrderBuyer.objects.create(order=order, email=buyer.email, given_name=buyer.given_name,
                                  family_name=buyer.family_name, phone=buyer.phone)
    if purpose in (Purpose.DONATION, Purpose.OFFERING) and donor:
        DonationDetail.objects.create(
            order=order, donor_name=donor.name[:150], donor_email=donor.email[:254], donor_phone=donor.phone[:40],
            is_anonymous=donor.is_anonymous, message=donor.message,
        )
    return order


def start_checkout(order: Order, return_url: str) -> providers.Checkout:
    """Open the provider's checkout page for a waiting order."""
    if order.status != Status.PENDING:
        raise CheckoutRefused("This order is not waiting for payment")
    if not is_allowed_return_url(return_url):
        raise CheckoutRefused("return_url is not one of our sites or apps")
    email = order.email or f"{order.reference.lower()}@{settings.PAYMENT_FALLBACK_EMAIL_DOMAIN}"
    try:
        checkout = providers.get(order.provider).start_checkout(order, email, return_url)
    except providers.ProviderError as e:
        logger.warning("Checkout failed for %s: %s", order.reference, e)
        raise PaymentUnavailable("The payment page could not be opened. No money was taken.") from None
    order.provider_checkout_id, order.checkout_url = checkout.checkout_id, checkout.url
    order.save(update_fields=["provider_checkout_id", "checkout_url", "updated_at"])
    return checkout


# --- Orders that other modules price (the shop) --------------------------------------
#
# The shop works out what a cart costs from its own product prices (never from
# the client) and asks for an order here; the money then moves exactly as for
# any other order. Modules that give something when an order is paid register
# a handler with `on_paid`; `confirm` calls it in its own transaction.

SOLD_BY_MODULES = {Purpose.SHOP: Recipient.FOUNDATION}
_ON_PAID: dict[str, list] = {}


def on_paid(purpose: str, handler) -> None:
    """Call `handler(order, transaction)` whenever an order of `purpose` is
    confirmed (once per payment). Register in an AppConfig.ready."""
    if handler not in _ON_PAID.setdefault(purpose, []):
        _ON_PAID[purpose].append(handler)


@transaction.atomic
def create_priced_order(*, purpose: str, currency: str, amount_minor: int, person: Person | None = None,
                        email: str = "") -> Order:
    """An online order whose amount the calling module computed from its own
    server-side prices (a shop cart). Only for purposes in SOLD_BY_MODULES."""
    if purpose not in SOLD_BY_MODULES:
        raise CheckoutRefused(f"{purpose} orders are not priced by a module")
    if not amount_minor or amount_minor <= 0:
        raise CheckoutRefused("Nothing to pay")
    order = Order(reference=new_reference(), person=person, purpose=purpose, currency=currency,
                  provider=provider_for(currency), recipient=SOLD_BY_MODULES[purpose], amount_minor=amount_minor,
                  email=receipt_email(person, email))
    order.full_clean()
    order.save()
    return order


def payment_card(order: Order) -> dict:
    """How a paid order was paid, as the provider told us: {channel, last4,
    brand}. Empty strings when unknown (office payments, Stripe)."""
    txn = order.transactions.order_by("verified_at").first() if order.pk else None
    if txn is None:
        return {"channel": "", "last4": "", "brand": ""}
    auth = txn.raw.get("authorization") if isinstance(txn.raw, dict) else None
    auth = auth if isinstance(auth, dict) else {}
    return {"channel": txn.channel, "last4": str(auth.get("last4") or "")[:4],
            "brand": str(auth.get("brand") or auth.get("card_type") or "")[:30]}


# --- Confirming ------------------------------------------------------------------------


def confirm(payment: ProviderPayment, *, recorded_by: Account | None = None, terms: Terms | None = None) -> Order:
    """Record a payment the provider (or the office) confirmed and give what
    was bought. Safe to call any number of times for the same payment."""
    with transaction.atomic():
        order = Order.objects.select_for_update().get(reference=payment.reference)
        if Transaction.objects.filter(provider=payment.provider, provider_ref=payment.provider_ref).exists():
            return order  # already done
        if payment.provider != order.provider:
            raise PaymentMismatch(f"{order.reference}: paid through {payment.provider}, expected {order.provider}")
        if (payment.amount_minor, payment.currency) != (order.amount_minor, order.currency):
            raise PaymentMismatch(
                f"{order.reference}: paid {payment.currency} {payment.amount_minor / 100:,.2f}, "
                f"expected {order.currency} {order.amount_minor / 100:,.2f}"
            )
        if order.status in (Status.PAID, Status.REFUNDED):
            raise PaymentMismatch(f"{order.reference} was already paid; this second payment needs a refund")

        txn = Transaction.objects.create(
            order=order, provider=payment.provider, provider_ref=payment.provider_ref,
            amount_minor=payment.amount_minor, currency=payment.currency, fee_minor=payment.fee_minor,
            channel=payment.channel[:40], verified_at=timezone.now(), recorded_by=recorded_by, raw=payment.raw,
        )
        order.status, order.paid_at = Status.PAID, payment.paid_at or timezone.now()
        order.save(update_fields=["status", "paid_at", "updated_at"])
        _claim_for_buyer(order)
        _fulfil(order, txn, recorded_by, terms)
        return order


def _claim_for_buyer(order: Order) -> None:
    """A guest's membership payment: find or make their person and account,
    then email the receipt with a one-time sign-in link (after commit, once:
    confirm only gets here for the first record of a payment)."""
    if order.purpose != Purpose.MEMBERSHIP or order.person_id is not None:
        return
    buyer = OrderBuyer.objects.filter(order=order).first()
    if buyer is None:
        return
    person, account, created = accounts.person_for_buyer(
        email=buyer.email, given_name=buyer.given_name, family_name=buyer.family_name, phone=buyer.phone)
    order.person = person
    order.save(update_fields=["person", "updated_at"])
    buyer.created_account = created
    buyer.save(update_fields=["created_account", "updated_at"])
    link = links.create(account, buyer.email, SignInLinkPurpose.CHECKOUT)
    context = {"name": person.given_name, "program": order.program.name, "reference": order.reference,
               "amount": f"{order.currency} {order.amount_minor / 100:,.2f}", "link": link}
    transaction.on_commit(lambda: _send_enrolment(buyer.email, context))


def _send_enrolment(email: str, context: dict) -> None:
    try:
        mail.send_templated("payments/email/enrolled", email, context)
    except Exception:
        logger.exception("The enrolment email could not be sent")


@transaction.atomic
def take_checkout_key(order: Order, key: str) -> Account | None:
    """The account to sign in after a guest's paid checkout: only for the
    browser holding the key, only once, and only when the payment made a new
    account (an existing account's owner signs in with the emailed link)."""
    order = Order.objects.select_for_update().get(pk=order.pk)
    if not key or not order.checkout_key_hash or order.status != Status.PAID:
        return None
    if not hmac.compare_digest(order.checkout_key_hash, _hash(key)):
        return None
    buyer = OrderBuyer.objects.filter(order=order).first()
    Order.objects.filter(pk=order.pk).update(checkout_key_hash="", updated_at=timezone.now())
    if buyer is None or not buyer.created_account or order.person_id is None:
        return None
    account = Account.objects.filter(person_id=order.person_id, is_active=True).first()
    return account


def _fulfil(order: Order, txn: Transaction, actor: Account | None, terms: Terms | None = None) -> None:
    for handler in _ON_PAID.get(order.purpose, ()):
        handler(order, txn)  # inside confirm's transaction: a failure undoes the whole confirmation
    if order.purpose == Purpose.PROGRAMME:
        from apps.programmes import services as programmes

        programmes.paid(order, txn)
        return
    if order.purpose != Purpose.MEMBERSHIP or order.person is None:
        return  # gifts give nothing but thanks
    if terms:
        memberships.grant(order.person, order.program.code, source=Membership.Source.OFFICE, level=terms.level,
                          expires_at=terms.expires_at, months=terms.months, actor=actor, note=terms.note, payment=txn)
        return
    current = memberships.current_membership(order.person, order.program.code)
    if current and current.expires_at is None:
        return  # lifetime already; the payment is still recorded
    price = order.price
    expires_at = None
    if price and price.duration_days:
        start = current.expires_at if current and current.expires_at else timezone.now()
        expires_at = max(start, timezone.now()) + timedelta(days=price.duration_days)
    level = None
    if order.program.has_levels:
        levels = [lv for lv in ((current.level if current else ""), (price.level if price else "")) if lv]
        level = max(levels, key=Level.rank) if levels else None
    source = {Provider.PAYSTACK: Membership.Source.PAYSTACK, Provider.STRIPE: Membership.Source.STRIPE}.get(
        order.provider, Membership.Source.OFFICE
    )
    memberships.grant(
        order.person, order.program.code, source=source, level=level, expires_at=expires_at,
        actor=actor, note=f"Paid: order {order.reference}", payment=txn,
    )


def _settle(order: Order, payment: ProviderPayment) -> Order:
    """Act on what the provider says about an order's payment."""
    if payment.status == "succeeded":
        return confirm(payment)
    if payment.status in ("failed", "cancelled"):
        Order.objects.filter(pk=order.pk, status=Status.PENDING).update(
            status=Status.FAILED if payment.status == "failed" else Status.CANCELLED, updated_at=timezone.now()
        )
        order.refresh_from_db()
    return order


def refresh_order(order: Order, *, must_answer: bool = False) -> Order:
    """Ask the provider how a waiting order's payment went (the return trip,
    or staff checking). A provider that cannot be reached leaves it waiting;
    with `must_answer` it also raises PaymentUnavailable, so no one mistakes
    silence for "not paid"."""
    if order.status != Status.PENDING or order.provider not in ONLINE_PROVIDERS:
        return order
    try:
        payment = providers.get(order.provider).fetch(order)
    except providers.ProviderError as e:
        logger.warning("Could not check %s with %s: %s", order.reference, order.provider, e)
        if must_answer:
            raise PaymentUnavailable(
                f"{order.get_provider_display()} could not be asked just now, so we don’t know if this was paid. "
                "Try again later, or look on its website."
            ) from None
        return order
    if payment.status == "succeeded" and payment.reference != order.reference:
        logger.error("%s answered for %s about %s", order.provider, payment.reference, order.reference)
        return order
    payment.reference = order.reference
    return _settle(order, payment)


def check_waiting(*, after_minutes: int = 5, days: int = 3) -> dict[str, int]:
    """Ask about every online order still waiting (`check_payments`), for
    people who paid and never came back. One that goes wrong never stops the
    rest; it stays waiting, where staff see it."""
    now = timezone.now()
    waiting = Order.objects.filter(
        status=Status.PENDING, provider__in=ONLINE_PROVIDERS,
        created_at__gt=now - timedelta(days=days), created_at__lt=now - timedelta(minutes=after_minutes),
    ).order_by("created_at")
    counts = {"asked": 0, "paid": 0, "ended": 0, "not answered": 0, "need staff": 0}
    for order in list(waiting):
        counts["asked"] += 1
        try:
            order = refresh_order(order, must_answer=True)
        except PaymentUnavailable:
            counts["not answered"] += 1
            continue
        except PaymentMismatch as e:
            logger.error("Checking waiting payments: %s", e)
            counts["need staff"] += 1
            continue
        except Exception:
            logger.exception("Checking waiting payments: %s", order.reference)
            counts["need staff"] += 1
            continue
        if order.status == Status.PAID:
            counts["paid"] += 1
        elif order.status != Status.PENDING:
            counts["ended"] += 1
    return counts


def handle_webhook(provider: str, body: bytes, headers) -> WebhookEvent:
    """Store a provider notification once and act on it. Raises BadSignature
    for anything not signed by the provider."""
    notice = providers.get(provider).parse_webhook(body, headers)
    event, _ = WebhookEvent.objects.get_or_create(
        provider=provider, event_id=notice.event_id[:255],
        defaults={"type": notice.type[:100], "payload": notice.payload},
    )
    if event.processed_at:
        return event  # a repeated delivery
    payment = notice.payment
    order = Order.objects.filter(reference=payment.reference).first() if payment and payment.reference else None
    try:
        if payment is None:
            event.outcome = "Ignored: not a payment event"
        elif order is None:
            event.outcome = "Ignored: not one of our orders"  # e.g. the old websites' payments
        else:
            order = _settle(order, payment)
            event.outcome = f"Order {order.reference} is {order.status}"
    except PaymentMismatch as e:
        logger.error("Webhook %s: %s", event.event_id, e)
        event.error = str(e)
    event.processed_at = timezone.now()
    event.save(update_fields=["outcome", "error", "processed_at", "updated_at"])
    return event


# --- Office ----------------------------------------------------------------------------


def _check_receipt(provider: str, receipt_number: str, order: Order | None = None) -> None:
    """A receipt number stands for one payment: typed twice, it is usually
    the same money recorded twice."""
    other = (Transaction.objects.filter(provider=provider, provider_ref=receipt_number)
             .exclude(order=order).select_related("order").first())
    if other:
        raise CheckoutRefused(f"{receipt_number} is already recorded: {other.currency} {other.amount_minor / 100:,.2f}, "
                              f"order {other.order.reference}. Check that it isn’t the same payment.")


def _check_paid_at(paid_at: datetime | None) -> None:
    if paid_at and paid_at > timezone.now() + timedelta(days=1):
        raise CheckoutRefused("The payment date hasn’t come yet.")


@transaction.atomic
def record_office_payment(
    *,
    staff: Account,
    purpose: str,
    provider: str,
    amount_minor: int,
    currency: str,
    person: Person | None = None,
    price: Price | None = None,
    program: Program | None = None,
    terms: Terms | None = None,
    campaign: Campaign | None = None,
    receipt_number: str = "",
    paid_at: datetime | None = None,
    note: str = "",
    donor: Donor | None = None,
) -> Order:
    """Money taken by the office (cash, Mobile Money to the office line, bank
    transfer): an order and its transaction at once, then the same fulfilment.
    A membership is bought at a `price`, or given on the office's own `terms`
    for a `program`."""
    if provider not in OFFICE_PROVIDERS:
        raise CheckoutRefused(f"The office records {', '.join(sorted(OFFICE_PROVIDERS))} payments only")
    receipt_number = receipt_number.strip()
    _check_receipt(provider, receipt_number)
    _check_paid_at(paid_at)
    if purpose == Purpose.MEMBERSHIP and person and program and terms:
        usual = Price.objects.filter(program=program).order_by("-is_active", "-created_at").first()
        recipient = usual.recipient if usual else Recipient.FOUNDATION
    elif purpose == Purpose.MEMBERSHIP:
        if person is None or price is None:
            raise CheckoutRefused("A membership payment needs the person and the price paid")
        recipient, program = price.recipient, price.program
    elif purpose == Purpose.DONATION:
        recipient, program = Recipient.FOUNDATION, None
    elif purpose == Purpose.OFFERING:
        recipient, program = Recipient.DR_JAN, None
    else:
        raise CheckoutRefused(f"{purpose} payments cannot be recorded yet")
    order = Order(
        reference=new_reference(), person=person, purpose=purpose, recipient=recipient, program=program, price=price,
        campaign=campaign if purpose == Purpose.DONATION else None, amount_minor=amount_minor, currency=currency,
        provider=provider, email=receipt_email(person), created_by=staff, note=note,
    )
    order.full_clean()
    order.save()
    if donor and purpose != Purpose.MEMBERSHIP:
        DonationDetail.objects.create(order=order, donor_name=donor.name, donor_email=donor.email,
                                      donor_phone=donor.phone, is_anonymous=donor.is_anonymous, message=donor.message)
    return confirm(
        ProviderPayment(
            provider=provider, reference=order.reference, status="succeeded",
            provider_ref=receipt_number or order.reference, amount_minor=amount_minor, currency=currency,
            paid_at=paid_at, channel=provider.lower(),
        ),
        recorded_by=staff, terms=terms,
    )


# What the office may put right on a payment it recorded itself. Money that
# came through Paystack or Stripe is what they say it is.
MONEY_FIELDS = {"provider", "amount_minor", "currency", "paid_at", "receipt_number"}


def _office_transaction(order: Order) -> Transaction:
    """The payment behind an order the office recorded, while it may still be
    put right."""
    if order.provider not in OFFICE_PROVIDERS:
        raise CheckoutRefused("This was paid online, so its amount, date and reference stay as the provider gave them.")
    txn = order.transactions.select_for_update().first()
    if txn is None or order.status != Status.PAID or txn.refunds.exists():
        raise CheckoutRefused("Only a payment that was received and not refunded can be corrected.")
    return txn


@transaction.atomic
def correct_order(order: Order, changes: dict) -> Order:
    """Put right what was typed wrongly. `changes` may hold MONEY_FIELDS (only
    for payments the office recorded), `note`, `campaign`, and `donor` (a dict
    of DonationDetail fields). Never changes a membership."""
    order = Order.objects.select_for_update().get(pk=order.pk)
    gift = order.purpose in (Purpose.DONATION, Purpose.OFFERING)
    if changes.get("campaign") and order.purpose != Purpose.DONATION:
        raise CheckoutRefused("Only donations belong to a campaign.")
    if changes.get("donor") and not gift:
        raise CheckoutRefused("Only gifts have a donor.")
    if MONEY_FIELDS & changes.keys():
        txn = _office_transaction(order)
        provider = changes.get("provider", order.provider)
        if provider not in OFFICE_PROVIDERS:
            raise CheckoutRefused(f"The office records {', '.join(sorted(OFFICE_PROVIDERS))} payments only")
        reference = (changes.get("receipt_number", txn.provider_ref) or "").strip() or order.reference
        _check_receipt(provider, reference, order)
        _check_paid_at(changes.get("paid_at"))
        order.provider = txn.provider = provider
        order.amount_minor = txn.amount_minor = changes.get("amount_minor", order.amount_minor)
        order.currency = txn.currency = changes.get("currency", order.currency)
        order.paid_at = changes.get("paid_at") or order.paid_at
        txn.provider_ref, txn.channel = reference, provider.lower()
        txn.full_clean()
        txn.save()
    if "note" in changes:
        order.note = changes["note"]
    if "campaign" in changes:
        order.campaign = changes["campaign"]
    order.full_clean()
    order.save()
    if changes.get("donor"):
        DonationDetail.objects.update_or_create(order=order, defaults=changes["donor"])
    return order


@transaction.atomic
def remove_office_payment(order: Order) -> None:
    """Take out a payment the office recorded by mistake (the wrong person,
    the same money twice). Money that was really received and given back is a
    refund instead, and a payment that gave a membership stays in its history."""
    order = Order.objects.select_for_update().get(pk=order.pk)
    txn = _office_transaction(order)
    if txn.membership_events.exists():
        raise CheckoutRefused("This payment is part of a membership’s history. Correct it, or record a refund instead.")
    txn.delete()
    order.delete()


@transaction.atomic
def record_refund(txn: Transaction, *, amount_minor: int, reason: str, staff: Account, provider_ref: str = "") -> Refund:
    """Record money given back (the refund itself is made in the provider's
    dashboard or in cash). A refund does not end a membership: staff revoke it
    separately if they mean to."""
    txn = Transaction.objects.select_for_update().get(pk=txn.pk)
    refunded = txn.refunds.filter(status=Refund.Status.DONE).aggregate(s=Sum("amount_minor"))["s"] or 0
    if amount_minor <= 0 or refunded + amount_minor > txn.amount_minor:
        raise CheckoutRefused(f"At most {txn.currency} {(txn.amount_minor - refunded) / 100:,.2f} can be refunded")
    refund = Refund.objects.create(transaction=txn, amount_minor=amount_minor, reason=reason,
                                   provider_ref=provider_ref, recorded_by=staff)
    full = refunded + amount_minor == txn.amount_minor
    txn.status = Transaction.Status.REFUNDED if full else Transaction.Status.PARTLY_REFUNDED
    txn.save(update_fields=["status", "updated_at"])
    order = txn.order
    if full and not order.transactions.exclude(status=Transaction.Status.REFUNDED).exists():
        order.status = Status.REFUNDED
        order.save(update_fields=["status", "updated_at"])
    return refund


# --- Totals ----------------------------------------------------------------------------


def received(orders) -> list[dict]:
    """Money received for `orders` (a queryset), per currency and less
    refunds: [{currency, amount_minor, count}]. Currencies are never added
    together; an order refunded in full is not counted."""
    ids = orders.order_by().values("pk")
    refunded = dict(Refund.objects.filter(status=Refund.Status.DONE, transaction__order__in=ids)
                    .values_list("transaction__currency").annotate(total=Sum("amount_minor")))
    rows = (Transaction.objects.filter(order__in=ids).order_by().values("currency")
            .annotate(total=Sum("amount_minor"),
                      n=Count("order_id", distinct=True, filter=~Q(status=Transaction.Status.REFUNDED))))
    return sorted(({"currency": r["currency"], "amount_minor": r["total"] - refunded.get(r["currency"], 0), "count": r["n"]}
                   for r in rows if r["n"]), key=lambda r: r["currency"])


def campaign_totals(campaigns) -> dict:
    """{campaign id: (raised_minor, gift_count, donor_count)}: money confirmed
    in the campaign's own currency, less refunds. Donors are counted once
    each: by person, else by the donor's email, else by gift."""
    by_id = {c.id: c for c in campaigns}
    if not by_id:
        return {}
    in_currency = Q()
    for c in by_id.values():
        in_currency |= Q(order__campaign_id=c.id, currency=c.currency)
    donor = Coalesce(Cast("order__person_id", CharField()), NullIf(Lower("order__donation_detail__donor_email"), Value("")),
                     NullIf(Lower("order__email"), Value("")), Cast("order_id", CharField()))
    rows = (Transaction.objects.filter(in_currency).values("order__campaign_id")
            .annotate(total=Sum("amount_minor"), gifts=Count("order_id", distinct=True), donors=Count(donor, distinct=True)))
    refunds = (Refund.objects.filter(status=Refund.Status.DONE)
               .filter(Q(transaction__in=Transaction.objects.filter(in_currency)))
               .values("transaction__order__campaign_id").annotate(total=Sum("amount_minor")))
    refunded = {r["transaction__order__campaign_id"]: r["total"] for r in refunds}
    return {r["order__campaign_id"]: (r["total"] - refunded.get(r["order__campaign_id"], 0), r["gifts"], r["donors"])
            for r in rows}


# --- Import from the old systems (apps/legacy) ------------------------------------------


@transaction.atomic
def import_order(
    *,
    reference: str,
    purpose: str,
    recipient: str,
    amount_minor: int,
    currency: str,
    provider: str,
    status: str,
    created_at: datetime,
    provider_ref: str = "",
    paid_at: datetime | None = None,
    person: Person | None = None,
    program: Program | None = None,
    price: Price | None = None,
    campaign: Campaign | None = None,
    email: str = "",
    note: str = "",
    donor: Donor | None = None,
    raw: dict | None = None,
) -> Order:
    """A payment as it stood in an old system: the order, and its transaction
    when the money was received. Gives nothing: memberships are imported as
    they stood (memberships.services.import_membership)."""
    order = Order(
        reference=reference, person=person, purpose=purpose, recipient=recipient, program=program, price=price,
        campaign=campaign, amount_minor=amount_minor, currency=currency, provider=provider, email=email[:254],
        status=status, paid_at=paid_at if status in (Status.PAID, Status.REFUNDED) else None, note=note,
    )
    order.full_clean()
    order.save()
    Order.objects.filter(pk=order.pk).update(created_at=created_at)
    if donor:
        DonationDetail.objects.create(order=order, donor_name=donor.name[:150], donor_email=donor.email[:254],
                                      donor_phone=donor.phone[:40], is_anonymous=donor.is_anonymous, message=donor.message)
    if status in (Status.PAID, Status.REFUNDED):
        txn = Transaction.objects.create(
            order=order, provider=provider, provider_ref=provider_ref or reference, amount_minor=amount_minor,
            currency=currency, verified_at=paid_at or created_at, raw=raw or {},
            status=Transaction.Status.REFUNDED if status == Status.REFUNDED else Transaction.Status.SUCCEEDED,
        )
        if status == Status.REFUNDED:
            Refund.objects.create(transaction=txn, amount_minor=amount_minor, reason="Refunded in the old system")
    return order
