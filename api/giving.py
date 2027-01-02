"""
Giving in the app: causes, one-time gifts, a person's giving and receipts,
and monthly partnerships.

Causes are the campaigns taking donations (the websites read the same ones
at /v1/campaigns); the app's extras (category, featured, amounts and what
they do, progress notes) come from apps/giving. Gifts are payment orders:
start one here, open `checkout_url`, then call `.../verify` (the provider's
webhook confirms it too). Only `payments.services.confirm` decides paid.

Amounts are minor units (pesewas). Refusals are 422 with a `code` in the
detail entry the app acts on: bad_amount, bad_name, bad_email, cause_closed,
bad_plan, bad_day, already_partner, not_active, bad_months, refused.
"""

from datetime import date, datetime
from uuid import UUID

from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Field, Router, Schema, Status
from ninja.errors import HttpError

from apps.content.models import Campaign
from apps.giving import services
from apps.giving.models import CauseCategory, CauseUpdate, GivingPlan, MonthlyGift
from apps.giving.services import Giver
from apps.payments import services as payments
from apps.payments.models import Order, Provider
from apps.payments.services import PaymentUnavailable

from .security import bearer_auth, optional_bearer_auth, signed_in_account

router = Router(tags=["giving"])


# --- Schemas -----------------------------------------------------------------------------


class CauseOut(Schema):
    id: UUID
    slug: str
    title: str
    description: str
    image_url: str | None
    type: str = Field(description="SPECIFIC (has a goal) or ONGOING.")
    category: str
    category_slug: str
    currency: str
    has_goal: bool
    goal_minor: int
    raised_minor: int
    progress_percent: int
    goal_reached: bool
    givers_count: int
    impact_statement: str
    is_featured: bool


class CauseNewsOut(Schema):
    body: str
    posted_at: datetime


class AmountImpactOut(Schema):
    amount_minor: int
    text: str


class CauseDetailOut(CauseOut):
    content: str = Field(description="Markdown.")
    latest_update: CauseNewsOut | None
    suggested_amounts_minor: list[int]
    amount_impacts: list[AmountImpactOut]


class CategoryOut(Schema):
    slug: str
    name: str


class CausesOut(Schema):
    results: list[CauseOut]
    categories: list[CategoryOut] = Field(description="Only categories that have open causes.")


class RefOut(Schema):
    id: UUID
    name: str


class CauseRefOut(Schema):
    id: UUID
    title: str


class GivingCardOut(Schema):
    brand: str
    last4: str


class MonthlyOut(Schema):
    id: UUID
    status: str = Field(description="PENDING, ACTIVE, PAUSED or CANCELLED.")
    amount_minor: int
    currency: str
    plan: RefOut | None
    cause: CauseRefOut | None = Field(description="null: where it is needed most.")
    day_of_month: int
    next_charge_date: date | None
    paused_until: date | None
    card: GivingCardOut
    charged_automatically: bool = Field(description="False until monthly charging is built (D-400).")
    since: datetime | None
    gifts_count: int
    gifts_total_minor: int


class MonthlyEnvelope(Schema):
    monthly: MonthlyOut | None


class GivingMeOut(Schema):
    year: int
    year_total_minor: int
    currency: str
    monthly: MonthlyOut | None


class HomeOut(Schema):
    featured: CauseOut | None
    causes: list[CauseOut]
    causes_count: int
    standard_amounts_minor: list[int]
    me: GivingMeOut | None = Field(description="Signed-in people only.")


class PlanOut(Schema):
    id: UUID
    name: str
    amount_minor: int
    currency: str
    description: str
    highlighted: bool


class PlansOut(Schema):
    plans: list[PlanOut]
    days: list[int]
    min_minor: int
    max_minor: int
    currency: str


class GiftIn(Schema):
    amount_minor: int
    return_url: str = Field(..., max_length=500, description="Where the provider sends the person back to.")
    cause_id: UUID | None = Field(None, description="Leave out for where it is needed most.")
    name: str = Field("", max_length=150, description="Guests: required.")
    email: str = Field("", max_length=254, description="Guests: required, for the receipt.")
    phone: str = Field("", max_length=40)
    is_anonymous: bool = False


class GivingCheckoutOut(Schema):
    reference: str
    checkout_url: str
    callback_url: str = Field(description="The return_url: the checkout is over when the page reaches it.")
    amount_minor: int
    currency: str
    access_code: str | None = Field(description="Paystack's, for its in-app SDK.")
    monthly_id: UUID | None = None


