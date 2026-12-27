"""The website inbox: public forms, staff decisions, newsletter."""

import pytest
from django.core.cache import cache

from apps.community.models import CentreAffiliation
from apps.memberships.models import Membership, Program
from apps.office import inbox
from apps.office.models import Request, Subscription, VolunteerOpportunity
from apps.people.models import ContactPoint, Person

from .test_signup_and_me import sign_up
from .test_staff import URL, centres, h, staff  # noqa: F401  (fixtures)

pytestmark = pytest.mark.django_db
JSON = {"content_type": "application/json"}


@pytest.fixture(autouse=True)
def _fresh_limits():
    cache.clear()


def foundation_member(person) -> bool:
    return Membership.objects.filter(person=person, program__code=Program.FOUNDATION, status="ACTIVE").exists()


def test_a_message_is_received_and_read(client, staff):
    r = client.post("/v1/messages", {"name": "Ama  Mensah", "email": "AMA@example.com", "subject": "Visit",
                                     "message": "Can I visit?"}, **JSON)
    assert r.status_code == 201
    req = Request.objects.get()
    assert (req.kind, req.name, req.email, req.details["subject"]) == ("CONTACT", "Ama Mensah", "ama@example.com", "Visit")
    secretary = staff("SECRETARY")
    counts = {c["kind"]: c["new"] for c in client.get(f"{URL}/inbox/counts", **h(secretary)).json()}
    assert counts["CONTACT"] == 1
    assert client.post(f"{URL}/inbox/{req.id}/review", **h(secretary)).json()["status"] == "REVIEWED"
    assert client.post(f"{URL}/inbox/{req.id}/accept", **h(secretary)).status_code == 409


def test_joining_a_centre_makes_a_member_and_texts_the_welcome(client, staff, centres, arkesel,
                                                               django_capture_on_commit_callbacks):
    accra = centres[0]
    accra.whatsapp_link = "https://chat.whatsapp.com/abc"
    accra.save()
    r = client.post("/v1/centre-requests", {"centre": "accra", "name": "Kofi Boateng", "email": "kofi@example.com",
                                            "phone": "0244123456"}, **JSON)
    assert r.status_code == 201
    req = Request.objects.get()
    admin = staff("ADMINISTRATOR")
    with django_capture_on_commit_callbacks(execute=True):
        r = client.post(f"{URL}/inbox/{req.id}/accept", **h(admin))
    assert r.status_code == 200, r.content
    assert r.json()["status"] == "ACCEPTED" and "texted" in r.json()["note"]
    person = Person.objects.get(display_name="Kofi Boateng")
    assert foundation_member(person)
    assert CentreAffiliation.objects.get(person=person).centre == accra
    (number, text), = arkesel.sent
    assert number == "+233244123456" and "welcome to Accra" in text and "chat.whatsapp.com/abc" in text
    assert client.post(f"{URL}/inbox/{req.id}/decline", {}, **JSON, **h(admin)).status_code == 409


def test_a_welcome_abroad_goes_by_email(client, staff, centres, mailoutbox, django_capture_on_commit_callbacks):
    client.post("/v1/centre-requests", {"centre": "kumasi", "name": "Jane Doe", "email": "jane@example.com",
                                        "phone": "+447400123456"}, **JSON)
    req = Request.objects.get()
    with django_capture_on_commit_callbacks(execute=True):
        r = client.post(f"{URL}/inbox/{req.id}/accept", **h(staff("SECRETARY")))
    assert "emailed" in r.json()["note"]
    assert mailoutbox[-1].to == ["jane@example.com"] and "Kumasi" in mailoutbox[-1].subject


def test_accepting_finds_the_person_already_on_file(client, staff, centres):
    known = Person.objects.create(display_name="Kofi Boateng")
    ContactPoint.objects.create(person=known, kind="PHONE", value="+233244123456", is_primary=True)
    client.post("/v1/centre-requests", {"centre": "accra", "name": "kofi boateng", "email": "kofi@example.com",
                                        "phone": "0244123456"}, **JSON)
    client.post(f"{URL}/inbox/{Request.objects.get().id}/accept", **h(staff("SECRETARY")))
    assert Person.objects.filter(display_name__iexact="kofi boateng").count() == 1 and foundation_member(known)
    assert known.contact_points.filter(kind="EMAIL", value="kofi@example.com").exists()


def test_foundation_registration_waits_for_staff_unless_signed_in(client, staff):
    body = {"name": "Esi Owusu", "email": "esi@example.com", "country": "Ghana", "region": "Ashanti"}
    assert client.post("/v1/foundation-registrations", body, **JSON).status_code == 201
    assert client.post("/v1/foundation-registrations", body, **JSON).status_code == 200  # still waiting
    req = Request.objects.get()
    client.post(f"{URL}/inbox/{req.id}/accept", **h(staff("ADMINISTRATOR")))
    assert foundation_member(Person.objects.get(display_name="Esi Owusu"))

    token = sign_up(client, email="yaw@example.com", given_name="Yaw")
    r = client.post("/v1/foundation-registrations", {**body, "email": "yaw@example.com"}, **JSON,
                    HTTP_AUTHORIZATION=f"Bearer {token}")
    assert r.json()["status"] == "ACCEPTED" and Request.objects.count() == 1


