"""The learning API as apps use it: guests browse outlines and previews,
members watch and save progress. Locked lessons never leak a playable id."""

import pytest

from apps.identity.models import Account
from apps.learning.tests.factories import make_course, make_lesson, video_id
from apps.memberships import services as memberships
from apps.memberships.models import Level, Membership, Program

from .test_signup_and_me import sign_up

pytestmark = pytest.mark.django_db
URL = "/v1/learning"


@pytest.fixture
def course():
    course = make_course("path-to-truth", min_level=Level.BEGINNER)
    make_lesson(course, 1, slug="opening", is_preview=True)
    make_lesson(course, 2, slug="the-breath")
    make_lesson(course, 3, slug="stillness", languages=("en", "tw"))
    make_lesson(course, 4, slug="not-ready", status="DRAFT")
    return course


@pytest.fixture
def auth(client, sms_outbox):
    """A signed-in account with a current Inner Space membership."""
    token = sign_up(client, sms_outbox)
    memberships.grant(Account.objects.get().person, Program.INNER_SPACE, source=Membership.Source.OFFICE)
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def lessons_by_slug(body):
    return {lesson["slug"]: lesson for lesson in body["lessons"]}


# --- Guests --------------------------------------------------------------------


def test_guests_browse_published_courses(client, course):
    make_course("unfinished", status="DRAFT")
    body = client.get(f"{URL}/courses").json()
    assert [(c["slug"], c["locked"], c["lesson_count"], c["completed_count"]) for c in body] == [
        ("path-to-truth", True, 3, 0)
    ]


def test_a_locked_outline_shows_lessons_without_playable_ids(client, course):
    r = client.get(f"{URL}/courses/path-to-truth")
    lessons = lessons_by_slug(r.json())
    assert list(lessons) == ["opening", "the-breath", "stillness"]
    assert {slug: lesson["locked"] for slug, lesson in lessons.items()} == {
        "opening": False, "the-breath": True, "stillness": True,
    }
    assert lessons["the-breath"]["thumbnail"] and lessons["the-breath"]["duration_sec"] == 600
    assert "vimeo-" not in r.content.decode()  # outlines never carry playable ids


def test_guests_can_watch_previews_but_not_locked_lessons(client, course):
    preview = client.get(f"{URL}/courses/path-to-truth/lessons/opening")
    assert preview.status_code == 200
    assert [m["provider_id"] for m in preview.json()["media"]] == [video_id("opening")]

    locked = client.get(f"{URL}/courses/path-to-truth/lessons/the-breath")
    assert locked.status_code == 403
    assert "vimeo-" not in locked.content.decode()


def test_drafts_and_unknown_lessons_are_not_found(client, course):
    assert client.get(f"{URL}/courses/path-to-truth/lessons/not-ready").status_code == 404
    assert client.get(f"{URL}/courses/nope").status_code == 404


def test_an_invalid_token_is_refused_rather_than_treated_as_a_guest(client, course):
    assert client.get(f"{URL}/courses", HTTP_AUTHORIZATION="Bearer not-a-token").status_code == 401


def test_saving_progress_needs_a_token(client, course):
    lesson = course.lessons.get(slug="opening")
    r = client.put(f"{URL}/lessons/{lesson.id}/progress", {"position_sec": 5}, content_type="application/json")
    assert r.status_code == 401


# --- Members -------------------------------------------------------------------


def test_signed_in_without_inner_space_is_still_locked(client, sms_outbox, course):
    headers = {"HTTP_AUTHORIZATION": f"Bearer {sign_up(client, sms_outbox)}"}
    assert client.get(f"{URL}/courses/path-to-truth/lessons/the-breath", **headers).status_code == 403
    lesson = course.lessons.get(slug="the-breath")
    r = client.put(f"{URL}/lessons/{lesson.id}/progress", {"position_sec": 5}, content_type="application/json", **headers)
    assert r.status_code == 403


def test_members_watch_lessons_with_every_language(client, auth, course):
    assert [c["locked"] for c in client.get(f"{URL}/courses", **auth).json()] == [False]
    body = client.get(f"{URL}/courses/path-to-truth/lessons/stillness", **auth).json()
    assert {m["language"]: m["provider_id"] for m in body["media"]} == {
        "en": video_id("stillness", "en"), "tw": video_id("stillness", "tw"),
    }
    assert (body["previous_lesson"], body["next_lesson"]) == ("the-breath", None)
    assert body["progress"] is None


def test_progress_round_trip(client, auth, course):
    breath = course.lessons.get(slug="the-breath")
    put = lambda body: client.put(  # noqa: E731
        f"{URL}/lessons/{breath.id}/progress", body, content_type="application/json", **auth
    )

    assert put({"position_sec": 120}).json()["completed_at"] is None
    assert put({"position_sec": -1}).status_code == 422

    cont = client.get(f"{URL}/me/continue", **auth).json()
    assert [(c["course"]["slug"], c["lesson"]["slug"], c["lesson"]["position_sec"]) for c in cont] == [
        ("path-to-truth", "the-breath", 120)
    ]
    lesson = client.get(f"{URL}/courses/path-to-truth/lessons/the-breath", **auth).json()
    assert lesson["progress"]["position_sec"] == 120

    assert put({"position_sec": 600, "completed": True}).json()["completed_at"]
    assert client.get(f"{URL}/me/continue", **auth).json() == []
    outline = client.get(f"{URL}/courses/path-to-truth", **auth).json()
    assert outline["completed_count"] == 1 and lessons_by_slug(outline)["the-breath"]["completed"] is True
    assert client.get(f"{URL}/courses", **auth).json()[0]["completed_count"] == 1


def test_outline_queries_do_not_grow_with_lessons(client, auth, course, django_assert_max_num_queries):
    for n in range(5, 25):
        make_lesson(course, n)
    with django_assert_max_num_queries(12):
        assert len(client.get(f"{URL}/courses/path-to-truth", **auth).json()["lessons"]) == 23


def test_lessons_say_what_they_are_and_our_own_files_come_with_a_link(client, auth, course):
    from apps.learning.models import LessonMedia
    from apps.media.models import MediaAsset

    talk = make_lesson(course, 5, slug="evening-talk", languages=())
    asset = MediaAsset.objects.create(
        kind=MediaAsset.Kind.AUDIO, provider=MediaAsset.Provider.R2, storage_key="lessons/evening.m4a",
        language="en", duration_sec=900, is_private=True,
    )
    LessonMedia.objects.create(lesson=talk, media_asset=asset, language="en")
    make_lesson(course, 6, slug="reading", languages=())

    rows = lessons_by_slug(client.get(f"{URL}/courses/path-to-truth", **auth).json())
    assert (rows["evening-talk"]["kind"], rows["the-breath"]["kind"], rows["reading"]["kind"]) == (
        "AUDIO", "VIDEO", None,
    )
    body = client.get(f"{URL}/courses/path-to-truth/lessons/evening-talk", **auth).json()
    [media] = body["media"]
    assert media["kind"] == "AUDIO" and "lessons/evening.m4a" in media["url"]
    vimeo = client.get(f"{URL}/courses/path-to-truth/lessons/the-breath", **auth).json()["media"][0]
    assert vimeo["url"] is None


def test_locked_lessons_carry_no_file_link(client, course):
    body = client.get(f"{URL}/courses/path-to-truth", **{}).json()
    assert all("url" not in row for row in body["lessons"])
