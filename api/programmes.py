"""
Programmes (retreats, courses, workshops, gatherings) and registering for
them, for the app. Anyone may browse what is for everyone; signing in shows
members' and students' programmes (students-only ones marked not eligible
unless the reader is a student), the reader's own registration and their
details to start the form from.

Refusals answer `{"code", "detail"}` with a code the app acts on: `full`,
`rooms_sold_out`, `too_many_people`, `invalid_options`, `not_open`,
`closed`, `consent_required`, `not_eligible` (409/403), `expired`,
`cancelled`, `confirmed`, `free` (paying), `contact_centre` (403,
cancelling after free cancellation ended). Wrong answers to the
programme's questions answer 422 `{"code": "invalid", "fields": {name: error},
"participants": {"0": {name: error}}}`.
"""

from datetime import date, datetime
from uuid import UUID

from django.db.models import Count, F, Prefetch, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Field, Query, Router, Schema, Status
from ninja.errors import HttpError

from apps.payments.services import CheckoutRefused, PaymentUnavailable
from apps.programmes import form_schema, receipts
from apps.programmes import services as rules
from apps.programmes.models import (
    AgeGroup, Programme, ProgrammeRegistration, ProgrammeTier, ProgrammeType, ProgrammeWaitlist, RegistrationStatus,
)
from apps.programmes.services import Refused

from .security import bearer_auth, optional_bearer_auth, signed_in_account

router = Router(tags=["programmes"], auth=optional_bearer_auth)
registrations_router = Router(tags=["programmes"], auth=bearer_auth)

# Where the provider's checkout returns to by default: the app's in-app
# browser closes on it. It must be an allowed payment return origin.
APP_RETURN_URL = "jiva://payments/done"


class RefusalOut(Schema):
    code: str
    detail: str


class InvalidOut(RefusalOut):
    fields: dict[str, str]
    participants: dict[str, dict[str, str]]


def _refused(e: Refused, status: int | None = None):
    return Status(status or (403 if e.code in ("contact_centre", "not_eligible") else 409),
                  {"code": e.code, "detail": e.message})


REFUSALS = {403: RefusalOut, 409: RefusalOut}


# --- Shapes ----------------------------------------------------------------------------


class ProgrammesCentreRef(Schema):
    id: UUID
    slug: str
    name: str
    city: str


class ProgrammeCardOut(Schema):
    id: UUID
    slug: str
    title: str
    year: int
    type: str = Field(description="RETREAT, COURSE, WORKSHOP or GATHERING.")
    audience: str = Field(description="PUBLIC, MEMBERS or STUDENTS.")
    summary: str
    cover_image: str | None
    centre: ProgrammesCentreRef | None
    is_online: bool
    is_featured: bool
    starts_on: date | None
    ends_on: date | None
    venue: str
    location: str
    venue_address: str
    requires_payment: bool
    currency: str
    from_price_minor: int = Field(description="The lowest total for one adult.")
    price_varies: bool = Field(description="More than one room type: say \"from\".")
    state: str = Field(description="For the reader: open, opening_soon, closed, full or registered.")
    places_left: int | None = Field(description="Null when places are not limited.")
    capacity: int | None
    registration_opens_at: datetime | None
    registration_closes_at: datetime | None
    eligible: bool = Field(description="The reader may register (signed in, and a student for STUDENTS).")


class TierOut(Schema):
    id: UUID
    name: str
    description: str
    photo: str | None
    price_per_person_minor: int
    beds_per_room: int
    total_rooms: int = Field(description="0: no limit.")
    rooms_available: int
    is_sold_out: bool
    on_waitlist: bool = Field(description="The reader waits for a room of this type.")


class CostOut(Schema):
    id: UUID
    label: str
    amount_minor: int
    unit: str = Field(description="FLAT or PER_PERSON.")
    is_optional: bool = Field(description="An add-on each participant may choose.")
    description: str
    age_groups: list[str] = Field(description="ADULT, TEEN, CHILD; empty for everyone.")


