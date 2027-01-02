"""
Giving rules: causes as the app shows them, gifts, a person's giving, and
monthly partnerships.

Every gift is a DONATION order made by `payments.services.create_order` and
confirmed only by `payments.services.confirm` (return trip, webhook or the
office). This module never decides that money arrived; when a partnership's
first gift is confirmed, `confirm` calls `_first_gift_paid` (registered in
apps.py), which starts the partnership in the same transaction.

Refusals are ValidationErrors with a `code` the app acts on (422).
"""

import calendar
from dataclasses import dataclass
from datetime import date

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone

from apps.content.models import Campaign
from apps.payments import services as payments
from apps.payments.models import Order, Purpose
from apps.people.models import Person

from .models import CauseDetail, GivingPlan, MonthlyGift, MonthlyGiftOrder

# The amounts offered when a cause sets none, in minor units (GHS 50 … 1,000).
STANDARD_AMOUNTS_MINOR = (5_000, 10_000, 20_000, 50_000, 100_000)
# The days offered for a monthly gift; any 1–28 is accepted.
STANDARD_DAYS = (1, 15, 25)
HOME_CAUSES = 4
CURRENCY = "GHS"  # the app gives in cedis
GIFT_STATUSES = (Order.Status.PAID, Order.Status.REFUNDED)
MEMBER_CANCEL_REASONS = {"MONEY_TIGHT", "GIVING_ANOTHER_WAY", "CARD_CHANGED", "OTHER"}


def refuse(code: str, message: str, field: str | None = None):
    error = ValidationError(message, code=code)
    return ValidationError({field: error}) if field else error


# --- Causes ------------------------------------------------------------------------------


def open_causes():
    return (Campaign.objects.filter(status=Campaign.Status.ACTIVE)
            .select_related("cover", "giving_detail__category").order_by("position", "-created_at"))


def detail_of(campaign: Campaign) -> CauseDetail | None:
    try:
        return campaign.giving_detail
    except CauseDetail.DoesNotExist:
        return None


def featured(causes: list[Campaign]) -> Campaign | None:
    marked = [c for c in causes if (d := detail_of(c)) and d.is_featured]
    return max(marked, key=lambda c: detail_of(c).updated_at) if marked else None


def gift_limits(currency: str = CURRENCY) -> tuple[int, int]:
    """A cause gift's limits: the same as any Foundation donation."""
    return settings.GIFT_LIMITS_MINOR["DONATION"][currency]


def offered_amounts(detail: CauseDetail | None, currency: str = CURRENCY) -> list[int]:
    low, high = gift_limits(currency)
    amounts = [a for a in (detail.suggested_amounts_minor if detail else []) if low <= a <= high]
    return amounts or [a for a in STANDARD_AMOUNTS_MINOR if low <= a <= high]


def open_cause(cause_id) -> Campaign:
    campaign = Campaign.objects.filter(id=cause_id, status=Campaign.Status.ACTIVE).first() if cause_id else None
    if campaign is None:
        raise refuse("cause_closed", "Choose a cause that is taking gifts.", "cause_id")
    return campaign


# --- Gifts -------------------------------------------------------------------------------


@dataclass
class Giver:
    name: str = ""
    email: str = ""
    phone: str = ""
    is_anonymous: bool = False


def _checked_amount(amount_minor: int | None, currency: str) -> int:
    low, high = gift_limits(currency)
    if amount_minor is None or not low <= amount_minor <= high:
        raise refuse("bad_amount", f"Give between {currency} {low / 100:,.2f} and {currency} {high / 100:,.2f}.",
                     "amount_minor")
    return amount_minor


def start_gift(*, person: Person | None, amount_minor: int | None, cause_id=None, giver: Giver,
               currency: str = CURRENCY) -> Order:
    """A one-time gift's order, waiting for checkout. Guests give a name and
    an email for the receipt; a signed-in person's receipt goes to their own."""
    amount_minor = _checked_amount(amount_minor, currency)
    campaign = open_cause(cause_id) if cause_id else None
    if person is None:
        if len(giver.name.strip()) < 2:
            raise refuse("bad_name", "Enter your name.", "name")
        if "@" not in giver.email:
            raise refuse("bad_email", "Enter an email for the receipt.", "email")
    donor = payments.Donor(name=giver.name.strip() or (person.name if person else ""), email=giver.email.strip(),
                           phone=giver.phone.strip(), is_anonymous=giver.is_anonymous)
    try:
        return payments.create_order(purpose=Purpose.DONATION, currency=currency, person=person,
                                     campaign_slug=campaign.slug if campaign else None, amount_minor=amount_minor,
                                     email="" if person else donor.email, donor=donor)
    except payments.CheckoutRefused as e:
        raise refuse("refused", str(e)) from None


