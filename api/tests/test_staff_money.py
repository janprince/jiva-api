"""Events, campaigns and the office's payments, as the staff portal uses them."""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.content.models import Campaign, Event, EventRsvp
from apps.media.models import MediaAsset
from apps.memberships.models import Membership
from apps.payments.models import Order, OrderBuyer, Transaction
from apps.people.models import Person
from apps.staff.models import AuditLog

from .test_staff import JSON, URL, h, staff  # noqa: F401 (fixture)

pytestmark = pytest.mark.django_db


@pytest.fixture
def office(staff):  # noqa: F811
    return h(staff("ADMINISTRATOR"))


@pytest.fixture
def ama():
    return Person.objects.create(given_name="Ama", family_name="Mensah")


def send(client, method, path, body, headers):
    return getattr(client, method)(f"{URL}{path}", body, **JSON, **headers)


def get(client, path, headers):
    r = client.get(f"{URL}{path}", **headers)
    assert r.status_code == 200, r.content
    return r.json()


def give(client, headers, amount=10_000, **more):
    r = send(client, "post", "/payments", {"purpose": "DONATION", "provider": "CASH", "amount_minor": amount, **more}, headers)
    assert r.status_code == 201, r.content
    return r.json()


def photo(title="Photo"):
    return MediaAsset.objects.create(kind="IMAGE", provider="R2", storage_key=title, title=title, thumbnail="https://x.test/a.jpg")


# --- Payments ---------------------------------------------------------------------------


def test_the_list_names_donors_and_campaigns_and_searches_every_word(client, office, ama):
    water = Campaign.objects.create(slug="water", title="Water", status="ACTIVE")
    give(client, office, campaign_id=str(water.id), donor_name="Kofi Owusu", donor_email="kofi@example.com", is_anonymous=True)
    give(client, office, person_id=str(ama.id), receipt_number="R-7")
    row = get(client, "/orders?q=owusu kofi", office)["items"][0]
    assert (row["donor_name"], row["is_anonymous"], row["campaign_title"]) == ("Kofi Owusu", True, "Water")
    for words, n in (("kofi@example.com", 1), ("mensah ama", 1), ("r-7", 1), ("ama kofi", 0)):
        assert get(client, f"/orders?q={words}", office)["total"] == n, words
    assert get(client, "/orders?general=true", office)["total"] == 1


def test_a_guest_buyer_has_a_name(client, office, ama):
    order = Order.objects.create(reference="JIVA-B", purpose="OFFERING", recipient="DR_JAN", amount_minor=100, currency="GHS", provider="PAYSTACK")
    OrderBuyer.objects.create(order=order, email="yaw@example.com", given_name="Yaw", family_name="Boateng", phone="+233200000000")
    assert get(client, "/orders?q=boateng", office)["items"][0]["payer_name"] == "Yaw Boateng"
    assert get(client, f"/orders/{order.id}", office)["buyer"]["phone"] == "+233200000000"
    paid = give(client, office, person_id=str(ama.id))
    assert paid["payer_name"] == "Ama Mensah" and paid["created_by_name"] and paid["buyer"] is None


def test_the_summary_counts_each_state_and_takes_off_refunds(client, office):
    first = give(client, office, 10_000)
    give(client, office, 5_000, currency="USD")
    back = give(client, office, 7_000)
    Order.objects.create(reference="JIVA-WAIT", purpose="OFFERING", recipient="DR_JAN", amount_minor=100, currency="GHS", provider="PAYSTACK")
    refund = lambda order, amount: send(  # noqa: E731
        client, "post", f"/transactions/{order['transactions'][0]['id']}/refunds", {"amount_minor": amount, "reason": "x"}, office)
    refund(first, 2_500), refund(back, 7_000)
    summary = get(client, "/orders/summary", office)
    assert summary["by_status"] == {"PAID": 2, "REFUNDED": 1, "PENDING": 1}
    assert summary["received"] == [{"currency": "GHS", "amount_minor": 7_500, "count": 1},
                                   {"currency": "USD", "amount_minor": 5_000, "count": 1}]
    assert get(client, "/overview", office)["received_30_days"] == summary["received"]
    assert get(client, "/orders/summary?purpose=OFFERING", office) == {"by_status": {"PENDING": 1}, "received": []}
    assert get(client, f"/orders/{first['id']}", office)["refunded_minor"] == 2_500


