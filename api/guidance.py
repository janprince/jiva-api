"""Guidance requests (app design 12): the signed-in person's own letters to
the master and the replies. Anyone else's request answers 404. The rules are
in apps/community/guidance.py."""

from datetime import datetime
from uuid import UUID

from django.db.models import Count, Max, Q
from django.shortcuts import get_object_or_404
from ninja import Field, Query, Router, Schema, Status

from apps.community import guidance as svc
from apps.community.models import (GUIDANCE_BODY_MAX, GUIDANCE_TITLE_MAX, GuidanceCategory, GuidanceKind,
                                   GuidanceMessage, GuidanceRequest)
from apps.content.models import ContentMedia, PublishStatus

from .security import signed_in_account

router = Router(tags=["guidance"])

RequestStatus = GuidanceRequest.Status
FILTERS = {
    "open": Q(status__in=GuidanceRequest.OPEN),
    "answered": Q(status=RequestStatus.ANSWERED),
    "closed": Q(status__in=[RequestStatus.CLOSED, RequestStatus.WITHDRAWN]),
}


class GuidanceCategoryOut(Schema):
    id: UUID
    name: str
    description: str


class GuidanceOptionsOut(Schema):
    kinds: list[str]
    categories: list[GuidanceCategoryOut]
    title_max_length: int
    body_max_length: int
    reply_days: int = Field(description="The reply time to promise, in days.")
    attachments_enabled: bool


class RowOut(Schema):
    id: UUID
    reference: str
    kind: str
    category: str
    title: str
    status: str = Field(description="SENT, WITH_MASTER, ANSWERED, CLOSED or WITHDRAWN.")
    created_at: datetime
    updated_at: datetime
    answered_at: datetime | None
    unread_replies: int
    last_reply_at: datetime | None


class GuidanceRefOut(Schema):
    id: UUID
    reference: str
    title: str
    status: str


class TeachingOut(Schema):
    slug: str
    title: str
    duration_minutes: int | None


class MessageOut(Schema):
    id: UUID
    author: str = Field(description="MEMBER (the writer) or MASTER (a reply).")
    body: str
    created_at: datetime
    read: bool = Field(description="The other side has read it.")
    suggested_teaching: TeachingOut | None


class GuidanceDetailOut(RowOut):
    category_id: UUID | None
    with_master_at: datetime | None
    closed_at: datetime | None
    closed_by: str
    helpful: bool | None
    follow_up_of: GuidanceRefOut | None
    follow_ups: list[GuidanceRefOut]
    messages: list[MessageOut]
    can_add: bool
    can_withdraw: bool
    can_close: bool
    can_follow_up: bool
    reply_days: int


class GuidanceCountsOut(Schema):
    open: int
    answered: int
    closed: int


class GuidanceListOut(Schema):
    counts: GuidanceCountsOut
    results: list[RowOut]


class NewIn(Schema):
    kind: str = Field(GuidanceKind.GUIDANCE, description="GUIDANCE or PRAYER.")
    category_id: UUID | None = None
    title: str = Field("", max_length=1000)
    body: str = Field("", max_length=20000)
    follow_up_of: UUID | None = None


class BodyIn(Schema):
    body: str = Field("", max_length=20000)


class GuidanceCloseIn(Schema):
    helpful: bool | None = None


class HelpfulIn(Schema):
    helpful: bool


class ReadOut(Schema):
    marked: int


def _row(r: GuidanceRequest) -> dict:
    return dict(id=r.id, reference=r.reference, kind=r.kind, category=r.category.name if r.category_id else "",
                title=r.title, status=r.status, created_at=r.created_at, updated_at=r.updated_at,
                answered_at=r.answered_at, unread_replies=getattr(r, "unread", 0),
                last_reply_at=getattr(r, "last_reply", None))


def _ref(r: GuidanceRequest) -> GuidanceRefOut:
    return GuidanceRefOut(id=r.id, reference=r.reference, title=r.title, status=r.status)


def _teaching(item) -> TeachingOut | None:
    if item is None or item.status != PublishStatus.PUBLISHED:
        return None
    primary = item.media.filter(role=ContentMedia.Role.PRIMARY).select_related("media_asset").first()
    seconds = primary.media_asset.duration_sec if primary else None
    return TeachingOut(slug=item.slug, title=item.title, duration_minutes=round(seconds / 60) if seconds else None)