def gift_orders():
    return Order.objects.filter(purpose=Purpose.DONATION).select_related(
        "campaign", "donation_detail", "monthly_link", "monthly_setup")


def is_monthly(order: Order) -> bool:
    return hasattr(order, "monthly_link") or hasattr(order, "monthly_setup")


def mine(person: Person):
    """Every gift of the person's that happened (online or recorded by the
    office); refunds stay listed. Waiting and failed attempts are left out."""
    return gift_orders().filter(person=person, status__in=GIFT_STATUSES).order_by("-paid_at", "-created_at")


def group_of(order: Order) -> tuple[str, str, str]:
    """(key, kind, label): how a gift is grouped in totals and filters."""
    if is_monthly(order):
        return "monthly", "monthly", "Monthly partnership"
    if order.campaign_id:
        return f"cause-{order.campaign_id}", "cause", order.campaign.title
    return "general", "general", "Where it is needed most"


def years_of(person: Person) -> list[int]:
    years = {d.year for d in mine(person).exclude(paid_at=None).dates("paid_at", "year")}
    years.add(timezone.localdate().year)
    return sorted(years, reverse=True)


def summary(person: Person, year: int, currency: str = CURRENCY) -> dict:
    """The year's totals: paid gifts in `currency` (refunds out), largest
    group first."""
    gifts = [g for g in mine(person).filter(paid_at__year=year, status=Order.Status.PAID, currency=currency)]
    groups: dict[str, dict] = {}
    for gift in gifts:
        key, kind, label = group_of(gift)
        group = groups.setdefault(key, {"key": key, "kind": kind, "label": label, "amount_minor": 0, "count": 0})
        group["amount_minor"] += gift.amount_minor
        group["count"] += 1
    by_cause = sorted(groups.values(), key=lambda g: (-g["amount_minor"], g["label"]))
    return {
        "year": year, "currency": currency, "total_minor": sum(g.amount_minor for g in gifts), "count": len(gifts),
        "causes_count": len(by_cause), "by_cause": by_cause, "is_final": year < timezone.localdate().year,
        "gifts": gifts,
    }


def history(person: Person, year: int, group: str = "") -> tuple[list[Order], list[dict]]:
    """A year's gifts, optionally of one group (`monthly`, `general` or a
    cause id), and the groups that year has."""
    gifts = list(mine(person).filter(paid_at__year=year))
    options = {}
    for gift in gifts:
        key, kind, label = group_of(gift)
        options.setdefault(key, {"key": key, "kind": kind, "label": label})
    if group:
        wanted = group if group in ("monthly", "general") else f"cause-{group}"
        gifts = [g for g in gifts if group_of(g)[0] == wanted]
    return gifts, sorted(options.values(), key=lambda o: o["label"])


def send_summary(person: Person, year: int) -> str:
    """Email the year's summary to the person's own address (after commit).
    Returns the address, or "" when they have none."""
    email = payments.receipt_email(person)
    if not email:
        return ""
    data = summary(person, year)
    lines = [f"{g['label']}: {data['currency']} {g['amount_minor'] / 100:,.2f}" for g in data["by_cause"]]
    receipts = [f"{g.paid_at:%d %b} · {g.reference} · {g.currency} {g.amount_minor / 100:,.2f}" for g in data["gifts"]]
    context = {"name": person.given_name, "year": year, "total": f"{data['currency']} {data['total_minor'] / 100:,.2f}",
               "count": data["count"], "lines": lines, "receipts": receipts, "is_final": data["is_final"]}
    from apps.core import mail

    transaction.on_commit(lambda: mail.send_templated("giving/email/summary", email, context))
    return email


# --- Monthly dates -------------------------------------------------------------------------


def add_months(day_of_month: int, base: date, months: int) -> date:
    """The `day_of_month` (1–28) of the month `months` after `base`'s."""
    index = base.year * 12 + (base.month - 1) + months
    year, month = divmod(index, 12)
    return date(year, month + 1, min(day_of_month, calendar.monthrange(year, month + 1)[1]))