class CauseProgressOut(Schema):
    id: UUID
    title: str
    has_goal: bool
    raised_minor: int
    goal_minor: int
    progress_percent: int


class GiftStatusOut(Schema):
    reference: str
    status: str = Field(description="The order's: PENDING, PAID, FAILED, CANCELLED or REFUNDED.")
    amount_minor: int
    currency: str
    receipt_number: str = Field(description="Once paid.")
    gift_id: UUID | None = Field(description="Once paid.")
    channel: str
    last4: str
    cause: CauseProgressOut | None = Field(description="Its progress now.")
    donor_name: str = Field(description="Empty when anonymous, or when the gift is another person's.")
    is_anonymous: bool
    monthly: MonthlyOut | None = None
    monthly_started: bool = False


class GiftOut(Schema):
    id: UUID
    amount_minor: int
    currency: str
    status: str = Field(description="PAID or REFUNDED.")
    recorded_by_office: bool
    method: str = Field(description="PAYSTACK, STRIPE, CASH, MOMO or BANK.")
    channel: str
    last4: str
    cause: CauseRefOut | None
    monthly: bool
    donated_at: datetime | None
    receipt_number: str
    provider_reference: str = Field(description="Masked.")
    shown_as: str = Field(description="The name on the receipt; 'Anonymous' when anonymous.")
    is_anonymous: bool


class GroupOut(Schema):
    key: str = Field(description="cause-<id>, general or monthly.")
    kind: str = Field(description="cause, general or monthly.")
    label: str


class GroupTotalOut(GroupOut):
    amount_minor: int
    count: int


class SummaryOut(Schema):
    year: int
    currency: str
    total_minor: int
    count: int
    causes_count: int
    by_cause: list[GroupTotalOut]
    is_final: bool = Field(description="The year is over.")
    receipt_numbers: list[str]
    years: list[int]
    recent: list[GiftOut]
    monthly: MonthlyOut | None
    name: str


class GivingHistoryOut(Schema):
    year: int
    years: list[int]
    causes: list[GroupOut]
    results: list[GiftOut]


class GivingSentOut(Schema):
    status: str
    email: str


class MonthlyIn(Schema):
    day_of_month: int
    return_url: str = Field(..., max_length=500)
    amount_minor: int | None = Field(None, description="Defaults to the plan's.")
    plan_id: UUID | None = None
    cause_id: UUID | None = None


class MonthlyPatch(Schema):
    """Only what is sent changes. cause_id null: where it is needed most."""

    amount_minor: int | None = None
    day_of_month: int | None = None
    plan_id: UUID | None = None
    cause_id: UUID | None = None


class PauseIn(Schema):
    months: int


class GivingCancelIn(Schema):
    reason: str = Field("", description="MONEY_TIGHT, GIVING_ANOTHER_WAY, CARD_CHANGED or OTHER.")


# --- Builders ------------------------------------------------------------------------------


def _image(asset) -> str | None:
    return (asset.thumbnail or None) if asset else None


