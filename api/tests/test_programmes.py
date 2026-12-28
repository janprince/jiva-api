"""Programmes and registrations, as the app and the staff console use them."""

from datetime import date, timedelta

import pytest
from django.utils import timezone

from apps.identity.models import Account
from apps.memberships import services as memberships
from apps.payments.models import Order, Transaction
from apps.payments.tests.fakes import paystack  # noqa: F401  (fixture)
from apps.programmes.models import (
    Programme, ProgrammeCost, ProgrammeParticipant, ProgrammeRegistration, ProgrammeSession, ProgrammeTier,
)
from apps.staff.models import AuditLog

from .test_signup_and_me import sign_up
from .test_staff import h, staff  # noqa: F401 (fixture)

pytestmark = pytest.mark.django_db
JSON = {"content_type": "application/json"}
_emails = iter(f"pilgrim{n}@example.com" for n in range(1000, 2000))
CONSENT = {"guidelines": True, "cancellation_policy": True}


@pytest.fixture
def member(client, sms_outbox):
    def make(name="Ama"):
        email = next(_emails)
        token = sign_up(client, sms_outbox, email=email, given_name=name)
        account = Account.objects.get(person__contact_points__value=email)
        return {"HTTP_AUTHORIZATION": f"Bearer {token}"}, account

    return make


def programme(slug="harmattan-retreat", **extra):
    today = timezone.localdate()
    fields = dict(slug=slug, title="Harmattan Retreat", year=today.year + 1, status="PUBLISHED",
                  starts_on=today + timedelta(days=30), ends_on=today + timedelta(days=32), location="Aburi",
                  currency="GHS")
    fields.update(extra)
    return Programme.objects.create(**fields)


def paid_programme(**extra):
    p = programme(**{"requires_payment": True, "capacity": 10, **extra})
    ProgrammeCost.objects.create(programme=p, label="Registration", amount_minor=10_000, unit="PER_PERSON")
    ProgrammeCost.objects.create(programme=p, label="Children's fee", amount_minor=2_000, unit="PER_PERSON",
                                 age_groups=["CHILD"])
    ProgrammeCost.objects.create(programme=p, label="Materials", amount_minor=5_000, unit="FLAT")
    ProgrammeCost.objects.create(programme=p, label="Shuttle", amount_minor=3_000, unit="PER_PERSON",
                                 is_optional=True, description="Sat 6:00 AM from Accra")
    ProgrammeTier.objects.create(programme=p, name="Shared room", price_per_person_minor=20_000, total_rooms=2,
                                 beds_per_room=2, position=1)
    ProgrammeTier.objects.create(programme=p, name="Single room", price_per_person_minor=50_000, total_rooms=1,
                                 beds_per_room=1, position=2)
    return p


def register(client, headers, slug, **body):
    return client.post(f"/v1/programmes/{slug}/register", {"consent": CONSENT, **body}, **JSON, **headers)


# --- Browsing --------------------------------------------------------------------------


def test_who_sees_what(client, member):
    programme("open-day")
    programme("members-day", audience="MEMBERS")
    programme("students-day", audience="STUDENTS")
    programme("draft-day", status="DRAFT")
    programme("old-day", starts_on=date(2020, 1, 1), ends_on=date(2020, 1, 2))

    guest = client.get("/v1/programmes").json()
    assert [p["slug"] for p in guest["items"]] == ["open-day"]
    assert guest["items"][0]["eligible"] is True  # signing in is asked when registering
    assert client.get("/v1/programmes/members-day").status_code == 404

    headers, account = member()
    rows = {p["slug"]: p for p in client.get("/v1/programmes", **headers).json()["items"]}
    assert set(rows) == {"open-day", "members-day", "students-day"}
    assert rows["members-day"]["eligible"] and not rows["students-day"]["eligible"]
    assert client.get("/v1/programmes?include_past=true", **headers).json()["total"] == 4

    memberships.grant(account.person, "INNER_SPACE", source="OFFICE")
    rows = {p["slug"]: p for p in client.get("/v1/programmes", **headers).json()["items"]}
    assert rows["students-day"]["eligible"]