def next_occurrence(day_of_month: int, today: date | None = None) -> date:
    """The chosen day's next date strictly after today."""
    today = today or timezone.localdate()
    this_month = add_months(day_of_month, today, 0)
    return this_month if this_month > today else add_months(day_of_month, today, 1)


def _day(day_of_month) -> int:
    if not isinstance(day_of_month, int) or not 1 <= day_of_month <= 28:
        raise refuse("bad_day", "Choose a day from 1 to 28.", "day_of_month")
    return day_of_month


# --- Monthly partnerships ------------------------------------------------------------------


def refresh_pause(gift: MonthlyGift, today: date | None = None) -> MonthlyGift:
    """A pause ends by itself on `paused_until`."""
    today = today or timezone.localdate()
    if gift.status == MonthlyGift.Status.PAUSED and gift.paused_until and gift.paused_until <= today:
        gift.status, gift.next_charge_date, gift.paused_until = MonthlyGift.Status.ACTIVE, gift.paused_until, None
        gift.save(update_fields=["status", "next_charge_date", "paused_until", "updated_at"])
    return gift


def current(person: Person) -> MonthlyGift | None:
    gift = (MonthlyGift.objects.filter(person=person, status__in=[MonthlyGift.Status.ACTIVE, MonthlyGift.Status.PAUSED])
            .select_related("campaign", "plan", "first_order").first())
    return refresh_pause(gift) if gift else None


def start_monthly(person: Person, *, day_of_month, amount_minor: int | None = None, plan_id=None,
                  cause_id=None) -> MonthlyGift:
    """A partnership waiting for its first gift, and that gift's order."""
    plan = None
    if plan_id:
        plan = GivingPlan.objects.filter(id=plan_id, is_active=True).first()
        if plan is None:
            raise refuse("bad_plan", "Choose one of the plans offered.", "plan_id")
    day = _day(day_of_month)
    amount = _checked_amount(amount_minor if amount_minor is not None else (plan.amount_minor if plan else None),
                             CURRENCY)
    campaign = open_cause(cause_id) if cause_id else None
    with transaction.atomic():
        Person.objects.select_for_update().get(pk=person.pk)  # one start at a time per person
        if current(person) is not None:
            raise refuse("already_partner", "You already have a monthly partnership.")
        MonthlyGift.objects.filter(person=person, status=MonthlyGift.Status.PENDING).update(
            status=MonthlyGift.Status.CANCELLED, cancel_reason=MonthlyGift.CancelReason.NOT_STARTED,
            cancelled_at=timezone.now(), updated_at=timezone.now())
        try:
            order = payments.create_order(purpose=Purpose.DONATION, currency=CURRENCY, person=person,
                                          campaign_slug=campaign.slug if campaign else None, amount_minor=amount,
                                          donor=payments.Donor(name=person.name))
        except payments.CheckoutRefused as e:
            raise refuse("refused", str(e)) from None
        return MonthlyGift.objects.create(
            person=person, plan=plan, campaign=campaign, amount_minor=amount, currency=CURRENCY, day_of_month=day,
            first_order=order, next_charge_date=add_months(day, timezone.localdate(), 1))


def _first_gift_paid(order: Order, txn) -> None:
    """payments.confirm calls this for every confirmed DONATION: a
    partnership's first gift starts it (unless another one started first)."""
    gift = MonthlyGift.objects.select_for_update().filter(first_order=order).first()
    if gift is None or gift.status != MonthlyGift.Status.PENDING:
        return
    MonthlyGiftOrder.objects.get_or_create(monthly_gift=gift, order=order)
    if MonthlyGift.objects.filter(person_id=gift.person_id,
                                  status__in=[MonthlyGift.Status.ACTIVE, MonthlyGift.Status.PAUSED]).exists():
        gift.status, gift.cancel_reason = MonthlyGift.Status.CANCELLED, MonthlyGift.CancelReason.NOT_STARTED
        gift.cancelled_at = timezone.now()
        gift.save()
        return
    today = timezone.localdate()
    gift.status, gift.started_at = MonthlyGift.Status.ACTIVE, timezone.now()
    gift.next_charge_date = add_months(gift.day_of_month, today, 1)
    gift.save()


