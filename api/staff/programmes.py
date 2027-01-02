"""Programmes in the staff console (Perm.EVENTS): editing programmes, their
room types, costs and schedule (`editable`), and the registrations: the
list, one registration with its people and payments, cancelling for the
office (a paid one is marked for a refund through the centre), checking
people in at the gate, and who waits for which room type."""

from datetime import datetime
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.shortcuts import get_object_or_404
from ninja import Field, Query, Router, Schema
from ninja.errors import HttpError

from apps.programmes import form_schema, receipts
from apps.programmes import services as rules
from apps.programmes.models import (
    AgeGroup, Programme, ProgrammeCost, ProgrammeParticipant, ProgrammeRegistration, ProgrammeSession,
    ProgrammeTier, ProgrammeWaitlist,
)
from apps.staff import audit
from apps.staff.permissions import Perm

from .base import PageIn, PageOut, paginate, require
from .publishing import editable

router = Router(tags=["staff: programmes"])
EVENTS = (Perm.EVENTS,)


def _check_programme(p: Programme) -> None:
    errors = {}
    if not isinstance(p.form_schema, list) or any(not isinstance(f, dict) for f in p.form_schema):
        errors["form_schema"] = "A list of questions, each with a name and a label."
    else:
        names = [str(f.get("name") or "").strip() for f in p.form_schema]
        if any(not n for n in names) or len(set(names)) != len(names):
            errors["form_schema"] = "Every question needs its own name."
        elif any(form_schema.field_type(f) == "choice" and not f.get("options") for f in p.form_schema):
            errors["form_schema"] = "A choice question needs its options."
    if not isinstance(p.whats_included, list):
        errors["whats_included"] = "A list of short lines."
    if p.registration_opens_at and p.registration_closes_at and p.registration_closes_at < p.registration_opens_at:
        errors["registration_closes_at"] = "Registration must close after it opens."
    if p.requires_payment and p.currency not in ("GHS", "USD"):
        errors["currency"] = "Choose GHS or USD."
    if errors:
        raise ValidationError(errors)


def _check_tier(t: ProgrammeTier) -> None:
    """Rooms taken are counted by the registration rules only, never typed."""
    was = ProgrammeTier.objects.filter(pk=t.pk).values("rooms_confirmed", "rooms_held").first() if t.pk else None
    t.rooms_confirmed, t.rooms_held = (was["rooms_confirmed"], was["rooms_held"]) if was else (0, 0)


def _check_cost(c: ProgrammeCost) -> None:
    if not isinstance(c.age_groups, list) or any(a not in AgeGroup.values for a in c.age_groups):
        raise ValidationError({"age_groups": f"Choose from {', '.join(AgeGroup.values)}, or leave empty for everyone."})


def _check_session(s: ProgrammeSession) -> None:
    if s.end_time and s.end_time < s.start_time:
        raise ValidationError({"end_time": "The end must come after the start."})


editable("/programmes", Programme, perms=EVENTS, filters={"status": "status", "type": "type", "year": "year",
                                                          "centre_id": "centre_id"},
         search=("title", "slug", "location", "venue"), ordering=("-year", "starts_on", "title"),
         prepare=_check_programme)
editable("/programme-tiers", ProgrammeTier, perms=EVENTS, filters={"programme_id": "programme_id"},
         ordering=("programme_id", "position", "created_at"), prepare=_check_tier)
editable("/programme-costs", ProgrammeCost, perms=EVENTS, filters={"programme_id": "programme_id"},
         ordering=("programme_id", "position", "created_at"), prepare=_check_cost)
editable("/programme-sessions", ProgrammeSession, perms=EVENTS, filters={"programme_id": "programme_id"},
         ordering=("programme_id", "date", "start_time", "position"), prepare=_check_session)


# --- Numbers ---------------------------------------------------------------------------


class TierNumbersOut(Schema):
    id: UUID
    name: str
    total_rooms: int
    rooms_confirmed: int
    rooms_held: int
    waiting: int


class ProgrammeNumbersOut(Schema):
    capacity: int | None
    seats_taken: int = Field(description="Confirmed people plus unpaid holds.")
    confirmed_people: int
    registrations: dict[str, int] = Field(description="By status.")
    needs_attention: int = Field(description="Payments to look at (refund due, paid too late).")
    checked_in: int
    tiers: list[TierNumbersOut]


@router.get("/programmes/{programme_id}/numbers", response=ProgrammeNumbersOut,
            summary="Places, rooms and registrations of a programme")
def programme_numbers(request, programme_id: UUID):
    require(request, *EVENTS)
    p = get_object_or_404(Programme, id=programme_id)
    rules.expire_due(programme=p)
    regs = ProgrammeRegistration.objects.filter(programme=p)
    by_status = dict(regs.order_by().values_list("status").annotate(n=Count("id")))
    return dict(
        capacity=p.capacity, seats_taken=rules.seats_taken(p),
        confirmed_people=regs.filter(status="CONFIRMED").aggregate(n=Sum("quantity"))["n"] or 0,
        registrations=by_status, needs_attention=regs.exclude(payment_issue="").count(),
        checked_in=ProgrammeParticipant.objects.filter(registration__programme=p, checked_in_at__isnull=False).count(),
        tiers=[dict(id=t.id, name=t.name, total_rooms=t.total_rooms, rooms_confirmed=t.rooms_confirmed,
                    rooms_held=t.rooms_held, waiting=t.waiting)
               for t in p.tiers.annotate(waiting=Count("waitlist")).order_by("position", "created_at")],
    )