def test_filters_and_facets(client):
    programme("a", type="COURSE", is_online=True)
    programme("b", type="RETREAT", requires_payment=True, is_featured=True)
    assert [p["slug"] for p in client.get("/v1/programmes?type=course").json()["items"]] == ["a"]
    assert [p["slug"] for p in client.get("/v1/programmes?online=false").json()["items"]] == ["b"]
    assert [p["slug"] for p in client.get("/v1/programmes?cost=paid").json()["items"]] == ["b"]
    assert [p["slug"] for p in client.get("/v1/programmes?featured=true").json()["items"]] == ["b"]
    assert [p["slug"] for p in client.get("/v1/programmes?city=aburi").json()["items"]] == ["a", "b"]
    facets = client.get("/v1/programmes/facets").json()
    assert {t["value"]: t["count"] for t in facets["types"]} == {"RETREAT": 1, "COURSE": 1, "WORKSHOP": 0,
                                                                  "GATHERING": 0}
    assert (facets["online_count"], facets["total"]) == (1, 2)


def test_detail_prices_schedule_and_prefill(client, member):
    p = paid_programme(form_schema=[
        {"name": "diet", "label": "Diet", "type": "choice", "options": ["None", "Vegetarian"], "required": True},
        {"name": "phone_on_site", "label": "Phone", "type": "phone", "per_person": True},
    ])
    ProgrammeSession.objects.create(programme=p, date=p.starts_on, start_time="09:00", title="Opening",
                                    leader="Dr. Baffour Jan")
    ProgrammeSession.objects.create(programme=p, date=p.starts_on, start_time="07:00", end_time="08:00",
                                    title="Meditation")
    guest = client.get(f"/v1/programmes/{p.slug}").json()
    assert guest["prefill"] is None and guest["session_count"] == 2
    assert guest["from_price_minor"] == 10_000 + 5_000 + 20_000 and guest["price_varies"]
    assert [t["name"] for t in guest["tiers"]] == ["Shared room", "Single room"]
    assert guest["state"] == "open" and guest["places_left"] == 10

    headers, account = member()
    detail = client.get(f"/v1/programmes/{p.slug}", **headers).json()
    assert detail["prefill"]["full_name"].startswith("Ama") and "@" in detail["prefill"]["email"]
    days = client.get(f"/v1/programmes/{p.slug}/schedule").json()["days"]
    assert [s["title"] for s in days[0]["sessions"]] == ["Meditation", "Opening"]


def test_the_quote_is_what_registering_charges(client, member, paystack):  # noqa: F811
    p = paid_programme()
    shared = p.tiers.get(name="Shared room")
    shuttle = p.costs.get(label="Shuttle")
    people = [{"full_name": "Ama", "age_group": "adult", "options": [str(shuttle.id)]},
              {"full_name": "Kofi", "age_group": "child"},
              {"full_name": "Yaa", "age_group": "ADULT"}]
    q = client.post(f"/v1/programmes/{p.slug}/quote", {"participants": people, "tier_id": str(shared.id)}, **JSON).json()
    assert {line["label"]: line["amount_minor"] for line in q["lines"]} == {
        "Registration": 30_000, "Children's fee": 2_000, "Materials": 5_000, "Shuttle": 3_000, "Shared room": 60_000}
    assert (q["people"], q["rooms"], q["total_minor"]) == (3, 2, 100_000)
    bad = client.post(f"/v1/programmes/{p.slug}/quote", {"participants": [{"options": ["nope"]}]}, **JSON)
    assert (bad.status_code, bad.json()["code"]) == (409, "invalid_options")

    headers, account = member()
    r = register(client, headers, p.slug, participants=people, tier_id=str(shared.id))
    assert r.status_code == 201, r.content
    body = r.json()
    assert body["requires_payment"] and body["registration"]["amount_minor"] == 100_000
    reg = body["registration"]
    assert reg["status"] == "PENDING" and reg["rooms"] == {"tier_name": "Shared room", "beds_per_room": 2, "count": 2}
    assert [x["code"] for x in reg["participants"]] == [f"{reg['reference']}-{n}" for n in (1, 2, 3)]
    assert reg["participants"][0]["addons"] == ["Shuttle"]
    shared.refresh_from_db()
    assert (shared.rooms_held, shared.rooms_confirmed) == (2, 0)
    # The hold counts: the detail shows the reader registered, with fewer places.
    detail = client.get(f"/v1/programmes/{p.slug}", **headers).json()
    assert (detail["state"], detail["my_registration_reference"], detail["places_left"]) == (
        "registered", reg["reference"], 7)
    assert detail["tiers"][0]["is_sold_out"] is True and detail["tiers"][0]["rooms_available"] == 0


