"""Live streams and online sessions as the app uses them, and their staff side."""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.content.models import Event, EventRsvp, Visibility
from apps.content.tests.factories import make_event
from apps.identity.models import Account
from apps.live.models import ChatMessage, OnlineSession, SessionAttendance, SessionQuestion
from apps.media.models import MediaAsset
from apps.memberships.models import Program
from apps.staff.models import AuditLog

from .test_signup_and_me import sign_up
from .test_staff import URL as STAFF, h, staff  # noqa: F401 (fixture)

pytestmark = pytest.mark.django_db
JSON = {"content_type": "application/json"}
STREAM_URL = "https://stream.example/secret-live.m3u8"
REPLAY_KEY = "replays/secret-replay.mp4"


def member(client, sms_outbox, email="ama@example.com", name="Ama"):
    token = sign_up(client, sms_outbox, email=email, given_name=name, family_name="Mensah")
    return Account.objects.get(person__contact_points__value=email), {"HTTP_AUTHORIZATION": f"Bearer {token}"}


@pytest.fixture
def ama(client, sms_outbox):
    return member(client, sms_outbox)


@pytest.fixture
def kofi(client, sms_outbox):
    return member(client, sms_outbox, "kofi@example.com", "Kofi")


def stream(slug="evening-meditation", *, minutes=-10, length=60, visibility=Visibility.PUBLIC, replay=False, **online):
    """A stream that started `-minutes` ago (negative: in the past)."""
    starts = timezone.now() + timedelta(minutes=minutes)
    event = make_event(slug, format=Event.Format.ONLINE)
    Event.objects.filter(pk=event.pk).update(starts_at=starts, ends_at=starts + timedelta(minutes=length))
    event.refresh_from_db()
    asset = None
    if replay:
        asset = MediaAsset.objects.create(kind=MediaAsset.Kind.VIDEO, provider=MediaAsset.Provider.R2,
                                          storage_key=REPLAY_KEY, is_private=True, duration_sec=3600)
    OnlineSession.objects.create(
        event=event, streams_in_app=True, playback_url=STREAM_URL, category="Meditation", host_name="Dr. Jan",
        visibility=visibility, visibility_program=Program.objects.get(code=Program.INNER_SPACE)
        if visibility == Visibility.PROGRAM_MEMBERS else None, replay=asset,
        replay_status=OnlineSession.ReplayStatus.AVAILABLE if replay else OnlineSession.ReplayStatus.NONE,
        replay_chapters=[{"at": 600, "title": "Breath"}, {"at": 60, "title": "Welcome"}, {"at": 9999, "title": "x"}],
        **online,
    )
    return event


def meeting(slug="study-circle", *, minutes=5, kind=OnlineSession.Kind.QA, **online):
    event = make_event(slug, format=Event.Format.ONLINE, online_url="https://us02web.zoom.us/j/123")
    starts = timezone.now() + timedelta(minutes=minutes)
    Event.objects.filter(pk=event.pk).update(starts_at=starts, ends_at=starts + timedelta(hours=1))
    event.refresh_from_db()
    OnlineSession.objects.create(event=event, kind=kind, questions_enabled=True, meeting_id="123 456",
                                 meeting_passcode="peace", **online)
    return event


# --- Streams ----------------------------------------------------------------------------------


def test_hub_lists_streams_without_their_addresses(client):
    stream("on-now")
    stream("later", minutes=600)
    stream("last-week", minutes=-7 * 24 * 60, replay=True)
    r = client.get("/v1/live")
    hub = r.json()
    assert [c["slug"] for c in hub["live_now"]] == ["on-now"]
    assert [c["slug"] for c in hub["upcoming"]] == ["later"]
    assert [c["slug"] for c in hub["replays"]] == ["last-week"]
    assert hub["replays"][0]["replay"]["chapters_count"] == 2
    assert "secret" not in r.content.decode()
    page = client.get("/v1/live/upcoming", {"category": "Meditation"}).json()
    assert page["categories"] == ["Meditation"] and len(page["results"]) == 1


