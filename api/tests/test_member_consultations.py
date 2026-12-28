"""Consultations in the app: free times, asking, moving, cancelling, the
office's answers, the video link, and the staff side (hours, confirm,
suggest, decline a move), all audited."""

from datetime import datetime, time, timedelta

import pytest
from django.utils import timezone

from apps.community.models import Centre
from apps.office.models import Consultation, ConsultationEvent, ConsultationHours
from apps.people.models import ContactPoint
from apps.staff.models import AuditLog

from .test_signup_and_me import bearer, sign_up
from .test_staff import URL, h, staff  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db
JSON = {"content_type": "application/json"}
ME = "/v1/me/consultations"


@pytest.fixture
def hours():
    """Video every day 09:00–12:00; Accra on Saturdays 10:00–11:00."""
    accra = Centre.objects.create(name="Accra", slug="accra", contact_phone="+233302000000")
    for day in range(1, 8):
        ConsultationHours.objects.create(weekday=day, starts=time(9), ends=time(12))
    ConsultationHours.objects.create(centre=accra, weekday=6, starts=time(10), ends=time(11))
    return accra


def at(days: int, hour: int = 10, minute: int = 0) -> datetime:
    day = timezone.localdate() + timedelta(days=days)
    return timezone.make_aware(datetime.combine(day, time(hour, minute)))


@pytest.fixture
def member(client):
    token = sign_up(client, email="ama@example.com", given_name="Ama")
    return bearer(token)


def ask(client, member, start, **extra):
    body = {"mode": "REMOTE", "starts_at": start.isoformat(), "topic": "PRACTICE", "note": "About my practice",
            "first_time": True, **extra}
    return client.post(ME, body, **JSON, **member)


def test_options_month_and_slots(client, member, hours):
    o = client.get(f"{ME}/options", **member).json()
    assert o["remote_available"] and o["remote_weekdays"] == [1, 2, 3, 4, 5, 6, 7]
    assert [c["name"] for c in o["centres"]] == ["Accra"] and o["centres"][0]["weekdays"] == [6]
    assert o["slot_minutes"] == 30 and "PRACTICE" in o["topics"]

    day = timezone.localdate() + timedelta(days=3)
    slots = client.get(f"{ME}/slots?mode=REMOTE&date={day.isoformat()}", **member).json()["slots"]
    assert len(slots) == 6 and not any(s["taken"] for s in slots)  # 09:00 … 11:30

    month = client.get(f"{ME}/availability?mode=remote&month={day:%Y-%m}", **member).json()
    states = {d["date"]: d["state"] for d in month["days"]}
    assert states[day.isoformat()] == "FREE"
    assert states.get(timezone.localdate().isoformat(), "CLOSED") == "CLOSED"  # inside the 24 hours

    assert client.get(f"{ME}/slots?mode=ONSITE&date={day.isoformat()}", **member).status_code == 422
    assert client.get(f"{ME}/options").status_code == 401


def test_ask_then_the_time_is_taken_for_others(client, member, hours):
    r = ask(client, member, at(3))
    assert r.status_code == 201, r.content
    c = r.json()
    assert (c["status"], c["mode"], c["confirmed"], c["can_change"]) == ("REQUESTED", "REMOTE", False, True)
    assert c["starts_at"].startswith(at(3).date().isoformat()) and c["history"][0]["kind"] == "REQUESTED"
    assert c["join"]["reason"] == "not_confirmed"

    other = bearer(sign_up(client, email="kofi@example.com", given_name="Kofi"))
    taken = ask(client, other, at(3))
    assert taken.status_code == 409 and taken.json()["code"] == "slot_taken"
    day = at(3).date().isoformat()
    slots = client.get(f"{ME}/slots?mode=REMOTE&date={day}", **other).json()["slots"]
    assert sum(s["taken"] for s in slots) == 1
    # Moving my own, my own time counts as free.
    mine = client.get(f"{ME}/slots?mode=REMOTE&date={day}&consultation={c['id']}", **member).json()["slots"]
    assert not any(s["taken"] for s in mine)
    # Someone else's id does not free it.
    theirs = client.get(f"{ME}/slots?mode=REMOTE&date={day}&consultation={c['id']}", **other).json()["slots"]
    assert sum(s["taken"] for s in theirs) == 1

    assert ask(client, member, at(3, 10, 15)).json()["code"] == "not_a_slot"
    assert ask(client, member, at(0, 11)).json()["code"] == "not_a_slot"  # inside 24 hours
    # Only one's own consultations are seen.
    assert client.get(f"{ME}/{c['id']}", **other).status_code == 404
    assert [x["id"] for x in client.get(ME, **member).json()["results"]] == [c["id"]]


