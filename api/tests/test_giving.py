"""Giving as the app uses it, and the office's side of it. Money only moves
through apps/payments; the provider is the fake in apps/payments/tests."""

from datetime import date, timedelta

import pytest
from django.core import mail
from django.utils import timezone

from apps.content.models import Campaign
from apps.giving import services
from apps.giving.models import CauseCategory, CauseDetail, CauseUpdate, GivingPlan, MonthlyGift
from apps.identity.models import Account
from apps.payments.models import Order, Transaction
from apps.payments.tests.fakes import paystack, stripe  # noqa: F401  (fixtures)
from apps.staff.models import AuditLog

from .test_signup_and_me import sign_up
from .test_staff import h, staff  # noqa: F401 (fixture)

pytestmark = pytest.mark.django_db
URL = "/v1/giving"
JSON = {"content_type": "application/json"}
APP = "jiva://payments/return"
_emails = iter(f"giver{n}@example.com" for n in range(1000, 2000))


@pytest.fixture
def member(client, sms_outbox):
    email = next(_emails)
    token = sign_up(client, sms_outbox, email=email, given_name="Ama")
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}, Account.objects.get(person__contact_points__value=email)


@pytest.fixture
def retreat():
    building = CauseCategory.objects.create(name="Building", slug="building")
    c = Campaign.objects.create(slug="retreat", title="Retreat house", status="ACTIVE", goal_amount_minor=100_000,
                                body="Twelve rooms.")
    CauseDetail.objects.create(campaign=c, category=building, is_featured=True, suggested_amounts_minor=[5_000, 20_000],
                               amount_impacts=[{"amount_minor": 20_000, "text": "One night's bedding"}])
    CauseUpdate.objects.create(campaign=c, body="The roof is on.", posted_at=timezone.now() - timedelta(days=1))
    return c


def post(client, path, body=None, headers=None):
    return client.post(f"{URL}{path}", body or {}, **JSON, **(headers or {}))


def give(client, body, headers=None):
    return post(client, "/gifts", {"return_url": APP, "amount_minor": 20_000, **body}, headers)


def test_causes_for_guests_with_the_app_extras(client, retreat):
    Campaign.objects.create(slug="draft", title="Draft", status="DRAFT")
    home = client.get(f"{URL}/home").json()
    assert home["featured"]["slug"] == "retreat" and home["me"] is None and home["causes_count"] == 1
    assert home["featured"]["category"] == "Building" and home["featured"]["has_goal"]
    listed = client.get(f"{URL}/causes?category=building").json()
    assert [c["slug"] for c in listed["results"]] == ["retreat"]
    assert listed["categories"] == [{"slug": "building", "name": "Building"}]
    assert client.get(f"{URL}/causes?category=other").json()["results"] == []
    detail = client.get(f"{URL}/causes/retreat").json()
    assert detail["suggested_amounts_minor"] == [5_000, 20_000]
    assert detail["amount_impacts"] == [{"amount_minor": 20_000, "text": "One night's bedding"}]
    assert detail["latest_update"]["body"] == "The roof is on." and detail["content"] == "Twelve rooms."
    assert client.get(f"{URL}/causes/draft").status_code == 404


def test_a_guest_gift_end_to_end_counts_towards_the_cause(client, paystack, retreat):
    assert give(client, {"cause_id": str(retreat.id)}).status_code == 422  # a guest needs a name and email
    r = give(client, {"cause_id": str(retreat.id), "name": "Kofi Asante", "email": "kofi@example.com",
                      "amount_minor": 20_000})
    assert r.status_code == 201, r.content
    body = r.json()
    assert body["checkout_url"].startswith("https://checkout.paystack.com/") and body["callback_url"] == APP
    reference = body["reference"]
    order = Order.objects.get(reference=reference)
    assert (order.purpose, order.recipient, order.campaign, order.amount_minor) == ("DONATION", "FOUNDATION", retreat, 20_000)

    assert post(client, f"/gifts/{reference}/verify").json()["status"] == "PENDING"
    paystack.paid(order)
    status = post(client, f"/gifts/{reference}/verify").json()
    assert (status["status"], status["receipt_number"], status["donor_name"]) == ("PAID", reference, "Kofi Asante")
    assert status["cause"]["raised_minor"] == 20_000 and status["cause"]["progress_percent"] == 20
    assert Transaction.objects.filter(order=order).count() == 1
    post(client, f"/gifts/{reference}/verify")
    assert Transaction.objects.filter(order=order).count() == 1  # once only
    receipt = client.get(f"{URL}/receipts/{reference}").json()
    assert (receipt["amount_minor"], receipt["shown_as"], receipt["method"]) == (20_000, "Kofi Asante", "PAYSTACK")