def test_paying_end_to_end(client, member, paystack):  # noqa: F811
    p = paid_programme(is_online=True, online_link="https://meet.example/retreat")
    single = p.tiers.get(name="Single room")
    headers, account = member()
    reg = register(client, headers, p.slug, tier_id=str(single.id)).json()["registration"]
    ref = reg["reference"]

    started = client.post(f"/v1/registrations/{ref}/pay", {"channel": "card"}, **JSON, **headers)
    assert started.status_code == 200, started.content
    start = started.json()
    assert start["amount_minor"] == 65_000 and start["return_url"] == "jiva://payments/done"
    assert start["checkout_url"].startswith("https://checkout.paystack.com/")
    order = Order.objects.get(reference=start["order_reference"])
    assert (order.purpose, order.amount_minor, order.person_id) == ("PROGRAMME", 65_000, account.person_id)

    status = client.get(f"/v1/registrations/{ref}/payment", **headers).json()
    assert (status["state"], status["hold_active"]) == ("pending", True)
    paystack.paid(order)
    paid = client.post(f"/v1/registrations/{ref}/verify", **headers).json()
    assert paid["status"] == "CONFIRMED" and paid["receipt_number"].startswith(f"R-{timezone.now().year}-")
    assert paid["payment"]["amount_paid_minor"] == 65_000 and paid["payment"]["method"] == "Mobile money"
    assert paid["online_link"] == "https://meet.example/retreat"
    assert client.get(f"/v1/registrations/{ref}/payment", **headers).json()["state"] == "confirmed"
    single.refresh_from_db()
    assert (single.rooms_held, single.rooms_confirmed) == (0, 1)
    # The webhook arriving afterwards changes nothing.
    paystack.webhook(client, paystack.transactions[order.reference])
    assert Transaction.objects.filter(order=order).count() == 1
    again = client.post(f"/v1/registrations/{ref}/pay", {}, **JSON, **headers)
    assert (again.status_code, again.json()["code"]) == (409, "confirmed")

    pdf = client.get(f"/v1/registrations/{ref}/receipt.pdf", **headers)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF-1.4") and pdf["Content-Type"] == "application/pdf"
    assert paid["receipt_number"].encode() in pdf.content

    mine = client.get("/v1/registrations", **headers).json()
    assert [r["reference"] for r in mine["results"]] == [ref] and mine["counts"] == {"upcoming": 1, "past": 0}
    # Someone else never sees it.
    other, _ = member("Kojo")
    assert client.get(f"/v1/registrations/{ref}", **other).status_code == 404


def test_the_webhook_alone_confirms(client, member, paystack):  # noqa: F811
    p = paid_programme()
    headers, _ = member()
    ref = register(client, headers, p.slug).json()["registration"]["reference"]
    order = Order.objects.get(reference=client.post(f"/v1/registrations/{ref}/pay", {}, **JSON, **headers)
                              .json()["order_reference"])
    assert paystack.webhook(client, paystack.paid(order)).status_code == 200
    assert ProgrammeRegistration.objects.get(reference=ref).status == "CONFIRMED"


def test_free_programmes_confirm_at_once(client, member):
    p = programme(capacity=2)
    headers, _ = member()
    r = register(client, headers, p.slug, quantity=2)
    assert r.status_code == 201 and r.json() ["requires_payment"] is False
    assert r.json()["registration"]["status"] == "CONFIRMED"
    other, _ = member("Kojo")
    full = register(client, other, p.slug)
    assert (full.status_code, full.json()["code"]) == (409, "full")
    assert client.get(f"/v1/programmes/{p.slug}", **other).json()["state"] == "full"


