"""The course and content editors: what is saved together with a record."""

import pytest

from apps.content.models import Channel, ContentItem, Tag
from apps.content.tests.factories import make_item
from apps.learning.models import Lesson, LessonPractice, LessonProgress, Practice
from apps.learning.tests.factories import make_course, make_lesson
from apps.media.models import MediaAsset
from apps.people.models import Person
from apps.staff.models import AuditLog

from .test_staff import JSON, URL, h, staff  # noqa: F401 (fixture)

pytestmark = pytest.mark.django_db
ENGLISH = {"language": "en", "provider": "VIMEO", "provider_id": "123456789", "duration_sec": 725,
           "thumbnail": "https://i.vimeocdn.com/x.jpg"}
TWI = {"language": "tw", "provider": "YOUTUBE", "provider_id": "abcdefghijk"}


@pytest.fixture
def media(staff):  # noqa: F811
    return h(staff("MEDIA_OPERATIONS"))


def send(client, method, path, body, headers):
    return getattr(client, method)(f"{URL}{path}", body, **JSON, **headers)


def test_a_lesson_is_saved_with_its_videos_and_practices(client, media):
    course = make_course("path")
    make_lesson(course, 4)
    breath = Practice.objects.create(title="Breath", slug="breath")
    body = {"course_id": str(course.id), "title": "The First Step", "videos": [ENGLISH, TWI],
            "practices": [{"practice_id": str(breath.id), "starts_at_sec": 65}]}
    r = send(client, "post", "/lessons", body, media)
    assert r.status_code == 201, r.json()
    lesson = r.json()
    assert (lesson["slug"], lesson["position"], lesson["status"]) == ("the-first-step", 5, "DRAFT")
    assert [(v["language"], v["provider_id"], v["duration_sec"]) for v in lesson["videos"]] == [
        ("en", "123456789", 725), ("tw", "abcdefghijk", None)]
    assert [(p["title"], p["starts_at_sec"]) for p in lesson["practices"]] == [("Breath", 65)]
    assert MediaAsset.objects.get(provider_id="123456789").is_private

    # A second lesson of that name gets its own address.
    again = send(client, "post", "/lessons", {"course_id": str(course.id), "title": "The First Step"}, media).json()
    assert again["slug"] == "the-first-step-2"

    # Leaving them out changes neither; the English video is swapped in place; Twi and practice go.
    path = f"/lessons/{lesson['id']}"
    assert len(send(client, "patch", path, {"summary": "Start here."}, media).json()["videos"]) == 2
    changed = send(client, "patch", path, {"videos": [{**ENGLISH, "provider_id": "987654321"}], "practices": []}, media).json()
    assert [v["provider_id"] for v in changed["videos"]] == ["987654321"] and changed["practices"] == []
    assert changed["videos"][0]["media_asset_id"] == lesson["videos"][0]["media_asset_id"]
    assert not MediaAsset.objects.filter(provider_id="abcdefghijk").exists()
    assert AuditLog.objects.filter(action="media_asset.delete").count() == 1


def test_a_bad_video_saves_nothing(client, media):
    course = make_course("path")
    body = {"course_id": str(course.id), "title": "Broken", "videos": [{**ENGLISH, "provider_id": "https://example.com"}]}
    r = send(client, "post", "/lessons", body, media)
    assert r.status_code == 422 and "YouTube or Vimeo" in r.json()["detail"][0]["message"]
    assert not Lesson.objects.filter(title="Broken").exists() and not AuditLog.objects.filter(action="lesson.create").exists()
    body["videos"] = [ENGLISH, ENGLISH]
    assert send(client, "post", "/lessons", body, media).status_code == 422


def test_a_video_shown_elsewhere_is_not_changed_under_it(client, media):
    lesson = make_lesson(make_course("path"), 1)
    asset = lesson.media.get().media_asset
    practice = Practice.objects.create(title="Breath", slug="breath", media_asset=asset)
    r = send(client, "patch", f"/lessons/{lesson.id}", {"videos": [ENGLISH]}, media)
    assert r.status_code == 200
    practice.refresh_from_db()
    assert practice.media_asset_id == asset.id and lesson.media.get().media_asset_id != asset.id


