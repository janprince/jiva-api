"""
Live streams and online sessions (apps/live): the Live hub, upcoming streams,
replays, the player, chat, reactions, viewers; sessions with RSVP, joining,
attendance, recordings, and questions with votes.

Streams and sessions are online events (`/v1/events`), found by id or slug.
Lists never carry a stream address, a replay file or a meeting link; the
player (`GET /live/{event}`) and `POST /sessions/{event}/join` give them only
to someone who may watch, inside the join window.
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from django.db.models import Count, F, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Field, Query, Router, Schema, Status
from ninja.errors import HttpError

from apps.content import services as content
from apps.content.models import Event, EventRsvp
from apps.content.services import RsvpRefused
from apps.live import services
from apps.live.models import ChatMessage, OnlineSession, SessionQuestion, StreamReaction
from apps.live.services import Locked, Refused
from apps.memberships.services import Viewer

from .content import _event_lookup, _image
from .security import bearer_auth, optional_bearer_auth, signed_in_account

live_router = Router(tags=["live"], auth=optional_bearer_auth)
sessions_router = Router(tags=["sessions"], auth=optional_bearer_auth)
questions_router = Router(tags=["sessions"], auth=optional_bearer_auth)

LOCKED_MESSAGE = "Sign in or join the program to watch this."
HUB_UPCOMING, HUB_REPLAYS, UPCOMING_LIMIT, REPLAY_PAGE, SESSION_LIMIT = 5, 6, 50, 20, 50


def _viewer(request) -> Viewer:
    return Viewer.of(signed_in_account(request))


def _refused(e: Refused):
    body = {"detail": str(e)}
    if e.code:
        body["code"] = e.code
    if e.retry_after is not None:
        body["retry_after"] = e.retry_after
    return Status(e.status, body)


def _event(identifier: str, qs=None) -> Event:
    return get_object_or_404(qs if qs is not None else services.online_events(), **_event_lookup(identifier))


def _stream(identifier: str) -> Event:
    return _event(identifier, services.streams())


# --- Schemas ----------------------------------------------------------------------------


class ErrorOut(Schema):
    detail: str
    code: str | None = None
    retry_after: int | None = None


class AccessOut(Schema):
    allowed: bool
    visibility: str = Field(description="PUBLIC, SIGNED_IN or PROGRAM_MEMBERS.")
    program: str | None = Field(description="The program whose members may watch, for PROGRAM_MEMBERS.")
    sign_in_required: bool


class CardReplayOut(Schema):
    duration_sec: int | None
    chapters_count: int
    position_sec: int
    completed: bool


class StreamCardOut(Schema):
    id: UUID
    slug: str
    title: str
    status: str = Field(description="SCHEDULED, STARTING_SOON, LIVE, UNAVAILABLE, ENDED, REPLAY_PROCESSING, "
                                    "REPLAY_AVAILABLE, CANCELLED or RESCHEDULED.")
    starts_at: datetime
    ends_at: datetime
    cover_image: str | None
    category: str
    host_name: str
    access: AccessOut
    viewer_count: int | None = Field(description="Only while live, when the host shows it.")
    replay: CardReplayOut | None


class HubOut(Schema):
    live_now: list[StreamCardOut]
    upcoming: list[StreamCardOut]
    replays: list[StreamCardOut]


class StreamPageOut(Schema):
    results: list[StreamCardOut]
    categories: list[str]
    next_page: int | None = None


class HostOut(Schema):
    name: str
    role: str
    portrait: str | None


class StreamOut(Schema):
    playback_url: str
    playback_type: str
    dvr_enabled: bool
    low_latency: bool
    captions_url: str


class ChapterOut(Schema):
    at_sec: int
    title: str


class ReplayOut(Schema):
    status: str = Field(description="NONE, PROCESSING or AVAILABLE.")
    url: str | None = Field(description="Plays directly; only once it is ready and the viewer may watch.")
    duration_sec: int | None
    thumbnail: str | None
    captions_url: str
    available_until: datetime | None
    chapters: list[ChapterOut]
    position_sec: int
    completed: bool


class ChatSettingsOut(Schema):
    enabled: bool
    visible_to_guests: bool
    slow_mode_seconds: int
    max_message_length: int
    muted: bool


class QuestionsFlagOut(Schema):
    enabled: bool
    open: bool


class CampaignRefOut(Schema):
    slug: str
    title: str


class GivingOut(Schema):
    enabled: bool
    campaign: CampaignRefOut | None


class StreamDetailOut(StreamCardOut):
    summary: str
    body: str
    language: str
    location: str
    viewer_count_visible: bool
    joined_count: int
    host: HostOut | None
    stream: StreamOut | None = Field(description="Only inside the join window, for those who may watch.")
    replay_detail: ReplayOut | None
    chat: ChatSettingsOut
    questions: QuestionsFlagOut
    giving: GivingOut
    saved: bool
    sharing_allowed: bool
    share_url: str = Field(description="The stream's website page; never the stream itself.")
    rescheduled_note: str
    updated_at: datetime


# --- Builders -------------------------------------------------------------------------------


def _access(viewer: Viewer, s: OnlineSession) -> AccessOut:
    locked = services.locked(viewer, s)
    return AccessOut(allowed=not locked, visibility=s.visibility,
                     program=s.visibility_program.code if s.visibility_program_id else None,
                     sign_in_required=locked and not viewer.is_signed_in)


def _card(viewer: Viewer, event: Event, now, progress: dict) -> dict:
    s = services.settings_of(event)
    status = services.stream_status(event, s, now)
    replay = None
    if status == "REPLAY_AVAILABLE":
        p = progress.get(event.id)
        replay = CardReplayOut(duration_sec=s.replay.duration_sec, chapters_count=len(services.chapters(s)),
                               position_sec=p.position_sec if p else 0, completed=bool(p and p.completed))
    return dict(
        id=event.id, slug=event.slug, title=event.title, status=status, starts_at=event.starts_at,
        ends_at=services.ends_at(event), cover_image=_image(event.cover), category=s.category, host_name=s.host_name,
        access=_access(viewer, s), replay=replay,
        viewer_count=services.viewer_count(event, now) if status == "LIVE" and s.viewer_count_visible else None,
    )


def _cards(viewer: Viewer, events, now) -> list[dict]:
    progress = services.progress_for(viewer, events)
    return [_card(viewer, e, now, progress) for e in events]


def _categories(events) -> list[str]:
    seen = []
    for e in events:
        name = services.settings_of(e).category
        if name and name not in seen:
            seen.append(name)
    return seen


def _replays(now) -> list[Event]:
    events = services.streams().filter(online__replay_status=OnlineSession.ReplayStatus.AVAILABLE,
                                       online__replay_published=True, online__replay__isnull=False)
    return [e for e in events.order_by("-starts_at") if services.stream_status(e, e.online, now) == "REPLAY_AVAILABLE"]


# --- The Live hub, upcoming streams, replays --------------------------------------------------------


@live_router.get("", response=HubOut, summary="The Live hub: on now, next, recent replays")
def hub(request):
    viewer, now = _viewer(request), timezone.now()
    running = services.streams().filter(starts_at__lte=now).exclude(status=Event.Status.CANCELLED).order_by("starts_at")
    live_now = [e for e in running.filter(starts_at__gte=now - services.DEFAULT_LENGTH * 24)
                if services.stream_status(e, e.online, now) == "LIVE"]
    upcoming = list(services.streams().filter(starts_at__gt=now).exclude(status=Event.Status.CANCELLED)
                    .order_by("starts_at")[:HUB_UPCOMING])
    return HubOut(live_now=_cards(viewer, live_now, now), upcoming=_cards(viewer, upcoming, now),
                  replays=_cards(viewer, _replays(now)[:HUB_REPLAYS], now))


@live_router.get("/upcoming", response=StreamPageOut, summary="Upcoming streams, soonest first")
def upcoming_streams(request, category: str = ""):
    viewer, now = _viewer(request), timezone.now()
    events = list(services.streams().filter(starts_at__gt=now).exclude(status=Event.Status.CANCELLED)
                  .order_by("starts_at")[:UPCOMING_LIMIT * 2])
    categories = _categories(events)
    if category:
        events = [e for e in events if e.online.category == category]
    return StreamPageOut(results=_cards(viewer, events[:UPCOMING_LIMIT], now), categories=categories)


@live_router.get("/replays", response=StreamPageOut, summary="Replays, newest first",
                 description="Replays the viewer cannot open are listed with `access.allowed: false`.")
def replay_library(request, category: str = "", page: int = Query(1, ge=1)):
    viewer, now = _viewer(request), timezone.now()
    events = _replays(now)
    categories = _categories(events)
    if category:
        events = [e for e in events if e.online.category == category]
    start = (page - 1) * REPLAY_PAGE
    return StreamPageOut(results=_cards(viewer, events[start:start + REPLAY_PAGE], now), categories=categories,
                         next_page=page + 1 if start + REPLAY_PAGE < len(events) else None)


# --- The player ----------------------------------------------------------------------------------


@live_router.get("/{identifier}", response=StreamDetailOut, summary="A stream: everything the player needs",
                 description="By id or slug. `stream` and `replay_detail.url` only for those who may watch, "
                             "inside the join window or once the replay is ready.")
def stream_detail(request, identifier: str):
    viewer, now = _viewer(request), timezone.now()
    event = _stream(identifier)
    s = event.online
    status = services.stream_status(event, s, now)
    try:
        playable = services.stream_for(viewer, event, s, now)
    except Locked:
        playable = services.Playable()
    progress = services.progress_for(viewer, [event]).get(event.id)
    replay = None
    if s.replay_id or s.replay_status != OnlineSession.ReplayStatus.NONE:
        replay = ReplayOut(
            status=s.replay_status, url=playable.replay_url or None,
            duration_sec=s.replay.duration_sec if s.replay_id else None,
            thumbnail=_image(s.replay) or _image(event.cover), captions_url=s.captions_url,
            available_until=s.replay_available_until, chapters=services.chapters(s),
            position_sec=progress.position_sec if progress else 0, completed=bool(progress and progress.completed),
        )
    person = viewer.account.person if viewer.account else None
    campaign = s.campaign if s.campaign_id and s.campaign.status == s.campaign.Status.ACTIVE else None
    return dict(
        _card(viewer, event, now, {event.id: progress} if progress else {}),
        summary=event.summary, body=event.body, language=s.language, location=event.location,
        viewer_count_visible=s.viewer_count_visible,
        joined_count=0 if status in ("SCHEDULED", "STARTING_SOON") else services.joined_count(event),
        host=HostOut(name=s.host_name, role=s.host_role, portrait=_image(s.host_portrait)) if s.host_name else None,
        stream=StreamOut(playback_url=playable.playback_url, playback_type=s.playback_type,
                         dvr_enabled=s.dvr_enabled, low_latency=s.low_latency,
                         captions_url=s.captions_url) if playable.playback_url else None,
        replay_detail=replay,
        chat=ChatSettingsOut(enabled=s.chat_enabled, visible_to_guests=s.chat_visible_to_guests,
                             slow_mode_seconds=s.slow_mode_seconds, max_message_length=s.max_message_length,
                             muted=person is not None and services.is_muted(event, person, now)),
        questions=QuestionsFlagOut(enabled=s.questions_enabled, open=services.questions_open(event, s, now)),
        giving=GivingOut(enabled=s.giving_enabled and not services.is_cancelled(event),
                         campaign=CampaignRefOut(slug=campaign.slug, title=campaign.title) if campaign else None),
        saved=services.is_saved(viewer, event), sharing_allowed=s.sharing_allowed,
        share_url=services.share_url(event), rescheduled_note=s.rescheduled_note, updated_at=s.updated_at,
    )


class ViewerIn(Schema):
    key: str = Field(..., min_length=1, max_length=64, description="A random key the device keeps while playing.")


class ViewerCountOut(Schema):
    viewer_count: int


@live_router.post("/{identifier}/viewers", response=ViewerCountOut, summary="Playing: count me as watching",
                  description="Send when playback starts and about every minute while it plays; not on opening the page.")
def viewer_heartbeat(request, identifier: str, body: ViewerIn):
    return ViewerCountOut(viewer_count=services.heartbeat(_viewer(request), _stream(identifier), body.key))


@live_router.delete("/{identifier}/viewers", response=ViewerCountOut, summary="Stopped playing")
def viewer_left(request, identifier: str, key: str = Query(..., max_length=64)):
    return ViewerCountOut(viewer_count=services.leave(_stream(identifier), key))


class ChatMessageOut(Schema):
    id: UUID
    display_name: str
    role: str = Field(description="PARTICIPANT, HOST or MODERATOR.")
    text: str = Field(description="Empty once a moderator hid it (`hidden`).")
    hidden: bool
    pinned: bool
    mine: bool
    author_key: str | None = Field(description="Stands for the author within this event, to hide their messages "
                                               "after blocking them.")
    created_at: datetime


class ChatPageOut(Schema):
    enabled: bool
    results: list[ChatMessageOut]
    pinned: ChatMessageOut | None


def _message(event: Event, m: ChatMessage, viewer: Viewer) -> ChatMessageOut:
    hidden = m.hidden_at is not None
    return ChatMessageOut(
        id=m.id, display_name=m.display_name, role=m.role, text="" if hidden else m.text, hidden=hidden,
        pinned=m.pinned, created_at=m.created_at, author_key=services.author_key(event, m.person_id),
        mine=viewer.account is not None and m.person_id == viewer.account.person_id,
    )


@live_router.get("/{identifier}/chat", response={200: ChatPageOut, 401: ErrorOut, 403: ErrorOut},
                 summary="Chat messages", description="The latest page, or with `after` (a message id) the ones since. "
                                                      "Poll every few seconds while the player is open.")
def read_chat(request, identifier: str, after: UUID | None = None):
    viewer, event = _viewer(request), _stream(identifier)
    s = event.online
    if not s.chat_enabled:
        return ChatPageOut(enabled=False, results=[], pinned=None)
    try:
        rows, pinned = services.chat_page(viewer, event, s, after)
    except Refused as e:
        return _refused(e)
    except Locked:
        raise HttpError(403, LOCKED_MESSAGE) from None
    return ChatPageOut(enabled=True, results=[_message(event, m, viewer) for m in rows],
                       pinned=_message(event, pinned, viewer) if pinned else None)


class ChatIn(Schema):
    text: str = Field(..., max_length=2000)


@live_router.post("/{identifier}/chat", response={201: ChatMessageOut, 400: ErrorOut, 403: ErrorOut, 429: ErrorOut},
                  auth=bearer_auth, summary="Send a chat message",
                  description="429 with `retry_after` (seconds) in slow mode; 403 with `code` muted or chat_closed.")
def send_chat(request, identifier: str, body: ChatIn):
    viewer, event = _viewer(request), _stream(identifier)
    try:
        message = services.post_message(viewer, event, event.online, body.text)
    except Refused as e:
        return _refused(e)
    except Locked:
        raise HttpError(403, LOCKED_MESSAGE) from None
    return Status(201, _message(event, message, viewer))


def _chat_message(identifier: str, message_id: UUID) -> tuple[Event, ChatMessage]:
    event = _stream(identifier)
    return event, get_object_or_404(ChatMessage, id=message_id, event=event)


@live_router.post("/{identifier}/chat/{message_id}/report", response={204: None}, auth=bearer_auth,
                  summary="Report a message to the moderators")
def report_message(request, identifier: str, message_id: UUID):
    _, message = _chat_message(identifier, message_id)
    services.report(_viewer(request), message)
    return Status(204, None)


@live_router.post("/{identifier}/chat/{message_id}/block", response={204: None, 400: ErrorOut}, auth=bearer_auth,
                  summary="Hide this message's author from my chat, in every stream")
def block_author(request, identifier: str, message_id: UUID):
    _, message = _chat_message(identifier, message_id)
    try:
        services.block_author(_viewer(request), message)
    except Refused as e:
        return _refused(e)
    return Status(204, None)


class ReactionIn(Schema):
    kind: StreamReaction.Kind


class ReactionsOut(Schema):
    counts: dict[str, int]


@live_router.post("/{identifier}/reactions", response={201: ReactionsOut, 429: ErrorOut}, auth=bearer_auth,
                  summary="React (appreciate, thanks, insight)", description="At most one every 3 seconds.")
def react(request, identifier: str, body: ReactionIn):
    try:
        counts = services.react(_viewer(request), _stream(identifier), body.kind)
    except Refused as e:
        return _refused(e)
    return Status(201, ReactionsOut(counts=counts))


@live_router.put("/{identifier}/saved", response={204: None}, auth=bearer_auth, summary="Save a stream or replay")
def save_stream(request, identifier: str):
    services.set_saved(_viewer(request), _stream(identifier), True)
    return Status(204, None)


@live_router.delete("/{identifier}/saved", response={204: None}, auth=bearer_auth, summary="Unsave a stream")
def unsave_stream(request, identifier: str):
    services.set_saved(_viewer(request), _stream(identifier), False)
    return Status(204, None)


class ReplayProgressIn(Schema):
    position_sec: int = Field(ge=0)
    completed: bool = False


class ReplayProgressOut(Schema):
    position_sec: int
    completed: bool


@live_router.put("/{identifier}/replay-progress", response=ReplayProgressOut, auth=bearer_auth,
                 summary="Where I stopped in a replay")
def save_replay_progress(request, identifier: str, body: ReplayProgressIn):
    event = _stream(identifier)
    try:
        row = services.save_progress(_viewer(request), event, event.online, position_sec=body.position_sec,
                                     completed=body.completed)
    except Locked:
        raise HttpError(403, LOCKED_MESSAGE) from None
    return ReplayProgressOut(position_sec=row.position_sec, completed=row.completed)


# --- Sessions ----------------------------------------------------------------------------------------


class JoinStateOut(Schema):
    opens_at: datetime
    closes_at: datetime
    allowed: bool
    reason: str = Field(description="Why not now: SIGN_IN, NOT_ALLOWED, RSVP, NOT_OPEN_YET, ENDED, CANCELLED, "
                                    "NO_LINK; empty when allowed.")


class RsvpStateOut(Schema):
    status: str | None = Field(description="GOING, INTERESTED or NOT_GOING; null when not answered.")
    going_count: int
    interested_count: int


class PlatformOut(Schema):
    key: str = Field(description="jcf_live, zoom, meet, jitsi, teams, whereby or other.")
    label: str


class TopQuestionOut(Schema):
    id: UUID
    text: str


class QuestionSummaryOut(Schema):
    enabled: bool
    open: bool
    count: int
    answered_count: int
    top: TopQuestionOut | None


class AttendanceOut(Schema):
    attended: bool | None
    source: str = Field(description="SELF, HOST (the host's list wins), STREAM, or empty.")
    can_confirm: bool
    opened_at: datetime | None
    feedback: str


class RecordingStateOut(Schema):
    available: bool
    kind: str = Field(description="REPLAY (plays in the app's replay player) or EXTERNAL; empty when none.")
    locked: bool
    duration_sec: int | None


class LiveSessionOut(Schema):
    id: UUID
    slug: str
    title: str
    kind: str = Field(description="QA, MEETING or STUDY_CIRCLE.")
    starts_at: datetime
    ends_at: datetime
    cover_image: str | None
    in_app: bool = Field(description="Streams in the app (JCF Live) rather than an outside meeting.")
    platform: PlatformOut
    cancelled: bool
    ended: bool
    questions_enabled: bool
    questions_open: bool
    question_count: int
    rsvp: RsvpStateOut
    access: AccessOut
    join: JoinStateOut


class SessionDetailOut(LiveSessionOut):
    summary: str
    body: str
    language: str
    host: HostOut | None
    questions: QuestionSummaryOut
    attendance: AttendanceOut
    recording: RecordingStateOut
    live_status: str = Field(description="The stream's status for an in-app session; empty otherwise.")
    rescheduled_note: str


KNOWN_PLATFORMS = [
    (("zoom.us", "zoom.com", "zoomgov.com"), "zoom", "Zoom"),
    (("meet.google.com",), "meet", "Google Meet"),
    (("meet.jit.si", "8x8.vc", "jitsi"), "jitsi", "Jitsi Meet"),
    (("teams.microsoft.com", "teams.live.com"), "teams", "Microsoft Teams"),
    (("whereby.com",), "whereby", "Whereby"),
]


def _platform(event: Event, s: OnlineSession) -> PlatformOut:
    """Named from the link's host, so the app can say "Open Zoom?" without
    the link itself being sent."""
    from urllib.parse import urlsplit

    if s.streams_in_app:
        return PlatformOut(key="jcf_live", label="JCF Live")
    host = (urlsplit(event.online_url or "").hostname or "").lower().removeprefix("www.")
    for hosts, key, label in KNOWN_PLATFORMS:
        if any(host == h or host.endswith("." + h) or h in host.split(".") for h in hosts):
            return PlatformOut(key=key, label=label)
    return PlatformOut(key="other", label=s.platform_name or host)


def _session(viewer: Viewer, event: Event, now, *, mine: str | None, counts: dict, question_count: int) -> dict:
    s = services.settings_of(event)
    return dict(
        id=event.id, slug=event.slug, title=event.title, kind=s.kind, starts_at=event.starts_at,
        ends_at=services.ends_at(event), cover_image=_image(event.cover), in_app=s.streams_in_app,
        platform=_platform(event, s), cancelled=services.is_cancelled(event), ended=now >= services.ends_at(event),
        questions_enabled=s.questions_enabled, questions_open=services.questions_open(event, s, now),
        question_count=question_count,
        rsvp=RsvpStateOut(status=mine, going_count=counts.get(EventRsvp.Status.GOING, 0),
                          interested_count=counts.get(EventRsvp.Status.INTERESTED, 0)),
        access=_access(viewer, s), join=services.join_state(viewer, event, s, mine, now),
    )


def _session_detail(viewer: Viewer, event: Event) -> dict:
    now = timezone.now()
    s = services.settings_of(event)
    mine = content.rsvps_for(viewer, [event]).get(event.id)
    summary = services.question_summary(event, s, now)
    return dict(
        _session(viewer, event, now, mine=mine, counts=services.rsvp_counts([event]).get(event.id, {}),
                 question_count=summary["count"]),
        summary=event.summary, body=event.body, language=s.language,
        host=HostOut(name=s.host_name, role=s.host_role, portrait=_image(s.host_portrait)) if s.host_name else None,
        questions=summary, attendance=services.attendance(viewer, event, s, now),
        recording=services.recording_state(viewer, event, s, now),
        live_status=services.stream_status(event, s, now) if s.streams_in_app else "",
        rescheduled_note=s.rescheduled_note,
    )


@sessions_router.get("", response=list[LiveSessionOut], summary="Online sessions",
                     description="Upcoming (and still running) soonest first, or past most recent first.")
def list_sessions(request, when: Literal["upcoming", "past"] = "upcoming",
                  kind: Literal["QA", "MEETING", "STUDY_CIRCLE"] | None = None):
    viewer, now = _viewer(request), timezone.now()
    shown = (SessionQuestion.objects.filter(event=OuterRef("pk"), status__in=services.SHOWN).order_by()
             .values("event").annotate(n=Count("id")).values("n"))
    events = services.online_events().annotate(
        ends=Coalesce(F("ends_at"), F("starts_at") + services.DEFAULT_LENGTH),
        shown_questions=Coalesce(Subquery(shown), 0),
    )
    events = events.filter(ends__lte=now).order_by("-starts_at") if when == "past" else \
        events.filter(ends__gt=now).order_by("starts_at")
    if kind == "MEETING":
        events = events.filter(Q(online__isnull=True) | Q(online__kind=kind))
    elif kind:
        events = events.filter(online__kind=kind)
    events = list(events[:SESSION_LIMIT])
    mine, counts = content.rsvps_for(viewer, events), services.rsvp_counts(events)
    return [_session(viewer, e, now, mine=mine.get(e.id), counts=counts.get(e.id, {}),
                     question_count=e.shown_questions) for e in events]


@sessions_router.get("/{identifier}", response=SessionDetailOut, summary="An online session", description="By id or slug.")
def session_detail(request, identifier: str):
    return _session_detail(_viewer(request), _event(identifier))


class SessionRsvpIn(Schema):
    status: EventRsvp.Status


@sessions_router.put("/{identifier}/rsvp", response={200: SessionDetailOut, 403: ErrorOut, 409: ErrorOut},
                     auth=bearer_auth, summary="Will you attend?",
                     description="The same answer as the event's (`PUT /v1/events/{id}/rsvp`).")
def session_rsvp(request, identifier: str, body: SessionRsvpIn):
    viewer, event = _viewer(request), _event(identifier)
    if services.locked(viewer, services.settings_of(event)):
        raise HttpError(403, LOCKED_MESSAGE)
    if timezone.now() >= services.ends_at(event):
        return Status(409, {"detail": "This session is over."})
    try:
        content.rsvp(viewer, event, body.status)
    except RsvpRefused as e:
        return Status(409, {"detail": str(e)})
    return _session_detail(viewer, _event(identifier))


@sessions_router.delete("/{identifier}/rsvp", response=SessionDetailOut, auth=bearer_auth, summary="Clear my answer")
def clear_session_rsvp(request, identifier: str):
    viewer, event = _viewer(request), _event(identifier)
    services.clear_rsvp(viewer, event)
    return _session_detail(viewer, _event(identifier))


class LiveJoinIn(Schema):
    opening: bool = Field(False, description="True when the app hands the member over to the meeting now.")


class LiveJoinOut(Schema):
    in_app: bool = Field(description="Plays in the app: open the player (`GET /v1/live/{id}`).")
    event_id: UUID
    url: str | None
    platform: PlatformOut
    meeting_id: str
    passcode: str


@sessions_router.post("/{identifier}/join", response={200: LiveJoinOut, 403: ErrorOut}, summary="The meeting link",
                      description="Only for someone who may attend, inside the join window (15 minutes before "
                                  "the start until the end). 403 with `code` set to the reason otherwise.")
def join_session(request, identifier: str, body: LiveJoinIn):
    viewer, event = _viewer(request), _event(identifier)
    s = services.settings_of(event)
    try:
        ticket = services.join(viewer, event, s, content.rsvps_for(viewer, [event]).get(event.id), opening=body.opening)
    except Refused as e:
        return _refused(e)
    return LiveJoinOut(event_id=event.id, platform=_platform(event, s), **ticket)


class AttendanceIn(Schema):
    attended: bool | None = None
    feedback: Literal["HELPFUL", "VERY_HELPFUL", "HARD_TO_FOLLOW", ""] | None = None
    opened_at: datetime | None = None
    returned_at: datetime | None = None


@sessions_router.put("/{identifier}/attendance", response={200: AttendanceOut, 409: ErrorOut}, auth=bearer_auth,
                     summary="Did you attend?", description="The member's own answer; a host's mark stays the record.")
def confirm_attendance(request, identifier: str, body: AttendanceIn):
    event = _event(identifier)
    try:
        return services.confirm_attendance(_viewer(request), event, services.settings_of(event),
                                           body.model_dump(exclude_unset=True))
    except Refused as e:
        return _refused(e)


class RecordingChapterOut(Schema):
    question_id: UUID
    at_sec: int
    text: str
    upvoted: bool
    mine: bool


class RecordingOut(Schema):
    session: LiveSessionOut
    kind: str = Field(description="REPLAY plays through the stream's player (`GET /v1/live/{id}`); EXTERNAL opens `url`.")
    url: str | None
    duration_sec: int | None
    answered_count: int
    chapters: list[RecordingChapterOut] = Field(description="Each answered question with its time in the recording.")


@sessions_router.get("/{identifier}/recording", response={200: RecordingOut, 403: ErrorOut, 404: ErrorOut},
                     summary="The recording and its chapters")
def session_recording(request, identifier: str):
    viewer, event = _viewer(request), _event(identifier)
    s, now = services.settings_of(event), timezone.now()
    state = services.recording_state(viewer, event, s, now)
    if state["locked"]:
        raise HttpError(403, LOCKED_MESSAGE)
    if not state["available"]:
        return Status(404, {"detail": "No recording yet."})
    answered = list(SessionQuestion.objects.filter(event=event, status=SessionQuestion.Status.ANSWERED)
                    .order_by("answer_at_sec"))
    voted = services.voted_ids(viewer, answered)
    me = viewer.account.person_id if viewer.account else None
    mine = content.rsvps_for(viewer, [event]).get(event.id)
    return RecordingOut(
        session=_session(viewer, event, now, mine=mine, counts=services.rsvp_counts([event]).get(event.id, {}),
                         question_count=services.question_summary(event, s, now)["count"]),
        kind=state["kind"], url=s.recording_url if state["kind"] == "EXTERNAL" else None,
        duration_sec=state["duration_sec"], answered_count=len(answered),
        chapters=[RecordingChapterOut(question_id=q.id, at_sec=q.answer_at_sec, text=q.text, upvoted=q.id in voted,
                                      mine=q.person_id == me) for q in answered if q.answer_at_sec is not None],
    )


# --- Questions ---------------------------------------------------------------------------------------


class MergedIntoOut(Schema):
    id: UUID
    text: str
    answer_at_sec: int | None
    answered: bool


class QuestionSessionOut(Schema):
    id: UUID
    title: str
    starts_at: datetime
    kind: str


class QuestionOut(Schema):
    id: UUID
    session_id: UUID
    text: str
    topic: str = Field(description="MEDITATION, DAILY_LIFE, PATH, OTHER or empty.")
    is_anonymous: bool
    author_name: str = Field(description="Empty when the asker stays anonymous (hosts and the asker still see it).")
    mine: bool
    status: str = Field(description="PENDING (in review), APPROVED (in the queue), ANSWERED or HIDDEN.")
    upvotes: int
    upvoted: bool
    answering_now: bool
    created_at: datetime
    approved_at: datetime | None
    answered_at: datetime | None
    answer_text: str
    answer_at_sec: int | None
    queue_position: int | None
    hidden_reason: str = Field(description="To the asker only: MERGED, NOT_REACHED, OFF_TOPIC, OTHER.")
    hidden_note: str
    merged_into: MergedIntoOut | None
    session: QuestionSessionOut | None


class QuestionsPageOut(Schema):
    session_id: UUID
    open: bool
    count: int
    answered_count: int
    answering_now: QuestionOut | None
    results: list[QuestionOut]


def _question(q: SessionQuestion, viewer: Viewer, *, host: bool, voted: set, queue: list | None,
              with_session: bool = False) -> QuestionOut:
    mine = viewer.account is not None and q.person_id == viewer.account.person_id
    upvotes = getattr(q, "upvote_count", None)
    position = None
    if queue is not None and q.status == SessionQuestion.Status.APPROVED and q.id in queue:
        position = queue.index(q.id) + 1
    merged = q.merged_into if mine and q.merged_into_id else None
    return QuestionOut(
        id=q.id, session_id=q.event_id, text=q.text, topic=q.topic, is_anonymous=q.is_anonymous,
        author_name=services.short_name(q.person) if (mine or host or not q.is_anonymous) else "",
        mine=mine, status=q.status, upvotes=upvotes if upvotes is not None else q.votes.count(),
        upvoted=q.id in voted, answering_now=q.answering_now, created_at=q.created_at, approved_at=q.approved_at,
        answered_at=q.answered_at, answer_text=q.answer_text, answer_at_sec=q.answer_at_sec, queue_position=position,
        hidden_reason=q.hidden_reason if mine else "", hidden_note=q.hidden_note if mine else "",
        merged_into=MergedIntoOut(id=merged.id, text=merged.text, answer_at_sec=merged.answer_at_sec,
                                  answered=merged.status == SessionQuestion.Status.ANSWERED) if merged else None,
        session=QuestionSessionOut(id=q.event.id, title=q.event.title, starts_at=q.event.starts_at,
                                   kind=services.settings_of(q.event).kind) if with_session else None,
    )


@sessions_router.get("/{identifier}/questions", response=QuestionsPageOut, summary="A session's questions",
                     description="TOP (most upvoted first) or NEW lists the queue; ANSWERED the answered ones. "
                                 "Your own questions show in any state. Poll while the session runs.")
def session_questions(request, identifier: str, sort: Literal["TOP", "NEW", "ANSWERED"] = "TOP"):
    viewer, event = _viewer(request), _event(identifier)
    s = services.settings_of(event)
    if services.locked(viewer, s):
        raise HttpError(403, LOCKED_MESSAGE)
    qs = services.visible_questions(viewer, event)
    answering = qs.filter(answering_now=True, status=SessionQuestion.Status.APPROVED).first()
    if sort == "ANSWERED":
        qs = qs.filter(status=SessionQuestion.Status.ANSWERED).order_by("-answered_at")
    else:
        qs = (qs.exclude(status__in=[SessionQuestion.Status.ANSWERED, SessionQuestion.Status.HIDDEN])
              .exclude(answering_now=True, status=SessionQuestion.Status.APPROVED))
        qs = qs.order_by("-created_at") if sort == "NEW" else qs.order_by("-upvote_count", "created_at")
    rows = list(qs[:200])
    host = services.is_host(viewer)
    voted = services.voted_ids(viewer, rows + ([answering] if answering else []))
    queue = services.queue_order(event)
    summary = services.question_summary(event, s)
    return QuestionsPageOut(
        session_id=event.id, open=summary["open"], count=summary["count"], answered_count=summary["answered_count"],
        answering_now=_question(answering, viewer, host=host, voted=voted, queue=queue) if answering else None,
        results=[_question(q, viewer, host=host, voted=voted, queue=queue) for q in rows],
    )


class QuestionIn(Schema):
    text: str = Field(..., max_length=2000)
    topic: Literal["MEDITATION", "DAILY_LIFE", "PATH", "OTHER", ""] = ""
    is_anonymous: bool = False


class QuestionPatch(Schema):
    text: str | None = Field(None, max_length=2000)
    topic: Literal["MEDITATION", "DAILY_LIFE", "PATH", "OTHER", ""] | None = None
    is_anonymous: bool | None = None


@sessions_router.post("/{identifier}/questions", response={201: QuestionOut, 400: ErrorOut, 409: ErrorOut, 429: ErrorOut},
                      auth=bearer_auth, summary="Ask a question",
                      description="It waits for review (PENDING). 429 (`too_many`) with 3 still in review.")
def ask_question(request, identifier: str, body: QuestionIn):
    viewer, event = _viewer(request), _event(identifier)
    try:
        q = services.ask(viewer, event, services.settings_of(event), text=body.text, topic=body.topic,
                         anonymous=body.is_anonymous)
    except Refused as e:
        return _refused(e)
    except Locked:
        raise HttpError(403, LOCKED_MESSAGE) from None
    return Status(201, _question(q, viewer, host=False, voted=set(), queue=None, with_session=True))


def _my_questions(viewer: Viewer, qs) -> list[QuestionOut]:
    rows = list(services.with_votes(qs)[:200])
    voted, host, queues = services.voted_ids(viewer, rows), services.is_host(viewer), {}
    out = []
    for q in rows:
        if q.event_id not in queues:
            queues[q.event_id] = services.queue_order(q.event)
        out.append(_question(q, viewer, host=host, voted=voted, queue=queues[q.event_id], with_session=True))
    return out


@questions_router.get("/mine", response=list[QuestionOut], auth=bearer_auth, summary="Every question I sent")
def my_questions(request):
    viewer = _viewer(request)
    return _my_questions(viewer, SessionQuestion.objects.filter(person=viewer.account.person).order_by("-created_at"))


@questions_router.get("/upvoted", response=list[QuestionOut], auth=bearer_auth, summary="Questions I upvoted")
def upvoted_questions(request):
    viewer = _viewer(request)
    qs = (SessionQuestion.objects.filter(votes__person=viewer.account.person, status__in=services.SHOWN)
          .exclude(event__status=Event.Status.DRAFT).order_by("-event__starts_at", "-created_at"))
    return _my_questions(viewer, qs)


def _visible_question(viewer: Viewer, question_id: UUID) -> SessionQuestion:
    q = services.with_votes(SessionQuestion.objects.filter(id=question_id).exclude(event__status=Event.Status.DRAFT)).first()
    if q is None or not services.may_see_question(viewer, q):
        raise HttpError(404, "Question not found.")
    return q


@questions_router.get("/{question_id}", response=QuestionOut, summary="A question")
def get_question(request, question_id: UUID):
    viewer = _viewer(request)
    q = _visible_question(viewer, question_id)
    return _question(q, viewer, host=services.is_host(viewer), voted=services.voted_ids(viewer, [q]),
                     queue=services.queue_order(q.event), with_session=True)


@questions_router.patch("/{question_id}", response={200: QuestionOut, 400: ErrorOut, 404: ErrorOut, 409: ErrorOut},
                        auth=bearer_auth, summary="Edit my question while it is in review")
def edit_question(request, question_id: UUID, body: QuestionPatch):
    viewer = _viewer(request)
    try:
        q = services.own_pending(viewer, _visible_question(viewer, question_id))
        data = body.model_dump(exclude_unset=True)
        if data.get("text") is not None:
            q.text = services.clean_question(data["text"])
        if data.get("topic") is not None:
            q.topic = data["topic"]
        if data.get("is_anonymous") is not None:
            q.is_anonymous = data["is_anonymous"]
    except Refused as e:
        return _refused(e)
    q.full_clean()
    q.save()
    return _question(q, viewer, host=False, voted=set(), queue=None, with_session=True)


@questions_router.delete("/{question_id}", response={204: None, 404: ErrorOut, 409: ErrorOut}, auth=bearer_auth,
                         summary="Withdraw my question while it is in review")
def withdraw_question(request, question_id: UUID):
    viewer = _viewer(request)
    try:
        q = services.own_pending(viewer, _visible_question(viewer, question_id))
    except Refused as e:
        return _refused(e)
    q.delete()
    return Status(204, None)


class VoteOut(Schema):
    upvoted: bool
    upvotes: int


@questions_router.put("/{question_id}/vote", response={200: VoteOut, 400: ErrorOut, 409: ErrorOut}, auth=bearer_auth,
                      summary="Upvote a question in the queue")
def upvote(request, question_id: UUID):
    viewer = _viewer(request)
    try:
        n = services.set_vote(viewer, _visible_question(viewer, question_id), True)
    except Refused as e:
        return _refused(e)
    return VoteOut(upvoted=True, upvotes=n)


@questions_router.delete("/{question_id}/vote", response=VoteOut, auth=bearer_auth, summary="Take my upvote back")
def remove_upvote(request, question_id: UUID):
    viewer = _viewer(request)
    return VoteOut(upvoted=False, upvotes=services.set_vote(viewer, _visible_question(viewer, question_id), False))
