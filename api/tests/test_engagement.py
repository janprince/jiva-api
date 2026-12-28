"""The app's announcements, inbox, preferences, push devices, saved things,
event reminders and search; and the office's side of announcements."""

from datetime import timedelta

import pytest
from django.core.management import call_command
from django.utils import timezone

from apps.content.models import Channel, ContentItem, Inspiration
from apps.content.tests.factories import make_event, make_item
from apps.engagement import push
from apps.engagement.models import AnnouncementSetting, Notification, NotificationPreference, PushDevice
from apps.engagement.notify import deliver, notification_data
from apps.identity.models import Account
from apps.learning.models import Course, Lesson, LessonPractice, Practice
from apps.memberships import services as memberships
from apps.memberships.models import Program
from apps.staff.models import AuditLog

from .test_signup_and_me import sign_up
from .test_staff import URL as STAFF, centres, h, in_centre, staff  # noqa: F401  (fixtures)

pytestmark = pytest.mark.django_db
JSON = {"content_type": "application/json"}
Visibility = ContentItem.Visibility


@pytest.fixture(autouse=True)
def outbox(settings):
    settings.PUSH_BACKEND = "apps.engagement.push.LocmemPushBackend"
    push.LocmemPushBackend.outbox.clear()
    return push.LocmemPushBackend.outbox