def test_a_practice_is_saved_with_its_video_and_lessons(client, media):
    course = make_course("path")
    first, second = make_lesson(course, 1), make_lesson(course, 2)
    LessonPractice.objects.create(lesson=second, practice=Practice.objects.create(title="Other", slug="other"), position=3)
    video = {k: v for k, v in ENGLISH.items() if k != "language"}
    body = {"title": "Breath", "video": video, "lessons": [{"lesson_id": str(first.id)}, {"lesson_id": str(second.id), "starts_at_sec": 9}]}
    r = send(client, "post", "/practices", body, media)
    assert r.status_code == 201, r.json()
    practice = r.json()
    assert practice["video"]["provider_id"] == "123456789"
    assert [(x["title"], x["course"], x["starts_at_sec"]) for x in practice["lessons"]] == [("Lesson 1", "Path", None), ("Lesson 2", "Path", 9)]
    assert LessonPractice.objects.get(lesson=second, practice_id=practice["id"]).position == 4  # after the other one
    done = send(client, "patch", f"/practices/{practice['id']}", {"video": None, "lessons": []}, media).json()
    assert done["video"] is None and done["lessons"] == [] and not MediaAsset.objects.filter(provider_id="123456789").exists()


def test_content_is_saved_with_its_video_and_topics(client, media):
    tag = Tag.objects.create(name="Healing", slug="healing")
    channel = Channel.objects.get(code=Channel.FOUNDATION)
    body = {"channel_id": str(channel.id), "type": "ARTICLE", "title": "On rest", "tag_ids": [str(tag.id)],
            "video": {"provider": "YOUTUBE", "provider_id": "abcdefghijk"}}
    r = send(client, "post", "/content-items", body, media)
    assert r.status_code == 201, r.json()
    item = r.json()
    assert item["slug"] == "on-rest" and item["video"]["provider_id"] == "abcdefghijk"
    assert [t["name"] for t in item["tags"]] == ["Healing"]
    path = f"/content-items/{item['id']}"
    assert send(client, "patch", path, {"tag_ids": [str(channel.id)]}, media).status_code == 422
    assert send(client, "patch", path, {"tag_ids": [], "video": None}, media).json()["tags"] == []
    assert not ContentItem.objects.get(id=item["id"]).media.exists()


def test_content_lists_by_kind_and_topic(client, media):
    make_item("a-teaching", tags=("healing",))
    make_item("a-note", type="ANNOUNCEMENT", video=False)
    make_item("an-article", type="ARTICLE", video=False)
    rows = client.get(f"{URL}/content-items", {"types": "TEACHING,ARTICLE"}, **media).json()["items"]
    assert {r["slug"] for r in rows} == {"a-teaching", "an-article"}
    tag = Tag.objects.get(slug="healing")
    assert client.get(f"{URL}/content-items", {"tag_id": str(tag.id)}, **media).json()["total"] == 1


def test_lessons_are_put_in_order(client, staff, media):  # noqa: F811
    course = make_course("path")
    a, b, c = (make_lesson(course, n) for n in (1, 2, 3))
    Lesson.objects.filter(pk=b.pk).update(position=1)  # tied, as after an import
    url = f"{URL}/courses/{course.id}/lesson-order"
    ids = [str(x.id) for x in (c, a, b)]
    assert client.put(url, {"lesson_ids": ids}, **JSON, **h(staff("SECRETARY"))).status_code == 403
    assert client.put(url, {"lesson_ids": ids[:2]}, **JSON, **media).status_code == 409
    assert client.put(url, {"lesson_ids": [ids[0], *ids[:2]]}, **JSON, **media).status_code == 409
    assert client.put(url, {"lesson_ids": ids}, **JSON, **media).status_code == 204
    assert [str(i) for i in course.lessons.order_by("position").values_list("id", flat=True)] == ids
    assert AuditLog.objects.get(action="course.order_lessons").after == {"lessons": ids}