def test_the_same_receipt_is_not_recorded_twice(client, office):
    give(client, office, receipt_number="R-1")
    r = send(client, "post", "/payments", {"purpose": "DONATION", "provider": "CASH", "amount_minor": 5, "receipt_number": " R-1 "}, office)
    assert r.status_code == 422 and "already recorded" in r.json()["detail"]
    assert Order.objects.count() == 1  # nothing left waiting
    give(client, office, provider="BANK", receipt_number="R-1")  # another book of receipts
    late = (timezone.now() + timedelta(days=3)).isoformat()
    r = send(client, "post", "/payments", {"purpose": "DONATION", "provider": "CASH", "amount_minor": 5, "paid_at": late}, office)
    assert r.status_code == 422


def test_an_office_payment_can_be_corrected(client, office):
    water = Campaign.objects.create(slug="water", title="Water", status="ACTIVE")
    order = give(client, office, 10_000, receipt_number="R-1")
    give(client, office, receipt_number="R-2")
    path = f"/orders/{order['id']}"
    r = send(client, "patch", path, {"amount_minor": 12_000, "provider": "MOMO", "receipt_number": "M-9", "paid_at": "2026-11-02T00:00:00Z",
                                     "campaign_id": str(water.id), "donor_name": "Esi", "note": "Typed wrongly"}, office)
    assert r.status_code == 200, r.content
    body = r.json()
    assert (body["amount_minor"], body["provider"], body["paid_at"][:10], body["campaign_title"], body["donor_name"], body["note"]) == (
        12_000, "MOMO", "2026-11-02", "Water", "Esi", "Typed wrongly")
    txn = body["transactions"][0]
    assert (txn["amount_minor"], txn["provider"], txn["provider_ref"]) == (12_000, "MOMO", "M-9")
    log = AuditLog.objects.get(action="order.correct")
    assert (log.before["transaction"]["amount_minor"], log.after["transaction"]["amount_minor"]) == (10_000, 12_000)

    r = send(client, "patch", path, {"provider": "CASH", "receipt_number": "R-2"}, office)
    assert r.status_code == 422 and "already recorded" in r.json()["detail"]
    r = send(client, "patch", path, {"receipt_number": ""}, office)
    assert r.json()["transactions"][0]["provider_ref"] == order["reference"]
    send(client, "post", f"/transactions/{txn['id']}/refunds", {"amount_minor": 1, "reason": "x"}, office)
    assert send(client, "patch", path, {"amount_minor": 5}, office).status_code == 422
    assert send(client, "patch", path, {"note": "Still fine"}, office).status_code == 200


def test_online_money_stays_as_the_provider_said(client, office):
    order = Order.objects.create(reference="JIVA-ON", purpose="DONATION", recipient="FOUNDATION", amount_minor=100, currency="GHS",
                                 provider="PAYSTACK", status="PAID", paid_at=timezone.now())
    Transaction.objects.create(order=order, provider="PAYSTACK", provider_ref="1", amount_minor=100, currency="GHS", verified_at=timezone.now())
    assert send(client, "patch", f"/orders/{order.id}", {"amount_minor": 5}, office).status_code == 422
    assert client.delete(f"{URL}/orders/{order.id}", **office).status_code == 409
    r = send(client, "patch", f"/orders/{order.id}", {"donor_name": "Esi"}, office)
    assert r.status_code == 200 and r.json()["donation"]["donor_name"] == "Esi"