def test_registering_refusals(client, member):
    p = paid_programme(form_schema=[{"name": "diet", "label": "Diet", "type": "choice", "options": ["None"],
                                     "required": True}], max_people_per_registration=2)
    headers, _ = member()
    assert register(client, {}, p.slug).status_code == 401
    r = client.post(f"/v1/programmes/{p.slug}/register", {}, **JSON, **headers)
    assert r.json()["code"] == "consent_required"
    r = register(client, headers, p.slug, answers={"diet": "Meat"}, participants=[{}, {}])
    assert r.status_code == 422
    assert r.json()["fields"] == {"diet": "choice"} and r.json()["participants"] == {"1": {"full_name": "required"}}
    assert register(client, headers, p.slug, answers={"diet": "None"}, quantity=3).json()["code"] == "too_many_people"
    single = p.tiers.get(name="Single room")
    assert register(client, headers, p.slug, answers={"diet": "None"}, tier_id=str(single.id)).status_code == 201
    other, _ = member("Kojo")
    sold = register(client, other, p.slug, answers={"diet": "None"}, tier_id=str(single.id))
    assert sold.json()["code"] == "rooms_sold_out"

    students = programme("inner", audience="STUDENTS")
    assert register(client, headers, students.slug).json()["code"] == "not_eligible"
    later = programme("later", registration_opens_at=timezone.now() + timedelta(days=1))
    assert register(client, headers, later.slug).json()["code"] == "not_open"
    assert client.get("/v1/programmes/later", **headers).json()["state"] == "opening_soon"


def test_unpaid_holds_expire_and_late_payments_are_kept(client, member, paystack):  # noqa: F811
    p = paid_programme(capacity=1)
    headers, _ = member()
    ref = register(client, headers, p.slug).json()["registration"]["reference"]
    order = Order.objects.get(reference=client.post(f"/v1/registrations/{ref}/pay", {}, **JSON, **headers)
                              .json()["order_reference"])
    ProgrammeRegistration.objects.filter(reference=ref).update(expires_at=timezone.now() - timedelta(minutes=1))
    assert client.get(f"/v1/registrations/{ref}", **headers).json()["status"] == "EXPIRED"
    assert client.post(f"/v1/registrations/{ref}/pay", {}, **JSON, **headers).json()["code"] == "expired"

    other, _ = member("Kojo")
    assert register(client, other, p.slug).status_code == 201  # the place was released
    paystack.paid(order)
    status = client.get(f"/v1/registrations/{ref}/payment", **headers).json()
    assert (status["state"], status["reason"]) == ("paid_not_confirmed", "paid_but_full")
    r = ProgrammeRegistration.objects.get(reference=ref)
    assert (r.status, r.payment_issue, r.receipt_number is not None) == ("EXPIRED", "PAID_AFTER_EXPIRY", True)


def test_cancelling(client, member, paystack):  # noqa: F811
    p = paid_programme(free_cancellation_until=timezone.now() - timedelta(days=1))
    shared = p.tiers.get(name="Shared room")
    headers, _ = member()
    unpaid = register(client, headers, p.slug, tier_id=str(shared.id)).json()["registration"]["reference"]
    assert client.post(f"/v1/registrations/{unpaid}/cancel", **headers).json()["status"] == "CANCELLED"
    shared.refresh_from_db()
    assert shared.rooms_held == 0

    ref = register(client, headers, p.slug).json()["registration"]["reference"]
    order = Order.objects.get(reference=client.post(f"/v1/registrations/{ref}/pay", {}, **JSON, **headers)
                              .json()["order_reference"])
    paystack.paid(order)
    detail = client.post(f"/v1/registrations/{ref}/verify", **headers).json()
    assert detail["cancel_rule"] == "contact_centre"
    r = client.post(f"/v1/registrations/{ref}/cancel", **headers)
    assert (r.status_code, r.json()["code"]) == (403, "contact_centre")
    past = client.get("/v1/registrations?when=past", **headers).json()
    assert [x["reference"] for x in past["results"]] == [unpaid]