def test_gifts_are_refused_outside_the_limits_or_to_closed_causes(client, paystack, member, retreat):
    headers, _ = member
    assert give(client, {"amount_minor": 5}, headers).json()["detail"][0]["code"] == "bad_amount"
    retreat.status = "CLOSED"
    retreat.save()
    r = give(client, {"cause_id": str(retreat.id)}, headers)
    assert (r.status_code, r.json()["detail"][0]["code"]) == (422, "cause_closed")
    assert give(client, {"return_url": "https://evil.example/"}, headers).status_code == 422


def test_a_members_receipt_is_theirs_alone(client, paystack, member, retreat):
    headers, account = member
    reference = give(client, {}, headers).json()["reference"]
    paystack.paid(Order.objects.get(reference=reference))
    assert post(client, f"/gifts/{reference}/verify", headers=headers).json()["donor_name"] == "Ama Mensah"
    assert post(client, f"/gifts/{reference}/verify").json()["donor_name"] == ""  # not to someone else
    assert client.get(f"{URL}/receipts/{reference}").status_code == 404
    assert client.get(f"{URL}/receipts/{reference}", **headers).status_code == 200


def test_my_giving_summary_history_and_email(client, paystack, member, retreat, django_capture_on_commit_callbacks):
    headers, account = member
    for body in ({"cause_id": str(retreat.id), "amount_minor": 20_000}, {"amount_minor": 5_000}):
        ref = give(client, body, headers).json()["reference"]
        paystack.paid(Order.objects.get(reference=ref))
        post(client, f"/gifts/{ref}/verify")
    give(client, {"amount_minor": 7_000}, headers)  # never paid: left out
    summary = client.get(f"{URL}/mine/summary", **headers).json()
    assert (summary["total_minor"], summary["count"], summary["causes_count"]) == (25_000, 2, 2)
    assert [g["key"] for g in summary["by_cause"]] == [f"cause-{retreat.id}", "general"]
    assert summary["years"] == [timezone.localdate().year] and len(summary["recent"]) == 2
    history = client.get(f"{URL}/mine/history?cause={retreat.id}", **headers).json()
    assert [g["amount_minor"] for g in history["results"]] == [20_000]
    gift_id = history["results"][0]["id"]
    assert client.get(f"{URL}/mine/gifts/{gift_id}", **headers).json()["cause"]["title"] == "Retreat house"
    home = client.get(f"{URL}/home", **headers).json()
    assert home["me"]["year_total_minor"] == 25_000
    with django_capture_on_commit_callbacks(execute=True):
        sent = post(client, f"/mine/summary/{summary['year']}/email", headers=headers).json()
    assert sent["email"] == account.person.contact_points.get().value
    assert "GHS 250.00" in mail.outbox[-1].body and mail.outbox[-1].to == [sent["email"]]
    assert client.get(f"{URL}/mine/summary").status_code == 401