class PrefillOut(Schema):
    full_name: str
    phone: str
    email: str
    answers: dict


class ProgrammeOut(ProgrammeCardOut):
    description: str
    whats_included: list[str]
    latitude: float | None
    longitude: float | None
    max_people_per_registration: int
    free_cancellation_until: datetime | None
    registration_open: bool
    is_full: bool
    form_schema: list[dict]
    tiers: list[TierOut]
    costs: list[CostOut]
    guidelines_text: str
    cancellation_policy_text: str
    before_you_go: str
    session_count: int
    my_registration_reference: str | None = Field(description="The reader's live registration, if any.")
    prefill: PrefillOut | None = Field(description="Signed-in readers: their details and earlier answers.")
    online_link: str = Field(description="Only once the reader's place is confirmed.")


class ProgrammePageOut(Schema):
    items: list[ProgrammeCardOut]
    total: int
    page: int
    size: int


class ProgrammesFacetOut(Schema):
    value: str
    label: str
    count: int


class FacetsOut(Schema):
    types: list[ProgrammesFacetOut]
    cities: list[ProgrammesFacetOut]
    online_count: int
    total: int


def _image(asset) -> str | None:
    return (asset.thumbnail or None) if asset else None


def _float(value) -> float | None:
    return float(value) if value is not None else None


def _state(p: Programme, *, registered: bool, seats: int | None, now) -> str:
    if registered:
        return "registered"
    refusal = rules.registration_window_refusal(p, now)
    if refusal == "closed":
        return "closed"
    if refusal == "not_open":
        return "opening_soon"
    return "full" if seats == 0 else "open"


def _seats(p: Programme) -> int | None:
    if not p.capacity:
        return None
    taken = getattr(p, "seats_taken_now", None)
    return rules.seats_left(p) if taken is None else max(0, p.capacity - taken)


def _card(p: Programme, *, attendable: set, registered: set, now) -> dict:
    seats = _seats(p)
    centre = p.centre
    return dict(
        id=p.id, slug=p.slug, title=p.title, year=p.year, type=p.type, audience=p.audience, summary=p.summary,
        cover_image=_image(p.cover),
        centre=ProgrammesCentreRef(id=centre.id, slug=centre.slug, name=centre.name, city=centre.city) if centre else None,
        is_online=p.is_online, is_featured=p.is_featured, starts_on=p.starts_on, ends_on=p.ends_on, venue=p.venue,
        location=p.location, venue_address=p.venue_address, requires_payment=p.requires_payment, currency=p.currency,
        from_price_minor=rules.from_price(p), price_varies=len([t for t in p.tiers.all() if t.is_active]) > 1,
        state=_state(p, registered=p.id in registered, seats=seats, now=now), places_left=seats, capacity=p.capacity,
        registration_opens_at=p.registration_opens_at, registration_closes_at=p.registration_closes_at,
        eligible=p.audience in attendable,
    )


def _base(account):
    return (rules.published().filter(audience__in=rules.visible(account))
            .select_related("centre", "cover").prefetch_related("tiers", "costs"))


def _csv(value: str | None) -> list[str]:
    return [v.strip() for v in (value or "").split(",") if v.strip()]


class ProgrammeFilters(Schema):
    type: str | None = Field(None, description="Comma-separated: RETREAT, COURSE, WORKSHOP, GATHERING.")
    centre: str | None = Field(None, description="Comma-separated centre ids or slugs.")
    city: str | None = Field(None, description="Comma-separated: a centre's city or the programme's location.")
    include_online: bool = Field(False, description="With centre or city: online programmes as well.")
    online: bool | None = Field(None, description="true: online only; false: in person only.")
    date_from: date | None = Field(None, alias="from", description="Running at any time from this day…")
    date_to: date | None = Field(None, alias="to", description="…to this day.")
    cost: str | None = Field(None, description="free or paid.")
    eligible_only: bool = Field(False, description="Only those the reader may register for, still open.")
    featured: bool = False
    q: str | None = Field(None, max_length=100)
    include_past: bool = False


