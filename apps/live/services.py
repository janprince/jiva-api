"""
Live rules. The member API and the staff portal both go through these.

Who may watch, chat, ask and join is the session's `visibility` (as content
items): PUBLIC, SIGNED_IN, or current members of a program. An online event
without an `online_session` row is a public meeting.

Never leaked: the stream's `playback_url`, the replay file and the meeting's
link, id and passcode. Lists never carry them; `stream_for` and `join` hand
them out only to someone who may watch, inside the join window (the replay
once it is ready), and raise first otherwise.
"""

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Count, Q, QuerySet
from django.utils import timezone
from django.utils.html import strip_tags

from apps.content import services as content
from apps.content.models import Event, EventRsvp, Visibility
from apps.media.files import file_url
from apps.memberships.services import Viewer
from apps.staff.permissions import Perm, StaffAccess

from .models import (
    QUESTION_MAX_LENGTH, ChatBlock, ChatMessage, ChatMute, ChatReport, OnlineSession, QuestionVote, ReplayProgress,
    SessionAttendance, SessionQuestion, StreamReaction, StreamSave, StreamViewer,
)

JOIN_LEAD = timedelta(minutes=15)  # joining (and the stream) opens this long before the start
STARTING_SOON = timedelta(minutes=60)
DEFAULT_LENGTH = timedelta(hours=1)  # an event with no end time
VIEWER_FRESH = timedelta(minutes=2)  # a heartbeat counts this long
ATTENDANCE_DAYS = 14  # how long after the end a member may say they attended
CHAT_PAGE = 50
MIN_POST_INTERVAL = timedelta(seconds=2)
REACTION_INTERVAL = timedelta(seconds=3)
MAX_PENDING_QUESTIONS = 3  # per member per session
ONLINE = (Event.Format.ONLINE, Event.Format.HYBRID)
SHOWN = (SessionQuestion.Status.APPROVED, SessionQuestion.Status.ANSWERED)


class Locked(Exception):
    """The viewer may see the session exists but not open what it holds."""


class Refused(Exception):
    """A member action the rules do not allow now. `status` is the HTTP
    status the API answers with; `retry_after` is set for slow mode."""

    def __init__(self, message: str, status: int = 409, *, code: str = "", retry_after: int | None = None):
        super().__init__(message)
        self.status, self.code, self.retry_after = status, code, retry_after


# --- Sessions and their settings ------------------------------------------------------------


def online_events() -> QuerySet[Event]:
    """Published and cancelled online and hybrid events, with their settings."""
    return content.published_events().filter(format__in=ONLINE).select_related(
        "online", "online__host_portrait", "online__visibility_program", "online__replay", "online__campaign",
    )


def streams() -> QuerySet[Event]:
    return online_events().filter(online__streams_in_app=True)


def settings_of(event: Event) -> OnlineSession:
    """The event's session settings; defaults for an event that has none."""
    try:
        return event.online
    except OnlineSession.DoesNotExist:
        return OnlineSession(event=event)


def ends_at(event: Event) -> datetime:
    return event.ends_at or event.starts_at + DEFAULT_LENGTH


def is_cancelled(event: Event) -> bool:
    return event.status == Event.Status.CANCELLED


def locked(viewer: Viewer, s: OnlineSession) -> bool:
    if s.visibility == Visibility.PUBLIC:
        return False
    if s.visibility == Visibility.SIGNED_IN:
        return not viewer.is_signed_in
    return not viewer.can_access(s.visibility_program.code)


def is_host(viewer: Viewer) -> bool:
    """Staff who run events see anonymous askers and chat as moderators."""
    return viewer.account is not None and StaffAccess.for_account(viewer.account).has(Perm.EVENTS)


def replay_ready(s: OnlineSession, now: datetime) -> bool:
    return (s.replay_status == s.ReplayStatus.AVAILABLE and s.replay_id is not None and s.replay_published
            and (s.replay_available_until is None or s.replay_available_until > now))


def stream_status(event: Event, s: OnlineSession, now: datetime | None = None) -> str:
    """Server-authoritative state of a stream."""
    now = now or timezone.now()
    if is_cancelled(event):
        return "CANCELLED"
    if s.rescheduled_note:
        return "RESCHEDULED"
    if now < event.starts_at:
        return "STARTING_SOON" if event.starts_at - now <= STARTING_SOON else "SCHEDULED"
    if now < ends_at(event):
        return "LIVE" if s.playback_url else "UNAVAILABLE"
    if replay_ready(s, now):
        return "REPLAY_AVAILABLE"
    if s.replay_status == s.ReplayStatus.PROCESSING:
        return "REPLAY_PROCESSING"
    return "ENDED"