def test_the_player_gets_the_stream_only_inside_the_window(client):
    early = stream("tomorrow", minutes=24 * 60)
    r = client.get(f"/v1/live/{early.slug}")
    assert r.json()["status"] == "SCHEDULED" and r.json()["stream"] is None and STREAM_URL not in r.content.decode()
    soon = stream("soon", minutes=10)
    detail = client.get(f"/v1/live/{soon.id}").json()
    assert detail["status"] == "STARTING_SOON" and detail["stream"]["playback_url"] == STREAM_URL
    assert detail["share_url"].endswith("/live/soon")


def test_members_only_streams_never_leak_to_others(client, ama):
    event = stream("inner", visibility=Visibility.PROGRAM_MEMBERS)
    for headers in ({}, ama[1]):
        r = client.get(f"/v1/live/{event.slug}", **headers)
        assert r.status_code == 200 and r.json()["stream"] is None and not r.json()["access"]["allowed"]
        assert STREAM_URL not in r.content.decode()
    assert client.get(f"/v1/live/{event.slug}").json()["access"]["sign_in_required"]
    assert client.get(f"/v1/live/{event.slug}/chat", **ama[1]).status_code == 403


def test_replays_play_once_ready_with_chapters_and_progress(client, ama):
    event = stream("replayed", minutes=-180, replay=True)
    r = client.get(f"/v1/live/{event.slug}", **ama[1])
    replay = r.json()["replay_detail"]
    assert r.json()["status"] == "REPLAY_AVAILABLE" and "secret-replay" in replay["url"]
    assert [c["title"] for c in replay["chapters"]] == ["Welcome", "Breath"]
    r = client.put(f"/v1/live/{event.slug}/replay-progress", {"position_sec": 99999, "completed": False}, **JSON, **ama[1])
    assert r.json()["position_sec"] == 3600  # never past the end
    assert client.get("/v1/live/replays", **ama[1]).json()["results"][0]["replay"]["position_sec"] == 3600

    hidden = stream("unchecked", minutes=-180, replay=True, replay_published=False)
    r = client.get(f"/v1/live/{hidden.slug}", **ama[1])
    assert r.json()["status"] == "ENDED" and r.json()["replay_detail"]["url"] is None


def test_viewers_reactions_and_saves(client, ama):
    event = stream()
    assert client.post(f"/v1/live/{event.slug}/viewers", {"key": "phone-1"}, **JSON).json() == {"viewer_count": 1}
    assert client.post(f"/v1/live/{event.slug}/viewers", {"key": "phone-2"}, **JSON, **ama[1]).json()["viewer_count"] == 2
    assert client.delete(f"/v1/live/{event.slug}/viewers?key=phone-1").json()["viewer_count"] == 1
    assert client.get(f"/v1/live/{event.slug}").json()["joined_count"] == 2

    assert client.post(f"/v1/live/{event.slug}/reactions", {"kind": "THANKS"}, **JSON).status_code == 401
    r = client.post(f"/v1/live/{event.slug}/reactions", {"kind": "THANKS"}, **JSON, **ama[1])
    assert r.status_code == 201 and r.json()["counts"] == {"APPRECIATE": 0, "THANKS": 1, "INSIGHT": 0}
    assert client.post(f"/v1/live/{event.slug}/reactions", {"kind": "INSIGHT"}, **JSON, **ama[1]).status_code == 429

    assert client.put(f"/v1/live/{event.slug}/saved", **ama[1]).status_code == 204
    assert client.get(f"/v1/live/{event.slug}", **ama[1]).json()["saved"] is True
    client.delete(f"/v1/live/{event.slug}/saved", **ama[1])
    assert client.get(f"/v1/live/{event.slug}", **ama[1]).json()["saved"] is False


# --- Chat ------------------------------------------------------------------------------------