def _cause(c: Campaign, totals: dict, givers: dict | None = None) -> dict:
    raised, _gifts, donors = totals.get(c.id, (0, 0, 0))
    detail = services.detail_of(c)
    has_goal = c.type == Campaign.Type.SPECIFIC and c.goal_amount_minor > 0
    return dict(
        id=c.id, slug=c.slug, title=c.title, description=c.summary, image_url=_image(c.cover), type=c.type,
        category=detail.category.name if detail and detail.category else "",
        category_slug=detail.category.slug if detail and detail.category else "",
        currency=c.currency, has_goal=has_goal, goal_minor=c.goal_amount_minor, raised_minor=raised,
        progress_percent=min(100, raised * 100 // c.goal_amount_minor) if has_goal else 0,
        goal_reached=has_goal and raised >= c.goal_amount_minor, givers_count=donors,
        impact_statement=c.impact_statement, is_featured=bool(detail and detail.is_featured),
    )


def _cause_detail(c: Campaign) -> dict:
    detail = services.detail_of(c)
    update = CauseUpdate.objects.filter(campaign=c, is_published=True, posted_at__lte=timezone.now()).first()
    low, high = services.gift_limits(c.currency) if c.currency in ("GHS", "USD") else services.gift_limits()
    return dict(
        _cause(c, payments.campaign_totals([c])), content=c.body,
        latest_update=dict(body=update.body, posted_at=update.posted_at) if update else None,
        suggested_amounts_minor=services.offered_amounts(detail, c.currency if c.currency in ("GHS", "USD") else "GHS"),
        amount_impacts=[i for i in (detail.amount_impacts if detail else []) if low <= i["amount_minor"] <= high],
    )


def _monthly(gift: MonthlyGift | None) -> dict | None:
    if gift is None:
        return None
    card = payments.payment_card(gift.first_order)
    data = dict(
        id=gift.id, status=gift.status, amount_minor=gift.amount_minor, currency=gift.currency,
        plan=dict(id=gift.plan_id, name=gift.plan.name) if gift.plan_id else None,
        cause=dict(id=gift.campaign_id, title=gift.campaign.title) if gift.campaign_id else None,
        day_of_month=gift.day_of_month, next_charge_date=gift.next_charge_date if gift.running else None,
        paused_until=gift.paused_until, card=dict(brand=card["brand"], last4=card["last4"]),
        charged_automatically=False, since=None, gifts_count=0, gifts_total_minor=0,
    )
    if gift.running:
        data.update(services.stats(gift))
    return data


def _masked(value: str) -> str:
    return value if len(value) <= 8 else f"{value[:4]}•••{value[-3:]}"


def _gift(o: Order) -> dict:
    detail = getattr(o, "donation_detail", None)
    anonymous = bool(detail and detail.is_anonymous)
    card = payments.payment_card(o)
    txn = o.transactions.order_by("verified_at").first()
    name = (detail.donor_name if detail else "") or (o.person.name if o.person_id else "")
    return dict(
        id=o.id, amount_minor=o.amount_minor, currency=o.currency, status=o.status,
        recorded_by_office=o.provider not in (Provider.PAYSTACK, Provider.STRIPE), method=o.provider,
        channel=card["channel"], last4=card["last4"],
        cause=dict(id=o.campaign_id, title=o.campaign.title) if o.campaign_id else None,
        monthly=services.is_monthly(o), donated_at=o.paid_at, receipt_number=o.reference if o.paid_at else "",
        provider_reference=_masked(txn.provider_ref if txn else ""),
        shown_as="Anonymous" if anonymous else name, is_anonymous=anonymous,
    )


def _status(order: Order, viewer) -> dict:
    detail = getattr(order, "donation_detail", None)
    anonymous = bool(detail and detail.is_anonymous)
    own = order.person_id is None or (viewer is not None and viewer.person_id == order.person_id)
    card = payments.payment_card(order) if order.paid_at else {"channel": "", "last4": ""}
    cause = None
    if order.campaign_id:
        c = order.campaign
        progress = _cause(c, payments.campaign_totals([c]))
        cause = {k: progress[k] for k in ("id", "title", "has_goal", "raised_minor", "goal_minor", "progress_percent")}
    paid = order.status in (Order.Status.PAID, Order.Status.REFUNDED)
    return dict(
        reference=order.reference, status=order.status, amount_minor=order.amount_minor, currency=order.currency,
        receipt_number=order.reference if paid else "", gift_id=order.id if paid else None,
        channel=card["channel"], last4=card["last4"], cause=cause,
        donor_name="" if anonymous or not own or not detail else detail.donor_name, is_anonymous=anonymous,
    )


def _checkout(order: Order, return_url: str, **extra) -> dict:
    try:
        checkout = payments.start_checkout(order, return_url)
    except payments.CheckoutRefused as e:
        raise services.refuse("refused", str(e), "return_url") from None
    except PaymentUnavailable as e:
        raise HttpError(503, str(e)) from None
    return dict(reference=order.reference, checkout_url=checkout.url, callback_url=return_url,
                amount_minor=order.amount_minor, currency=order.currency,
                access_code=checkout.extra.get("access_code"), **extra)


def _return_url(url: str) -> str:
    if not payments.is_allowed_return_url(url):
        raise services.refuse("refused", "return_url is not one of our sites or apps", "return_url")
    return url


def _person(request):
    return signed_in_account(request).person


def _year(year: int | None) -> int:
    return year or timezone.localdate().year


# --- Causes and plans ----------------------------------------------------------------------


@router.get("/home", response=HomeOut, auth=optional_bearer_auth, summary="Give: featured cause, causes, my year")
def home(request):
    causes = list(services.open_causes())
    top = services.featured(causes)
    totals = payments.campaign_totals(causes)
    rest = [c for c in causes if c is not top][:services.HOME_CAUSES]
    account = signed_in_account(request)
    me = None
    if account is not None:
        year = timezone.localdate().year
        data = services.summary(account.person, year)
        me = dict(year=year, year_total_minor=data["total_minor"], currency=data["currency"],
                  monthly=_monthly(services.current(account.person)))
    return dict(featured=_cause(top, totals) if top else None, causes=[_cause(c, totals) for c in rest],
                causes_count=len(causes), standard_amounts_minor=services.offered_amounts(None), me=me)


@router.get("/causes", response=CausesOut, auth=None, summary="Causes taking gifts")
def causes(request, category: str = ""):
    qs = services.open_causes()
    if category:
        qs = qs.filter(giving_detail__category__slug=category)
    rows = list(qs)
    used = CauseCategory.objects.filter(causes__campaign__status=Campaign.Status.ACTIVE).distinct()
    totals = payments.campaign_totals(rows)
    return dict(results=[_cause(c, totals) for c in rows], categories=list(used.values("slug", "name")))


@router.get("/causes/{slug}", response=CauseDetailOut, auth=None, summary="A cause")
def cause(request, slug: str):
    return _cause_detail(get_object_or_404(services.open_causes(), slug=slug))


@router.get("/plans", response=PlansOut, auth=None, summary="Monthly amounts offered")
def plans(request):
    low, high = services.gift_limits()
    rows = GivingPlan.objects.filter(is_active=True, currency=services.CURRENCY)
    return dict(plans=[dict(id=p.id, name=p.name, amount_minor=p.amount_minor, currency=p.currency,
                            description=p.description, highlighted=p.is_highlighted) for p in rows],
                days=list(services.STANDARD_DAYS), min_minor=low, max_minor=high, currency=services.CURRENCY)


# --- One-time gifts ------------------------------------------------------------------------


@router.post("/gifts", response={201: GivingCheckoutOut}, auth=optional_bearer_auth, summary="Start a gift")
def start_gift(request, body: GiftIn):
    account = signed_in_account(request)
    return_url = _return_url(body.return_url)
    try:
        order = services.start_gift(
            person=account.person if account else None, amount_minor=body.amount_minor, cause_id=body.cause_id,
            giver=Giver(name=body.name, email=body.email, phone=body.phone, is_anonymous=body.is_anonymous))
    except PaymentUnavailable as e:
        raise HttpError(503, str(e)) from None
    return Status(201, _checkout(order, return_url))


@router.post("/gifts/{reference}/verify", response=GiftStatusOut, auth=optional_bearer_auth,
             summary="Check a gift with the provider")
def verify_gift(request, reference: str):
    """Call it while the gift is processing: confirms it if the provider has
    the money (as the webhook does); otherwise it stays PENDING."""
    order = get_object_or_404(services.gift_orders(), reference=reference)
    order = payments.refresh_order(order)
    order = services.gift_orders().get(pk=order.pk)
    return _status(order, signed_in_account(request))


@router.get("/receipts/{reference}", response=GiftOut, auth=optional_bearer_auth, summary="A gift's receipt")
def receipt(request, reference: str):
    """By the reference only the paying device holds. A signed-in person's
    gift is shown only to them."""
    order = get_object_or_404(services.gift_orders().filter(status__in=services.GIFT_STATUSES), reference=reference)
    if order.person_id is not None:
        account = signed_in_account(request)
        if account is None or account.person_id != order.person_id:
            raise HttpError(404, "Not found")
    return _gift(order)


# --- My giving -----------------------------------------------------------------------------


@router.get("/mine/summary", response=SummaryOut, auth=bearer_auth, summary="My giving this year")
def my_summary(request, year: int | None = None):
    person = _person(request)
    data = services.summary(person, _year(year))
    gifts = data.pop("gifts")
    return dict(data, receipt_numbers=[g.reference for g in gifts], years=services.years_of(person),
                recent=[_gift(g) for g in services.mine(person)[:3]], monthly=_monthly(services.current(person)),
                name=person.name)


@router.get("/mine/history", response=GivingHistoryOut, auth=bearer_auth, summary="My gifts in a year")
def my_history(request, year: int | None = None, cause: str = ""):
    """`cause`: a cause id, `general` or `monthly`. Refunded gifts are listed."""
    person = _person(request)
    gifts, groups = services.history(person, _year(year), cause)
    return dict(year=_year(year), years=services.years_of(person), causes=groups, results=[_gift(g) for g in gifts])


@router.get("/mine/gifts/{gift_id}", response=GiftOut, auth=bearer_auth, summary="One of my gifts")
def my_gift(request, gift_id: UUID):
    return _gift(get_object_or_404(services.mine(_person(request)), id=gift_id))


@router.post("/mine/summary/{year}/email", response=GivingSentOut, auth=bearer_auth,
             summary="Email my year's summary to me")
def email_summary(request, year: int):
    """Always to the person's own email, never one the app sends."""
    email = services.send_summary(_person(request), year)
    if not email:
        raise services.refuse("no_email", "Your record has no email.")
    return dict(status="sent", email=email)


# --- Monthly partnership -------------------------------------------------------------------


def _my_monthly(request, monthly_id: UUID) -> MonthlyGift:
    return get_object_or_404(MonthlyGift.objects.select_related("campaign", "plan", "first_order"),
                             id=monthly_id, person=_person(request))


@router.get("/monthly", response=MonthlyEnvelope, auth=bearer_auth, summary="My monthly partnership")
def my_monthly(request):
    return dict(monthly=_monthly(services.current(_person(request))))


@router.post("/monthly", response={201: GivingCheckoutOut}, auth=bearer_auth, summary="Start a monthly partnership")
def start_monthly(request, body: MonthlyIn):
    """Pays the first gift through checkout; the partnership starts when it
    is confirmed. Later months are not charged automatically yet (D-400)."""
    return_url = _return_url(body.return_url)
    try:
        gift = services.start_monthly(_person(request), day_of_month=body.day_of_month, amount_minor=body.amount_minor,
                                      plan_id=body.plan_id, cause_id=body.cause_id)
    except PaymentUnavailable as e:
        raise HttpError(503, str(e)) from None
    return Status(201, _checkout(gift.first_order, return_url, monthly_id=gift.id))


@router.post("/monthly/{reference}/verify", response=GiftStatusOut, auth=bearer_auth,
             summary="Check a partnership's first gift")
def verify_monthly(request, reference: str):
    gift = get_object_or_404(MonthlyGift.objects.select_related("first_order"), first_order__reference=reference,
                             person=_person(request))
    payments.refresh_order(gift.first_order)
    gift = MonthlyGift.objects.select_related("campaign", "plan", "first_order").get(pk=gift.pk)
    order = services.gift_orders().get(pk=gift.first_order_id)
    return dict(_status(order, signed_in_account(request)), monthly=_monthly(gift), monthly_started=gift.running)


@router.patch("/monthly/{monthly_id}", response=MonthlyEnvelope, auth=bearer_auth, summary="Change my partnership")
def change_monthly(request, monthly_id: UUID, body: MonthlyPatch):
    changes = body.dict(exclude_unset=True)
    gift = services.update_monthly(_my_monthly(request, monthly_id), **changes)
    return dict(monthly=_monthly(MonthlyGift.objects.select_related("campaign", "plan", "first_order").get(pk=gift.pk)))


@router.post("/monthly/{monthly_id}/pause", response=MonthlyEnvelope, auth=bearer_auth, summary="Pause 1–3 months")
def pause_monthly(request, monthly_id: UUID, body: PauseIn):
    gift = services.pause_monthly(_my_monthly(request, monthly_id), body.months)
    return dict(monthly=_monthly(gift))


@router.post("/monthly/{monthly_id}/resume", response=MonthlyEnvelope, auth=bearer_auth, summary="End a pause")
def resume_monthly(request, monthly_id: UUID):
    return dict(monthly=_monthly(services.resume_monthly(_my_monthly(request, monthly_id))))


@router.post("/monthly/{monthly_id}/cancel", response=MonthlyEnvelope, auth=bearer_auth, summary="Stop it")
def cancel_monthly(request, monthly_id: UUID, body: GivingCancelIn | None = None):
    gift = services.cancel_monthly(_my_monthly(request, monthly_id), body.reason if body else "")
    return dict(monthly=_monthly(gift))