# --- Registrations ---------------------------------------------------------------------


class StaffProgrammesPersonRef(Schema):
    id: UUID
    name: str


class StaffParticipantOut(Schema):
    id: UUID
    position: int
    full_name: str
    age_group: str
    relationship: str
    phone: str
    email: str
    answers: dict
    addons: list[str]
    code: str
    checked_in_at: datetime | None
    checked_in_by: str | None


class StaffProgrammesOrderOut(Schema):
    reference: str
    status: str
    amount_minor: int
    currency: str
    provider: str
    paid_at: datetime | None
    created_at: datetime


class StaffRegistrationOut(Schema):
    id: UUID
    reference: str
    programme_id: UUID
    programme_title: str
    person: StaffProgrammesPersonRef
    status: str
    quantity: int
    tier_name: str
    amount_minor: int
    currency: str
    expires_at: datetime | None
    confirmed_at: datetime | None
    cancelled_at: datetime | None
    cancelled_by: str | None
    paid_at: datetime | None
    amount_paid_minor: int | None
    payment_method: str
    receipt_number: str
    payment_issue: str = Field(description="PAID_AFTER_EXPIRY, PAID_AFTER_CANCEL, REFUND_DUE or empty.")
    staff_note: str
    created_at: datetime


class StaffRegistrationDetailOut(StaffRegistrationOut):
    answers: dict
    price_lines: list[dict]
    participants: list[StaffParticipantOut]
    orders: list[StaffProgrammesOrderOut]


def _qs():
    return (ProgrammeRegistration.objects.select_related("programme", "person", "tier", "cancelled_by__person")
            .order_by("-created_at"))


def _out(r: ProgrammeRegistration) -> dict:
    return dict(
        id=r.id, reference=r.reference, programme_id=r.programme_id, programme_title=r.programme.title,
        person=StaffProgrammesPersonRef(id=r.person.id, name=r.person.name), status=r.status, quantity=r.quantity,
        tier_name=r.tier.name if r.tier else "", amount_minor=r.amount_minor, currency=r.currency,
        expires_at=r.expires_at, confirmed_at=r.confirmed_at, cancelled_at=r.cancelled_at,
        cancelled_by=r.cancelled_by.person.name if r.cancelled_by else None, paid_at=r.paid_at,
        amount_paid_minor=r.amount_paid_minor, payment_method=receipts.payment_method(r) if r.is_paid else "",
        receipt_number=r.receipt_number or "", payment_issue=r.payment_issue, staff_note=r.staff_note,
        created_at=r.created_at,
    )


def _detail(r: ProgrammeRegistration) -> dict:
    return dict(
        _out(r), answers=r.answers, price_lines=receipts.lines(r),
        participants=[dict(id=p.id, position=p.position, full_name=p.full_name, age_group=p.age_group,
                           relationship=p.relationship, phone=p.phone, email=p.email, answers=p.answers,
                           addons=[str(a) for a in p.addons or []], code=p.code, checked_in_at=p.checked_in_at,
                           checked_in_by=p.checked_in_by.person.name if p.checked_in_by else None)
                      for p in r.participants.select_related("checked_in_by__person")],
        orders=[dict(reference=link.order.reference, status=link.order.status, amount_minor=link.order.amount_minor,
                     currency=link.order.currency, provider=link.order.provider, paid_at=link.order.paid_at,
                     created_at=link.order.created_at)
                for link in r.orders.select_related("order").order_by("-created_at")],
    )


class RegistrationFilters(Schema):
    programme_id: UUID | None = None
    status: str | None = Field(None, description="PENDING, CONFIRMED, CANCELLED or EXPIRED")
    payment_issue: bool | None = Field(None, description="true: only those with a payment to look at.")
    q: str | None = Field(None, max_length=100, description="Reference, the booker's or a participant's name.")


@router.get("/programme-registrations", response=PageOut[StaffRegistrationOut], summary="Registrations")
def list_registrations(request, filters: Query[RegistrationFilters], page: Query[PageIn]):
    require(request, *EVENTS)
    rules.expire_due(programme=Programme.objects.filter(pk=filters.programme_id).first()
                     if filters.programme_id else None)
    qs = _qs()
    if filters.programme_id:
        qs = qs.filter(programme_id=filters.programme_id)
    if filters.status:
        qs = qs.filter(status=filters.status)
    if filters.payment_issue is True:
        qs = qs.exclude(payment_issue="")
    elif filters.payment_issue is False:
        qs = qs.filter(payment_issue="")
    if filters.q and filters.q.strip():
        q = filters.q.strip()
        qs = qs.filter(Q(reference__icontains=q) | Q(person__display_name__icontains=q)
                       | Q(person__given_name__icontains=q) | Q(person__family_name__icontains=q)
                       | Q(participants__full_name__icontains=q) | Q(participants__code__iexact=q)).distinct()
    return paginate(qs, page, _out)