def _running(gift: MonthlyGift) -> MonthlyGift:
    gift = MonthlyGift.objects.select_for_update(of=("self",)).select_related("campaign", "plan").get(pk=gift.pk)
    gift = refresh_pause(gift)
    if not gift.running:
        raise refuse("not_active", "This partnership is not running.")
    return gift


_UNSET = object()


@transaction.atomic
def update_monthly(gift: MonthlyGift, *, amount_minor=None, day_of_month=None, plan_id=_UNSET,
                   cause_id=_UNSET) -> MonthlyGift:
    """Change amount, day, plan or cause; from the next gift on. A plan sets
    its amount unless an amount is given; a new amount alone leaves the plan."""
    gift = _running(gift)
    if plan_id is not _UNSET:
        plan = GivingPlan.objects.filter(id=plan_id, is_active=True).first() if plan_id else None
        if plan_id and plan is None:
            raise refuse("bad_plan", "Choose one of the plans offered.", "plan_id")
        gift.plan = plan
        if plan and amount_minor is None:
            amount_minor = plan.amount_minor
    elif amount_minor is not None:
        gift.plan = None
    if amount_minor is not None:
        gift.amount_minor = _checked_amount(amount_minor, gift.currency)
    if cause_id is not _UNSET:
        gift.campaign = open_cause(cause_id) if cause_id else None
    if day_of_month is not None and _day(day_of_month) != gift.day_of_month:
        gift.day_of_month = day_of_month
        if gift.status == MonthlyGift.Status.PAUSED:
            start = add_months(day_of_month, gift.paused_until, 0)
            gift.paused_until = start if start >= gift.paused_until else add_months(day_of_month, gift.paused_until, 1)
            gift.next_charge_date = gift.paused_until
        else:
            gift.next_charge_date = next_occurrence(day_of_month)
    gift.full_clean()
    gift.save()
    return gift


@transaction.atomic
def pause_monthly(gift: MonthlyGift, months) -> MonthlyGift:
    """Skip the next 1–3 gifts; it restarts by itself."""
    if months not in (1, 2, 3):
        raise refuse("bad_months", "Pause for 1, 2 or 3 months.", "months")
    gift = _running(gift)
    if gift.status != MonthlyGift.Status.ACTIVE:
        raise refuse("not_active", "This partnership is already paused.")
    upcoming = gift.next_charge_date or next_occurrence(gift.day_of_month)
    if upcoming <= timezone.localdate():
        upcoming = next_occurrence(gift.day_of_month)
    gift.status, gift.paused_until = MonthlyGift.Status.PAUSED, add_months(gift.day_of_month, upcoming, months)
    gift.next_charge_date = gift.paused_until
    gift.save()
    return gift


@transaction.atomic
def resume_monthly(gift: MonthlyGift) -> MonthlyGift:
    gift = _running(gift)
    if gift.status != MonthlyGift.Status.PAUSED:
        raise refuse("not_active", "This partnership is not paused.")
    gift.status, gift.paused_until = MonthlyGift.Status.ACTIVE, None
    gift.next_charge_date = next_occurrence(gift.day_of_month)
    gift.save()
    return gift


@transaction.atomic
def cancel_monthly(gift: MonthlyGift, reason: str = "", *, by_office: bool = False) -> MonthlyGift:
    """Stop it (one tap). Cancelling twice is harmless."""
    gift = MonthlyGift.objects.select_for_update().get(pk=gift.pk)
    if gift.status == MonthlyGift.Status.CANCELLED:
        return gift
    reason = reason.upper()
    gift.status, gift.cancelled_at = MonthlyGift.Status.CANCELLED, timezone.now()
    gift.cancel_reason = MonthlyGift.CancelReason.OFFICE if by_office else (
        reason if reason in MEMBER_CANCEL_REASONS else "")
    gift.paused_until = gift.next_charge_date = None
    gift.save()
    return gift


def stats(gift: MonthlyGift) -> dict:
    """"Partner since March · 10 gifts · GHS 2,000"."""
    paid = Order.objects.filter(Q(monthly_link__monthly_gift__person=gift.person_id), status=Order.Status.PAID)
    totals = paid.aggregate(count=Count("id"), total=Sum("amount_minor"))
    first = (MonthlyGift.objects.filter(person_id=gift.person_id).exclude(started_at=None)
             .order_by("started_at").values_list("started_at", flat=True).first())
    return {"since": first or gift.started_at or gift.created_at, "gifts_count": totals["count"] or 0,
            "gifts_total_minor": totals["total"] or 0}