def chapters(s: OnlineSession) -> list[dict]:
    """The replay's chapters, cleaned: whole seconds, a title, in order."""
    rows = []
    length = s.replay.duration_sec if s.replay_id and s.replay else None
    for row in s.replay_chapters or []:
        if not isinstance(row, dict):
            continue
        try:
            at = int(row.get("at"))
        except (TypeError, ValueError):
            continue
        title = str(row.get("title") or "").strip()[:120]
        if at < 0 or not title or (length and at >= length):
            continue
        rows.append({"at_sec": at, "title": title})
    return sorted(rows, key=lambda r: r["at_sec"])


def viewer_count(event: Event, now: datetime | None = None) -> int:
    now = now or timezone.now()
    return StreamViewer.objects.filter(event=event, left_at__isnull=True, last_seen_at__gte=now - VIEWER_FRESH).count()


def joined_count(event: Event) -> int:
    return StreamViewer.objects.filter(event=event).count()


@dataclass
class Playable:
    playback_url: str = ""
    replay_url: str = ""


def stream_for(viewer: Viewer, event: Event, s: OnlineSession, now: datetime | None = None) -> Playable:
    """The only place the stream and replay addresses come from. Raises
    `Locked` for someone who may not watch; empty while nothing may play."""
    now = now or timezone.now()
    if locked(viewer, s):
        raise Locked
    if not s.streams_in_app or is_cancelled(event):
        return Playable()
    if event.starts_at - JOIN_LEAD <= now < ends_at(event) and s.playback_url:
        return Playable(playback_url=s.playback_url)
    if now >= ends_at(event) and replay_ready(s, now):
        return Playable(replay_url=file_url(s.replay) or "")
    return Playable()


def share_url(event: Event) -> str:
    return f"{settings.LIVE_URL.rstrip('/')}/{event.slug}"


def progress_for(viewer: Viewer, events) -> dict:
    if viewer.account is None or not events:
        return {}
    return {p.event_id: p for p in ReplayProgress.objects.filter(account=viewer.account, event__in=events)}


def is_saved(viewer: Viewer, event: Event) -> bool:
    return viewer.account is not None and StreamSave.objects.filter(account=viewer.account, event=event).exists()


def set_saved(viewer: Viewer, event: Event, saved: bool) -> None:
    if saved:
        StreamSave.objects.get_or_create(account=viewer.account, event=event)
    else:
        StreamSave.objects.filter(account=viewer.account, event=event).delete()


def save_progress(viewer: Viewer, event: Event, s: OnlineSession, *, position_sec: int, completed: bool) -> ReplayProgress:
    if locked(viewer, s):
        raise Locked
    length = s.replay.duration_sec if s.replay_id and s.replay else None
    position = min(position_sec, length) if length else position_sec
    row, _ = ReplayProgress.objects.update_or_create(
        account=viewer.account, event=event, defaults={"position_sec": position, "completed": completed})
    return row


# --- Viewers and reactions ------------------------------------------------------------------


def heartbeat(viewer: Viewer, event: Event, key: str) -> int:
    now = timezone.now()
    person = viewer.account.person if viewer.account else None
    StreamViewer.objects.update_or_create(event=event, key=key,
                                          defaults={"person": person, "last_seen_at": now, "left_at": None})
    return viewer_count(event, now)


def leave(event: Event, key: str) -> int:
    now = timezone.now()
    StreamViewer.objects.filter(event=event, key=key).update(left_at=now)
    return viewer_count(event, now)


def react(viewer: Viewer, event: Event, kind: str) -> dict:
    person = viewer.account.person
    now = timezone.now()
    last = StreamReaction.objects.filter(event=event, person=person).order_by("-created_at").first()
    if last is not None and now - last.created_at < REACTION_INTERVAL:
        raise Refused("Too fast.", 429)
    StreamReaction.objects.create(event=event, person=person, kind=kind)
    counts = dict(StreamReaction.objects.filter(event=event).values_list("kind").annotate(n=Count("id")))
    return {k: counts.get(k, 0) for k in StreamReaction.Kind.values}


