"""My learning: continue, courses, history and the summary, across teachings
and course lessons. Rows never carry bodies or playable ids."""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.content.models import Channel, ContentProgress
from apps.content.tests.factories import Visibility, make_item
from apps.identity.models import Account
from apps.learning.models import LessonProgress
from apps.learning.tests.factories import make_course, make_lesson
from apps.memberships import services as memberships
from apps.memberships.models import Level, Membership, Program

from .test_signup_and_me import sign_up

pytestmark = pytest.mark.django_db
URL = "/v1/me/learning"
JSON = {"content_type": "application/json"}


@pytest.fixture
def auth(client, sms_outbox):
    token = sign_up(client, sms_outbox)
    memberships.grant(Account.objects.get().person, Program.INNER_SPACE, source=Membership.Source.OFFICE)
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


@pytest.fixture
def course():
    course = make_course("path-to-truth", min_level=Level.BEGINNER)
    for n, slug in enumerate(["opening", "the-breath", "stillness"], start=1):
        make_lesson(course, n, slug=slug, is_preview=n == 1)
    return course


def put(client, auth, path, body):
    r = client.put(path, body, **JSON, **auth)
    assert r.status_code == 200, r.content
    return r.json()


def lesson_progress(client, auth, lesson, **body):
    return put(client, auth, f"/v1/learning/lessons/{lesson.id}/progress", body)


def item_progress(client, auth, item, **body):
    return put(client, auth, f"/v1/content/items/{item.id}/progress", body)


def age(model, minutes):
    """Makes every progress row of `model` look `minutes` older, in order."""
    for n, row in enumerate(model.objects.order_by("-updated_at")):
        model.objects.filter(pk=row.pk).update(updated_at=timezone.now() - timedelta(minutes=minutes + n))


def test_needs_sign_in(client):
    assert client.get(URL).status_code == 401
    assert client.get(f"{URL}/history").status_code == 401


def test_an_empty_hub_recommends_courses(client, auth, course):
    body = client.get(URL, **auth).json()
    assert body["resume"] is None and body["in_progress"] == [] and body["courses"] == []
    assert [(c["slug"], c["lesson_count"], c["locked"]) for c in body["recommended"]] == [("path-to-truth", 3, False)]
    assert body["summary"] == {"completed_lessons": 0, "completed_items": 0, "completed_courses": 0,
                               "active_courses": 0, "streak_days": 0, "total_seconds": 0}


def test_hub_combines_teachings_and_lessons(client, auth, course):
    talk = make_item("a-talk")
    lessons = {lesson.slug: lesson for lesson in course.lessons.all()}
    lesson_progress(client, auth, lessons["opening"], position_sec=600, completed=True)
    lesson_progress(client, auth, lessons["the-breath"], position_sec=120)
    age(LessonProgress, 10)
    item_progress(client, auth, talk, position_sec=300)

    r = client.get(URL, **auth)
    body = r.json()
    assert [(e["kind"], e["slug"]) for e in body["in_progress"]] == [("ITEM", "a-talk"), ("LESSON", "the-breath")]
    assert body["resume"]["slug"] == "a-talk" and body["resume"]["channel"] == "MASTER"
    assert body["in_progress"][1]["course"] == {"slug": "path-to-truth", "title": "Path To Truth"}
    [state] = body["courses"]
    assert (state["slug"], state["completed_count"], state["lesson_count"], state["status"]) == (
        "path-to-truth", 1, 3, "IN_PROGRESS")
    assert state["current_lesson"]["slug"] == "the-breath"
    assert [e["slug"] for e in body["up_next"]] == ["the-breath", "stillness"]
    assert body["recommended"] == []
    assert body["summary"]["completed_lessons"] == 1 and body["summary"]["active_courses"] == 1
    assert body["summary"]["total_seconds"] == 600 + 120 + 300
    assert body["summary"]["streak_days"] == 1
    text = r.content.decode()
    assert "vimeo-" not in text and "yt-" not in text and "The full text" not in text

    assert client.get(URL, {"status": "COMPLETED"}, **auth).json()["courses"] == []
    assert client.get(URL, {"kind": "AUDIO"}, **auth).json()["up_next"] == []


def test_finishing_a_course(client, auth, course):
    for lesson in course.lessons.all():
        lesson_progress(client, auth, lesson, position_sec=600, completed=True)
    body = client.get(URL, **auth).json()
    assert body["courses"][0]["status"] == "COMPLETED" and body["courses"][0]["current_lesson"] is None
    assert body["summary"]["completed_courses"] == 1 and body["in_progress"] == [] and body["resume"] is None


def test_lost_access_leaves_continue_but_stays_in_history(client, auth, course):
    members = make_item("inner-study", channel=Channel.INNER_SPACE, visibility=Visibility.PROGRAM_MEMBERS)
    item_progress(client, auth, members, position_sec=60)
    memberships.revoke(Account.objects.get().person, Program.INNER_SPACE)
    assert client.get(URL, **auth).json()["in_progress"] == []
    [row] = client.get(f"{URL}/history", **auth).json()["items"]
    assert row["slug"] == "inner-study" and row["locked"] is True


def test_history_pages_hides_and_clears(client, auth, course):
    items = [make_item(f"talk-{n}") for n in range(3)]
    for item in items:
        item_progress(client, auth, item, position_sec=30)
    age(ContentProgress, 5)
    breath = course.lessons.get(slug="the-breath")
    lesson_progress(client, auth, breath, position_sec=60)

    page = client.get(f"{URL}/history", {"limit": 2}, **auth).json()
    assert [r["slug"] for r in page["items"]] == ["the-breath", "talk-2"] and page["next_offset"] == 2
    page = client.get(f"{URL}/history", {"limit": 2, "offset": 2}, **auth).json()
    assert [r["slug"] for r in page["items"]] == ["talk-1", "talk-0"] and page["next_offset"] is None

    assert client.delete(f"{URL}/history/lessons/{breath.id}", **auth).status_code == 204
    assert client.delete(f"{URL}/history/items/{items[2].id}", **auth).status_code == 204
    slugs = [r["slug"] for r in client.get(f"{URL}/history", **auth).json()["items"]]
    assert slugs == ["talk-1", "talk-0"]
    assert [e["slug"] for e in client.get(URL, **auth).json()["in_progress"]] == ["talk-1", "talk-0"]
    # Its progress stays.
    assert client.get("/v1/learning/courses/path-to-truth/lessons/the-breath", **auth).json()["progress"]

    # Played again: back in history.
    lesson_progress(client, auth, breath, position_sec=90)
    assert client.get(f"{URL}/history", **auth).json()["items"][0]["slug"] == "the-breath"

    assert client.post(f"{URL}/history/clear", **auth).json() == {"hidden": 4}
    assert client.get(f"{URL}/history", **auth).json()["items"] == []
    assert client.get(URL, **auth).json()["summary"]["total_seconds"] == 90 + 30 * 3