def test_course_summaries_and_outline(client, staff, media):  # noqa: F811
    course = make_course("path")
    lesson = make_lesson(course, 1, languages=("tw", "en"))
    bare = make_lesson(course, 2, languages=())
    untimed = make_lesson(course, 3)
    MediaAsset.objects.filter(id=untimed.media.get().media_asset_id).update(duration_sec=None)
    make_lesson(course, 4, status="ARCHIVED", languages=())
    student = staff(None)["account"]
    for x in (lesson, bare):
        LessonProgress.objects.create(account=student, lesson=x)
    (row,) = client.get(f"{URL}/course-summaries", **media).json()
    assert (row["lessons"], row["duration_sec"], row["learners"], row["no_video"], row["no_duration"]) == (3, 600, 1, 1, 1)
    outline = client.get(f"{URL}/courses/{course.id}/outline", **media).json()
    assert [x["has_video"] for x in outline] == [True, False, True, False]
    assert outline[0]["languages"] == ["en", "tw"] and outline[0]["learners"] == 1
    found = client.get(f"{URL}/lesson-options", {"q": "path 2"}, **media).json()
    assert [(x["title"], x["course"]) for x in found] == [("Lesson 2", "Path")]
    assert client.get(f"{URL}/course-summaries", **h(staff("SECRETARY"))).status_code == 403


def test_the_website_team_picks_and_adds_authors_without_seeing_people(client, staff, media):  # noqa: F811
    writer = Person.objects.create(display_name="Nana Writer", profession="Elder")
    make_item("words", author=writer)
    Person.objects.create(display_name="Private Person")
    assert client.get(f"{URL}/authors", **media).json() == [{"id": str(writer.id), "name": "Nana Writer", "role": "Elder"}]
    assert send(client, "post", "/authors", {"name": "nana  writer"}, media).status_code == 409
    assert send(client, "post", "/authors", {"name": "   "}, media).status_code == 422
    new = send(client, "post", "/authors", {"name": "Abena Scribe", "role": "Editor"}, media)
    assert new.status_code == 201
    assert [a["name"] for a in client.get(f"{URL}/authors", **media).json()] == ["Abena Scribe", "Nana Writer"]
    assert client.get(f"{URL}/authors", **h(staff("SECRETARY"))).status_code == 403
    assert client.get(f"{URL}/people", **media).status_code == 403


def test_other_roles_list_only_active_resources(client, staff, media):  # noqa: F811
    for title, active in (("Songs", True), ("Old form", False)):
        body = {"title": title, "url": "https://example.com/x", "is_active": active}
        assert send(client, "post", "/resources", body, media).status_code == 201
    assert client.get(f"{URL}/resources", **media).json()["total"] == 2
    assert [r["title"] for r in client.get(f"{URL}/resources", **h(staff("SECRETARY"))).json()["items"]] == ["Songs"]


def test_an_announcement_ends_after_it_starts_and_its_button_goes_somewhere(client, media):
    channel = Channel.objects.get(code=Channel.INNER_SPACE)
    body = {"channel_id": str(channel.id), "type": "ANNOUNCEMENT", "title": "Retreat dates", "status": "PUBLISHED",
            "published_at": "2026-12-20T08:00:00Z", "ends_at": "2026-12-19T08:00:00Z"}
    r = send(client, "post", "/content-items", body, media)
    assert r.status_code == 422 and "after the start" in r.json()["detail"][0]["message"]
    r = send(client, "post", "/content-items", {**body, "ends_at": None, "link_label": "See dates"}, media)
    assert r.status_code == 422 and "button" in r.json()["detail"][0]["message"]
    assert send(client, "post", "/content-items", {**body, "ends_at": None}, media).status_code == 201


def test_several_media_at_once(client, media):
    ids = [str(MediaAsset.objects.create(kind="IMAGE", provider="R2", storage_key=f"site/{n}.webp").id) for n in range(3)]
    rows = client.get(f"{URL}/media", {"ids": ",".join(ids[:2])}, **media).json()["items"]
    assert {r["id"] for r in rows} == set(ids[:2])