def _filter(qs, f: ProgrammeFilters, account, today):
    types = [t.upper() for t in _csv(f.type) if t.upper() in ProgrammeType.values]
    if types:
        qs = qs.filter(type__in=types)
    place = Q()
    for c in _csv(f.centre):
        try:
            place |= Q(centre_id=UUID(c))
        except ValueError:
            place |= Q(centre__slug=c)
    for city in _csv(f.city):
        place |= Q(centre__city__iexact=city) | Q(location__iexact=city)
    if place:
        if f.include_online:
            place |= Q(is_online=True)
        qs = qs.filter(place)
    if f.online is not None:
        qs = qs.filter(is_online=f.online)
    if f.date_from:
        qs = qs.filter(Q(ends_on__gte=f.date_from) | Q(ends_on__isnull=True, starts_on__gte=f.date_from))
    if f.date_to:
        qs = qs.filter(starts_on__lte=f.date_to)
    if (f.cost or "").lower() == "free":
        qs = qs.filter(requires_payment=False)
    elif (f.cost or "").lower() == "paid":
        qs = qs.filter(requires_payment=True)
    if f.eligible_only:
        qs = qs.filter(audience__in=rules.attendable(account)).exclude(registration_closes_at__lt=timezone.now())
    if f.featured:
        qs = qs.filter(is_featured=True)
    if f.q and f.q.strip():
        q = f.q.strip()
        qs = qs.filter(Q(title__icontains=q) | Q(summary__icontains=q) | Q(description__icontains=q)
                       | Q(venue__icontains=q) | Q(location__icontains=q) | Q(centre__name__icontains=q)
                       | Q(centre__city__icontains=q))
    if not f.include_past:
        qs = qs.filter(Q(ends_on__gte=today) | Q(ends_on__isnull=True, starts_on__gte=today)
                       | Q(ends_on__isnull=True, starts_on__isnull=True))
    return qs


def _registered_ids(account) -> set:
    if account is None:
        return set()
    return set(ProgrammeRegistration.objects.filter(person=account.person).filter(rules.live_q())
               .values_list("programme_id", flat=True))


@router.get("", response=ProgrammePageOut, summary="Programmes, soonest first")
def list_programmes(request, filters: Query[ProgrammeFilters], page: int = Query(1, ge=1),
                    size: int = Query(20, ge=1, le=100)):
    """Ended programmes are left out unless `include_past`. Featured ones
    only with `featured=true` (the newest first then)."""
    account = signed_in_account(request)
    now = timezone.now()
    qs = _filter(_base(account), filters, account, timezone.localdate())
    if filters.featured:
        qs = qs.order_by("-year", "-created_at")
    else:
        qs = qs.order_by(F("starts_on").asc(nulls_last=True), "title", "id")  # id: a stable order for ties
    start = (page - 1) * size
    attendable, registered = rules.attendable(account), _registered_ids(account)
    items = [_card(p, attendable=attendable, registered=registered, now=now) for p in qs[start:start + size]]
    return {"items": items, "total": qs.count(), "page": page, "size": size}


@router.get("/facets", response=FacetsOut, summary="Types and cities, with how many programmes each")
def facets(request):
    account = signed_in_account(request)
    qs = _filter(_base(account), ProgrammeFilters(), account, timezone.localdate())
    counts = dict(qs.order_by().values_list("type").annotate(n=Count("id")))
    cities: dict[str, int] = {}
    for city, n in qs.exclude(centre__isnull=True).order_by().values_list("centre__city").annotate(n=Count("id")):
        if (city or "").strip():
            cities[city.strip()] = cities.get(city.strip(), 0) + n
    return FacetsOut(
        types=[ProgrammesFacetOut(value=v, label=label, count=counts.get(v, 0)) for v, label in ProgrammeType.choices],
        cities=[ProgrammesFacetOut(value=c, label=c, count=n) for c, n in sorted(cities.items())],
        online_count=qs.filter(is_online=True).count(), total=qs.count())