def test_a_payment_recorded_by_mistake_can_be_removed(client, office, staff):  # noqa: F811
    order = give(client, office, 10_000, donor_name="Esi")
    assert client.delete(f"{URL}/orders/{order['id']}", **h(staff("SECRETARY"))).status_code == 403
    assert client.delete(f"{URL}/orders/{order['id']}", **office).status_code == 204
    assert not Order.objects.exists() and not Transaction.objects.exists()
    kept = AuditLog.objects.get(action="order.remove").before
    assert (kept["order"]["amount_minor"], kept["donation_detail"]["donor_name"]) == (10_000, "Esi")


def test_access_is_given_together_with_what_was_paid(client, office, ama):
    path = f"/people/{ama.id}/memberships/INNER_SPACE"
    paid = {"provider": "MOMO", "amount_minor": 45_000, "receipt_number": "M-1"}
    r = send(client, "post", f"{path}/grant", {"level": "INTERMEDIATE", "months": 3, "note": "At the desk", "payment": paid}, office)
    assert r.status_code == 200, r.content
    m = Membership.objects.get(person=ama)
    assert (m.level, m.source) == ("INTERMEDIATE", "OFFICE") and 85 < (m.expires_at - timezone.now()).days < 95
    order = Order.objects.get()
    assert (order.status, order.purpose, order.recipient, order.amount_minor, order.person) == ("PAID", "MEMBERSHIP", "DR_JAN", 45_000, ama)
    event = get(client, f"{path}/history", office)[-1]
    assert (event["note"], event["payment"]["amount_minor"], event["payment"]["order_id"]) == ("At the desk", 45_000, str(order.id))

    # Refused as a whole: neither the money nor the months.
    r = send(client, "post", f"{path}/grant", {"months": 3, "payment": paid}, office)
    assert r.status_code == 409 and "already recorded" in r.json()["detail"]
    assert Order.objects.count() == 1 and Membership.objects.get().expires_at == m.expires_at
    r = client.delete(f"{URL}/orders/{order.id}", **office)
    assert r.status_code == 409 and "history" in r.json()["detail"]


def test_the_secretary_sees_no_amounts_and_records_none(client, office, staff, ama):  # noqa: F811
    path = f"/people/{ama.id}/memberships/FOUNDATION"
    secretary = h(staff("SECRETARY"))
    assert send(client, "post", f"{path}/grant", {"payment": {"provider": "CASH", "amount_minor": 5}}, secretary).status_code == 403
    assert send(client, "post", f"{path}/grant", {"payment": {"provider": "CASH", "amount_minor": 5}}, office).status_code == 200
    assert get(client, f"{path}/history", secretary)[0]["payment"] is None
    assert get(client, f"{path}/history", office)[0]["payment"]["amount_minor"] == 5


# --- Events and campaigns ---------------------------------------------------------------


def test_events_show_how_many_answered(client, office, ama):
    event = Event.objects.create(slug="retreat", title="Retreat", starts_at=timezone.now(), status="PUBLISHED", capacity=20)
    EventRsvp.objects.create(event=event, person=ama, status="GOING")
    EventRsvp.objects.create(event=event, person=Person.objects.create(given_name="Kofi"), status="INTERESTED")
    row = get(client, "/event-summaries", office)[0]
    assert (row["title"], row["going"], row["interested"], row["capacity"]) == ("Retreat", 1, 1, 20)


def test_an_event_ends_after_it_starts(client, office):
    body = {"title": "Retreat", "starts_at": "2027-01-02T10:00:00Z", "ends_at": "2027-01-01T10:00:00Z"}
    r = send(client, "post", "/events", body, office)
    assert r.status_code == 422 and "after the start" in str(r.json())


def test_staff_set_an_online_event_and_its_join_link(client, office):
    body = {"title": "Evening talk", "slug": "evening-talk", "starts_at": "2027-01-02T18:00:00Z",
            "format": "HYBRID", "online_url": "https://meet.example/talk", "status": "PUBLISHED"}
    r = send(client, "post", "/events", body, office)
    assert r.status_code in (200, 201), r.json()
    assert (r.json()["format"], r.json()["online_url"]) == ("HYBRID", "https://meet.example/talk")
    assert send(client, "post", "/events", {**body, "slug": "x", "format": "PODCAST"}, office).status_code == 422


