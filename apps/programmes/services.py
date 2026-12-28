"""
Registration rules: who may register, the price, places and rooms, holds,
confirming, paying, cancelling, waitlists and check-in. The API (app and
staff) and the payments hook all go through here.

**Who:** PUBLIC programmes are for everyone, MEMBERS for anyone signed in,
STUDENTS for people with a current Inner Space membership
(`memberships.services`). A signed-in person is shown students-only
programmes too, marked not eligible; a guest is not told they exist.

**Places** (`programme.capacity`, people) are taken by confirmed
registrations and by unpaid ones whose 24-hour hold has not run out.
**Rooms** (`programme_tier`): a registration takes ceil(people / beds) rooms,
counted in `rooms_held` while unpaid and `rooms_confirmed` once confirmed,
always with one conditional UPDATE so two people never get the last room.

**Locks:** every change of places or rooms locks the programme row first,
then the registration, then updates the tier: the same order everywhere.

**Price:** `quote` is the one computation; registering stores its lines and
total, and the order charges that total (payments.services.create_order).

**Payments** go through apps/payments only. `start_payment` makes an order
for the registration's total; `services.confirm` (return trip, status poll,
webhook) calls `paid` in its own transaction. A payment for a registration
that was cancelled, or whose hold ran out and whose places are gone, is kept
and flagged for staff (the refund goes through the centre); never overbooked.
"""

import logging
from dataclasses import dataclass

from django.core.cache import cache
from django.db import transaction
from django.db.models import F, Q, Sum
from django.utils import timezone

from apps.identity.models import Account
from apps.memberships import services as memberships
from apps.payments import services as payments
from apps.payments.models import Order, Purpose
from apps.people.models import Person

from .models import (
    HOLD_DURATION, AgeGroup, Audience, CostUnit, CounterKind, PaymentIssue, Programme, ProgrammeCost,
    ProgrammeCounter, ProgrammeOrder, ProgrammeParticipant, ProgrammeRegistration, ProgrammeTier,
    ProgrammeWaitlist, RegistrationStatus,
)

logger = logging.getLogger(__name__)
Status = RegistrationStatus
STUDENT_PROGRAM = "INNER_SPACE"
# The status poll asks the provider at most this often per registration.
STATUS_CHECK_SECONDS = 8