def _visible(request, slug: str) -> tuple[Programme, object]:
    account = signed_in_account(request)
    programme = get_object_or_404(_base(account), slug=slug)
    return programme, account


@router.get("/{slug}", response=ProgrammeOut, summary="A programme")
def get_programme(request, slug: str):
    """404 for a programme the reader may not see (guests see PUBLIC only)."""
    programme, account = _visible(request, slug)
    rules.expire_due(programme=programme)
    programme = get_object_or_404(_base(account), pk=programme.pk)  # fresh room counts
    now = timezone.now()
    mine, waiting, prefill = None, set(), None
    if account is not None:
        person = account.person
        mine = (ProgrammeRegistration.objects.filter(programme=programme, person=person).filter(rules.live_q())
                .order_by("-created_at").first())
        waiting = set(ProgrammeWaitlist.objects.filter(person=person, tier__programme=programme)
                      .values_list("tier_id", flat=True))
        prefill = {**form_schema.contact_details(person), "answers": form_schema.prefill(programme.form_schema, person)}
    card = _card(programme, attendable=rules.attendable(account), registered={programme.id} if mine else set(), now=now)
    seats = card["places_left"]
    confirmed = mine is not None and mine.status == RegistrationStatus.CONFIRMED
    return dict(
        card, description=programme.description, whats_included=[str(x) for x in programme.whats_included or []],
        latitude=_float(programme.latitude), longitude=_float(programme.longitude),
        max_people_per_registration=programme.max_people_per_registration,
        free_cancellation_until=programme.free_cancellation_until,
        registration_open=rules.registration_window_refusal(programme, now) is None,
        is_full=seats == 0, form_schema=form_schema.fields(programme.form_schema),
        tiers=[TierOut(id=t.id, name=t.name, description=t.description, photo=_image(t.photo),
                       price_per_person_minor=t.price_per_person_minor, beds_per_room=t.beds_per_room,
                       total_rooms=t.total_rooms, rooms_available=t.rooms_available, is_sold_out=t.is_sold_out,
                       on_waitlist=t.id in waiting)
               for t in programme.tiers.all() if t.is_active],
        costs=[CostOut(id=c.id, label=c.label, amount_minor=c.amount_minor, unit=c.unit, is_optional=c.is_optional,
                       description=c.description, age_groups=[str(a) for a in c.age_groups or []])
               for c in programme.costs.all() if c.is_active],
        guidelines_text=programme.guidelines_text, cancellation_policy_text=programme.cancellation_policy_text,
        before_you_go=programme.before_you_go, session_count=programme.sessions.count(),
        my_registration_reference=mine.reference if mine else None, prefill=prefill,
        online_link=programme.online_link if programme.is_online and confirmed else "",
    )


class ProgrammesSessionOut(Schema):
    id: UUID
    start_time: str = Field(description="HH:MM")
    end_time: str | None
    title: str
    leader: str
    location: str


class ScheduleDayOut(Schema):
    date: date
    sessions: list[ProgrammesSessionOut]


class ScheduleOut(Schema):
    days: list[ScheduleDayOut]


@router.get("/{slug}/schedule", response=ScheduleOut, summary="The schedule, by day")
def schedule(request, slug: str):
    programme, _ = _visible(request, slug)
    days: dict[date, list] = {}
    for s in programme.sessions.order_by("date", "start_time", "position"):
        days.setdefault(s.date, []).append(ProgrammesSessionOut(
            id=s.id, start_time=s.start_time.strftime("%H:%M"),
            end_time=s.end_time.strftime("%H:%M") if s.end_time else None,
            title=s.title, leader=s.leader, location=s.location))
    return {"days": [{"date": d, "sessions": rows} for d, rows in days.items()]}


class ProgrammesPersonIn(Schema):
    full_name: str = Field("", max_length=255)
    age_group: str = Field("ADULT", description="ADULT, TEEN or CHILD (any case).")
    relationship: str = Field("", max_length=40)
    phone: str = Field("", max_length=40)
    email: str = Field("", max_length=254)
    answers: dict = Field(default_factory=dict, description="Answers to the per-person questions.")
    options: list[str] = Field(default_factory=list, description="Add-on ids (optional costs) this person chose.")