def detail(r: GuidanceRequest) -> dict:
    messages = list(r.messages.select_related("suggested_item"))
    return dict(
        _row(r), category_id=r.category_id, with_master_at=r.with_master_at, closed_at=r.closed_at,
        closed_by=r.closed_by, helpful=r.helpful,
        unread_replies=sum(1 for m in messages if m.author == GuidanceMessage.Author.STAFF and m.read_at is None),
        last_reply_at=max((m.created_at for m in messages if m.author == GuidanceMessage.Author.STAFF), default=None),
        follow_up_of=_ref(r.follow_up_of) if r.follow_up_of_id else None,
        follow_ups=[_ref(f) for f in r.follow_ups.order_by("created_at")],
        messages=[MessageOut(id=m.id, author="MEMBER" if m.author == GuidanceMessage.Author.MEMBER else "MASTER",
                             body=m.body, created_at=m.created_at, read=m.read_at is not None,
                             suggested_teaching=_teaching(m.suggested_item)) for m in messages],
        can_add=r.is_open, can_withdraw=r.is_open, can_close=r.status == RequestStatus.ANSWERED,
        can_follow_up=r.status in (RequestStatus.ANSWERED, RequestStatus.CLOSED), reply_days=svc.reply_days(),
    )


def _person(request):
    return signed_in_account(request).person


def _own(request, request_id: UUID) -> GuidanceRequest:
    return get_object_or_404(GuidanceRequest.objects.select_related("category", "follow_up_of"),
                             pk=request_id, person=_person(request))


@router.get("/options", response=GuidanceOptionsOut, summary="What a request can be")
def options(request):
    return GuidanceOptionsOut(kinds=list(GuidanceKind.values),
                      categories=[GuidanceCategoryOut(id=c.id, name=c.name, description=c.description)
                                  for c in svc.active_categories()],
                      title_max_length=GUIDANCE_TITLE_MAX, body_max_length=GUIDANCE_BODY_MAX,
                      reply_days=svc.reply_days(), attachments_enabled=False)


@router.get("", response=GuidanceListOut, summary="My guidance requests")
def list_requests(request, status: str | None = Query(None, description="open, answered or closed")):
    """Most recently active first (100 at most), with how many are in each tab."""
    mine = GuidanceRequest.objects.filter(person=_person(request))
    staff = Q(messages__author=GuidanceMessage.Author.STAFF)
    rows = (mine.select_related("category")
            .annotate(unread=Count("messages", filter=staff & Q(messages__read_at__isnull=True)),
                      last_reply=Max("messages__created_at", filter=staff)))
    if status in FILTERS:
        rows = rows.filter(FILTERS[status])
    counts = mine.aggregate(**{k: Count("id", filter=q) for k, q in FILTERS.items()})
    return GuidanceListOut(counts=GuidanceCountsOut(**counts), results=[_row(r) for r in rows.order_by("-updated_at")[:100]])


@router.post("", response={201: GuidanceDetailOut}, summary="Write a request")
def create(request, body: NewIn):
    """422 codes: `bad_kind`, `title_required`, `title_too_long`, `body_required`,
    `body_too_long`, `too_many` (five are already waiting)."""
    person = _person(request)
    category = GuidanceCategory.objects.filter(pk=body.category_id).first() if body.category_id else None
    follow_up = (GuidanceRequest.objects.filter(pk=body.follow_up_of, person=person).first()
                 if body.follow_up_of else None)
    r = svc.create(person, kind=(body.kind or "").upper(), title=body.title, body=body.body, category=category,
                   follow_up_of=follow_up)
    return Status(201, detail(_own(request, r.id)))


@router.get("/{request_id}", response=GuidanceDetailOut, summary="One of my requests")
def get_request(request, request_id: UUID):
    return detail(_own(request, request_id))


@router.post("/{request_id}/read", response=ReadOut, summary="The replies are read")
def mark_read(request, request_id: UUID):
    return ReadOut(marked=svc.mark_read(_own(request, request_id), by_staff=False))


@router.post("/{request_id}/messages", response={201: GuidanceDetailOut}, summary="Add to an open request")
def add(request, request_id: UUID, body: BodyIn):
    """422 code `closed` once it is answered or closed (ask a follow-up instead)."""
    svc.add(_own(request, request_id), body.body)
    return Status(201, detail(_own(request, request_id)))


@router.post("/{request_id}/withdraw", response=GuidanceDetailOut, summary="Withdraw a request")
def withdraw(request, request_id: UUID):
    """Until a reply arrives; 422 code `not_open` after."""
    svc.withdraw(_own(request, request_id))
    return detail(_own(request, request_id))


@router.post("/{request_id}/close", response=GuidanceDetailOut, summary="Thank you, close")
def close(request, request_id: UUID, body: GuidanceCloseIn):
    """An answered request; 422 code `not_answered` otherwise."""
    svc.close(_own(request, request_id), helpful=body.helpful)
    return detail(_own(request, request_id))


@router.post("/{request_id}/helpful", response=GuidanceDetailOut, summary="Was the reply helpful")
def helpful(request, request_id: UUID, body: HelpfulIn):
    svc.set_helpful(_own(request, request_id), body.helpful)
    return detail(_own(request, request_id))
