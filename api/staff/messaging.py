"""Bulk SMS from the back office (Admin and Administrator: Perm.SMS).

1. `POST /sms/preview` with the message and audience: how many numbers, how
   many SMS parts, who is left out. Writes nothing.
2. `POST /sms/broadcasts` with the same and a `client_token` (a fresh UUID
   per send; resending the same token returns the first broadcast, so a
   double click or retried request never sends twice).
3. It is sent at once in the background (`messaging.sender`); follow progress on `GET /sms/broadcasts/{id}`.

Arkesel delivers only to Ghana numbers: others are listed as SKIPPED.
"""

from datetime import datetime
from uuid import UUID

from django.db import transaction
from django.shortcuts import get_object_or_404
from ninja import Field, Query, Router, Schema, Status
from ninja.errors import HttpError

from apps.messaging import sender, services
from apps.messaging.models import RecipientStatus, SmsBroadcast
from apps.messaging.services import BroadcastRefused
from apps.staff import audit
from apps.staff.permissions import Perm

from .base import PageIn, PageOut, paginate, require
from .people import PeopleFilters, filter_people

router = Router(tags=["staff: sms"])


class AudienceIn(Schema):
    people: PeopleFilters | None = Field(
        None, description="People found as in the people list ({} for everyone); each person's main phone.")
    person_ids: list[UUID] = Field(default_factory=list, max_length=5000)
    numbers: list[str] = Field(default_factory=list, max_length=5000, description="Pasted phone numbers.")


class MessageIn(Schema):
    message: str = Field(..., max_length=1000)
    audience: AudienceIn


class BroadcastIn(MessageIn):
    client_token: str = Field(..., min_length=8, max_length=64)


class PreviewOut(Schema):
    recipients: int
    outside_ghana: int
    skipped_no_phone: int
    skipped_invalid: int
    skipped_duplicate: int
    encoding: str
    segments: int
    characters: int
    total_parts: int


class BroadcastOut(Schema):
    id: UUID
    message: str
    sender_id: str
    status: str
    encoding: str
    segments: int
    audience: dict
    counts: dict[str, int]
    skipped_no_phone: int
    skipped_invalid: int
    skipped_duplicate: int
    created_by: str
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    error: str


class RecipientOut(Schema):
    phone: str
    person_id: UUID | None
    status: str
    error: str
    provider_ref: str
    sent_at: datetime | None


def _audience(request, body: AudienceIn) -> services.Audience:
    people = None
    if body.people is not None or body.person_ids:
        people = request.staff.people(Perm.SMS)
        if body.people is not None:
            people = filter_people(people, body.people)
        if body.person_ids:
            people = people.filter(id__in=body.person_ids)
    if people is None and not body.numbers:
        raise HttpError(422, "Choose who to send to.")
    return services.build_audience(people, body.numbers)


def _out(b: SmsBroadcast) -> BroadcastOut:
    return BroadcastOut(
        id=b.id, message=b.message, sender_id=b.sender_id, status=b.status, encoding=b.encoding, segments=b.segments,
        audience=b.audience, counts=services.counts(b), skipped_no_phone=b.skipped_no_phone,
        skipped_invalid=b.skipped_invalid, skipped_duplicate=b.skipped_duplicate, created_by=b.created_by.person.name,
        created_at=b.created_at, started_at=b.started_at, finished_at=b.finished_at, error=b.error,
    )


def _broadcasts():
    return SmsBroadcast.objects.select_related("created_by__person")


@router.post("/sms/preview", response=PreviewOut, summary="Count a bulk SMS before sending")
def preview(request, body: MessageIn):
    require(request, Perm.SMS)
    try:
        encoding, segments = services.check_message(body.message)
    except BroadcastRefused as e:
        raise HttpError(422, str(e)) from None
    a = _audience(request, body.audience)
    outside = a.outside_ghana
    sendable = len(a.numbers) - outside
    return PreviewOut(recipients=sendable, outside_ghana=outside, skipped_no_phone=a.no_phone,
                      skipped_invalid=a.invalid, skipped_duplicate=a.duplicate, encoding=encoding, segments=segments,
                      characters=len(body.message.strip()), total_parts=sendable * segments)


