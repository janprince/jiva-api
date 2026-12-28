"""The practice library, practice tracking and the journey as the app uses
them. Locked practices never carry their audio; logs are the person's own."""

from datetime import date, datetime, timedelta, timezone as tz

import pytest
from django.utils import timezone

from apps.identity.models import Account
from apps.learning import practice as practices
from apps.learning.models import LessonPractice, LessonProgress, Practice, PracticeLog
from apps.learning.tests.factories import make_course, make_lesson
from apps.media.models import MediaAsset
from apps.memberships import services as memberships
from apps.memberships.models import Level, Membership, Program
from apps.staff.models import Role, RoleAssignment

from .test_signup_and_me import sign_up

pytestmark = pytest.mark.django_db
URL = "/v1/practice"
JSON = {"content_type": "application/json"}


def make_practice(slug, *, audience=Practice.Audience.SIGNED_IN, program=None, min_level="", minutes=10,
                  category=Practice.Category.MEDITATION, position=1):
    audio = MediaAsset.objects.create(kind=MediaAsset.Kind.AUDIO, provider=MediaAsset.Provider.R2,
                                      storage_key=f"practices/{slug}.mp3", is_private=True, duration_sec=minutes * 60)
    return Practice.objects.create(
        slug=slug, title=slug.replace("-", " ").title(), instructions="Sit.", media_asset=audio, minutes=minutes,
        category=category, audience=audience, program=Program.objects.get(code=program) if program else None,
        min_level=min_level, position=position, status=Practice.Status.PUBLISHED,
        steps=[{"title": "Settle", "start_seconds": 0}, {"title": "Breathe", "start_seconds": 60}],
        languages=["en", "tw"],
    )


@pytest.fixture
def library():
    return {
        "free": make_practice("free-breath", audience=Practice.Audience.PUBLIC, category="BREATH", minutes=5),
        "members": make_practice("members-sit", minutes=15, position=2),
        "students": make_practice("deep-stillness", audience=Practice.Audience.PROGRAM_MEMBERS,
                                  program=Program.INNER_SPACE, min_level=Level.INTERMEDIATE, minutes=30, position=3),
    }


@pytest.fixture
def member(client, sms_outbox):
    token = sign_up(client, sms_outbox)
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def account():
    return Account.objects.get()


def student(level=Level.BEGINNER):
    memberships.grant(account().person, Program.INNER_SPACE, source=Membership.Source.OFFICE, level=level)


def by_slug(rows):
    return {r["slug"]: r for r in rows}


# --- The library ---------------------------------------------------------------------


def test_guests_see_every_practice_but_only_free_audio(client, library):
    r = client.get(f"{URL}/practices")
    rows = by_slug(r.json())
    assert list(rows) == ["free-breath", "members-sit", "deep-stillness"]
    assert {s: (p["locked"], p["is_free"]) for s, p in rows.items()} == {
        "free-breath": (False, True), "members-sit": (True, False), "deep-stillness": (True, False),
    }
    assert rows["free-breath"]["media"]["provider"] == "R2"
    body = r.content.decode()
    assert "members-sit.mp3" not in body and "deep-stillness.mp3" not in body


def test_members_open_members_practices_and_students_need_the_level(client, library, member):
    rows = by_slug(client.get(f"{URL}/practices", **member).json())
    assert not rows["members-sit"]["locked"] and rows["deep-stillness"]["locked"]
    student(Level.BEGINNER)
    assert client.get(f"{URL}/practices/deep-stillness", **member).json()["locked"]
    memberships.change_level(account().person, Program.INNER_SPACE, Level.INTERMEDIATE)
    detail = client.get(f"{URL}/practices/deep-stillness", **member).json()
    assert not detail["locked"] and detail["media"]["provider_id"] == ""
    assert detail["min_level"] == "INTERMEDIATE" and detail["program"] == "INNER_SPACE"
    assert [s["title"] for s in detail["steps"]] == ["Settle", "Breathe"]


def test_a_locked_detail_has_no_audio(client, library):
    r = client.get(f"{URL}/practices/deep-stillness")
    assert r.status_code == 200 and r.json()["locked"] and r.json()["media"] is None
    assert "deep-stillness.mp3" not in r.content.decode()
    assert client.get(f"{URL}/practices/nope").status_code == 404