def test_chat_posting_paging_reporting_and_blocking(client, ama, kofi):
    event = stream()
    url = f"/v1/live/{event.slug}/chat"
    assert client.post(url, {"text": "Hello"}, **JSON).status_code == 401
    r = client.post(url, {"text": "<b>Hello</b> all"}, **JSON, **ama[1])
    assert r.status_code == 201 and r.json()["text"] == "Hello all" and r.json()["mine"]
    assert r.json()["display_name"] == "Ama" and r.json()["role"] == "PARTICIPANT"
    r = client.post(url, {"text": "again"}, **JSON, **ama[1])
    assert r.status_code == 429 and r.json()["code"] == "slow_mode" and r.json()["retry_after"] >= 1
    first = ChatMessage.objects.get()
    ChatMessage.objects.filter(pk=first.pk).update(created_at=timezone.now() - timedelta(minutes=1))
    kofi_message = client.post(url, {"text": "Peace"}, **JSON, **kofi[1]).json()

    page = client.get(url).json()  # guests may read
    assert [m["text"] for m in page["results"]] == ["Hello all", "Peace"]
    assert page["results"][0]["author_key"] and "person" not in str(page)
    assert [m["text"] for m in client.get(url, {"after": str(first.id)}).json()["results"]] == ["Peace"]

    assert client.post(f"{url}/{kofi_message['id']}/report", **ama[1]).status_code == 204
    assert client.post(f"{url}/{kofi_message['id']}/report", **ama[1]).status_code == 204  # once counts once
    assert client.post(f"{url}/{kofi_message['id']}/block", **ama[1]).status_code == 204
    assert [m["text"] for m in client.get(url, **ama[1]).json()["results"]] == ["Hello all"]
    assert client.post(f"{url}/{first.id}/block", **ama[1]).status_code == 400  # not yourself


def test_staff_moderate_chat_audited(client, ama, kofi, staff):
    event = stream()
    url = f"/v1/live/{event.slug}/chat"
    message = client.post(url, {"text": "Buy my stuff"}, **JSON, **kofi[1]).json()
    client.post(f"{url}/{message['id']}/report", **ama[1])
    media = staff("MEDIA_OPERATIONS")
    assert client.get(f"{STAFF}/chat-reports", **h(staff("SECRETARY"))).status_code == 403
    reports = client.get(f"{STAFF}/chat-reports", **h(media)).json()
    assert reports["total"] == 1 and reports["items"][0]["person_name"] == "Kofi Mensah"

    r = client.post(f"{STAFF}/chat-messages/{message['id']}/moderate", {"action": "HIDE"}, **JSON, **h(media))
    assert r.json()["hidden_at"] and r.json()["open_reports"] == 0
    shown = client.get(url).json()["results"][0]
    assert shown["hidden"] and shown["text"] == ""
    assert AuditLog.objects.filter(action="chat_message.hide").count() == 1

    person_id = Account.objects.get(person__contact_points__value="kofi@example.com").person_id
    r = client.post(f"{STAFF}/events/{event.id}/mutes", {"person_id": str(person_id)}, **JSON, **h(media))
    assert r.status_code == 201
    r = client.post(url, {"text": "Still here"}, **JSON, **kofi[1])
    assert r.status_code == 403 and r.json()["code"] == "muted"
    assert client.get(f"/v1/live/{event.slug}", **kofi[1]).json()["chat"]["muted"] is True
    assert client.delete(f"{STAFF}/events/{event.id}/mutes/{person_id}", **h(media)).status_code == 204
    assert AuditLog.objects.filter(action__in=["chat_mute.create", "chat_mute.delete"]).count() == 2


# --- Sessions ---------------------------------------------------------------------------------