class QuoteIn(Schema):
    participants: list[ProgrammesPersonIn] = Field(default_factory=list, description="Empty: `quantity` adults.")
    quantity: int = Field(1, ge=1, le=50)
    tier_id: UUID | None = None


class QuoteLineOut(Schema):
    kind: str = Field(description="fee, option or room.")
    id: str | None
    label: str
    unit_amount_minor: int
    quantity: int
    amount_minor: int
    rooms: int | None = None


class QuoteOut(Schema):
    currency: str
    people: int
    rooms: int
    lines: list[QuoteLineOut]
    total_minor: int


def _tier(programme: Programme, tier_id: UUID | None) -> ProgrammeTier | None:
    if tier_id is None:
        return None
    tier = ProgrammeTier.objects.filter(pk=tier_id, programme=programme, is_active=True).first()
    if tier is None:
        raise Refused("invalid_tier", "Choose one of the programme's room types.")
    return tier


def _people(body) -> list[dict] | None:
    return [p.dict() for p in body.participants] or None


@router.post("/{slug}/quote", response={200: QuoteOut, **REFUSALS}, summary="What a registration would cost")
def get_quote(request, slug: str, body: QuoteIn):
    """The same computation as registering: what it shows is what is charged."""
    programme, _ = _visible(request, slug)
    participants = _people(body)
    people = len(participants) if participants else body.quantity
    try:
        if people > programme.max_people_per_registration:
            raise Refused("too_many_people", f"At most {programme.max_people_per_registration} people per registration.")
        tier = _tier(programme, body.tier_id)
        rules.validate_options(programme, participants)
    except Refused as e:
        return _refused(e)
    q = rules.quote(programme, people, tier, participants)
    return {"currency": programme.currency, **q}


class ConsentIn(Schema):
    guidelines: bool = False
    cancellation_policy: bool = False


class RegisterIn(QuoteIn):
    answers: dict = Field(default_factory=dict, description="Answers to the programme's (not per-person) questions.")
    consent: ConsentIn = Field(default_factory=ConsentIn)


def _check_answers(programme: Programme, answers: dict, participants: list[dict] | None):
    schema = programme.form_schema
    cleaned, field_errors = form_schema.validate_answers(schema, answers, per_person=False)
    people_errors, out = {}, []
    for index, person in enumerate(participants or []):
        own, errors = form_schema.validate_answers(schema, person.get("answers"), per_person=True)
        if index > 0 and not str(person.get("full_name") or "").strip():
            errors["full_name"] = "required"
        if str(person.get("age_group") or "ADULT").upper() not in AgeGroup.values:
            errors["age_group"] = "invalid"
        email = str(person.get("email") or "").strip()
        if email and form_schema.clean_value({"type": "email"}, email)[1]:
            errors["email"] = "invalid"
        if errors:
            people_errors[str(index)] = errors
        out.append({**person, "answers": own})
    return cleaned, out or None, field_errors, people_errors


class ProgrammesRegisteredOut(Schema):
    requires_payment: bool = Field(description="True: pay with POST /registrations/{reference}/pay.")
    registration: "RegistrationOut"


@router.post("/{slug}/register", auth=bearer_auth, response={201: ProgrammesRegisteredOut, 422: InvalidOut, **REFUSALS},
             summary="Register")