def test_at_most_three_open(client, member, hours):
    for n in range(3):
        assert ask(client, member, at(3 + n)).status_code == 201
    r = ask(client, member, at(7))
    assert r.status_code == 429 and r.json()["code"] == "too_many"


def test_onsite_needs_a_centre_that_holds_them(client, member, hours):
    saturday = next(d for d in range(2, 9) if (timezone.localdate() + timedelta(days=d)).isoweekday() == 6)
    assert ask(client, member, at(saturday), mode="ONSITE").json()["code"] == "centre_required"
    r = ask(client, member, at(saturday), mode="ONSITE", centre_id=str(hours.id))
    assert r.status_code == 201 and r.json()["centre"]["name"] == "Accra" and r.json()["join"] is None
    assert r.json()["office_phone"] == "+233302000000"


def test_office_confirms_member_moves_office_declines(client, member, hours, staff):
    c = ask(client, member, at(3)).json()
    secretary = staff("SECRETARY")
    queue = client.get(f"{URL}/consultations?needs_office=true", **h(secretary)).json()
    assert queue["total"] == 1 and queue["items"][0]["topic"] == "PRACTICE"

    r = client.post(f"{URL}/consultations/{c['id']}/confirm",
                    {"meeting_url": "https://meet.example.com/x", "location_note": "Join on time"}, **JSON,
                    **h(secretary))
    assert r.status_code == 200, r.content
    assert r.json()["status"] == "SCHEDULED" and r.json()["starts_at"] is not None
    assert AuditLog.objects.filter(action="consultation.confirm").count() == 1

    mine = client.get(f"{ME}/{c['id']}", **member).json()
    assert mine["confirmed"] and mine["location_note"] == "Join on time"
    assert "meet.example.com" not in str(mine)  # only /join hands out the link

    moved = client.post(f"{ME}/{c['id']}/reschedule", {"starts_at": at(4).isoformat()}, **JSON, **member).json()
    assert moved["status"] == "SCHEDULED" and moved["pending_start"] is not None
    assert moved["starts_at"].startswith(at(3).date().isoformat())  # the booked time stands

    r = client.post(f"{URL}/consultations/{c['id']}/decline-move", **h(secretary)).json()
    assert r["requested_start"] is None and r["starts_at"].startswith(at(3).date().isoformat())
    kinds = [e["kind"] for e in client.get(f"{ME}/{c['id']}", **member).json()["history"]]
    assert kinds == ["REQUESTED", "CONFIRMED", "CHANGE_REQUESTED", "CHANGE_DECLINED"]
    detail = client.get(f"{URL}/consultations/{c['id']}", **h(secretary)).json()
    assert [e["staff"] for e in detail["history"]][1] == "Staff"


def test_office_suggests_member_accepts(client, member, hours, staff):
    c = ask(client, member, at(3)).json()
    secretary = staff("SECRETARY")
    r = client.post(f"{URL}/consultations/{c['id']}/propose", {"starts_at": at(5, 11).isoformat(), "note": "Sorry"},
                    **JSON, **h(secretary))
    assert r.status_code == 200 and r.json()["status"] == "PROPOSED"
    mine = client.get(f"{ME}/{c['id']}", **member).json()
    assert mine["proposal"]["note"] == "Sorry" and mine["can_change"]
    # The suggested time is held for this member.
    day = at(5).date().isoformat()
    other = bearer(sign_up(client, email="kofi@example.com", given_name="Kofi"))
    assert ask(client, other, at(5, 11)).json()["code"] == "slot_taken"

    ok = client.post(f"{ME}/{c['id']}/accept", **member).json()
    assert ok["status"] == "SCHEDULED" and ok["confirmed"] and ok["starts_at"].startswith(day)
    assert client.post(f"{ME}/{c['id']}/accept", **member).json()["code"] == "no_proposal"