def test_sessions_list_and_rsvp(client, ama):
    event = meeting()
    make_event("in-person")  # not a session
    rows = client.get("/v1/sessions").json()
    assert [s["slug"] for s in rows] == ["study-circle"]
    assert rows[0]["platform"] == {"key": "zoom", "label": "Zoom"} and rows[0]["kind"] == "QA"
    assert "zoom.us/j" not in str(rows) and "peace" not in str(rows)
    assert client.get("/v1/sessions", {"kind": "STUDY_CIRCLE"}).json() == []

    r = client.put(f"/v1/sessions/{event.slug}/rsvp", {"status": "INTERESTED"}, **JSON, **ama[1])
    assert r.json()["rsvp"] == {"status": "INTERESTED", "going_count": 0, "interested_count": 1}
    assert EventRsvp.objects.get().status == "INTERESTED"
    r = client.delete(f"/v1/sessions/{event.slug}/rsvp", **ama[1])
    assert r.json()["rsvp"]["status"] is None


def test_joining_gives_the_link_only_inside_the_window(client, ama):
    later = meeting("later", minutes=120)
    r = client.post(f"/v1/sessions/{later.slug}/join", {}, **JSON, **ama[1])
    assert r.status_code == 403 and r.json()["code"] == "NOT_OPEN_YET" and "zoom" not in r.content.decode()
    soon = meeting("soon", minutes=5)
    assert client.post(f"/v1/sessions/{soon.slug}/join", {}, **JSON).json()["code"] == "SIGN_IN"
    r = client.post(f"/v1/sessions/{soon.slug}/join", {"opening": True}, **JSON, **ama[1])
    assert r.json()["url"] == "https://us02web.zoom.us/j/123" and r.json()["passcode"] == "peace"
    assert SessionAttendance.objects.get().opened_at is not None
    in_app = stream("in-app", minutes=5)
    r = client.post(f"/v1/sessions/{in_app.slug}/join", {}, **JSON, **ama[1])
    assert r.json()["in_app"] is True and r.json()["url"] is None


def test_attendance_self_answer_and_the_host_list_wins(client, ama, staff):
    event = meeting(minutes=-90)
    r = client.put(f"/v1/sessions/{event.slug}/attendance", {"attended": True, "feedback": "HELPFUL"}, **JSON, **ama[1])
    assert r.json()["attended"] is True and r.json()["source"] == "SELF"
    media = staff("MEDIA_OPERATIONS")
    rows = client.get(f"{STAFF}/events/{event.id}/attendance", **h(media)).json()
    r = client.put(f"{STAFF}/events/{event.id}/attendance/{rows[0]['person_id']}", {"attended": False}, **JSON, **h(media))
    assert r.json()["attended"] is False and r.json()["source"] == "HOST"
    detail = client.get(f"/v1/sessions/{event.slug}", **ama[1]).json()
    assert detail["attendance"]["attended"] is False and detail["attendance"]["source"] == "HOST"
    assert AuditLog.objects.filter(action="session_attendance.mark").exists()


# --- Questions -----------------------------------------------------------------------------------