def register(request, slug: str, body: RegisterIn):
    """Holds the places (and rooms) for 24 hours until paid; a free
    registration is confirmed at once."""
    programme, account = _visible(request, slug)
    try:
        if programme.audience not in rules.attendable(account):
            raise Refused("not_eligible", "This programme is for Inner Space students.")
        if refusal := rules.registration_window_refusal(programme):
            raise Refused(refusal, "Registration has closed." if refusal == "closed" else "Registration is not open yet.")
        if not (body.consent.guidelines and body.consent.cancellation_policy):
            raise Refused("consent_required", "Please agree to the guidelines and the cancellation policy.")
        tier = _tier(programme, body.tier_id)
        answers, participants, field_errors, people_errors = _check_answers(programme, body.answers, _people(body))
        if field_errors or people_errors:
            return Status(422, {"code": "invalid", "detail": "Some answers need another look.",
                                "fields": field_errors, "participants": people_errors})
        r = rules.create_registration(programme, account.person, quantity=body.quantity, tier=tier, answers=answers,
                                      participants=participants, consented=True)
    except Refused as e:
        return _refused(e)
    r = _registration_qs().get(pk=r.pk)
    return Status(201, {"requires_payment": r.status == RegistrationStatus.PENDING, "registration": _detail(r)})


class WaitlistIn(Schema):
    people: int = Field(1, ge=1, le=50)


class WaitlistOut(Schema):
    tier_id: UUID
    on_waitlist: bool


def _waitlist_tier(request, slug: str, tier_id: UUID) -> ProgrammeTier:
    programme, _ = _visible(request, slug)
    return get_object_or_404(ProgrammeTier, pk=tier_id, programme=programme, is_active=True)


@router.put("/{slug}/tiers/{tier_id}/waitlist", auth=bearer_auth, response=WaitlistOut,
            summary="Wait for a room of a sold-out type")
def join_waitlist(request, slug: str, tier_id: UUID, body: WaitlistIn):
    tier = _waitlist_tier(request, slug, tier_id)
    rules.join_waitlist(tier, request.user.person, body.people)
    return {"tier_id": tier.id, "on_waitlist": True}


@router.delete("/{slug}/tiers/{tier_id}/waitlist", auth=bearer_auth, response=WaitlistOut, summary="Stop waiting")
def leave_waitlist(request, slug: str, tier_id: UUID):
    tier = _waitlist_tier(request, slug, tier_id)
    rules.leave_waitlist(tier, request.user.person)
    return {"tier_id": tier.id, "on_waitlist": False}


# --- My registrations ------------------------------------------------------------------


class RegistrationProgrammeOut(Schema):
    id: UUID
    slug: str
    title: str
    starts_on: date | None
    ends_on: date | None
    venue: str
    venue_address: str
    location: str
    latitude: float | None
    longitude: float | None
    cover_image: str | None
    free_cancellation_until: datetime | None
    before_you_go: str


class RegistrationSummaryOut(Schema):
    id: UUID
    reference: str
    status: str = Field(description="PENDING (to pay), CONFIRMED, CANCELLED or EXPIRED.")
    programme: RegistrationProgrammeOut
    quantity: int
    amount_minor: int
    currency: str
    tier_name: str
    expires_at: datetime | None = Field(description="An unpaid registration's places are released then.")
    created_at: datetime
    confirmed_at: datetime | None
    receipt_number: str
    attended: bool = Field(description="Someone in it was checked in.")


class ParticipantOut(Schema):
    position: int
    full_name: str
    age_group: str
    relationship: str
    code: str = Field(description="What this person's QR card carries.")
    addons: list[str]
    checked_in_at: datetime | None


class RoomsOut(Schema):
    tier_name: str
    beds_per_room: int
    count: int


class PaymentOut(Schema):
    paid_at: datetime | None
    amount_paid_minor: int | None
    channel: str
    method: str


class ReceiptOut(Schema):
    number: str
    pdf_path: str


class RegistrationOut(RegistrationSummaryOut):
    participants: list[ParticipantOut]
    rooms: RoomsOut | None
    price_lines: list[QuoteLineOut]
    payment: PaymentOut | None
    receipt: ReceiptOut | None
    cancel_rule: str = Field(description="allowed, contact_centre or closed.")
    online_link: str = Field(description="Once confirmed, for online programmes.")


ProgrammesRegisteredOut.model_rebuild()


class MyRegistrationsOut(Schema):
    results: list[RegistrationSummaryOut]
    counts: dict[str, int] = Field(description="{upcoming, past}")