# --- Chat -------------------------------------------------------------------------------------


def author_key(event: Event, person_id) -> str | None:
    """Stands for a message's author within one event, so a member can hide
    someone's messages without anyone's id being shown."""
    if person_id is None:
        return None
    raw = f"{settings.SECRET_KEY}:{event.id}:{person_id}".encode()
    return hashlib.sha256(raw).hexdigest()[:16]


def is_muted(event: Event, person, now: datetime | None = None) -> bool:
    now = now or timezone.now()
    return ChatMute.objects.filter(event=event, person=person).filter(Q(until__isnull=True) | Q(until__gt=now)).exists()


def chat_page(viewer: Viewer, event: Event, s: OnlineSession, after=None) -> tuple[list[ChatMessage], ChatMessage | None]:
    """Messages after a cursor (ids are time-ordered), or the latest page."""
    if not viewer.is_signed_in and not s.chat_visible_to_guests:
        raise Refused("Sign in to see the chat.", 401)
    if locked(viewer, s):
        raise Locked
    messages = ChatMessage.objects.filter(event=event)
    if viewer.account is not None:
        blocked = ChatBlock.objects.filter(person=viewer.account.person).values("blocked_id")
        messages = messages.exclude(person_id__in=blocked)
    if after is not None:
        rows = list(messages.filter(id__gt=after).order_by("id")[:CHAT_PAGE])
    else:
        rows = list(messages.order_by("-id")[:CHAT_PAGE])[::-1]
    pinned = messages.filter(pinned=True, hidden_at__isnull=True).order_by("-id").first()
    return rows, pinned


def post_message(viewer: Viewer, event: Event, s: OnlineSession, raw: str) -> ChatMessage:
    if not s.chat_enabled or is_cancelled(event):
        raise Refused("The chat is closed.", 403, code="chat_closed")
    if locked(viewer, s):
        raise Locked
    person = viewer.account.person
    now = timezone.now()
    if is_muted(event, person, now):
        raise Refused("You are muted.", 403, code="muted")
    text = strip_tags(raw or "").strip()
    if not text:
        raise Refused("The message is empty.", 400)
    if len(text) > s.max_message_length:
        raise Refused("The message is too long.", 400)
    interval = max(MIN_POST_INTERVAL, timedelta(seconds=s.slow_mode_seconds))
    last = ChatMessage.objects.filter(event=event, person=person).order_by("-id").first()
    if last is not None and now - last.created_at < interval:
        retry = int((interval - (now - last.created_at)).total_seconds())
        raise Refused("Slow mode is on.", 429, code="slow_mode", retry_after=max(1, retry))
    if last is not None and last.text == text:  # a double tap, not a second message
        raise Refused("You just sent this.", 400, code="duplicate")
    role = ChatMessage.Role.MODERATOR if is_host(viewer) else ChatMessage.Role.PARTICIPANT
    name = person.given_name or (person.name.split(" ")[0] if person.name else "") or "Member"
    return ChatMessage.objects.create(event=event, person=person, display_name=name, role=role, text=text)


def report(viewer: Viewer, message: ChatMessage) -> None:
    try:
        with transaction.atomic():
            ChatReport.objects.get_or_create(message=message, person=viewer.account.person)
    except IntegrityError:  # reported twice at once
        pass


def block_author(viewer: Viewer, message: ChatMessage) -> None:
    me = viewer.account.person
    if message.person_id is None or message.person_id == me.id:
        raise Refused("You cannot block this person.", 400)
    ChatBlock.objects.get_or_create(person=me, blocked_id=message.person_id)


# --- Sessions: RSVP, joining, attendance -------------------------------------------------------


def join_state(viewer: Viewer, event: Event, s: OnlineSession, my_rsvp: str | None,
               now: datetime | None = None) -> dict:
    """Whether the viewer may be given the link now, and if not why. Never
    carries the link itself."""
    now = now or timezone.now()
    opens, closes = event.starts_at - JOIN_LEAD, ends_at(event)
    if is_cancelled(event):
        reason = "CANCELLED"
    elif locked(viewer, s):
        reason = "SIGN_IN" if not viewer.is_signed_in else "NOT_ALLOWED"
    elif not s.streams_in_app and not viewer.is_signed_in:
        reason = "SIGN_IN"
    elif event.capacity is not None and my_rsvp != EventRsvp.Status.GOING:
        reason = "RSVP"
    elif now < opens:
        reason = "NOT_OPEN_YET"
    elif now >= closes:
        reason = "ENDED"
    elif (s.streams_in_app and not s.playback_url) or (not s.streams_in_app and not event.online_url):
        reason = "NO_LINK"
    else:
        reason = ""
    return {"opens_at": opens, "closes_at": closes, "allowed": reason == "", "reason": reason}