def test_filters(client, library):
    assert [p["slug"] for p in client.get(f"{URL}/practices?category=breath").json()] == ["free-breath"]
    assert [p["slug"] for p in client.get(f"{URL}/practices?length=medium").json()] == ["members-sit"]
    assert [p["slug"] for p in client.get(f"{URL}/practices?length=long").json()] == ["deep-stillness"]


def test_a_practice_taught_in_a_journey_course_names_its_level(client, library):
    first, second = make_course("foundations", position=1), make_course("going-deeper", position=2)
    make_lesson(first, 1)
    lesson = make_lesson(second, 1)
    LessonPractice.objects.create(lesson=lesson, practice=library["students"])
    level = client.get(f"{URL}/practices/deep-stillness").json()["level"]
    assert (level["number"], level["course"]) == (2, "going-deeper")


def test_staff_validate_steps_and_audience(library):
    p = library["members"]
    p.steps = [{"title": "A", "start_seconds": 30}, {"title": "B", "start_seconds": 10}]
    with pytest.raises(Exception, match="must start after"):
        p.full_clean()
    p.steps, p.min_level = [], Level.ADVANCED
    with pytest.raises(Exception):
        p.full_clean()


# --- Logging and tracking ----------------------------------------------------------------


def test_tracking_needs_a_sign_in(client):
    for path in ("summary", "today", "calendar", "streak", "stats", "history", "preferences"):
        assert client.get(f"{URL}/{path}").status_code == 401, path


def test_logging_a_guided_session(client, library, member):
    r = client.post(f"{URL}/logs", {"kind": "guided", "practice_id": str(library["members"].id), "mood": "calm"},
                    **JSON, **member)
    assert r.status_code == 201, r.content
    body = r.json()
    assert body["streak_days"] == 1
    assert (body["log"]["kind"], body["log"]["minutes"], body["log"]["mood"]) == ("GUIDED", 15, "CALM")


def test_log_rules(client, library, member):
    assert client.post(f"{URL}/logs", {"kind": "GUIDED"}, **JSON, **member).status_code == 422
    assert client.post(f"{URL}/logs", {"kind": "TIMER"}, **JSON, **member).status_code == 422  # no minutes
    assert client.post(f"{URL}/logs", {"kind": "NAP", "minutes": 5}, **JSON, **member).status_code == 422
    future = (timezone.now() + timedelta(hours=2)).isoformat()
    assert client.post(f"{URL}/logs", {"kind": "TIMER", "minutes": 5, "started_at": future},
                       **JSON, **member).status_code == 422
    locked = {"kind": "GUIDED", "practice_id": str(library["students"].id)}
    assert client.post(f"{URL}/logs", locked, **JSON, **member).status_code == 403
    assert client.post(f"{URL}/logs", {"kind": "TIMER", "minutes": 20}, **JSON, **member).status_code == 201


def test_mood_note_and_delete_only_on_my_own_logs(client, library, member, sms_outbox):
    log_id = client.post(f"{URL}/logs", {"kind": "TIMER", "minutes": 10}, **JSON, **member).json()["id"]
    r = client.patch(f"{URL}/logs/{log_id}", {"mood": "steady", "note": " quiet "}, **JSON, **member)
    assert (r.json()["mood"], r.json()["note"]) == ("STEADY", "quiet")
    r = client.patch(f"{URL}/logs/{log_id}", {"note": ""}, **JSON, **member)
    assert (r.json()["mood"], r.json()["note"]) == ("STEADY", "")

    other = {"HTTP_AUTHORIZATION": f"Bearer {sign_up(client, sms_outbox, email='kofi@example.com')}"}
    assert client.patch(f"{URL}/logs/{log_id}", {"note": "x"}, **JSON, **other).status_code == 404
    assert client.delete(f"{URL}/logs/{log_id}", **other).status_code == 404
    assert client.delete(f"{URL}/logs/{log_id}", **member).status_code == 204
    assert not PracticeLog.objects.exists()


def _log(day, minutes=10, hour=6, kind=PracticeLog.Kind.TIMER, practice=None):
    started = datetime(day.year, day.month, day.day, hour, tzinfo=tz.utc)
    return PracticeLog.objects.create(account=account(), kind=kind, date=day, minutes=minutes, started_at=started,
                                      practice=practice)