def _registration_qs():
    return (ProgrammeRegistration.objects.select_related("programme", "programme__cover", "tier")
            .prefetch_related("participants"))


def _summary(r: ProgrammeRegistration) -> dict:
    p = r.programme
    return dict(
        id=r.id, reference=r.reference, status=r.status,
        programme=dict(id=p.id, slug=p.slug, title=p.title, starts_on=p.starts_on, ends_on=p.ends_on, venue=p.venue,
                       venue_address=p.venue_address, location=p.location, latitude=_float(p.latitude),
                       longitude=_float(p.longitude), cover_image=_image(p.cover),
                       free_cancellation_until=p.free_cancellation_until, before_you_go=p.before_you_go),
        quantity=r.quantity, amount_minor=r.amount_minor, currency=r.currency, tier_name=r.tier.name if r.tier else "",
        expires_at=r.expires_at if r.status == RegistrationStatus.PENDING else None, created_at=r.created_at,
        confirmed_at=r.confirmed_at, receipt_number=r.receipt_number or "",
        attended=any(x.checked_in_at for x in r.participants.all()),
    )


def _detail(r: ProgrammeRegistration) -> dict:
    tier = r.tier
    confirmed = r.status == RegistrationStatus.CONFIRMED
    return dict(
        _summary(r),
        participants=[dict(position=x.position, full_name=x.full_name, age_group=x.age_group,
                           relationship=x.relationship, code=x.code, addons=[str(a) for a in x.addons or []],
                           checked_in_at=x.checked_in_at) for x in r.participants.all()],
        rooms=dict(tier_name=tier.name, beds_per_room=tier.beds_per_room,
                   count=r.rooms_reserved or tier.rooms_needed(r.quantity)) if tier else None,
        price_lines=receipts.lines(r),
        payment=dict(paid_at=r.paid_at, amount_paid_minor=r.amount_paid_minor, channel=r.payment_channel,
                     method=receipts.payment_method(r)) if r.is_paid else None,
        receipt=dict(number=r.receipt_number, pdf_path=f"registrations/{r.reference}/receipt.pdf")
        if r.receipt_number else None,
        cancel_rule=rules.cancel_rule(r),
        online_link=r.programme.online_link if r.programme.is_online and confirmed else "",
    )


def _mine(request, reference: str) -> ProgrammeRegistration:
    person = request.user.person
    rules.expire_due(person=person)
    return get_object_or_404(_registration_qs(), reference=reference, person=person)


@registrations_router.get("", response=MyRegistrationsOut, summary="My registrations")
def my_registrations(request, when: str = Query("upcoming", description="upcoming or past")):
    """Upcoming: unpaid or confirmed, for a programme not over yet; unpaid
    first, then by start. Past: everything else, newest first."""
    if when not in ("upcoming", "past"):
        raise HttpError(422, "when must be upcoming or past")
    person = request.user.person
    rules.expire_due(person=person)
    today = timezone.localdate()
    upcoming, past = [], []
    for r in _registration_qs().filter(person=person):
        end = r.programme.ends_on or r.programme.starts_on
        active = r.status in (RegistrationStatus.PENDING, RegistrationStatus.CONFIRMED)
        (upcoming if active and (end is None or end >= today) else past).append(r)
    far = date(9999, 12, 31)
    upcoming.sort(key=lambda r: (r.status != RegistrationStatus.PENDING, r.programme.starts_on or far, r.created_at))
    rows = upcoming if when == "upcoming" else past
    return {"results": [_summary(r) for r in rows], "counts": {"upcoming": len(upcoming), "past": len(past)}}


@registrations_router.get("/{reference}", response=RegistrationOut, summary="A registration, its cards and receipt")
def get_registration(request, reference: str):
    return _detail(_mine(request, reference))


@registrations_router.post("/{reference}/cancel", response={200: RegistrationOut, **REFUSALS},
                           summary="Cancel my registration")
