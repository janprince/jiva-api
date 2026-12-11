"""Asking for a higher level, and staff deciding."""

import pytest

from apps.identity.models import Account
from apps.learning.tests.factories import make_course
from apps.memberships import services as memberships
from apps.memberships.models import AccessRequest, Level, Membership, Program

from .test_signup_and_me import sign_up
from .test_staff import URL as STAFF, h, staff  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db
JSON = {"content_type": "application/json"}
URL = "/v1/learning/access-requests"


@pytest.fixture
def student(client):
    token = sign_up(client, email="ama@example.com", given_name="Ama")
    person = Account.objects.get(emailaddress__email="ama@example.com").person
    memberships.grant(person, Program.INNER_SPACE, source=Membership.Source.OFFICE, level=Level.BEGINNER)
    return person, {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def level_of(person):
    return Membership.objects.get(person=person, program__code=Program.INNER_SPACE).level


def test_ask_from_a_locked_course_then_staff_approve(client, staff, student, mailoutbox,
                                                     django_capture_on_commit_callbacks):
    person, auth = student
    make_course("deeper", min_level=Level.ADVANCED)
    r = client.post(URL, {"course": "deeper", "message": "Ready"}, **JSON, **auth)
    assert r.status_code == 201, r.content
    assert (r.json()["requested_level"], r.json()["current_level"]) == ("ADVANCED", "BEGINNER")
    assert client.post(URL, {"course": "deeper"}, **JSON, **auth).status_code == 200  # still waiting
    assert client.get(URL, **auth).json()[0]["status"] == "PENDING"

    admin = staff("ADMINISTRATOR", name="Esi")
    queue = client.get(f"{STAFF}/access-requests", **h(admin)).json()
    assert queue["total"] == 1 and queue["items"][0]["course"]["slug"] == "deeper"
    with django_capture_on_commit_callbacks(execute=True):
        r = client.post(f"{STAFF}/access-requests/{queue['items'][0]['id']}/approve", {"note": "Welcome"},
                        **JSON, **h(admin))
    assert r.json()["status"] == "APPROVED" and r.json()["decided_by"] == "Esi"
    assert level_of(person) == "ADVANCED"
    email = mailoutbox[-1]
    assert email.to == ["ama@example.com"] and "Advanced" in email.body and "Welcome" in email.body
    again = client.post(f"{STAFF}/access-requests/{r.json()['id']}/decline", {}, **JSON, **h(admin))
    assert again.status_code == 409


def test_approving_never_lowers_a_level(client, staff, student):
    person, auth = student
    client.post(URL, {"level": "INTERMEDIATE"}, **JSON, **auth)
    memberships.change_level(person, Program.INNER_SPACE, Level.ADVANCED)  # raised meanwhile
    req = AccessRequest.objects.get()
    r = client.post(f"{STAFF}/access-requests/{req.id}/approve", {}, **JSON, **h(staff("ADMINISTRATOR")))
    assert r.status_code == 409 and level_of(person) == "ADVANCED"


def test_decline_emails_the_note(client, staff, student, mailoutbox, django_capture_on_commit_callbacks):
    _, auth = student
    client.post(URL, {"level": "ADVANCED"}, **JSON, **auth)
    req = AccessRequest.objects.get()
    with django_capture_on_commit_callbacks(execute=True):
        client.post(f"{STAFF}/access-requests/{req.id}/decline", {"note": "Finish Beginner first"}, **JSON,
                    **h(staff("ADMINISTRATOR")))
    assert "Finish Beginner first" in mailoutbox[-1].body


def test_who_can_ask(client, student):
    _, auth = student
    assert client.post(URL, {"level": "BEGINNER"}, **JSON, **auth).status_code == 409  # already has it
    token = sign_up(client, email="kofi@example.com", given_name="Kofi")
    r = client.post(URL, {"level": "ADVANCED"}, **JSON, HTTP_AUTHORIZATION=f"Bearer {token}")
    assert r.status_code == 409 and "Join" in r.json()["detail"]
    assert client.post(URL, {"level": "ADVANCED"}, **JSON).status_code == 401


def test_the_queue_needs_memberships_permission(client, staff):
    assert client.get(f"{STAFF}/access-requests", **h(staff("SECRETARY"))).status_code == 403