def join(viewer: Viewer, event: Event, s: OnlineSession, my_rsvp: str | None, *, opening: bool) -> dict:
    """The meeting's link, id and passcode, or word that it plays in the app.
    Notes when a member is handed over (for their attendance)."""
    state = join_state(viewer, event, s, my_rsvp)
    if not state["allowed"]:
        raise Refused("You cannot join now.", 403, code=state["reason"])
    if s.streams_in_app:
        return {"in_app": True, "url": None, "meeting_id": "", "passcode": ""}
    if opening and viewer.account is not None:
        record, _ = SessionAttendance.objects.get_or_create(event=event, person=viewer.account.person)
        if record.opened_at is None:
            record.opened_at = timezone.now()
            record.save(update_fields=["opened_at", "updated_at"])
    return {"in_app": False, "url": event.online_url, "meeting_id": s.meeting_id, "passcode": s.meeting_passcode}


def clear_rsvp(viewer: Viewer, event: Event) -> None:
    EventRsvp.objects.filter(event=event, person=viewer.account.person).delete()


def rsvp_counts(events) -> dict:
    counts: dict = {}
    rows = EventRsvp.objects.filter(event__in=events).values_list("event_id", "status").annotate(n=Count("id"))
    for event_id, status, n in rows:
        counts.setdefault(event_id, {})[status] = n
    return counts


def attendance(viewer: Viewer, event: Event, s: OnlineSession, now: datetime | None = None,
               record: SessionAttendance | None = None) -> dict:
    now = now or timezone.now()
    empty = {"attended": None, "source": "", "can_confirm": False, "opened_at": None, "feedback": ""}
    if viewer.account is None:
        return empty
    person = viewer.account.person
    if s.streams_in_app:  # the app knows who watched
        watched = StreamViewer.objects.filter(event=event, person=person).exists()
        return {**empty, "attended": True if watched else None, "source": "STREAM" if watched else ""}
    record = record or SessionAttendance.objects.filter(event=event, person=person).first()
    can_confirm = (not locked(viewer, s) and not is_cancelled(event)
                   and event.starts_at - JOIN_LEAD <= now < ends_at(event) + timedelta(days=ATTENDANCE_DAYS))
    return {
        "attended": record.attended if record else None, "source": record.source if record else "",
        "can_confirm": can_confirm, "opened_at": record.opened_at if record else None,
        "feedback": record.feedback if record else "",
    }


def confirm_attendance(viewer: Viewer, event: Event, s: OnlineSession, data: dict) -> dict:
    now = timezone.now()
    if not attendance(viewer, event, s, now)["can_confirm"]:
        raise Refused("Attendance cannot be confirmed for this session now.", 409)
    record, _ = SessionAttendance.objects.get_or_create(event=event, person=viewer.account.person)
    if data.get("attended") is not None:
        record.self_confirmed, record.self_confirmed_at = data["attended"], now
    if data.get("feedback") is not None:
        record.feedback = data["feedback"]
    for name in ("opened_at", "returned_at"):  # only what the server did not note itself
        if data.get(name) and getattr(record, name) is None:
            setattr(record, name, data[name])
    record.full_clean()
    record.save()
    return attendance(viewer, event, s, now, record)


def recording_state(viewer: Viewer, event: Event, s: OnlineSession, now: datetime | None = None) -> dict:
    now = now or timezone.now()
    allowed = not locked(viewer, s)
    if s.streams_in_app:
        ready = now >= ends_at(event) and replay_ready(s, now)
        return {"available": ready and allowed, "kind": "REPLAY", "locked": ready and not allowed,
                "duration_sec": s.replay.duration_sec if s.replay_id and s.replay else None}
    ready = bool(s.recording_url) and now >= ends_at(event)
    return {"available": ready and allowed, "kind": "EXTERNAL" if s.recording_url else "",
            "locked": ready and not allowed, "duration_sec": s.recording_duration_sec}


# --- Questions ---------------------------------------------------------------------------------