def test_cancel_and_the_24_hour_rule(client, member, hours):
    c = ask(client, member, at(3)).json()
    bad = client.post(f"{ME}/{c['id']}/cancel", {"reason": "BORED"}, **JSON, **member)
    assert bad.status_code == 422 and bad.json()["code"] == "bad_reason"
    r = client.post(f"{ME}/{c['id']}/cancel", {"reason": "NOT_NEEDED", "note": "All good"}, **JSON, **member).json()
    assert (r["status"], r["cancelled_by"], r["cancel_reason"], r["upcoming"]) == (
        "CANCELLED", "MEMBER", "NOT_NEEDED", False)
    assert [x["id"] for x in client.get(f"{ME}?when=past", **member).json()["results"]] == [c["id"]]

    late = ask(client, member, at(4)).json()
    Consultation.objects.filter(pk=late["id"]).update(
        status="SCHEDULED", starts_at=timezone.now() + timedelta(hours=5), requested_start=None,
        scheduled_for=timezone.localdate(), mode="REMOTE")
    r = client.post(f"{ME}/{late['id']}/cancel", {}, **JSON, **member)
    assert r.status_code == 403 and r.json()["code"] == "too_late"


def test_join_only_in_its_window(client, member, hours):
    c = ask(client, member, at(3)).json()
    Consultation.objects.filter(pk=c["id"]).update(
        status="SCHEDULED", starts_at=timezone.now() + timedelta(minutes=30), requested_start=None,
        scheduled_for=timezone.localdate(), meeting_url="https://meet.example.com/x")
    r = client.post(f"{ME}/{c['id']}/join", **member)
    assert r.status_code == 403 and r.json()["reason"] == "not_open_yet"
    Consultation.objects.filter(pk=c["id"]).update(starts_at=timezone.now() + timedelta(minutes=10))
    r = client.post(f"{ME}/{c['id']}/join", **member)
    assert r.status_code == 200 and r.json()["url"] == "https://meet.example.com/x"


def test_unanswered_times_are_released(client, member, hours, staff):
    c = ask(client, member, at(3)).json()
    Consultation.objects.filter(pk=c["id"]).update(requested_start=timezone.now() - timedelta(minutes=1))
    r = client.get(f"{ME}/{c['id']}", **member).json()
    assert (r["status"], r["cancel_reason"]) == ("CANCELLED", "RELEASED")
    assert ConsultationEvent.objects.filter(consultation_id=c["id"], kind="RELEASED").exists()


def test_website_requests_without_a_day_are_not_listed(client, member):
    person = Consultation.objects.model.person.field.related_model.objects.get(
        contact_points__kind=ContactPoint.Kind.EMAIL, contact_points__value="ama@example.com")
    Consultation.objects.create(person=person, status="REQUESTED", source="FORM", requested_at=timezone.now())
    assert client.get(ME, **member).json()["results"] == []


def test_staff_edit_the_hours_and_see_the_times(client, staff, hours):
    admin = staff("SECRETARY")
    r = client.post(f"{URL}/consultation-hours", {"weekday": 8, "starts": "09:00", "ends": "10:00"}, **JSON, **h(admin))
    assert r.status_code == 422
    r = client.post(f"{URL}/consultation-hours", {"weekday": 1, "starts": "13:00", "ends": "14:00",
                                                  "centre_id": str(hours.id)}, **JSON, **h(admin))
    assert r.status_code == 201, r.content
    assert client.get(f"{URL}/consultation-hours?video=true", **h(admin)).json()["total"] == 7
    day = (timezone.localdate() + timedelta(days=3)).isoformat()
    assert len(client.get(f"{URL}/consultation-slots?mode=REMOTE&day={day}", **h(admin)).json()) == 6
    assert client.get(f"{URL}/consultation-hours", **h(staff("MEDIA_OPERATIONS"))).status_code == 403


def test_staff_set_the_link_and_book_a_time(client, staff, member, hours):
    c = ask(client, member, at(3)).json()
    secretary = staff("SECRETARY")
    bad = client.patch(f"{URL}/consultations/{c['id']}", {"meeting_url": "not a link"}, **JSON, **h(secretary))
    assert bad.status_code == 422
    ok = client.patch(f"{URL}/consultations/{c['id']}", {"meeting_url": "https://meet.example.com/y",
                                                         "staff_note": "Private"}, **JSON, **h(secretary))
    assert ok.status_code == 200 and ok.json()["meeting_url"] == "https://meet.example.com/y"
    assert "Private" not in str(client.get(f"{ME}/{c['id']}", **member).json())

    r = client.post(f"{URL}/consultations/{c['id']}/schedule", {"mode": "REMOTE", "starts_at": at(6, 9).isoformat()},
                    **JSON, **h(secretary)).json()
    assert r["status"] == "SCHEDULED" and r["scheduled_for"] == at(6).date().isoformat()
    assert r["requested_start"] is None and not r["needs_office"]
