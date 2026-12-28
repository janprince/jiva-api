"""
Live streams and online sessions in the staff portal: each online event's
session settings (stream, replay, chat, questions, who may join), chat
moderation (reports, hiding, pinning, muting), the question queue (approve,
hide, answer) and the attendance list. Every write is audited.
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Field, Query, Router, Schema, Status
from ninja.errors import HttpError

from apps.content.models import Event
from apps.live.models import ChatMessage, ChatMute, ChatReport, OnlineSession, SessionAttendance, SessionQuestion
from apps.media.models import MediaAsset
from apps.people.models import Person
from apps.staff import audit
from apps.staff.permissions import Perm

from .base import PageIn, PageOut, paginate, require
from .publishing import editable

router = Router(tags=["staff: live"])
EVENTS = (Perm.EVENTS,)


def _check_session(s: OnlineSession) -> None:
    """A replay plays in the app, so it is a video file in our own storage;
    chapters are seconds and titles."""
    if s.replay_id:
        replay = MediaAsset.objects.filter(id=s.replay_id).first()
        if replay is None or replay.kind != MediaAsset.Kind.VIDEO or replay.provider != MediaAsset.Provider.R2:
            raise ValidationError({"replay": "Choose a video uploaded to our own storage."})
    if s.replay_status == OnlineSession.ReplayStatus.AVAILABLE and not s.replay_id:
        raise ValidationError({"replay": "Add the replay video before making it available."})
    if not isinstance(s.replay_chapters, list) or any(
            not isinstance(c, dict) or not isinstance(c.get("at"), int) or not str(c.get("title") or "").strip()
            for c in s.replay_chapters):
        raise ValidationError({"replay_chapters": 'Give each chapter as {"at": seconds, "title": "..."}.'})
    if s.event_id and Event.objects.filter(id=s.event_id, format=Event.Format.IN_PERSON).exists():
        raise ValidationError({"event": "Make the event online or hybrid first."})


# One row per online event: what makes it a session or a stream.
editable("/online-sessions", OnlineSession, perms=EVENTS, filters={"event_id": "event_id", "kind": "kind",
                                                                   "streams_in_app": "streams_in_app"},
         search=("event__title", "host_name"), ordering=("-event__starts_at",), select=("event",),
         prepare=_check_session, drafts_only_delete=False)


def _write(request, obj, action: str, change) -> None:
    """Apply `change` to `obj` and save it, audited, in one transaction."""
    with transaction.atomic():
        before = audit.snapshot(obj)
        change(obj)
        obj.full_clean()
        obj.save()
        audit.record(request, action, obj, before=before, after=audit.snapshot(obj))


# --- Chat moderation -----------------------------------------------------------------------------


class StaffChatMessageOut(Schema):
    id: UUID
    event_id: UUID
    person_id: UUID | None
    person_name: str | None
    display_name: str
    role: str
    text: str
    pinned: bool
    hidden_at: datetime | None
    open_reports: int
    created_at: datetime


def _chat_out(m: ChatMessage) -> StaffChatMessageOut:
    return StaffChatMessageOut(
        id=m.id, event_id=m.event_id, person_id=m.person_id, person_name=m.person.name if m.person else None,
        display_name=m.display_name, role=m.role, text=m.text, pinned=m.pinned, hidden_at=m.hidden_at,
        open_reports=getattr(m, "open_reports", 0), created_at=m.created_at,
    )


def _messages():
    return ChatMessage.objects.select_related("person").annotate(
        open_reports=Count("reports", filter=Q(reports__resolved_at__isnull=True)))


@router.get("/events/{event_id}/chat", response=PageOut[StaffChatMessageOut], summary="A stream's chat, newest first")
def event_chat(request, event_id: UUID, page: Query[PageIn], reported: bool = False):
    require(request, *EVENTS)
    qs = _messages().filter(event_id=event_id).order_by("-id")
    if reported:
        qs = qs.filter(open_reports__gt=0)
    return paginate(qs, page, _chat_out)


@router.get("/chat-reports", response=PageOut[StaffChatMessageOut], summary="Reported messages waiting for a decision")
def chat_reports(request, page: Query[PageIn]):
    require(request, *EVENTS)
    return paginate(_messages().filter(open_reports__gt=0).order_by("-id"), page, _chat_out)


class ModerateIn(Schema):
    action: Literal["HIDE", "SHOW", "PIN", "UNPIN", "DISMISS_REPORTS"]


@router.post("/chat-messages/{message_id}/moderate", response=StaffChatMessageOut, summary="Hide, show, pin a message",
             description="HIDE takes its text out of the app and closes its reports; DISMISS_REPORTS keeps it.")
def moderate_message(request, message_id: UUID, body: ModerateIn):
    require(request, *EVENTS)
    message = get_object_or_404(ChatMessage, id=message_id)
    now = timezone.now()
    with transaction.atomic():
        before = audit.snapshot(message)
        if body.action == "HIDE":
            message.hidden_at, message.hidden_by, message.pinned = now, request.user, False
        elif body.action == "SHOW":
            message.hidden_at, message.hidden_by = None, None
        elif body.action in ("PIN", "UNPIN"):
            if body.action == "PIN" and message.hidden_at:
                raise HttpError(409, "Show the message before pinning it.")
            message.pinned = body.action == "PIN"
        message.save()
        if body.action in ("HIDE", "DISMISS_REPORTS"):
            ChatReport.objects.filter(message=message, resolved_at__isnull=True).update(
                resolved_at=now, resolved_by=request.user)
        audit.record(request, f"chat_message.{body.action.lower()}", message, before=before,
                     after=audit.snapshot(message))
    return _chat_out(_messages().get(id=message.id))


class MuteIn(Schema):
    person_id: UUID
    until: datetime | None = Field(None, description="Empty: for the rest of the event.")


class MuteOut(Schema):
    person_id: UUID
    person_name: str
    until: datetime | None


@router.get("/events/{event_id}/mutes", response=list[MuteOut], summary="Who may not post in a stream's chat")
def list_mutes(request, event_id: UUID):
    require(request, *EVENTS)
    return [MuteOut(person_id=m.person_id, person_name=m.person.name, until=m.until)
            for m in ChatMute.objects.filter(event_id=event_id).select_related("person")]


@router.post("/events/{event_id}/mutes", response={201: MuteOut}, summary="Stop someone posting in a stream's chat")
def mute(request, event_id: UUID, body: MuteIn):
    require(request, *EVENTS)
    event = get_object_or_404(Event, id=event_id)
    person = get_object_or_404(Person, id=body.person_id)
    with transaction.atomic():
        row, _ = ChatMute.objects.update_or_create(event=event, person=person,
                                                   defaults={"until": body.until, "created_by": request.user})
        audit.record(request, "chat_mute.create", row, after=audit.snapshot(row))
    return Status(201, MuteOut(person_id=person.id, person_name=person.name, until=row.until))


@router.delete("/events/{event_id}/mutes/{person_id}", response={204: None}, summary="Let someone post again")
def unmute(request, event_id: UUID, person_id: UUID):
    require(request, *EVENTS)
    row = get_object_or_404(ChatMute, event_id=event_id, person_id=person_id)
    with transaction.atomic():
        audit.record(request, "chat_mute.delete", row, before=audit.snapshot(row))
        row.delete()
    return Status(204, None)


# --- The question queue ---------------------------------------------------------------------------


class StaffQuestionOut(Schema):
    id: UUID
    event_id: UUID
    person_id: UUID
    person_name: str = Field(description="Always shown to staff, anonymous or not.")
    text: str
    topic: str
    is_anonymous: bool
    status: str
    upvotes: int
    answering_now: bool
    hidden_reason: str
    hidden_note: str
    merged_into_id: UUID | None
    answer_text: str
    answer_at_sec: int | None
    created_at: datetime
    approved_at: datetime | None
    answered_at: datetime | None


def _questions():
    return SessionQuestion.objects.select_related("person").annotate(upvotes=Count("votes", distinct=True))


def _question_out(q: SessionQuestion) -> StaffQuestionOut:
    return StaffQuestionOut(
        id=q.id, event_id=q.event_id, person_id=q.person_id, person_name=q.person.name, text=q.text, topic=q.topic,
        is_anonymous=q.is_anonymous, status=q.status, upvotes=getattr(q, "upvotes", 0), answering_now=q.answering_now,
        hidden_reason=q.hidden_reason, hidden_note=q.hidden_note, merged_into_id=q.merged_into_id,
        answer_text=q.answer_text, answer_at_sec=q.answer_at_sec, created_at=q.created_at, approved_at=q.approved_at,
        answered_at=q.answered_at,
    )


@router.get("/events/{event_id}/questions", response=PageOut[StaffQuestionOut], summary="A session's questions",
            description="Waiting for review first (oldest first), then the queue by upvotes.")
def event_questions(request, event_id: UUID, page: Query[PageIn],
                    status: Literal["PENDING", "APPROVED", "ANSWERED", "HIDDEN"] | None = None):
    require(request, *EVENTS)
    qs = _questions().filter(event_id=event_id)
    if status:
        qs = qs.filter(status=status)
    return paginate(qs.order_by("status", "-answering_now", "-upvotes", "created_at"), page, _question_out)


class QuestionDecisionIn(Schema):
    action: Literal["APPROVE", "HIDE", "ANSWERING_NOW", "ANSWERED"]
    hidden_reason: Literal["MERGED", "NOT_REACHED", "OFF_TOPIC", "OTHER"] | None = None
    hidden_note: str = Field("", max_length=255, description="Shown to the asker with the reason.")
    merged_into_id: UUID | None = None
    answer_text: str | None = None
    answer_at_sec: int | None = Field(None, ge=0, description="Where the answer starts in the recording.")


@router.post("/questions/{question_id}/decide", response=StaffQuestionOut, summary="Approve, hide or answer a question",
             description="ANSWERING_NOW pins it above the queue (and unpins any other); ANSWERED may add a written "
                         "answer and its time in the recording, which makes it a chapter.")
def decide_question(request, question_id: UUID, body: QuestionDecisionIn):
    require(request, *EVENTS)
    q = get_object_or_404(SessionQuestion, id=question_id)
    now = timezone.now()

    def change(q: SessionQuestion):
        if body.action == "APPROVE":
            q.status, q.approved_at = SessionQuestion.Status.APPROVED, q.approved_at or now
            q.hidden_reason, q.hidden_note, q.merged_into = "", "", None
        elif body.action == "HIDE":
            merged = None
            if body.merged_into_id:
                merged = get_object_or_404(SessionQuestion, id=body.merged_into_id, event_id=q.event_id)
                if merged.id == q.id:
                    raise ValidationError({"merged_into_id": "Choose another question."})
            q.status, q.answering_now = SessionQuestion.Status.HIDDEN, False
            q.hidden_reason = body.hidden_reason or ("MERGED" if merged else "OTHER")
            q.hidden_note, q.merged_into = body.hidden_note, merged
        elif body.action == "ANSWERING_NOW":
            if q.status != SessionQuestion.Status.APPROVED:
                raise HttpError(409, "Approve the question first.")
            for other in SessionQuestion.objects.filter(event_id=q.event_id, answering_now=True).exclude(id=q.id):
                _write(request, other, "session_question.answering_now_off",
                       lambda o: setattr(o, "answering_now", False))
            q.answering_now = True
        else:
            q.status, q.answering_now = SessionQuestion.Status.ANSWERED, False
            q.approved_at, q.answered_at = q.approved_at or now, q.answered_at or now
            if body.answer_text is not None:
                q.answer_text = body.answer_text
            if body.answer_at_sec is not None:
                q.answer_at_sec = body.answer_at_sec

    _write(request, q, f"session_question.{body.action.lower()}", change)
    return _question_out(_questions().get(id=q.id))


# --- Attendance -----------------------------------------------------------------------------------


class AttendanceRowOut(Schema):
    person_id: UUID
    name: str
    attended: bool | None
    source: str
    self_confirmed: bool | None
    host_marked: bool | None
    opened_at: datetime | None
    returned_at: datetime | None
    feedback: str


def _attendance_out(r: SessionAttendance) -> AttendanceRowOut:
    return AttendanceRowOut(person_id=r.person_id, name=r.person.name, attended=r.attended, source=r.source,
                            self_confirmed=r.self_confirmed, host_marked=r.host_marked, opened_at=r.opened_at,
                            returned_at=r.returned_at, feedback=r.feedback)


@router.get("/events/{event_id}/attendance", response=list[AttendanceRowOut], summary="Who attended a session")
def event_attendance(request, event_id: UUID):
    require(request, *EVENTS)
    rows = SessionAttendance.objects.filter(event_id=event_id).select_related("person").order_by("created_at")
    return [_attendance_out(r) for r in rows]


class MarkIn(Schema):
    attended: bool | None = Field(description="The host's list; it wins over the member's own answer. Null clears it.")


@router.put("/events/{event_id}/attendance/{person_id}", response=AttendanceRowOut,
            summary="Mark someone as attended or not")
def mark_attendance(request, event_id: UUID, person_id: UUID, body: MarkIn):
    require(request, *EVENTS)
    event = get_object_or_404(Event, id=event_id)
    person = get_object_or_404(Person, id=person_id)
    row, _ = SessionAttendance.objects.get_or_create(event=event, person=person)

    def change(r: SessionAttendance):
        r.host_marked = body.attended
        r.host_marked_at = timezone.now() if body.attended is not None else None
        r.host_marked_by = request.user if body.attended is not None else None

    _write(request, row, "session_attendance.mark", change)
    return _attendance_out(row)