def questions_open(event: Event, s: OnlineSession, now: datetime | None = None) -> bool:
    now = now or timezone.now()
    return s.questions_enabled and not is_cancelled(event) and now < ends_at(event)


def with_votes(qs: QuerySet) -> QuerySet:
    return qs.select_related("person", "merged_into", "event").annotate(upvote_count=Count("votes", distinct=True))


def visible_questions(viewer: Viewer, event: Event) -> QuerySet[SessionQuestion]:
    """Approved and answered questions, plus the viewer's own in any state."""
    visible = Q(status__in=SHOWN)
    if viewer.account is not None:
        visible |= Q(person=viewer.account.person)
    return with_votes(SessionQuestion.objects.filter(event=event).filter(visible))


def queue_order(event: Event) -> list:
    """Approved, unanswered question ids, the one being answered then the most upvoted first."""
    return list(SessionQuestion.objects.filter(event=event, status=SessionQuestion.Status.APPROVED)
                .annotate(n=Count("votes")).order_by("-answering_now", "-n", "created_at").values_list("id", flat=True))


def question_summary(event: Event, s: OnlineSession, now: datetime | None = None) -> dict:
    rows = SessionQuestion.objects.filter(event=event, status__in=SHOWN)
    top = (rows.filter(status=SessionQuestion.Status.APPROVED).annotate(n=Count("votes"))
           .order_by("-n", "created_at").first())
    return {"enabled": s.questions_enabled, "open": questions_open(event, s, now), "count": rows.count(),
            "answered_count": rows.filter(status=SessionQuestion.Status.ANSWERED).count(),
            "top": {"id": top.id, "text": top.text} if top else None}


def voted_ids(viewer: Viewer, questions) -> set:
    if viewer.account is None:
        return set()
    return set(QuestionVote.objects.filter(person=viewer.account.person, question__in=questions)
               .values_list("question_id", flat=True))


def clean_question(raw: str) -> str:
    text = strip_tags(raw or "").strip()
    if not text:
        raise Refused("The question is empty.", 400)
    if len(text) > QUESTION_MAX_LENGTH:
        raise Refused("The question is too long.", 400)
    return text


def ask(viewer: Viewer, event: Event, s: OnlineSession, *, text: str, topic: str, anonymous: bool) -> SessionQuestion:
    if locked(viewer, s):
        raise Locked
    if not questions_open(event, s):
        raise Refused("Questions are closed.", 409, code="closed")
    text = clean_question(text)
    person = viewer.account.person
    mine = SessionQuestion.objects.filter(event=event, person=person)
    if mine.filter(text__iexact=text).exists():
        raise Refused("You already asked this.", 400, code="duplicate")
    if mine.filter(status=SessionQuestion.Status.PENDING).count() >= MAX_PENDING_QUESTIONS:
        raise Refused("Please wait for your questions to be reviewed.", 429, code="too_many")
    q = SessionQuestion(event=event, person=person, text=text, topic=topic, is_anonymous=anonymous)
    q.full_clean()
    q.save()
    return q


def own_pending(viewer: Viewer, q: SessionQuestion) -> SessionQuestion:
    if q.person_id != viewer.account.person_id:
        raise Refused("Question not found.", 404)
    if q.status != SessionQuestion.Status.PENDING:
        raise Refused("Only a question still in review can change.", 409, code="not_pending")
    return q


def may_see_question(viewer: Viewer, q: SessionQuestion) -> bool:
    if viewer.account is not None and q.person_id == viewer.account.person_id:
        return True
    return q.is_shown and not locked(viewer, settings_of(q.event))


@transaction.atomic
def set_vote(viewer: Viewer, q: SessionQuestion, up: bool) -> int:
    person = viewer.account.person
    if up:
        if q.person_id == person.id:
            raise Refused("You cannot upvote your own question.", 400)
        if q.status != SessionQuestion.Status.APPROVED:
            raise Refused("This question is no longer in the queue.", 409)
        QuestionVote.objects.get_or_create(question=q, person=person)
    else:
        QuestionVote.objects.filter(question=q, person=person).delete()
    return QuestionVote.objects.filter(question=q).count()


def short_name(person) -> str:
    """"Kwame O.": the first name and the last name's initial."""
    first = person.given_name or (person.name.split(" ")[0] if person.name else "")
    last = person.family_name
    if not first:
        return "Member"
    return f"{first} {last[0]}." if last else first