def cancel_registration(request, reference: str):
    """While free cancellation allows (unpaid, free, or paid before
    `free_cancellation_until`); otherwise 403 `contact_centre`. Refunds are
    never made in the app."""
    r = _mine(request, reference)
    try:
        rules.cancel(r)
    except Refused as e:
        return _refused(e)
    return _detail(_registration_qs().get(pk=r.pk))


class PayIn(Schema):
    channel: str = Field("", description="mobile_money or card: what the person picked (kept; every method is offered).")
    return_url: str = Field(APP_RETURN_URL, max_length=500, description="Where the checkout returns to.")


class PayOut(Schema):
    order_reference: str
    checkout_url: str
    return_url: str = Field(description="The checkout is over when the page reaches this address.")
    amount_minor: int
    currency: str
    expires_at: datetime | None


@registrations_router.post("/{reference}/pay", response={200: PayOut, **REFUSALS}, summary="Start paying")
def pay(request, reference: str, body: PayIn):
    """Each call starts a new payment attempt for the registration's total
    (priced when it was made). Then poll GET …/payment."""
    r = _mine(request, reference)
    try:
        checkout = rules.start_payment(r, body.return_url)
    except Refused as e:
        return _refused(e)
    except CheckoutRefused as e:
        raise HttpError(422, str(e)) from None
    except PaymentUnavailable as e:
        raise HttpError(503, str(e)) from None
    return {"order_reference": checkout.order.reference, "checkout_url": checkout.url,
            "return_url": checkout.return_url, "amount_minor": r.amount_minor, "currency": r.currency,
            "expires_at": r.expires_at}


class PaymentStatusOut(Schema):
    reference: str
    state: str = Field(description="pending, confirmed, failed, expired, cancelled or paid_not_confirmed.")
    status: str
    reason: str
    channel: str
    amount_minor: int
    currency: str
    expires_at: datetime | None
    hold_active: bool
    receipt_number: str
    order_reference: str | None
    payment: PaymentOut | None


def _payment_status(r: ProgrammeRegistration) -> dict:
    state, reason = rules.payment_state(r)
    order = rules.latest_order(r)
    return dict(
        reference=r.reference, state=state, status=r.status, reason=reason, channel=r.payment_channel,
        amount_minor=r.amount_minor, currency=r.currency, expires_at=r.expires_at,
        hold_active=r.status == RegistrationStatus.PENDING and bool(r.expires_at and r.expires_at > timezone.now()),
        receipt_number=r.receipt_number or "", order_reference=order.reference if order else None,
        payment=dict(paid_at=r.paid_at, amount_paid_minor=r.amount_paid_minor, channel=r.payment_channel,
                     method=receipts.payment_method(r)) if r.is_paid else None,
    )


@registrations_router.get("/{reference}/payment", response=PaymentStatusOut, summary="How the payment stands")
def payment_status(request, reference: str):
    """Poll while paying. An unpaid attempt is checked with the provider (at
    most every few seconds) and confirmed as the webhook would; the app never
    decides "paid" itself."""
    r = rules.check_payment(_mine(request, reference))
    return _payment_status(r)


@registrations_router.post("/{reference}/verify", response=RegistrationOut, summary="Check the payment now")
def verify(request, reference: str):
    """Asks the provider about the latest attempt now; 503 if it cannot be asked."""
    r = _mine(request, reference)
    try:
        rules.check_payment(r, must_answer=True)
    except PaymentUnavailable as e:
        raise HttpError(503, str(e)) from None
    return _detail(_registration_qs().get(pk=r.pk))


@registrations_router.get("/{reference}/receipt.pdf", summary="The receipt as a PDF",
                          openapi_extra={"responses": {200: {"content": {"application/pdf": {}}}}})
def receipt_pdf(request, reference: str):
    r = _mine(request, reference)
    if not r.receipt_number:
        raise HttpError(404, "No receipt for this registration.")
    response = HttpResponse(receipts.render_pdf(r), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="Receipt-{r.receipt_number}.pdf"'
    return response