@router.get("/programme-registrations/{registration_id}", response=StaffRegistrationDetailOut,
            summary="A registration with its people and payments")
def get_registration(request, registration_id: UUID):
    require(request, *EVENTS)
    return _detail(get_object_or_404(_qs(), id=registration_id))


class StaffProgrammesCancelIn(Schema):
    note: str = Field("", max_length=2000)


@router.post("/programme-registrations/{registration_id}/cancel", response=StaffRegistrationDetailOut,
             summary="Cancel a registration for the office")
def cancel_registration(request, registration_id: UUID, body: StaffProgrammesCancelIn):
    """Frees its places and rooms at any time. A paid one is marked
    REFUND_DUE: refund it with the payment's refund in Payments."""
    require(request, *EVENTS)
    r = get_object_or_404(_qs(), id=registration_id)
    with transaction.atomic():
        before = audit.snapshot(r)
        try:
            r = rules.cancel(r, staff=request.user, note=body.note)
        except rules.Refused as e:
            raise HttpError(409, e.message) from None
        audit.record(request, "programme_registration.cancel", r, before=before, after=audit.snapshot(r))
    return _detail(_qs().get(pk=r.pk))


class IssueIn(Schema):
    resolved: bool = Field(True, description="The payment issue was dealt with (refunded or settled).")
    note: str = Field("", max_length=2000)


@router.post("/programme-registrations/{registration_id}/resolve", response=StaffRegistrationDetailOut,
             summary="Mark a payment issue dealt with")
def resolve_issue(request, registration_id: UUID, body: IssueIn):
    require(request, *EVENTS)
    with transaction.atomic():
        r = get_object_or_404(ProgrammeRegistration.objects.select_for_update(), id=registration_id)
        if not r.payment_issue:
            raise HttpError(409, "There is no payment issue on this registration.")
        before = audit.snapshot(r)
        note = f"{r.get_payment_issue_display()}: dealt with." + (f" {body.note.strip()}" if body.note.strip() else "")
        r.payment_issue = ""
        r.staff_note = "\n".join(p for p in (r.staff_note, note) if p)
        r.save(update_fields=["payment_issue", "staff_note", "updated_at"])
        audit.record(request, "programme_registration.resolve", r, before=before, after=audit.snapshot(r))
    return _detail(_qs().get(pk=r.pk))


class CheckInIn(Schema):
    undo: bool = False


class CheckInOut(Schema):
    id: UUID
    code: str
    full_name: str
    registration_reference: str
    checked_in_at: datetime | None


def _checked(p: ProgrammeParticipant) -> dict:
    return dict(id=p.id, code=p.code, full_name=p.full_name, registration_reference=p.registration.reference,
                checked_in_at=p.checked_in_at)


@router.get("/programme-participants/by-code/{code}", response=CheckInOut, summary="Find a person by their QR code")
def find_by_code(request, code: str):
    require(request, *EVENTS)
    return _checked(get_object_or_404(ProgrammeParticipant.objects.select_related("registration"), code=code))


@router.post("/programme-participants/{participant_id}/check-in", response=CheckInOut,
             summary="Check a person in at the gate (or undo)")
def check_in(request, participant_id: UUID, body: CheckInIn):
    require(request, *EVENTS)
    p = get_object_or_404(ProgrammeParticipant.objects.select_related("registration"), id=participant_id)
    with transaction.atomic():
        before = audit.snapshot(p)
        try:
            p = rules.check_in(p, staff=request.user, undo=body.undo)
        except rules.Refused as e:
            raise HttpError(409, e.message) from None
        audit.record(request, "programme_participant.check_in", p, before=before, after=audit.snapshot(p))
    return _checked(p)


class WaitingOut(Schema):
    id: UUID
    tier_id: UUID
    tier_name: str
    person: StaffProgrammesPersonRef
    people: int
    notified_at: datetime | None
    created_at: datetime


@router.get("/programme-waitlist", response=PageOut[WaitingOut], summary="Who waits for which room type")
def waitlist(request, page: Query[PageIn], programme_id: UUID | None = None, tier_id: UUID | None = None):
    require(request, *EVENTS)
    qs = ProgrammeWaitlist.objects.select_related("tier", "person").order_by("tier__position", "created_at")
    if programme_id:
        qs = qs.filter(tier__programme_id=programme_id)
    if tier_id:
        qs = qs.filter(tier_id=tier_id)
    return paginate(qs, page, lambda w: dict(id=w.id, tier_id=w.tier_id, tier_name=w.tier.name,
                                              person=StaffProgrammesPersonRef(id=w.person.id, name=w.person.name), people=w.people,
                                              notified_at=w.notified_at, created_at=w.created_at))
