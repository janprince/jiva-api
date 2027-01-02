"""Guidance requests (Perm.GUIDANCE): the guidance team reads people's letters
to the master and answers them. Private: only this permission reaches them,
and the audit log keeps who did what to which request, never a title or a
letter. Replies reach the app signed as the master's. The rules are in
apps/community/guidance.py."""

from datetime import datetime
from uuid import UUID

from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from ninja import Field, Query, Router, Schema

from apps.community import guidance as svc
from apps.community.models import GuidanceMessage, GuidanceRequest, GuidanceStatus
from apps.content.models import ContentItem
from apps.staff import audit
from apps.staff.permissions import Perm

from .base import PageIn, PageOut, paginate, require

router = Router(tags=["staff: guidance"])

PRIVATE = {"title", "body"}  # never copied into the audit log


class StaffGuidanceRef(Schema):
    id: UUID
    name: str


class StaffRequestOut(Schema):
    id: UUID
    reference: str
    person: StaffGuidanceRef
    kind: str
    category: str
    title: str
    status: str
    assigned_to: str | None
    helpful: bool | None
    unread: int = Field(description="The writer's letters no one on the team has read yet.")
    follow_up_of: UUID | None
    created_at: datetime
    updated_at: datetime
    answered_at: datetime | None
    closed_at: datetime | None
    closed_by: str


class StaffMessageOut(Schema):
    id: UUID
    author: str = Field(description="MEMBER or STAFF.")
    staff: str | None = Field(description="Who on the team wrote it (never shown in the app).")
    body: str
    suggested_item_id: UUID | None
    read_at: datetime | None
    created_at: datetime


class StaffThreadOut(StaffRequestOut):
    messages: list[StaffMessageOut]


class StaffGuidanceFilters(Schema):
    status: str | None = Field(None, description=", ".join(GuidanceStatus.values) + ", or OPEN for SENT and WITH_MASTER")
    kind: str | None = None
    category_id: UUID | None = None
    q: str | None = Field(None, max_length=100, description="Reference or the writer's name.")


class ReplyIn(Schema):
    body: str = Field(..., max_length=20000)
    suggested_item_id: UUID | None = Field(None, description="A published teaching (content item) to suggest.")


def _private_snapshot(obj) -> dict | None:
    data = audit.snapshot(obj)
    return {k: v for k, v in data.items() if k not in PRIVATE} if data else data


def _qs():
    return (GuidanceRequest.objects.select_related("person", "category", "assigned_to__person")
            .annotate(unread_total=Count("messages", filter=Q(messages__author=GuidanceMessage.Author.MEMBER,
                                                               messages__read_at__isnull=True))))


def _out(r: GuidanceRequest) -> dict:
    return dict(id=r.id, reference=r.reference, person=StaffGuidanceRef(id=r.person.id, name=r.person.name), kind=r.kind,
                category=r.category.name if r.category_id else "", title=r.title, status=r.status,
                assigned_to=r.assigned_to.person.name if r.assigned_to_id else None, helpful=r.helpful,
                unread=r.unread_total, follow_up_of=r.follow_up_of_id, created_at=r.created_at,
                updated_at=r.updated_at, answered_at=r.answered_at, closed_at=r.closed_at, closed_by=r.closed_by)


def _thread(request_id: UUID) -> dict:
    r = get_object_or_404(_qs(), pk=request_id)
    return dict(_out(r), messages=[
        StaffMessageOut(id=m.id, author=m.author, staff=m.staff.person.name if m.staff_id else None, body=m.body,
                        suggested_item_id=m.suggested_item_id, read_at=m.read_at, created_at=m.created_at)
        for m in r.messages.select_related("staff__person")])


@router.get("/guidance", response=PageOut[StaffRequestOut], summary="Guidance requests")
def list_requests(request, filters: Query[StaffGuidanceFilters], page: Query[PageIn]):
    """Waiting longest first for open requests, otherwise most recent first."""
    require(request, Perm.GUIDANCE)
    qs = _qs()
    status = (filters.status or "").upper()
    if status == "OPEN":
        qs = qs.filter(status__in=GuidanceRequest.OPEN).order_by("created_at")
    else:
        if status:
            qs = qs.filter(status=status)
        qs = qs.order_by("-updated_at")
    if filters.kind:
        qs = qs.filter(kind=filters.kind.upper())
    if filters.category_id:
        qs = qs.filter(category_id=filters.category_id)
    if filters.q:
        q = filters.q.strip()
        qs = qs.filter(Q(reference__iexact=q) | Q(person__display_name__icontains=q)
                       | Q(person__given_name__icontains=q) | Q(person__family_name__icontains=q))
    return paginate(qs, page, _out)


@router.get("/guidance/{request_id}", response=StaffThreadOut, summary="A request and its letters")
def get_request(request, request_id: UUID):
    require(request, Perm.GUIDANCE)
    return _thread(request_id)


@router.post("/guidance/{request_id}/read", response=StaffThreadOut, summary="The writer's letters are read")
def mark_read(request, request_id: UUID):
    require(request, Perm.GUIDANCE)
    svc.mark_read(get_object_or_404(GuidanceRequest, pk=request_id), by_staff=True)
    return _thread(request_id)


def _act(request, request_id: UUID, action: str, change) -> dict:
    require(request, Perm.GUIDANCE)
    r = get_object_or_404(GuidanceRequest, pk=request_id)
    before = _private_snapshot(r)
    with transaction.atomic():
        change(r)
        r.refresh_from_db()
        audit.record(request, f"guidance_request.{action}", r, before=before, after=_private_snapshot(r))
    return _thread(request_id)


@router.post("/guidance/{request_id}/with-master", response=StaffThreadOut, summary="Taken to the master")
def with_master(request, request_id: UUID):
    """The app shows "With the master"."""
    return _act(request, request_id, "with_master", lambda r: svc.with_master(r, request.user))


@router.post("/guidance/{request_id}/reply", response=StaffThreadOut, summary="Answer")
def reply(request, request_id: UUID, body: ReplyIn):
    """The request becomes ANSWERED; the writer reads it in the app as the
    master's reply. 422 code `withdrawn` if the writer withdrew it."""
    item = None
    if body.suggested_item_id:
        item = get_object_or_404(ContentItem, pk=body.suggested_item_id)
    return _act(request, request_id, "reply", lambda r: svc.reply(r, request.user, body.body, item))


@router.post("/guidance/{request_id}/close", response=StaffThreadOut, summary="Close a request")
def close(request, request_id: UUID):
    return _act(request, request_id, "close", svc.staff_close)