def test_questions_review_queue_votes_and_answers(client, ama, kofi, staff):
    event = meeting()
    url = f"/v1/sessions/{event.slug}/questions"
    r = client.post(url, {"text": "How do I start?", "topic": "MEDITATION", "is_anonymous": True}, **JSON, **ama[1])
    assert r.status_code == 201 and r.json()["status"] == "PENDING" and r.json()["author_name"] == "Ama M."
    qid = r.json()["id"]
    assert client.post(url, {"text": "how do i start?"}, **JSON, **ama[1]).json()["code"] == "duplicate"
    assert client.get(url, **kofi[1]).json()["results"] == []  # in review: only the asker sees it
    assert client.patch(f"/v1/questions/{qid}", {"text": "How do I begin?"}, **JSON, **ama[1]).json()["text"] == "How do I begin?"

    media = staff("MEDIA_OPERATIONS")
    queue = client.get(f"{STAFF}/events/{event.id}/questions", **h(media)).json()
    assert queue["items"][0]["person_name"] == "Ama Mensah"  # staff see anonymous askers
    client.post(f"{STAFF}/questions/{qid}/decide", {"action": "APPROVE"}, **JSON, **h(media))
    assert client.patch(f"/v1/questions/{qid}", {"text": "x"}, **JSON, **ama[1]).json()["code"] == "not_pending"

    seen = client.get(url, **kofi[1]).json()["results"][0]
    assert seen["author_name"] == "" and seen["queue_position"] == 1
    assert client.put(f"/v1/questions/{qid}/vote", **ama[1]).status_code == 400  # not your own
    assert client.put(f"/v1/questions/{qid}/vote", **kofi[1]).json() == {"upvoted": True, "upvotes": 1}
    assert [q["id"] for q in client.get("/v1/questions/upvoted", **kofi[1]).json()] == [qid]
    assert client.delete(f"/v1/questions/{qid}/vote", **kofi[1]).json() == {"upvoted": False, "upvotes": 0}

    client.post(f"{STAFF}/questions/{qid}/decide", {"action": "ANSWERING_NOW"}, **JSON, **h(media))
    assert client.get(url, **kofi[1]).json()["answering_now"]["id"] == qid
    client.post(f"{STAFF}/questions/{qid}/decide", {"action": "ANSWERED", "answer_at_sec": 300}, **JSON, **h(media))
    assert [q["id"] for q in client.get(url, {"sort": "ANSWERED"}, **kofi[1]).json()["results"]] == [qid]
    assert client.get(f"/v1/questions/mine", **ama[1]).json()[0]["status"] == "ANSWERED"
    assert AuditLog.objects.filter(target_type="session_question").count() == 3

    other = client.post(url, {"text": "Off topic"}, **JSON, **kofi[1]).json()
    client.post(f"{STAFF}/questions/{other['id']}/decide", {"action": "HIDE", "hidden_reason": "OFF_TOPIC",
                                                              "hidden_note": "Ask at the centre"}, **JSON, **h(media))
    mine = client.get(f"/v1/questions/{other['id']}", **kofi[1]).json()
    assert mine["status"] == "HIDDEN" and mine["hidden_reason"] == "OFF_TOPIC"
    assert client.get(f"/v1/questions/{other['id']}", **ama[1]).status_code == 404
    assert client.delete(f"/v1/questions/{other['id']}", **kofi[1]).status_code == 409


def test_recording_chapters_come_from_answered_questions(client, ama):
    event = meeting(minutes=-120, recording_url="https://recordings.example/abc")
    SessionQuestion.objects.create(event=event, person=ama[0].person, text="Why breathe?",
                                   status=SessionQuestion.Status.ANSWERED, answer_at_sec=120)
    r = client.get(f"/v1/sessions/{event.slug}/recording", **ama[1]).json()
    assert r["kind"] == "EXTERNAL" and r["url"] == "https://recordings.example/abc"
    assert [(c["at_sec"], c["mine"]) for c in r["chapters"]] == [(120, True)]
    assert client.get(f"/v1/sessions/{meeting('none').slug}/recording").status_code == 404


def test_staff_set_up_a_stream_with_a_replay_from_our_storage(client, staff):
    event = make_event("set-up", format=Event.Format.ONLINE)
    media = staff("MEDIA_OPERATIONS")
    youtube = MediaAsset.objects.create(kind="VIDEO", provider="YOUTUBE", provider_id="abc")
    body = {"event_id": str(event.id), "streams_in_app": True, "replay_id": str(youtube.id)}
    r = client.post(f"{STAFF}/online-sessions", body, **JSON, **h(media))
    assert r.status_code == 422 and r.json()["detail"][0]["field"] == "replay"
    body["replay_id"] = None
    r = client.post(f"{STAFF}/online-sessions", body, **JSON, **h(media))
    assert r.status_code == 201 and AuditLog.objects.filter(action="online_session.create").exists()
    assert client.post(f"{STAFF}/online-sessions", body, **JSON, **h(staff("SECRETARY"))).status_code == 403