@pytest.fixture
def ama(client, sms_outbox):
    token = sign_up(client, sms_outbox, email="ama@example.com")
    account = Account.objects.get(person__contact_points__value="ama@example.com")
    return account, {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def note(slug, *, centre=None, pinned=False, pinned_until=None, summary=None, body=None, **fields):
    item = make_item(slug, type="ANNOUNCEMENT", channel=Channel.FOUNDATION, video=False, **fields)
    if summary is not None or body is not None:
        item.summary, item.body = summary if summary is not None else item.summary, body or item.body
        item.save()
    if centre or pinned:
        AnnouncementSetting.objects.create(content_item=item, centre=centre, pinned=pinned, pinned_until=pinned_until)
    return item


def student(account):
    memberships.grant(account.person, Program.INNER_SPACE, source="OFFICE", months=12)


# --- Announcements ---------------------------------------------------------------------


def test_guests_see_announcements_for_everyone_only(client, centres):
    note("open")
    note("signed-in", visibility=Visibility.SIGNED_IN)
    note("students", visibility=Visibility.PROGRAM_MEMBERS)
    note("accra-only", centre=centres[0])
    page = client.get("/v1/announcements").json()
    assert [a["slug"] for a in page["items"]] == ["open"]
    (a,) = page["items"]
    assert (a["audience"], a["is_read"], a["body"], a["centre"], page["next_offset"]) == (
        "public", True, "The full text of open.", None, None)


def test_members_see_their_audience_and_centre_pinned_first(client, ama, centres):
    account, auth = ama
    in_centre(account.person, centres[0])
    note("old", minutes_ago=300)
    note("pinned", pinned=True, minutes_ago=200)
    note("expired-pin", pinned=True, pinned_until=timezone.now() - timedelta(hours=1), minutes_ago=100)
    note("signed-in", visibility=Visibility.SIGNED_IN, minutes_ago=50)
    note("students", visibility=Visibility.PROGRAM_MEMBERS)
    note("accra", centre=centres[0], minutes_ago=10)
    note("kumasi", centre=centres[1])
    rows = client.get("/v1/announcements", **auth).json()["items"]
    assert [a["slug"] for a in rows] == ["pinned", "accra", "signed-in", "expired-pin", "old"]
    assert rows[0]["pinned"] and not rows[3]["pinned"] and rows[3]["pinned_until"] is None
    assert rows[1]["centre"]["name"] == "Accra" and rows[2]["audience"] == "members"

    student(account)
    chips = {chip: [a["slug"] for a in client.get("/v1/announcements", {"audience": chip}, **auth).json()["items"]]
             for chip in ("everyone", "members", "students", "centre")}
    assert chips == {"everyone": ["pinned", "expired-pin", "old"], "members": ["signed-in"], "students": ["students"],
                     "centre": ["accra"]}
    assert [a["slug"] for a in client.get("/v1/announcements", {"pinned": True}, **auth).json()["items"]] == ["pinned"]
    page = client.get("/v1/announcements", {"limit": 2}, **auth).json()
    assert (page["count"], page["next_offset"]) == (6, 2)


def test_the_home_feed_keeps_centre_announcements_to_their_centre(client, ama, centres):
    account, auth = ama
    note("accra", centre=centres[0])
    note("open")
    assert [a["slug"] for a in client.get("/v1/content/announcements", **auth).json()] == ["open"]
    in_centre(account.person, centres[0])
    assert len(client.get("/v1/content/announcements", **auth).json()) == 2


def test_one_announcement_is_found_only_by_those_it_is_for(client, ama, centres):
    _, auth = ama
    kumasi = note("kumasi", centre=centres[1])
    assert client.get(f"/v1/announcements/{kumasi.id}", **auth).status_code == 404
    draft = note("draft", status="DRAFT")
    assert client.get(f"/v1/announcements/{draft.id}").status_code == 404
    item = note("open")
    assert client.get(f"/v1/announcements/{item.id}").json()["title"] == "Open"


def test_read_dots_clear_one_at_a_time_or_all_at_once(client, ama, centres):
    _, auth = ama
    first, second = note("first"), note("second")
    hidden = note("kumasi", centre=centres[1])
    assert [a["is_read"] for a in client.get("/v1/announcements", **auth).json()["items"]] == [False, False]
    assert client.post(f"/v1/announcements/{first.id}/read", **auth).status_code == 204
    assert client.get(f"/v1/announcements/{first.id}", **auth).json()["is_read"] is True
    assert client.post(f"/v1/announcements/{hidden.id}/read", **auth).status_code == 404
    assert client.post("/v1/announcements/read-all", **auth).json() == {"marked": 1}
    assert client.get(f"/v1/announcements/{second.id}", **auth).json()["is_read"] is True
    assert client.post("/v1/announcements/read-all").status_code == 401


def test_the_summary_falls_back_to_the_start_of_the_text(client):
    note("long", summary="", body="word " * 60)
    (a,) = client.get("/v1/announcements").json()["items"]
    assert a["summary"].endswith("…") and len(a["summary"]) <= 141


# --- Sending (staff) ----------------------------------------------------------------------


def test_staff_pin_and_send_an_announcement_once(client, ama, staff, centres, outbox,
                                                django_capture_on_commit_callbacks):
    account, auth = ama
    in_centre(account.person, centres[0])
    client.post("/v1/devices", {"token": "ama-phone", "platform": "android"}, **JSON, **auth)
    media = staff("MEDIA_OPERATIONS")
    item = note("retreat", visibility=Visibility.SIGNED_IN)
    r = client.post(f"{STAFF}/announcement-settings", {"content_item_id": str(item.id),
                                                       "centre_id": str(centres[0].id), "pinned": True}, **JSON, **h(media))
    assert r.status_code == 201, r.content
    assert client.post(f"{STAFF}/announcements/{item.id}/send", **h(staff("SECRETARY"))).status_code == 403

    with django_capture_on_commit_callbacks(execute=True):
        r = client.post(f"{STAFF}/announcements/{item.id}/send", **h(media))
    assert r.status_code == 200 and r.json()["reached"] == 1
    (n,) = Notification.objects.filter(account=account)
    assert n.data == {"type": "announcement", "id": str(item.id), "route": f"/announcements/{item.id}"}
    (sent,) = outbox
    assert (sent.tokens, sent.title, sent.data["type"]) == (["ama-phone"], "Retreat", "announcement")
    assert client.post(f"{STAFF}/announcements/{item.id}/send", **h(media)).status_code == 409
    assert AuditLog.objects.filter(action="announcement.send").count() == 1

    draft = note("draft", status="DRAFT")
    assert client.post(f"{STAFF}/announcements/{draft.id}/send", **h(media)).status_code == 409
    teaching = make_item("a-teaching")
    r = client.post(f"{STAFF}/announcement-settings", {"content_item_id": str(teaching.id)}, **JSON, **h(media))
    assert r.status_code == 422


def test_an_announcement_for_everyone_goes_to_every_phone_that_wants_it(client, ama, staff, outbox,
                                                                       django_capture_on_commit_callbacks):
    account, auth = ama
    client.post("/v1/devices", {"token": "guest-phone", "platform": "IOS"}, **JSON)
    client.post("/v1/devices", {"token": "ama-phone", "platform": "ANDROID"}, **JSON, **auth)
    item = note("for-all")
    with django_capture_on_commit_callbacks(execute=True):
        client.post(f"{STAFF}/announcements/{item.id}/send", **h(staff("ADMIN")))
    assert sorted(outbox[0].tokens) == ["ama-phone", "guest-phone"]
    assert not Notification.objects.exists()  # no inbox entries for everyone

    client.patch("/v1/notifications/preferences", {"announcements": False}, **JSON, **auth)
    other = note("another")
    with django_capture_on_commit_callbacks(execute=True):
        client.post(f"{STAFF}/announcements/{other.id}/send", **h(staff("ADMIN")))
    assert outbox[1].tokens == ["guest-phone"]


def test_students_only_reach_students(client, ama, staff, django_capture_on_commit_callbacks):
    account, auth = ama
    item = note("students", visibility=Visibility.PROGRAM_MEMBERS)
    client.post(f"{STAFF}/announcements/{item.id}/send", **h(staff("ADMIN")))
    assert not Notification.objects.filter(account=account).exists()
    student(account)
    AnnouncementSetting.objects.filter(content_item=item).update(sent_at=None)
    client.post(f"{STAFF}/announcements/{item.id}/send", **h(staff("ADMIN")))
    assert Notification.objects.filter(account=account).count() == 1


# --- The inbox and preferences -----------------------------------------------------------


def test_the_inbox_reads_marks_undoes_and_deletes(client, ama):
    account, auth = ama
    first = deliver(account, "One", "", notification_data("message"))
    second = deliver(account, "Two", "Body", notification_data("event_reminder", event_id="abc"))
    other = deliver(Account.objects.create_account(person=account.person.__class__.objects.create(
        given_name="Kofi")), "Not mine", "", notification_data("message"))

    page = client.get("/v1/notifications", **auth).json()
    assert [n["title"] for n in page["items"]] == ["Two", "One"] and page["count"] == 2
    assert page["items"][0]["data"]["route"] == "/activities/abc"
    assert client.get("/v1/notifications/unread-count", **auth).json() == {"unread_count": 2}
    assert client.post(f"/v1/notifications/{first.id}/read", **auth).json() == {"updated": 1}
    assert client.get(f"/v1/notifications/{first.id}", **auth).json()["is_read"] is True
    assert client.get(f"/v1/notifications/{other.id}", **auth).status_code == 404

    r = client.post("/v1/notifications/read-all", **auth).json()
    assert r == {"marked": 1, "ids": [str(second.id)]}
    undo = client.post("/v1/notifications/mark-unread", {"ids": r["ids"] + [str(other.id)]}, **JSON, **auth)
    assert undo.json() == {"updated": 1}
    assert [n["title"] for n in client.get("/v1/notifications", {"unread": True}, **auth).json()["items"]] == ["Two"]
    assert client.delete(f"/v1/notifications/{second.id}", **auth).status_code == 204
    assert client.delete(f"/v1/notifications/{other.id}", **auth).status_code == 404
    assert client.get("/v1/notifications").status_code == 401


def test_preferences_start_with_the_defaults_and_change_one_at_a_time(client, ama, outbox,
                                                                       django_capture_on_commit_callbacks):
    account, auth = ama
    p = client.get("/v1/notifications/preferences", **auth).json()
    assert (p["announcements"], p["daily_inspiration"], p["quiet_start"], p["quiet_end"]) == (True, False, "22:00", "06:00")
    p = client.patch("/v1/notifications/preferences", {"reminders": False, "quiet_start": "21:30"}, **JSON, **auth).json()
    assert (p["reminders"], p["replies"], p["quiet_start"]) == (False, True, "21:30")
    assert client.patch("/v1/notifications/preferences", {"quiet_end": "25:00"}, **JSON, **auth).status_code == 422

    client.post("/v1/devices", {"token": "phone", "platform": "android"}, **JSON, **auth)
    with django_capture_on_commit_callbacks(execute=True):
        deliver(account, "Soon", "", notification_data("event_reminder", event_id="x"))
        deliver(account, "News", "", notification_data("message"))
    assert [p.title for p in outbox] == ["News"]  # the inbox keeps both
    assert Notification.objects.filter(account=account).count() == 2


# --- Devices --------------------------------------------------------------------------------


def test_a_new_token_from_the_same_install_replaces_the_old_one(client, ama, staff):
    account, auth = ama
    body = {"token": "old", "platform": "android", "registration_key": "install-1", "app_version": "1.0.0",
            "locale": "en-GB-with-a-very-long-tail"}
    assert client.post("/v1/devices", body, **JSON).json() == {"registered": True}
    assert PushDevice.objects.get(token="old").account is None
    client.post("/v1/devices", {**body, "token": "new"}, **JSON, **auth)
    assert list(PushDevice.objects.filter(is_active=True).values_list("token", "account")) == [("new", account.id)]
    assert len(PushDevice.objects.get(token="new").locale) == 16
    assert client.post("/v1/devices", {**body, "platform": "web"}, **JSON).status_code == 422

    rows = client.get(f"{STAFF}/people/{account.person_id}/devices", **h(staff("SECRETARY"))).json()
    assert [(r["platform"], r["is_active"]) for r in rows] == [("ANDROID", True)]  # the guest row was retired
    assert "token" not in rows[0]

    assert client.post("/v1/devices/unregister", {"registration_key": "install-1"}, **JSON).status_code == 204
    assert not PushDevice.objects.filter(is_active=True).exists()


# --- Saved things ------------------------------------------------------------------------------


def _course(slug="foundations", program=Program.INNER_SPACE):
    return Course.objects.create(program=Program.objects.get(code=program), slug=slug, title=slug.title(),
                                 type="MAIN", status="PUBLISHED")


def _practice(slug="breath", course=None):
    p = Practice.objects.create(slug=slug, title=slug.title(), summary="Sit still.", instructions="SECRET STEPS",
                                status="PUBLISHED")
    if course:
        lesson = Lesson.objects.create(course=course, slug="l1", title="L1", position=1, status="PUBLISHED")
        LessonPractice.objects.create(lesson=lesson, practice=p)
    return p


def test_save_anything_and_list_it_newest_first(client, ama):
    _, auth = ama
    locked = make_item("members-only", visibility=Visibility.PROGRAM_MEMBERS)
    event = make_event("retreat")
    course = _course()
    practice = _practice(course=course)
    inspiration = Inspiration.objects.create(date=timezone.localdate(), quote="Be still.", status="PUBLISHED")

    for kind, ident in [("teaching", locked.id), ("event", "retreat"), ("course", course.id),
                        ("practice", "breath"), ("inspiration", inspiration.slug)]:
        r = client.put(f"/v1/saved/{kind}/{ident}", **auth)
        assert r.status_code == 200 and r.json()["saved"] is True, (kind, r.content)
    client.put(f"/v1/saved/event/{event.id}", **auth)  # twice is fine

    body = client.get("/v1/saved", **auth).json()
    assert body["counts"] == {"teaching": 1, "inspiration": 1, "event": 1, "course": 1, "practice": 1,
                              "track": 0, "playlist": 0}
    assert [e["kind"] for e in body["items"]] == ["inspiration", "practice", "course", "event", "teaching"]
    by_kind = {e["kind"]: e for e in body["items"]}
    assert by_kind["teaching"]["item"]["locked"] is True
    assert by_kind["course"]["course"]["locked"] is True and by_kind["practice"]["practice"]["locked"] is True
    assert by_kind["event"]["event"]["slug"] == "retreat"
    raw = client.get("/v1/saved", **auth).content.decode()
    assert "The full text of" not in raw and "SECRET STEPS" not in raw and "yt-members-only" not in raw

    assert [e["kind"] for e in client.get("/v1/saved", {"kind": "event"}, **auth).json()["items"]] == ["event"]
    assert client.get(f"/v1/events/{event.id}/mine", **auth).json() == {"saved": True, "reminder": False}
    assert client.delete("/v1/saved/event/retreat", **auth).json()["saved"] is False
    assert client.put("/v1/saved/event/nope", **auth).status_code == 404
    assert client.put("/v1/saved/replay/1", **auth).status_code == 422
    assert client.put("/v1/saved/track/nope", **auth).status_code == 404

    course.status = "ARCHIVED"
    course.save()
    assert client.get("/v1/saved", **auth).json()["counts"]["course"] == 0  # taken down: left out


# --- Event reminders ------------------------------------------------------------------------


def test_reminders_go_once_shortly_before_the_event(client, ama, outbox, django_capture_on_commit_callbacks):
    account, auth = ama
    client.post("/v1/devices", {"token": "phone", "platform": "ios"}, **JSON, **auth)
    soon = make_event("soon", days=0)
    soon.starts_at = timezone.now() + timedelta(minutes=20)
    soon.save()
    later = make_event("later", days=3)
    assert client.put("/v1/events/soon/reminder", **auth).json() == {"saved": False, "reminder": True}
    client.put(f"/v1/events/{later.id}/reminder", **auth)
    assert [r["title"] for r in client.get("/v1/reminders", **auth).json()] == ["Soon", "Later"]

    with django_capture_on_commit_callbacks(execute=True):
        call_command("send_event_reminders", stdout=open("/dev/null", "w"))
        call_command("send_event_reminders", stdout=open("/dev/null", "w"))
    (n,) = Notification.objects.filter(account=account)
    assert (n.title, n.data["type"], n.data["event_id"]) == ("Soon", "event_reminder", str(soon.id))
    assert [p.title for p in outbox] == ["Soon"]

    assert client.delete("/v1/events/later/reminder", **auth).json()["reminder"] is False
    cancelled = make_event("cancelled", status="CANCELLED")
    assert client.put(f"/v1/events/{cancelled.slug}/reminder", **auth).status_code == 409


# --- Search ------------------------------------------------------------------------------------


def test_search_finds_every_kind_and_never_leaks_locked_text(client, centres):
    make_item("stillness-talk")
    make_item("stillness-secret", visibility=Visibility.PROGRAM_MEMBERS)
    _course("stillness-course")
    _practice("stillness-breath", course=Course.objects.get(slug="stillness-course"))
    make_event("stillness-retreat")
    centres[0].description = "Stillness every Sunday"
    centres[0].save()
    note("stillness-news", summary="Stillness day")
    note("stillness-members", visibility=Visibility.SIGNED_IN)

    body = client.get("/v1/search", {"q": "stillness"}).json()
    kinds = [(r["kind"], r["slug"], r["locked"]) for r in body["results"]]
    assert ("video", "stillness-secret", True) in kinds and ("video", "stillness-talk", False) in kinds
    assert ("course", "stillness-course", True) in kinds and ("practice", "stillness-breath", True) in kinds
    assert ("event", "stillness-retreat", False) in kinds and ("centre", "accra", False) in kinds
    assert ("announcement", "stillness-news", False) in kinds
    assert all(r["slug"] != "stillness-members" for r in body["results"])  # a guest cannot see it
    raw = client.get("/v1/search", {"q": "stillness"}).content.decode()
    assert "The full text of" not in raw and "SECRET STEPS" not in raw and "yt-stillness" not in raw

    only = client.get("/v1/search", {"q": "stillness", "kind": "events"}).json()["results"]
    assert [r["kind"] for r in only] == ["event"]
    assert client.get("/v1/search", {"q": "s"}).json()["total"] == 0
    assert client.get("/v1/search", {"kind": "centres"}).json()["total"] == 2  # browse a category

    client.get("/v1/search", {"q": "Peace"})
    client.get("/v1/search", {"q": "peace"})
    assert client.get("/v1/search/popular").json()["results"] == ["stillness", "peace"]  # 3 and 2 times


def test_preferences_rows_are_made_once(client, ama):
    account, auth = ama
    client.get("/v1/notifications/preferences", **auth)
    client.get("/v1/notifications/preferences", **auth)
    assert NotificationPreference.objects.filter(account=account).count() == 1