def test_volunteering_names_an_open_opportunity(client, staff):
    open_one = VolunteerOpportunity.objects.create(title="Ushering", description="Welcome guests")
    closed = VolunteerOpportunity.objects.create(title="Old", description="-", is_active=False)
    assert [o["title"] for o in client.get("/v1/volunteer-opportunities").json()] == ["Ushering"]
    base = {"name": "Abena", "email": "abena@example.com", "phone": "0201234567", "availability": "Weekends"}
    assert client.post("/v1/volunteer-applications", {**base, "opportunity_id": str(closed.id)}, **JSON).status_code == 422
    r = client.post("/v1/volunteer-applications", {**base, "opportunity_id": str(open_one.id)}, **JSON)
    assert r.status_code == 201
    req = Request.objects.get()
    assert req.details["opportunity"] == "Ushering"
    r = client.post(f"{URL}/inbox/{req.id}/decline", {"note": "Full for now"}, **JSON, **h(staff("SECRETARY")))
    assert r.json()["status"] == "DECLINED" and r.json()["details"]["staff_note"] == "Full for now"


def test_inbox_is_for_office_roles(client, staff):
    assert client.get(f"{URL}/inbox", **h(staff("MEDIA_OPERATIONS"))).status_code == 403
    assert client.get(f"{URL}/inbox", **h(staff("SECRETARY"))).status_code == 200


def test_unknown_centres_are_refused(client):
    r = client.post("/v1/centre-requests", {"centre": "nowhere", "name": "Kofi", "email": "k@example.com",
                                            "phone": "0244123456"}, **JSON)
    assert r.status_code == 422


def test_newsletter_subscribe_and_unsubscribe(client, staff):
    for _ in range(2):
        r = client.post("/v1/subscriptions", {"email": "Reader@Example.com", "source": "jancosmicfoundation.org"}, **JSON)
        assert r.json() == {"email": "reader@example.com", "list": "FOUNDATION_NEWS", "subscribed": True}
    sub = Subscription.objects.get()
    assert client.post("/v1/subscriptions/unsubscribe", {"token": inbox.unsubscribe_token(sub)}, **JSON).json()["subscribed"] is False
    assert client.post("/v1/subscriptions/unsubscribe", {"token": "forged"}, **JSON).status_code == 404
    client.post("/v1/subscriptions", {"email": "reader@example.com"}, **JSON)
    sub.refresh_from_db()
    assert sub.unsubscribed_at is None

    media = staff("MEDIA_OPERATIONS")
    assert client.get(f"{URL}/subscribers?active=true", **h(media)).json()["total"] == 1
    assert client.get(f"{URL}/subscribers", **h(staff("SECRETARY"))).status_code == 403


def test_volunteer_opportunities_are_edited_by_the_website_team(client, staff):
    media = staff("MEDIA_OPERATIONS")
    r = client.post(f"{URL}/volunteer-opportunities", {"title": "Media desk", "description": "Film gatherings", "skills": ["video"]}, **JSON, **h(media))
    assert r.status_code == 201, r.content
    assert client.get("/v1/volunteer-opportunities").json()[0]["skills"] == ["video"]


@pytest.mark.parametrize("path, kind, extra", [
    ("/v1/centre-requests", "JOIN_CENTRE", {"centre": "kumasi"}),
    ("/v1/volunteer-applications", "VOLUNTEER", {}),
])
def test_a_phone_is_optional(client, staff, centres, arkesel, mailoutbox, django_capture_on_commit_callbacks,
                             path, kind, extra):
    """The website marks phone (and a volunteer's availability) optional."""
    body = {"name": "Adwoa Darko", "email": "adwoa@example.com", "phone": " ", **extra}
    assert client.post(path, body, **JSON).status_code == 201
    bad = client.post(path, {**body, "phone": "12"}, **JSON)
    assert bad.status_code == 422 and bad.json()["detail"][0]["field"] == "phone"
    req = Request.objects.get()
    assert (req.kind, req.phone) == (kind, "")
    with django_capture_on_commit_callbacks(execute=True):
        r = client.post(f"{URL}/inbox/{req.id}/accept", **h(staff("ADMINISTRATOR")))
    assert r.status_code == 200, r.content
    if kind == "JOIN_CENTRE":
        person = Person.objects.get(display_name="Adwoa Darko")
        assert foundation_member(person)
        assert [p.kind for p in person.contact_points.all()] == ["EMAIL"]
        assert "emailed" in r.json()["note"] and mailoutbox[-1].to == ["adwoa@example.com"]
    assert arkesel.sent == []