def test_today_summary_and_weekly_goal(client, library, member):
    today = practices.today()
    _log(today, 10)
    _log(today, 5, hour=18)
    _log(today - timedelta(days=1), 20)
    body = client.get(f"{URL}/today", **member).json()
    assert (body["minutes"], len(body["sessions"]), body["streak_days"], body["weekly_goal"]) == (15, 2, 2, 5)
    assert [s["minutes"] for s in body["sessions"]] == [10, 5]
    assert len(body["week"]) == 7

    assert client.patch(f"{URL}/preferences", {"weekly_goal": 9}, **JSON, **member).status_code == 422
    assert client.patch(f"{URL}/preferences", {"weekly_goal": 2}, **JSON, **member).json() == {"weekly_goal": 2}
    summary = client.get(f"{URL}/summary", **member).json()
    assert summary["weekly_goal"] == 2 and summary["done_today"] and summary["streak_days"] == 2
    assert summary["todays_practice"]["slug"] in {"free-breath", "members-sit"}  # one they can begin
    assert "deep-stillness.mp3" not in str(summary)


def test_streak_milestones_and_calendar(client, member):
    today = practices.today()
    for n in range(8):
        _log(today - timedelta(days=20 + n))  # an old 8-day run
    _log(today - timedelta(days=1))
    body = client.get(f"{URL}/streak", **member).json()
    assert (body["current"], body["longest"], body["total_days"], body["done_today"]) == (1, 8, 9, False)
    marks = {m["days"]: m for m in body["milestones"]}
    assert marks[7]["reached"] and not marks[21]["reached"] and marks[21]["to_go"] == 20

    month = (today - timedelta(days=1)).strftime("%Y-%m")
    cal = client.get(f"{URL}/calendar?month={month}", **member).json()
    assert cal["month"] == month and cal["days_practised"] >= 1
    assert client.get(f"{URL}/calendar?month=nope", **member).status_code == 422


def test_stats_and_history(client, library, member):
    today = practices.today()
    _log(today, 10, hour=5, kind=PracticeLog.Kind.GUIDED, practice=library["members"])
    _log(today, 20, hour=13, kind=PracticeLog.Kind.GUIDED, practice=library["members"])
    _log(today, 5, hour=22)
    stats = client.get(f"{URL}/stats?range=week", **member).json()
    assert (stats["total_minutes"], stats["sessions"], stats["days"], stats["average_minutes"]) == (35, 3, 1, 12)
    assert stats["most_practised"][0]["title"] == "Members Sit" and stats["most_practised"][0]["count"] == 2
    assert stats["time_of_day"]["early_morning"] == 1 and stats["time_of_day"]["night"] == 1
    assert len(stats["series"]) == 7
    assert len(client.get(f"{URL}/stats?range=year", **member).json()["series"]) == 12
    assert client.get(f"{URL}/stats?range=decade", **member).status_code == 422

    hist = client.get(f"{URL}/history", **member).json()
    assert len(hist["results"]) == 3 and not hist["has_next"]
    assert hist["months"][today.strftime("%Y-%m")] == {"days": 1, "minutes": 35, "sessions": 3}
    assert len(client.get(f"{URL}/history?kind=guided", **member).json()["results"]) == 2
    assert client.get(f"{URL}/history?date={today - timedelta(days=3)}", **member).json()["results"] == []


# --- The journey ------------------------------------------------------------------------


@pytest.fixture
def curriculum(library):
    first = make_course("foundations", position=1, min_level=Level.BEGINNER)
    second = make_course("going-deeper", position=2, min_level=Level.INTERMEDIATE)
    make_course("a-mini-course", position=3).__class__.objects.filter(slug="a-mini-course").update(type="MINI")
    lessons = [make_lesson(first, 1), make_lesson(first, 2), make_lesson(second, 1)]
    LessonPractice.objects.create(lesson=lessons[0], practice=library["members"])
    return first, second, lessons


def test_no_journey_without_inner_space(client, curriculum, member):
    assert client.get("/v1/journey", **member).json()["reason"] == "no_enrolment"
    assert client.get("/v1/journey").status_code == 401
    progress = client.get("/v1/journey/progress", **member).json()
    assert progress["enrolment"] is None and not progress["has_journey"]