def test_room_waitlist(client, member):
    p = paid_programme()
    single = p.tiers.get(name="Single room")
    headers, _ = member()
    url = f"/v1/programmes/{p.slug}/tiers/{single.id}/waitlist"
    assert client.put(url, {"people": 2}, **JSON, **headers).json() == {"tier_id": str(single.id), "on_waitlist": True}
    tiers = client.get(f"/v1/programmes/{p.slug}", **headers).json()["tiers"]
    assert [t["on_waitlist"] for t in tiers] == [False, True]
    assert client.delete(url, **headers).json()["on_waitlist"] is False


# --- Staff -----------------------------------------------------------------------------


def test_staff_author_programmes_and_rooms_are_counted_not_typed(client, staff):  # noqa: F811
    office = h(staff("MEDIA_OPERATIONS"))
    assert client.get("/v1/staff/programmes", **h(staff("SECRETARY"))).status_code == 403
    r = client.post("/v1/staff/programmes", {"title": "Silent Retreat", "year": 2027, "slug": "silent-2027",
                                             "form_schema": [{"label": "No name"}]}, **JSON, **office)
    assert r.status_code == 422
    r = client.post("/v1/staff/programmes", {"title": "Silent Retreat", "year": 2027, "slug": "silent-2027"},
                    **JSON, **office)
    assert r.status_code == 201, r.content
    pid = r.json()["id"]
    tier = client.post("/v1/staff/programme-tiers", {"programme_id": pid, "name": "Dorm", "total_rooms": 3,
                                                     "rooms_held": 3}, **JSON, **office)
    assert tier.status_code == 201, tier.content
    assert tier.json()["rooms_held"] == 0
    cost = client.post("/v1/staff/programme-costs", {"programme_id": pid, "label": "Fee", "amount_minor": 100,
                                                     "age_groups": ["ELDER"]}, **JSON, **office)
    assert cost.status_code == 422
    assert AuditLog.objects.filter(action="programme.create").exists()


def test_staff_registrations_cancel_and_check_in(client, member, staff, paystack):  # noqa: F811
    office = h(staff("ADMINISTRATOR"))
    p = paid_programme()
    headers, _ = member()
    ref = register(client, headers, p.slug, quantity=2).json()["registration"]["reference"]
    order = Order.objects.get(reference=client.post(f"/v1/registrations/{ref}/pay", {}, **JSON, **headers)
                              .json()["order_reference"])
    paystack.paid(order)
    client.post(f"/v1/registrations/{ref}/verify", **headers)

    rows = client.get(f"/v1/staff/programme-registrations?programme_id={p.id}&q={ref}", **office).json()
    assert rows["total"] == 1
    rid = rows["items"][0]["id"]
    detail = client.get(f"/v1/staff/programme-registrations/{rid}", **office).json()
    assert [o["status"] for o in detail["orders"]] == ["PAID"] and len(detail["participants"]) == 2

    code = detail["participants"][1]["code"]
    found = client.get(f"/v1/staff/programme-participants/by-code/{code}", **office).json()
    checked = client.post(f"/v1/staff/programme-participants/{found['id']}/check-in", {}, **JSON, **office).json()
    assert checked["checked_in_at"] is not None
    assert client.get(f"/v1/registrations/{ref}", **headers).json()["attended"] is True
    numbers = client.get(f"/v1/staff/programmes/{p.id}/numbers", **office).json()
    assert (numbers["seats_taken"], numbers["checked_in"], numbers["registrations"]) == (2, 1, {"CONFIRMED": 1})

    cancelled = client.post(f"/v1/staff/programme-registrations/{rid}/cancel", {"note": "Asked by phone"},
                            **JSON, **office).json()
    assert (cancelled["status"], cancelled["payment_issue"]) == ("CANCELLED", "REFUND_DUE")
    assert client.post(f"/v1/staff/programme-participants/{found['id']}/check-in", {}, **JSON,
                       **office).status_code == 409
    resolved = client.post(f"/v1/staff/programme-registrations/{rid}/resolve", {"note": "Refunded"}, **JSON,
                           **office).json()
    assert resolved["payment_issue"] == "" and "Refunded" in resolved["staff_note"]
    assert {a.action for a in AuditLog.objects.filter(target_id=rid)} == {
        "programme_registration.cancel", "programme_registration.resolve"}
    assert ProgrammeParticipant.objects.filter(registration__reference=ref, checked_in_at__isnull=False).count() == 1