def test_a_monthly_partnership_starts_when_its_first_gift_is_paid(client, paystack, member, retreat):
    headers, account = member
    plan = GivingPlan.objects.create(name="Partner", amount_minor=20_000, is_highlighted=True)
    assert client.get(f"{URL}/plans").json()["plans"][0]["amount_minor"] == 20_000
    r = post(client, "/monthly", {"return_url": APP, "day_of_month": 3, "plan_id": str(plan.id)}, headers)
    assert r.status_code == 201, r.content
    reference, monthly_id = r.json()["reference"], r.json()["monthly_id"]
    assert r.json()["amount_minor"] == 20_000
    assert client.get(f"{URL}/monthly", **headers).json()["monthly"] is None  # not running yet

    paystack.paid(Order.objects.get(reference=reference))
    status = post(client, f"/monthly/{reference}/verify", headers=headers).json()
    assert status["status"] == "PAID" and status["monthly_started"]
    monthly = status["monthly"]
    assert (monthly["status"], monthly["gifts_count"], monthly["gifts_total_minor"]) == ("ACTIVE", 1, 20_000)
    assert monthly["charged_automatically"] is False
    assert monthly["next_charge_date"] == services.add_months(3, timezone.localdate(), 1).isoformat()

    again = post(client, "/monthly", {"return_url": APP, "day_of_month": 5, "amount_minor": 10_000}, headers)
    assert again.json()["detail"][0]["code"] == "already_partner"

    changed = client.patch(f"{URL}/monthly/{monthly_id}", {"amount_minor": 30_000, "cause_id": str(retreat.id)},
                           **JSON, **headers).json()["monthly"]
    assert (changed["amount_minor"], changed["plan"], changed["cause"]["title"]) == (30_000, None, "Retreat house")
    paused = post(client, f"/monthly/{monthly_id}/pause", {"months": 2}, headers).json()["monthly"]
    assert paused["status"] == "PAUSED" and paused["paused_until"]
    assert post(client, f"/monthly/{monthly_id}/pause", {"months": 5}, headers).json()["detail"][0]["code"] == "bad_months"
    assert post(client, f"/monthly/{monthly_id}/resume", headers=headers).json()["monthly"]["status"] == "ACTIVE"
    gone = post(client, f"/monthly/{monthly_id}/cancel", {"reason": "money_tight"}, headers).json()["monthly"]
    assert gone["status"] == "CANCELLED"
    assert MonthlyGift.objects.get(id=monthly_id).cancel_reason == "MONEY_TIGHT"
    history = client.get(f"{URL}/mine/history?cause=monthly", **headers).json()
    assert [g["monthly"] for g in history["results"]] == [True]


def test_someone_elses_partnership_is_not_found(client, paystack, member, sms_outbox):
    headers, _ = member
    other = {"HTTP_AUTHORIZATION": f"Bearer {sign_up(client, sms_outbox, email='other@example.com')}"}
    monthly_id = post(client, "/monthly", {"return_url": APP, "day_of_month": 3, "amount_minor": 10_000},
                      headers).json()["monthly_id"]
    assert post(client, f"/monthly/{monthly_id}/cancel", headers=other).status_code == 404


def test_month_maths():
    assert services.add_months(28, date(2026, 12, 3), 2) == date(2027, 2, 28)
    assert services.next_occurrence(3, date(2026, 12, 3)) == date(2027, 1, 3)
    assert services.next_occurrence(25, date(2026, 12, 3)) == date(2026, 12, 25)


# --- Staff ---------------------------------------------------------------------------------


def test_the_office_edits_the_app_extras_and_stops_a_partnership(client, staff, paystack, member, retreat):  # noqa: F811
    office = h(staff("ADMINISTRATOR"))
    r = client.post("/v1/staff/giving-plans", {"name": "Friend", "amount_minor": 10_000}, **JSON, **office)
    assert r.status_code == 201, r.content
    bad = client.patch(f"/v1/staff/cause-details/{retreat.giving_detail.id}", {"suggested_amounts_minor": ["x"]},
                       **JSON, **office)
    assert bad.status_code == 422
    r = client.post("/v1/staff/cause-updates", {"campaign_id": str(retreat.id), "body": "Walls done",
                                                "posted_at": timezone.now().isoformat()}, **JSON, **office)
    assert r.status_code == 201, r.content

    headers, _ = member
    reference = post(client, "/monthly", {"return_url": APP, "day_of_month": 3, "amount_minor": 10_000},
                     headers).json()["reference"]
    paystack.paid(Order.objects.get(reference=reference))
    post(client, f"/monthly/{reference}/verify", headers=headers)
    rows = client.get("/v1/staff/monthly-gifts?status=ACTIVE", **office).json()["items"]
    assert len(rows) == 1 and rows[0]["first_order_status"] == "PAID"
    r = client.post(f"/v1/staff/monthly-gifts/{rows[0]['id']}/cancel", **office)
    assert (r.json()["status"], r.json()["cancel_reason"]) == ("CANCELLED", "OFFICE")
    assert AuditLog.objects.filter(action="monthly_gift.cancel").count() == 1
    media = h(staff("MEDIA_OPERATIONS"))
    assert client.get("/v1/staff/monthly-gifts", **media).status_code == 403
    assert client.post("/v1/staff/giving-plans", {"name": "X", "amount_minor": 100}, **JSON, **media).status_code == 403