def test_journey_levels_follow_courses_and_the_membership_level(client, curriculum, member):
    first, second, lessons = curriculum
    student(Level.BEGINNER)
    body = client.get("/v1/journey", **member).json()
    assert [(lv["number"], lv["title"], lv["state"]) for lv in body["levels"]] == [
        (1, "Foundations", "current"), (2, "Going Deeper", "locked"),
    ]
    assert body["level_number"] == 1 and body["current_level_id"] == str(first.id)

    level = client.get(f"/v1/journey/levels/{first.id}", **member).json()
    assert level["primary_action"] == "start" and level["next_lesson"]["slug"] == lessons[0].slug
    assert [p["slug"] for p in level["practices"]] == ["members-sit"]
    assert level["requirements"] == [{"kind": "lessons", "done": 0, "required": 2, "met": False}]

    locked = client.get(f"/v1/journey/levels/{second.id}", **member)
    assert locked.json()["unlock"]["after_level"] == 1 and locked.json()["unlock"]["lessons_left"] == 2
    assert locked.json()["primary_action"] is None
    assert "vimeo-" not in locked.content.decode()

    for lesson in lessons[:2]:
        LessonProgress.objects.create(account=account(), lesson=lesson, position_sec=600, completed_at=timezone.now())
    memberships.change_level(account().person, Program.INNER_SPACE, Level.INTERMEDIATE)
    body = client.get("/v1/journey", **member).json()
    assert [lv["state"] for lv in body["levels"]] == ["done", "current"]
    done = client.get("/v1/journey/completed", **member).json()
    assert [r["title"] for r in done["results"]] == ["Foundations"] and done["results"][0]["days_taken"] == 1
    assert done["next"]["title"] == "Going Deeper"
    assert client.get(f"/v1/journey/levels/{first.id}", **member).json()["primary_action"] == "review"

    progress = client.get("/v1/journey/progress", **member).json()
    assert progress["enrolment"]["status"] == "active" and progress["enrolment"]["level"] == "INTERMEDIATE"
    assert (progress["level_number"], progress["lessons_done"], progress["lessons_total"]) == (2, 2, 3)


def test_an_unknown_level_is_not_found(client, curriculum, member):
    student()
    assert client.get(f"/v1/journey/levels/{curriculum[0].id}", **member).status_code == 200
    other = make_course("not-main", position=9)
    other.__class__.objects.filter(pk=other.pk).update(type="MINI")
    assert client.get(f"/v1/journey/levels/{other.id}", **member).status_code == 404


# --- Staff ------------------------------------------------------------------------------


def test_staff_see_totals_but_never_notes(client, library, member, sms_outbox):
    _log(practices.today(), 10)
    PracticeLog.objects.update(note="private thoughts", mood="TIRED")
    person = account().person
    token = sign_up(client, sms_outbox, email="office@example.com")
    office = Account.objects.get(person__contact_points__value="office@example.com")
    headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"}
    assert client.get(f"/v1/staff/people/{person.id}/practice", **headers).status_code == 403
    RoleAssignment.objects.create(account=office, role=Role.objects.get(code="ADMINISTRATOR"))
    r = client.get(f"/v1/staff/people/{person.id}/practice", **headers)
    assert r.status_code == 200
    assert (r.json()["total_days"], r.json()["total_minutes"], r.json()["current_streak"]) == (1, 10, 1)
    assert "private" not in r.content.decode() and "TIRED" not in r.content.decode()


def test_staff_edit_the_new_practice_fields(client, sms_outbox):
    token = sign_up(client, sms_outbox, email="editor@example.com")
    RoleAssignment.objects.create(account=Account.objects.get(), role=Role.objects.get(code="MEDIA_OPERATIONS"))
    headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"}
    body = {"title": "Evening", "instructions": "Rest.", "category": "SLEEP", "minutes": 12, "guide": "Dr. Baffour Jan",
            "languages": ["en"], "steps": [{"title": "Lie down"}], "audience": "PROGRAM_MEMBERS",
            "program_id": str(Program.objects.get(code=Program.INNER_SPACE).id), "min_level": "BEGINNER"}
    r = client.post("/v1/staff/practices", body, **JSON, **headers)
    assert r.status_code == 201, r.content
    assert r.json()["category"] == "SLEEP" and r.json()["steps"] == [{"title": "Lie down"}]
    bad = client.post("/v1/staff/practices", {**body, "title": "Other", "steps": [{"name": "x"}]}, **JSON, **headers)
    assert bad.status_code == 422
    loose = client.post("/v1/staff/practices", {**body, "title": "Third", "audience": "PUBLIC"}, **JSON, **headers)
    assert loose.status_code == 422


def test_a_day_is_the_start_day():
    assert practices.current_streak({date(2026, 1, 1)}, date(2026, 1, 2)) == 1
    assert practices.current_streak({date(2026, 1, 1)}, date(2026, 1, 3)) == 0
