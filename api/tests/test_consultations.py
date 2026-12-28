"""Consultations: the public booking form, booking, texts, closing."""

from datetime import date, timedelta

import pytest
from django.core.cache import cache
from django.utils import timezone

from apps.memberships import services as memberships
from apps.office.models import Consultation
from apps.people.models import ContactPoint, Person
from apps.staff.models import AuditLog

from .test_signup_and_me import sign_up
from .test_staff import URL, h, staff  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db
JSON = {"content_type": "application/json"}
FORM = {"full_name": "  Ama   Mensah ", "phone": "024 412 3456", "email": "Ama@Example.com", "profession": "Nurse",
        "hometown": "Cape Coast", "religion": "Christian", "residence": "Accra", "heard_from": "YOUTUBE",
        "heard_detail": "A lecture", "preferred_mode": "REMOTE", "note": "Since last year…"}


@pytest.fixture(autouse=True)
def _fresh_limits():
    cache.clear()


def ask(client, form=FORM, **headers):
    return client.post("/v1/consultations", form, **JSON, **headers)


def test_a_new_guest_becomes_a_person_with_a_request(client):
    r = ask(client)
    assert r.status_code == 201, r.content
    assert r.json()["status"] == "REQUESTED" and r.json()["received"]
    c = Consultation.objects.get()
    p = c.person
    assert (p.display_name, p.given_name, p.profession, p.hometown) == ("Ama Mensah", "Ama", "Nurse", "Cape Coast")
    assert set(p.contact_points.values_list("kind", "value")) == {("PHONE", "+233244123456"), ("EMAIL", "ama@example.com")}
    assert p.care_record.referral == "YouTube - A lecture" and p.care_record.religion == "Christian"
    assert c.created_person and c.preferred_mode == "REMOTE" and c.submitted["note"] == "Since last year…"

    again = ask(client)  # a second click while the first waits
    assert again.status_code == 200 and not again.json()["received"]
    assert Consultation.objects.count() == 1


def test_a_known_name_and_phone_is_linked_never_changed(client):
    known = Person.objects.create(display_name="Ama Mensah", profession="Teacher")
    ContactPoint.objects.create(person=known, kind="PHONE", value="+233244123456", is_primary=True)
    ask(client)
    c = Consultation.objects.get()
    assert c.person == known and not c.created_person
    known.refresh_from_db()
    assert known.profession == "Teacher" and not known.contact_points.filter(kind="EMAIL").exists()

    # The same phone with another name (a family phone) is someone else.
    ask(client, {**FORM, "full_name": "Kofi Mensah"})
    assert Person.objects.count() == 2


def test_a_signed_in_person_asks_as_themselves(client):
    token = sign_up(client, email="kofi@example.com", given_name="Kofi")
    ask(client, HTTP_AUTHORIZATION=f"Bearer {token}")
    assert Consultation.objects.get().person.account.emailaddress_set.get().email == "kofi@example.com"


def test_the_form_is_checked_and_limited(client):
    assert ask(client, {**FORM, "phone": "12"}).status_code == 422
    assert ask(client, {**FORM, "heard_from": "PIGEON"}).status_code == 422
    assert ask(client, {**FORM, "profession": ""}).status_code == 422
    # Ten tries an hour from one address; the two refused above count, the
    # schema-checked one (empty profession) never reached the form.
    for n in range(8):
        ask(client, {**FORM, "full_name": f"Person {n}", "phone": f"02441234{n:02d}"})
    assert ask(client, {**FORM, "full_name": "One more"}).status_code == 429


def test_staff_book_text_and_close(client, staff, arkesel):
    ask(client)
    c = Consultation.objects.get()
    secretary = staff("SECRETARY")
    queue = client.get(f"{URL}/consultations?status=REQUESTED", **h(secretary)).json()
    assert queue["total"] == 1 and queue["items"][0]["person"]["phone"] == "+233244123456"

    day = timezone.localdate() + timedelta(days=3)
    r = client.post(f"{URL}/consultations/{c.id}/schedule", {"mode": "REMOTE", "scheduled_for": day.isoformat(),
                                                               "send_sms": True}, **JSON, **h(secretary)).json()
    assert r["status"] == "SCHEDULED" and r["sms_sent"] is True
    (number, text), = arkesel.sent
    assert number == "+233244123456" and text.startswith("Dear Ama, your consultation with Dr. Baffour Jan is on ")
    assert "(by phone or video)" in text and "’" not in text

    later = day + timedelta(days=7)
    r = client.post(f"{URL}/consultations/{c.id}/schedule", {"mode": "ONSITE", "scheduled_for": later.isoformat(),
                                                               "send_sms": True}, **JSON, **h(secretary)).json()
    assert "has been moved to" in arkesel.sent[-1][1] and r["scheduled_for"] == later.isoformat()

    assert client.post(f"{URL}/consultations/{c.id}/done", **h(secretary)).json()["status"] == "DONE"
    assert client.post(f"{URL}/consultations/{c.id}/cancel", {}, **JSON, **h(secretary)).status_code == 409


