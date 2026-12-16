"""Daily inspiration: one quote a day for the app's home and its own page."""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.content.models import Inspiration
from apps.content.tests.factories import make_item
from apps.media.models import MediaAsset
from apps.staff.models import AuditLog

from .test_staff import JSON, URL, h, staff  # noqa: F401 (fixture)

pytestmark = pytest.mark.django_db
PUBLISHED, DRAFT = Inspiration.Status.PUBLISHED, Inspiration.Status.DRAFT


def make(days_from_today=0, status=PUBLISHED, **fields) -> Inspiration:
    day = timezone.localdate() + timedelta(days=days_from_today)
    return Inspiration.objects.create(date=day, quote=f"Quote for {day}", status=status, **fields)


def test_today_shows_todays_inspiration_to_guests(client):
    make(-1)
    today = make(0, title="Stillness", reflection="Sit for a minute.")
    make(1)  # tomorrow is written but not shown yet
    r = client.get("/v1/inspirations/today")
    assert r.status_code == 200
    body = r.json()
    assert body["id"] == str(today.id) and body["date"] == str(today.date)
    assert (body["title"], body["quote"], body["author"], body["reflection"]) == (
        "Stillness", today.quote, "Dr. Baffour Jan", "Sit for a minute.")
    assert "body" not in body  # the page's text comes with the detail only


def test_today_falls_back_to_the_latest_earlier_day(client):
    make(-5)
    latest = make(-2)
    make(0, status=DRAFT)
    assert client.get("/v1/inspirations/today").json()["id"] == str(latest.id)


def test_today_is_empty_without_any(client):
    make(3)  # only a future one
    assert client.get("/v1/inspirations/today").status_code == 204


def test_the_title_falls_back_to_the_quote(client):
    make(0)
    body = client.get("/v1/inspirations/today").json()
    assert body["title"] == body["quote"]


def test_recent_is_newest_first_without_drafts_or_days_ahead(client):
    days = [make(-n) for n in range(4)]
    make(-4, status=DRAFT)
    make(2)
    r = client.get("/v1/inspirations?limit=3")
    assert [i["id"] for i in r.json()] == [str(i.id) for i in days[:3]]


def test_the_detail_has_the_page_text_audio_and_related_teaching(client):
    teaching = make_item("on-stillness")
    audio = MediaAsset.objects.create(kind=MediaAsset.Kind.AUDIO, provider=MediaAsset.Provider.YOUTUBE,
                                      provider_id="yt-reading", duration_sec=120)
    i = make(0, body="Longer text.", prompt_question="What is still in you?", audio=audio, related_item=teaching)
    body = client.get(f"/v1/inspirations/{i.id}").json()
    assert (body["body"], body["prompt_question"]) == ("Longer text.", "What is still in you?")
    assert body["audio"] == {"provider": "YOUTUBE", "provider_id": "yt-reading", "duration_sec": 120}
    assert body["related_item"] == {"channel": "MASTER", "slug": "on-stillness", "title": "On Stillness"}


def test_an_unpublished_related_teaching_is_not_linked(client):
    i = make(0, related_item=make_item("draft-teaching", status="DRAFT"))
    assert client.get(f"/v1/inspirations/{i.id}").json()["related_item"] is None


def test_drafts_and_days_ahead_cannot_be_opened(client):
    assert client.get(f"/v1/inspirations/{make(0, status=DRAFT).id}").status_code == 404
    assert client.get(f"/v1/inspirations/{make(1).id}").status_code == 404


def test_content_staff_write_inspirations_and_it_is_audited(client, staff):  # noqa: F811
    editor = h(staff("MEDIA_OPERATIONS"))
    day = str(timezone.localdate())
    r = client.post(f"{URL}/inspirations", {"date": day, "quote": "Be here.", "status": "PUBLISHED"}, **JSON, **editor)
    assert r.status_code in (200, 201), r.content
    assert client.get("/v1/inspirations/today").json()["quote"] == "Be here."
    assert AuditLog.objects.filter(target_type="inspiration").exists()
    # One per day.
    again = client.post(f"{URL}/inspirations", {"date": day, "quote": "Twice."}, **JSON, **editor)
    assert again.status_code == 422


def test_other_staff_cannot_write_inspirations(client, staff):  # noqa: F811
    secretary = h(staff("SECRETARY"))
    r = client.post(f"{URL}/inspirations", {"date": str(timezone.localdate()), "quote": "No."}, **JSON, **secretary)
    assert r.status_code == 403