def test_staff_set_a_centre_s_weekly_sittings(client, office):
    from apps.community.models import Centre

    accra = Centre.objects.create(name="Accra", slug="accra")
    body = {"centre_id": str(accra.id), "title": "Sunday meditation", "weekday": 7, "starts_at": "08:00"}
    r = send(client, "post", "/centre-service-times", body, office)
    assert r.status_code in (200, 201), r.json()
    assert send(client, "post", "/centre-service-times", {**body, "weekday": 8}, office).status_code == 422
    rows = get(client, f"/centre-service-times?centre_id={accra.id}", office)["items"]
    assert [(t["title"], t["weekday"]) for t in rows] == [("Sunday meditation", 7)]


def test_campaigns_show_what_they_raised(client, office, ama):
    water = Campaign.objects.create(slug="water", title="Water", status="ACTIVE", goal_amount_minor=50_000)
    give(client, office, 10_000, campaign_id=str(water.id), person_id=str(ama.id))
    give(client, office, 5_000, campaign_id=str(water.id), person_id=str(ama.id))
    row = get(client, "/campaign-summaries", office)[0]
    assert (row["raised_minor"], row["gifts"], row["donors"], row["goal_amount_minor"]) == (15_000, 2, 1, 50_000)


def test_a_campaign_is_saved_with_its_gallery(client, office, ama):
    one, two = photo("One"), photo("Two")
    body = {"title": "Clean water", "type": "ONGOING", "goal_amount_minor": 5, "status": "ACTIVE", "image_ids": [str(one.id), str(two.id)]}
    r = send(client, "post", "/campaigns", body, office)
    assert r.status_code == 201, r.content
    campaign = r.json()
    assert campaign["goal_amount_minor"] == 0 and [i["title"] for i in campaign["gallery"]] == ["One", "Two"]
    path = f"/campaigns/{campaign['id']}"
    assert [i["title"] for i in send(client, "patch", path, {"summary": "x"}, office).json()["gallery"]] == ["One", "Two"]
    assert [i["title"] for i in send(client, "patch", path, {"image_ids": [str(two.id), str(one.id)]}, office).json()["gallery"]] == ["Two", "One"]
    assert AuditLog.objects.filter(action="campaign.gallery").count() == 2
    assert send(client, "patch", path, {"image_ids": [str(ama.id)]}, office).status_code == 422


def test_a_campaigns_goal_and_currency_make_sense(client, office):
    r = send(client, "post", "/campaigns", {"title": "Hall", "status": "ACTIVE"}, office)
    assert r.status_code == 422 and "amount to raise" in str(r.json())
    hall = send(client, "post", "/campaigns", {"title": "Hall", "status": "ACTIVE", "goal_amount_minor": 100}, office).json()
    give(client, office, campaign_id=hall["id"])
    r = send(client, "patch", f"/campaigns/{hall['id']}", {"currency": "USD"}, office)
    assert r.status_code == 422 and "already given" in str(r.json())
    assert send(client, "patch", f"/campaigns/{hall['id']}", {"currency": "EUR"}, office).status_code == 422


def test_event_and_campaign_editors_add_photos_but_not_videos_of_others(client, office):
    video = MediaAsset.objects.create(kind="VIDEO", provider="VIMEO", provider_id="1", title="Lesson", is_private=True)
    kept = photo()
    assert [m["id"] for m in get(client, "/media", office)["items"]] == [str(kept.id)]
    assert client.get(f"{URL}/media/{video.id}", **office).status_code == 404
    body = {"kind": "IMAGE", "provider": "R2", "storage_key": "events/a.webp", "thumbnail": "https://x.test/b.webp", "title": "New"}
    assert send(client, "post", "/media", body, office).status_code == 201
    assert send(client, "patch", f"/media/{kept.id}", {"title": "x"}, office).status_code == 403
    assert client.delete(f"{URL}/media/{kept.id}", **office).status_code == 403