class Refused(Exception):
    """A rule said no. `code` is what the app reads."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code
        self.message = message or code


# --- Who may see and register ----------------------------------------------------------


def attendable(account: Account | None) -> set[str]:
    if account is None:
        return {Audience.PUBLIC}
    out = {Audience.PUBLIC, Audience.MEMBERS}
    if memberships.can_access(account.person, STUDENT_PROGRAM):
        out.add(Audience.STUDENTS)
    return out


def visible(account: Account | None) -> set[str]:
    """What is listed: what they may attend, and for anyone signed in the
    students-only programmes too (they have a path to them)."""
    if account is None:
        return {Audience.PUBLIC}
    return {Audience.PUBLIC, Audience.MEMBERS, Audience.STUDENTS}


def published():
    return Programme.objects.filter(status=Programme.Status.PUBLISHED)


def live_q(prefix: str = "", now=None) -> Q:
    """Registrations that hold places: confirmed, or unpaid and still held."""
    now = now or timezone.now()
    return (Q(**{f"{prefix}status": Status.CONFIRMED})
            | Q(**{f"{prefix}status": Status.PENDING, f"{prefix}expires_at__gt": now}))


# --- Price -----------------------------------------------------------------------------


def normalize_people(quantity: int = 1, participants: list | None = None) -> list[dict]:
    """[{age_group, options: set of cost ids}]: one per participant (an
    unknown age group counts as adult), or `quantity` adults."""
    if participants:
        people = []
        for data in participants:
            data = data if isinstance(data, dict) else {}
            age = str(data.get("age_group") or "").upper()
            raw = data.get("options") or []
            options = {str(v) for v in raw} if isinstance(raw, (list, tuple)) else set()
            people.append({"age_group": age if age in AgeGroup.values else AgeGroup.ADULT, "options": options})
        return people
    return [{"age_group": AgeGroup.ADULT, "options": set()} for _ in range(max(1, int(quantity or 1)))]


def _costs(programme: Programme) -> list[ProgrammeCost]:
    return [c for c in programme.costs.all() if c.is_active]


def validate_options(programme: Programme, participants: list | None) -> None:
    allowed = {str(c.id) for c in _costs(programme) if c.is_optional}
    for person in normalize_people(1, participants) if participants else []:
        if person["options"] - allowed:
            raise Refused("invalid_options", "An option you chose is no longer offered.")


def price_lines(programme: Programme, people: list[dict], tier: ProgrammeTier | None) -> list[dict]:
    """[{kind, id, label, unit_amount_minor, quantity, amount_minor}] (the
    room line adds `rooms`). A required fee: once, or per person for everyone
    it applies to. An add-on: per person for each who chose it, or once when
    anyone did. The room type: price per person x people."""
    lines = []
    for cost in _costs(programme):
        applies = [p for p in people if cost.applies_to(p["age_group"])]
        if cost.is_optional:
            applies = [p for p in applies if str(cost.id) in p["options"]]
            if not applies:
                continue
        per_person = cost.unit == CostUnit.PER_PERSON
        if per_person and not applies:
            continue
        count = len(applies) if per_person else 1
        lines.append({"kind": "option" if cost.is_optional else "fee", "id": str(cost.id), "label": cost.label,
                      "unit_amount_minor": cost.amount_minor, "quantity": count,
                      "amount_minor": cost.amount_minor * count})
    if tier is not None:
        count = len(people)
        lines.append({"kind": "room", "id": str(tier.id), "label": tier.name,
                      "unit_amount_minor": tier.price_per_person_minor, "quantity": count,
                      "rooms": tier.rooms_needed(count), "amount_minor": tier.price_per_person_minor * count})
    return lines


def quote(programme: Programme, quantity: int = 1, tier: ProgrammeTier | None = None,
          participants: list | None = None) -> dict:
    people = normalize_people(quantity, participants)
    lines = price_lines(programme, people, tier)
    return {"lines": lines, "total_minor": sum(line["amount_minor"] for line in lines), "people": len(people),
            "rooms": tier.rooms_needed(len(people)) if tier is not None else 0}


def from_price(programme: Programme) -> int:
    """The lowest total for one adult: every required adult fee plus the
    cheapest room type with rooms left (the cheapest of all when all are
    sold out)."""
    total = sum(c.amount_minor for c in _costs(programme) if not c.is_optional and c.applies_to(AgeGroup.ADULT))
    tiers = [t for t in programme.tiers.all() if t.is_active]
    open_tiers = [t for t in tiers if not t.is_sold_out] or tiers
    if open_tiers:
        total += min(t.price_per_person_minor for t in open_tiers)
    return total


# --- Places and rooms ------------------------------------------------------------------


def seats_taken(programme: Programme, exclude: ProgrammeRegistration | None = None, now=None) -> int:
    qs = ProgrammeRegistration.objects.filter(programme=programme).filter(live_q(now=now))
    if exclude is not None:
        qs = qs.exclude(pk=exclude.pk)
    return qs.aggregate(n=Sum("quantity"))["n"] or 0


def seats_left(programme: Programme, now=None) -> int | None:
    if not programme.capacity:
        return None
    return max(0, programme.capacity - seats_taken(programme, now=now))


def _has_seats(programme: Programme, people: int, exclude=None) -> bool:
    return not programme.capacity or seats_taken(programme, exclude=exclude) + people <= programme.capacity


def _rooms_fit(extra: int) -> Q:
    return Q(total_rooms=0) | Q(total_rooms__gte=F("rooms_confirmed") + F("rooms_held") + extra)


def _release_rooms(r: ProgrammeRegistration) -> None:
    count, tier_id = r.rooms_reserved, r.tier_id
    r.rooms_reserved = 0
    if not count or tier_id is None:
        return
    field = "rooms_confirmed" if r.status == Status.CONFIRMED else "rooms_held"
    if not ProgrammeTier.objects.filter(pk=tier_id, **{f"{field}__gte": count}).update(**{field: F(field) - count}):
        ProgrammeTier.objects.filter(pk=tier_id).update(**{field: 0})
        logger.warning("Tier %s %s was below %s when releasing %s", tier_id, field, count, r.reference)


def _lock_programme(programme_id) -> Programme:
    return Programme.objects.select_for_update().get(pk=programme_id)


def _lock(r: ProgrammeRegistration) -> ProgrammeRegistration:
    return ProgrammeRegistration.objects.select_for_update(of=("self",)).select_related("tier", "programme").get(pk=r.pk)


def _expire_locked(programme: Programme, now) -> int:
    n = 0
    for r in ProgrammeRegistration.objects.select_for_update().filter(
            programme=programme, status=Status.PENDING, expires_at__lte=now):
        _release_rooms(r)
        r.status = Status.EXPIRED
        r.save(update_fields=["status", "rooms_reserved", "updated_at"])
        n += 1
    return n


def expire_due(programme: Programme | None = None, person: Person | None = None, now=None) -> int:
    """Expire overdue unpaid registrations (lazily, wherever places are read
    or taken). Each programme in its own transaction under its lock."""
    now = now or timezone.now()
    due = ProgrammeRegistration.objects.filter(status=Status.PENDING, expires_at__lte=now)
    if programme is not None:
        due = due.filter(programme=programme)
    if person is not None:
        due = due.filter(person=person)
    total = 0
    for programme_id in set(due.values_list("programme_id", flat=True)):
        with transaction.atomic():
            total += _expire_locked(_lock_programme(programme_id), now)
    return total


# --- Numbers ---------------------------------------------------------------------------


def next_number(kind: str, year: int) -> int:
    """Call inside a transaction: the UPDATE holds the row until commit."""
    ProgrammeCounter.objects.get_or_create(kind=kind, year=year)
    ProgrammeCounter.objects.filter(kind=kind, year=year).update(last=F("last") + 1, updated_at=timezone.now())
    return ProgrammeCounter.objects.get(kind=kind, year=year).last


# --- Registering -----------------------------------------------------------------------


def registration_window_refusal(programme: Programme, now=None) -> str | None:
    now = now or timezone.now()
    if programme.registration_opens_at and now < programme.registration_opens_at:
        return "not_open"
    end = programme.ends_on or programme.starts_on
    if (programme.registration_closes_at and now > programme.registration_closes_at) or (
            end and end < timezone.localdate(now)):
        return "closed"
    return None


def _participant_rows(person: Person, people: int, given: list | None, labels: dict) -> list[dict]:
    from .form_schema import contact_details

    given = [p for p in (given or []) if isinstance(p, dict)]
    priced = normalize_people(people, given) if given else []
    me = contact_details(person)
    rows = []
    for position in range(1, people + 1):
        data = given[position - 1] if position <= len(given) else {}
        option_ids = sorted(priced[position - 1]["options"]) if position <= len(priced) else []
        name = str(data.get("full_name") or "").strip()[:255] or (me["full_name"] if position == 1 else f"Guest {position}")
        age = str(data.get("age_group") or "").upper()
        rows.append({
            "position": position, "full_name": name,
            "age_group": age if age in AgeGroup.values else AgeGroup.ADULT,
            "relationship": str(data.get("relationship") or ("self" if position == 1 else ""))[:40],
            "phone": str(data.get("phone") or (me["phone"] if position == 1 else ""))[:40],
            "email": str(data.get("email") or (me["email"] if position == 1 else ""))[:254],
            "answers": data.get("answers") if isinstance(data.get("answers"), dict) else {},
            "option_ids": option_ids, "addons": [labels[i] for i in option_ids if i in labels],
        })
    return rows


def create_registration(programme: Programme, person: Person, *, quantity: int = 1, tier: ProgrammeTier | None = None,
                        answers: dict | None = None, participants: list | None = None,
                        consented: bool = True) -> ProgrammeRegistration:
    """A registration holding its places and rooms for 24 hours. A free one
    (nothing to pay) is confirmed at once. Raises Refused: too_many_people,
    invalid_options, full, rooms_sold_out."""
    participants = [p for p in (participants or []) if isinstance(p, dict)] or None
    quantity = len(participants) if participants else max(1, int(quantity or 1))
    if quantity > programme.max_people_per_registration:
        raise Refused("too_many_people", f"At most {programme.max_people_per_registration} people per registration.")
    validate_options(programme, participants)
    now = timezone.now()
    with transaction.atomic():
        locked = _lock_programme(programme.pk)
        _expire_locked(locked, now)
        if not _has_seats(locked, quantity):
            raise Refused("full", "This programme is full.")
        rooms = 0
        if tier is not None:
            rooms = tier.rooms_needed(quantity)
            if not ProgrammeTier.objects.filter(pk=tier.pk).filter(_rooms_fit(rooms)).update(
                    rooms_held=F("rooms_held") + rooms):
                raise Refused("rooms_sold_out", "The selected room type is sold out.")
        priced = quote(locked, quantity, tier, participants)
        year = locked.year or now.year
        r = ProgrammeRegistration.objects.create(
            programme=locked, person=person, reference=f"REG-{year}-{next_number(CounterKind.REFERENCE, year):05d}",
            quantity=quantity, tier=tier, answers=answers or {}, amount_minor=priced["total_minor"],
            currency=locked.currency, price_lines=priced["lines"], rooms_reserved=rooms,
            expires_at=now + HOLD_DURATION, consented_at=now if consented else None,
        )
        labels = {str(c.id): c.label for c in locked.costs.filter(is_optional=True)}
        ProgrammeParticipant.objects.bulk_create([
            ProgrammeParticipant(registration=r, code=f"{r.reference}-{row['position']}", **row)
            for row in _participant_rows(person, quantity, participants, labels)
        ])
        if not locked.requires_payment or r.amount_minor == 0:
            refused = _confirm_locked(r, now)
            if refused:  # cannot happen: the hold was just taken
                raise Refused(refused)
    return r


def needs_payment(r: ProgrammeRegistration) -> bool:
    return r.programme.requires_payment and r.amount_minor > 0


def _confirm_locked(r: ProgrammeRegistration, now) -> str | None:
    """Confirm with the programme and registration locked. A refusal code, or None."""
    if r.status == Status.CANCELLED:
        return "cancelled"
    hold = r.status == Status.PENDING and r.expires_at and r.expires_at > now
    if not hold and not _has_seats(r.programme, r.quantity, exclude=r):
        return "full"
    need = r.tier.rooms_needed(r.quantity) if r.tier_id else 0
    have = r.rooms_reserved if r.status == Status.PENDING else 0
    if r.tier_id:
        moved = ProgrammeTier.objects.filter(pk=r.tier_id)
        if need - have > 0:
            moved = moved.filter(_rooms_fit(need - have))
        if not moved.update(rooms_confirmed=F("rooms_confirmed") + need, rooms_held=F("rooms_held") - have):
            return "rooms_sold_out"
    if r.status == Status.EXPIRED:
        logger.warning("Registration %s confirmed after its hold ran out (places were still free)", r.reference)
    r.status, r.confirmed_at, r.rooms_reserved = Status.CONFIRMED, now, need
    r.save(update_fields=["status", "confirmed_at", "rooms_reserved", "updated_at"])
    return None


# --- Paying ----------------------------------------------------------------------------


@dataclass
class Checkout:
    order: Order
    url: str
    return_url: str


def start_payment(r: ProgrammeRegistration, return_url: str) -> Checkout:
    """A new payment attempt for an unpaid registration still holding its
    places. Raises Refused (confirmed, expired, cancelled, free) or the
    payments CheckoutRefused / PaymentUnavailable."""
    expire_due(programme=r.programme)
    r.refresh_from_db()
    if r.status == Status.CONFIRMED:
        raise Refused("confirmed", "This registration is already confirmed.")
    if r.status == Status.EXPIRED:
        raise Refused("expired", "This registration was not paid in time and its places were released.")
    if r.status == Status.CANCELLED:
        raise Refused("cancelled", "This registration was cancelled.")
    if not needs_payment(r):
        raise Refused("free", "There is nothing to pay.")
    with transaction.atomic():
        order = payments.create_order(purpose=Purpose.PROGRAMME, currency=r.currency, person=r.person, registration=r)
        ProgrammeOrder.objects.create(registration=r, order=order)
    checkout = payments.start_checkout(order, return_url)
    return Checkout(order=order, url=checkout.url, return_url=return_url)


def latest_order(r: ProgrammeRegistration) -> Order | None:
    link = r.orders.select_related("order").order_by("-created_at").first()
    return link.order if link else None


def check_payment(r: ProgrammeRegistration, *, must_answer: bool = False) -> ProgrammeRegistration:
    """Ask the provider about the latest unpaid attempt (at most every few
    seconds unless `must_answer`); a payment is confirmed exactly as the
    webhook would (payments.services.confirm -> `paid`)."""
    order = latest_order(r)
    if order is None or order.status != Order.Status.PENDING or r.is_paid:
        return r
    if not must_answer and not cache.add(f"programme-payment-check:{order.pk}", 1, STATUS_CHECK_SECONDS):
        return r
    payments.refresh_order(order, must_answer=must_answer)
    r.refresh_from_db()
    return r


def paid(order: Order, txn) -> None:
    """Called by payments.services.confirm, inside its transaction, once per
    payment. Records the payment and its receipt on the registration and
    confirms it if it still can; otherwise flags it for staff. Never raises
    for a refusal (the money is recorded either way)."""
    link = ProgrammeOrder.objects.filter(order=order).select_related("registration").first()
    if link is None:
        logger.error("Programme order %s has no registration", order.reference)
        return
    now = timezone.now()
    programme = _lock_programme(link.registration.programme_id)
    _expire_locked(programme, now)
    r = _lock(link.registration)
    if r.paid_at is not None:
        # A second payment for the same registration: kept for staff to refund.
        r.payment_issue = r.payment_issue or PaymentIssue.REFUND_DUE
        r.staff_note = "\n".join(p for p in (r.staff_note, f"Paid again: order {order.reference}.") if p)
        r.save(update_fields=["payment_issue", "staff_note", "updated_at"])
        logger.error("Registration %s was paid twice (order %s)", r.reference, order.reference)
        return
    paid_at = order.paid_at or now
    r.paid_at, r.amount_paid_minor, r.payment_channel = paid_at, txn.amount_minor, (txn.channel or "")[:40]
    r.receipt_number = f"R-{paid_at.year}-{next_number(CounterKind.RECEIPT, paid_at.year):05d}"
    r.save(update_fields=["paid_at", "amount_paid_minor", "payment_channel", "receipt_number", "updated_at"])
    if r.status == Status.CONFIRMED:
        return
    refused = _confirm_locked(r, now)
    if refused:
        r.payment_issue = PaymentIssue.PAID_AFTER_CANCEL if refused == "cancelled" else PaymentIssue.PAID_AFTER_EXPIRY
        r.save(update_fields=["payment_issue", "updated_at"])
        logger.error("Registration %s: paid (order %s) but could not be confirmed (%s); refund through the centre",
                     r.reference, order.reference, refused)


def payment_state(r: ProgrammeRegistration) -> tuple[str, str]:
    """(state, reason) for the app's payment screen: pending, confirmed,
    failed, expired, cancelled, or paid_not_confirmed."""
    if r.status == Status.CONFIRMED:
        return "confirmed", ""
    if r.is_paid and r.payment_issue in (PaymentIssue.PAID_AFTER_EXPIRY, PaymentIssue.PAID_AFTER_CANCEL):
        return "paid_not_confirmed", "paid_but_full"
    if r.status == Status.EXPIRED:
        return "expired", "expired"
    if r.status == Status.CANCELLED:
        return "cancelled", "cancelled"
    order = latest_order(r)
    if order is not None and order.status in (Order.Status.FAILED, Order.Status.CANCELLED):
        return "failed", order.status.lower()
    return "pending", ""


# --- Cancelling (no refunds in the app) ------------------------------------------------


def cancel_rule(r: ProgrammeRegistration, now=None) -> str:
    """'allowed', 'contact_centre' or 'closed'."""
    now = now or timezone.now()
    if r.status not in (Status.PENDING, Status.CONFIRMED):
        return "closed"
    programme = r.programme
    if programme.starts_on and timezone.localdate(now) >= programme.starts_on:
        return "closed"
    if r.status == Status.PENDING or not r.is_paid:
        return "allowed"
    if programme.free_cancellation_until and now <= programme.free_cancellation_until:
        return "allowed"
    return "contact_centre"


def cancel(r: ProgrammeRegistration, *, staff: Account | None = None, note: str = "") -> ProgrammeRegistration:
    """Cancel and release places and rooms. The person only while
    `cancel_rule` allows (else Refused contact_centre / closed); staff always.
    A paid cancellation is flagged REFUND_DUE (the centre refunds)."""
    now = timezone.now()
    with transaction.atomic():
        _lock_programme(r.programme_id)
        r = _lock(r)
        if r.status == Status.CANCELLED:
            return r
        if staff is None:
            rule = cancel_rule(r, now)
            if rule == "contact_centre":
                raise Refused("contact_centre", "Free cancellation has ended. Contact your centre to change or cancel.")
            if rule != "allowed":
                raise Refused("closed", "This registration cannot be cancelled.")
        elif r.status not in (Status.PENDING, Status.CONFIRMED):
            raise Refused("closed", "This registration is not active.")
        _release_rooms(r)
        r.status, r.cancelled_at, r.cancelled_by = Status.CANCELLED, now, staff
        if r.is_paid and not r.payment_issue:
            r.payment_issue = PaymentIssue.REFUND_DUE
        if note.strip():
            r.staff_note = "\n".join(p for p in (r.staff_note, note.strip()) if p)
        r.save()
    return r


# --- Waitlists and check-in ------------------------------------------------------------


def join_waitlist(tier: ProgrammeTier, person: Person, people: int = 1) -> ProgrammeWaitlist:
    people = max(1, int(people or 1))
    entry, created = ProgrammeWaitlist.objects.get_or_create(tier=tier, person=person, defaults={"people": people})
    if not created and (entry.people != people or entry.notified_at is not None):
        entry.people, entry.notified_at = people, None
        entry.save(update_fields=["people", "notified_at", "updated_at"])
    return entry


def leave_waitlist(tier: ProgrammeTier, person: Person) -> bool:
    return ProgrammeWaitlist.objects.filter(tier=tier, person=person).delete()[0] > 0


@transaction.atomic
def check_in(participant: ProgrammeParticipant, *, staff: Account, undo: bool = False) -> ProgrammeParticipant:
    p = ProgrammeParticipant.objects.select_for_update().select_related("registration").get(pk=participant.pk)
    if not undo and p.registration.status != Status.CONFIRMED:
        raise Refused("not_confirmed", "Only people with a confirmed place can be checked in.")
    if undo:
        p.checked_in_at, p.checked_in_by = None, None
    elif p.checked_in_at is None:
        p.checked_in_at, p.checked_in_by = timezone.now(), staff
    p.save(update_fields=["checked_in_at", "checked_in_by", "updated_at"])
    return p