def test_texts_only_go_to_ghana_numbers_and_future_dates(client, staff, arkesel):
    person = Person.objects.create(given_name="Jane")
    ContactPoint.objects.create(person=person, kind="PHONE", value="+447400123456", is_primary=True)
    admin = staff("ADMINISTRATOR")
    body = {"person_id": str(person.id), "mode": "ONSITE", "scheduled_for": (date.today() + timedelta(days=1)).isoformat(),
            "send_sms": True}
    r = client.post(f"{URL}/consultations", body, **JSON, **h(admin))
    assert r.status_code == 201 and r.json()["sms_sent"] is False and "Ghana" in r.json()["sms_note"]
    assert arkesel.sent == []


def test_closing_a_request_keeps_a_note(client, staff):
    ask(client)
    c = Consultation.objects.get()
    r = client.post(f"{URL}/consultations/{c.id}/cancel", {"note": "Could not reach them"}, **JSON,
                    **h(staff("SECRETARY"))).json()
    assert r["status"] == "CANCELLED" and r["staff_note"] == "Could not reach them"


def test_counts_and_order(client, staff):
    secretary, today = staff("SECRETARY"), timezone.localdate()
    ask(client)
    person = Person.objects.create(given_name="Yaw")
    for days, status in ((0, "SCHEDULED"), (5, "SCHEDULED"), (-2, "SCHEDULED"), (-9, "DONE"), (-3, "DONE")):
        Consultation.objects.create(person=person, status=status, mode="ONSITE", scheduled_for=today + timedelta(days=days))
    counts = client.get(f"{URL}/consultations/counts", **h(secretary)).json()
    assert counts == {"requested": 1, "today": 1, "upcoming": 2, "overdue": 1, "done": 2, "cancelled": 0,
                      "needs_office": 0, "proposed": 0}
    done = client.get(f"{URL}/consultations?status=DONE", **h(secretary)).json()["items"]
    assert [c["scheduled_for"] for c in done] == [(today - timedelta(days=d)).isoformat() for d in (3, 9)]
    assert client.get(f"{URL}/consultations/counts", **h(staff("MEDIA_OPERATIONS"))).status_code == 403


def test_a_closed_request_can_be_reopened(client, staff):
    ask(client)
    c, secretary = Consultation.objects.get(), staff("SECRETARY")
    url = f"{URL}/consultations/{c.id}"
    assert client.post(f"{url}/reopen", **h(secretary)).status_code == 409  # still waiting
    client.post(f"{url}/cancel", {}, **JSON, **h(secretary))
    assert client.post(f"{url}/reopen", **h(secretary)).json()["status"] == "REQUESTED"
    assert AuditLog.objects.filter(action="consultation.reopen", target_id=c.id).exists()

    # Not while another request waits, and not a cancelled booking.
    client.post(f"{url}/cancel", {}, **JSON, **h(secretary))
    ask(client)
    assert client.post(f"{url}/reopen", **h(secretary)).status_code == 409
    booked = Consultation.objects.create(person=c.person, status="CANCELLED", mode="ONSITE", scheduled_for=date.today(),
                                         requested_at=timezone.now())
    assert client.post(f"{URL}/consultations/{booked.id}/reopen", **h(secretary)).status_code == 409


def test_spam_goes_with_the_person_it_made(client, staff):
    ask(client)
    c, secretary = Consultation.objects.get(), staff("SECRETARY")
    url = f"{URL}/consultations/{c.id}"
    assert client.get(url, **h(secretary)).json()["removable"] is True
    assert client.delete(url, **h(staff("MEDIA_OPERATIONS"))).status_code == 403
    assert client.delete(url, **h(secretary)).status_code == 204
    assert not Consultation.objects.exists() and not Person.objects.filter(pk=c.person_id).exists()
    assert AuditLog.objects.filter(action="consultation.remove_spam", target_id=c.id).exists()


def test_a_person_in_use_is_never_removed_as_spam(client, staff):
    secretary = staff("SECRETARY")
    known = Person.objects.create(display_name="Ama Mensah")
    ContactPoint.objects.create(person=known, kind="PHONE", value="+233244123456", is_primary=True)
    ask(client)
    c = Consultation.objects.get()
    assert client.delete(f"{URL}/consultations/{c.id}", **h(secretary)).status_code == 409  # already on file

    ask(client, {**FORM, "full_name": "Kofi Boateng"})
    c = Consultation.objects.get(created_person=True)
    memberships.join_foundation(c.person)
    assert client.get(f"{URL}/consultations/{c.id}", **h(secretary)).json()["removable"] is False
    assert client.delete(f"{URL}/consultations/{c.id}", **h(secretary)).status_code == 409
    assert Person.objects.filter(pk=c.person_id).exists()
    assert not AuditLog.objects.filter(action="consultation.remove_spam").exists()


def test_only_office_roles_see_consultations(client, staff):
    for role in ("MEDIA_OPERATIONS",):
        assert client.get(f"{URL}/consultations", **h(staff(role))).status_code == 403
