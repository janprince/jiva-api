"""Teaching topics, resources (every staff role reads them) and the overview."""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.office.models import Consultation, DigitalResource, Request
from apps.people.models import Person

from .test_staff import URL, h, staff  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db
JSON = {"content_type": "application/json"}


def test_every_role_reads_resources_but_only_the_website_team_edits(client, staff):
    DigitalResource.objects.create(title="Inner Space", url="https://drbaffourjan.com")
    secretary, media = staff("SECRETARY"), staff("MEDIA_OPERATIONS")
    assert client.get(f"{URL}/resources", **h(secretary)).json()["items"][0]["title"] == "Inner Space"
    body = {"title": "Forms", "url": "https://forms.example.org", "category": "FORMS"}
    assert client.post(f"{URL}/resources", body, **JSON, **h(secretary)).status_code == 403
    assert client.post(f"{URL}/resources", body, **JSON, **h(media)).status_code == 201


def test_teaching_topics(client, staff):
    media = staff("MEDIA_OPERATIONS")
    r = client.post(f"{URL}/teaching-topics", {"topic": "The breath", "format": "LECTURE"}, **JSON, **h(media))
    assert r.status_code == 201, r.content
    assert client.post(f"{URL}/teaching-topics", {"topic": "The breath"}, **JSON, **h(media)).status_code in (409, 422)
    assert client.get(f"{URL}/teaching-topics", **h(staff("SECRETARY"))).status_code == 403


def test_the_overview_shows_only_what_the_role_can_act_on(client, staff):
    Request.objects.create(kind="CONTACT", name="Ama", email="ama@example.com")
    p = Person.objects.create(given_name="Kofi")
    Consultation.objects.create(person=p, status="REQUESTED")
    Consultation.objects.create(person=p, status="SCHEDULED", mode="ONSITE",
                                scheduled_for=timezone.localdate() + timedelta(days=2))
    sec = client.get(f"{URL}/overview", **h(staff("SECRETARY"))).json()
    assert sec["inbox_new"] == {"CONTACT": 1}
    assert (sec["consultations_requested"], sec["consultations_this_week"]) == (1, 1)
    assert "received_30_days" not in sec and "drafts" not in sec
    media = client.get(f"{URL}/overview", **h(staff("MEDIA_OPERATIONS"))).json()
    assert "inbox_new" not in media and media["drafts"] == 0


def test_inner_space_insights_show_each_role_its_part(client, staff):
    from apps.learning.tests.factories import make_course

    make_course("path", status="DRAFT")
    admin = client.get(f"{URL}/insights/inner-space", **h(staff("ADMIN"))).json()
    assert set(admin) == {"students", "revenue", "learning"}
    assert len(admin["students"]["weekly_signups"]) == 12 and admin["students"]["accounts"] >= 1
    assert admin["learning"]["draft_courses"] == 1 and admin["learning"]["courses_without_lessons"] == 1
    media = client.get(f"{URL}/insights/inner-space", **h(staff("MEDIA_OPERATIONS"))).json()
    assert set(media) == {"learning"}
    assert client.get(f"{URL}/insights/inner-space", **h(staff("SECRETARY"))).json() == {}