@router.post("/sms/broadcasts", response={200: BroadcastOut, 201: BroadcastOut}, summary="Send a bulk SMS")
def create(request, body: BroadcastIn):
    """Answers at once and sends in the background. 201 when new; 200 with the
    first broadcast when this client_token was already used."""
    require(request, Perm.SMS)
    audience = _audience(request, body.audience)
    try:
        broadcast, created = services.create_broadcast(
            message=body.message, audience=audience,
            audience_spec=body.audience.model_dump(mode="json", exclude_none=True),
            created_by=request.user, client_token=body.client_token)
    except BroadcastRefused as e:
        raise HttpError(422, str(e)) from None
    if created:
        audit.record(request, "sms_broadcast.create", broadcast, after=audit.snapshot(broadcast))
        transaction.on_commit(sender.start)
    return Status(201 if created else 200, _out(broadcast))


@router.get("/sms/broadcasts", response=PageOut[BroadcastOut], summary="Bulk SMS sent, newest first")
def list_broadcasts(request, page: Query[PageIn]):
    require(request, Perm.SMS)
    return paginate(_broadcasts().order_by("-created_at"), page, _out)


@router.get("/sms/broadcasts/{broadcast_id}", response=BroadcastOut, summary="A bulk SMS and its progress")
def get_broadcast(request, broadcast_id: UUID):
    require(request, Perm.SMS)
    return _out(get_object_or_404(_broadcasts(), id=broadcast_id))


class RecipientFilters(Schema):
    status: str | None = Field(None, description="PENDING, SENDING, SENT, FAILED, SKIPPED or CANCELLED")


@router.get("/sms/broadcasts/{broadcast_id}/recipients", response=PageOut[RecipientOut],
            summary="Who a bulk SMS went to")
def recipients(request, broadcast_id: UUID, filters: Query[RecipientFilters], page: Query[PageIn]):
    require(request, Perm.SMS)
    b = get_object_or_404(SmsBroadcast, id=broadcast_id)
    qs = b.recipients.order_by("phone")
    if filters.status:
        if filters.status not in RecipientStatus.values:
            raise HttpError(422, "Unknown status.")
        qs = qs.filter(status=filters.status)
    return paginate(qs, page, lambda r: RecipientOut(phone=r.phone, person_id=r.person_id, status=r.status,
                                                     error=r.error, provider_ref=r.provider_ref, sent_at=r.sent_at))


def _act(request, broadcast_id: UUID, action, name: str) -> BroadcastOut:
    require(request, Perm.SMS)
    b = get_object_or_404(_broadcasts(), id=broadcast_id)
    before = audit.snapshot(b)
    try:
        b = action(b)
    except BroadcastRefused as e:
        raise HttpError(409, str(e)) from None
    audit.record(request, name, b, before=before, after=audit.snapshot(b))
    return _out(_broadcasts().get(pk=b.pk))


@router.post("/sms/broadcasts/{broadcast_id}/cancel", response=BroadcastOut, summary="Stop a bulk SMS")
def cancel(request, broadcast_id: UUID):
    """Numbers not yet sent are not sent. Those already with Arkesel go out."""
    return _act(request, broadcast_id, services.cancel, "sms_broadcast.cancel")


@router.post("/sms/broadcasts/{broadcast_id}/retry", response=BroadcastOut, summary="Resend to failed numbers")
def retry(request, broadcast_id: UUID):
    """Queues again the numbers that failed (some of which may have been
    delivered; see their error) and any still waiting after a refusal."""
    out = _act(request, broadcast_id, services.retry, "sms_broadcast.retry")
    transaction.on_commit(sender.start)
    return out
