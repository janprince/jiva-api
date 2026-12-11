"""The website inbox (Perm.INBOX): messages, volunteer applications, and
centre and Foundation sign-ups from people who are not signed in.

Contact messages are only read (`review`). The others are accepted or
declined; accepting a centre or Foundation sign-up makes the sender a member
(see apps/office/inbox.py). Newsletter subscribers and volunteer
opportunities belong to the website team (Perm.CONTENT).
"""

from datetime import datetime
from uuid import UUID

from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from ninja import Field, Query, Router, Schema
from ninja.errors import HttpError

from apps.office import inbox
from apps.office.inbox import InboxRefused
from apps.office.models import Request, RequestKind, RequestStatus, Subscription
from apps.staff import audit
from apps.staff.permissions import Perm

from .base import PageIn, PageOut, paginate, require

router = Router(tags=["staff: inbox"])


class CentreRef(Schema):
    id: UUID
    name: str


class RequestOut(Schema):
    id: UUID
    kind: str
    status: str
    name: str
    email: str
    phone: str
    centre: CentreRef | None
    message: str
    details: dict
    person_id: UUID | None
    handled_by: str | None
    handled_at: datetime | None
    created_at: datetime


class DecidedOut(RequestOut):
    note: str = Field("", description="What happened about the welcome message, for staff.")


def _out(r: Request, **extra) -> dict:
    return dict(id=r.id, kind=r.kind, status=r.status, name=r.name, email=r.email, phone=r.phone,
                centre=CentreRef(id=r.centre.id, name=r.centre.name) if r.centre else None, message=r.message,
                details=r.details, person_id=r.person_id, handled_by=r.handled_by.person.name if r.handled_by else None,
                handled_at=r.handled_at, created_at=r.created_at, **extra)


def _qs():
    return Request.objects.select_related("centre", "handled_by__person")


class Filters(Schema):
    kind: str | None = Field(None, description=", ".join(RequestKind.values))
    status: str | None = Field(None, description=", ".join(RequestStatus.values))
    centre_id: UUID | None = None
    site: str | None = Field(None, description="FOUNDATION or DR_JAN (contact messages).")
    q: str | None = Field(None, max_length=100, description="Name, email or phone.")


@router.get("/inbox", response=PageOut[RequestOut], summary="The website inbox, newest first")
def list_inbox(request, filters: Query[Filters], page: Query[PageIn]):
    require(request, Perm.INBOX)
    qs = _qs()
    for field in ("kind", "status", "centre_id"):  # site is filtered below
        if (value := getattr(filters, field)) is not None:
            qs = qs.filter(**{field: value})
    if filters.site:
        qs = qs.filter(details__site=filters.site)
    if filters.q:
        q = filters.q.strip()
        qs = qs.filter(Q(name__icontains=q) | Q(email__icontains=q.lower()) | Q(phone__icontains=q))
    return paginate(qs.order_by("-created_at"), page, lambda r: _out(r))


class CountOut(Schema):
    kind: str
    new: int
    total: int


@router.get("/inbox/counts", response=list[CountOut], summary="How many of each kind are waiting")
def inbox_counts(request):
    require(request, Perm.INBOX)
    rows = {r["kind"]: r for r in Request.objects.values("kind").annotate(
        new=Count("id", filter=Q(status=RequestStatus.NEW)), total=Count("id"))}
    return [CountOut(kind=k, new=rows.get(k, {}).get("new", 0), total=rows.get(k, {}).get("total", 0))
            for k in RequestKind.values]


@router.get("/inbox/{request_id}", response=RequestOut, summary="One message or application")
def get_request(request, request_id: UUID):
    require(request, Perm.INBOX)
    return _out(get_object_or_404(_qs(), id=request_id))


class DecideIn(Schema):
    note: str = Field("", max_length=2000)


def _decide(request, request_id: UUID, action: str, change) -> dict:
    require(request, Perm.INBOX)
    req = get_object_or_404(_qs(), id=request_id)
    before = audit.snapshot(req)
    try:
        req, note = change(req)
    except InboxRefused as e:
        raise HttpError(409, str(e)) from None
    audit.record(request, f"request.{action}", req, before=before, after=audit.snapshot(req))
    return _out(_qs().get(pk=req.pk), note=note)


@router.post("/inbox/{request_id}/review", response=DecidedOut, summary="Mark as read")
def review(request, request_id: UUID):
    return _decide(request, request_id, "review", lambda r: (inbox.mark_reviewed(r, staff=request.user), ""))


@router.post("/inbox/{request_id}/accept", response=DecidedOut, summary="Accept an application or sign-up")
def accept(request, request_id: UUID):
    """Centre and Foundation sign-ups become members (and, for a centre, get
    the welcome with its group links)."""
    return _decide(request, request_id, "accept", lambda r: inbox.accept(r, staff=request.user))


@router.post("/inbox/{request_id}/decline", response=DecidedOut, summary="Decline an application or sign-up")
def decline(request, request_id: UUID, body: DecideIn):
    return _decide(request, request_id, "decline",
                   lambda r: (inbox.decline(r, staff=request.user, note=body.note), ""))


# --- Newsletter subscribers (website team) -------------------------------------------------


class SubscriberOut(Schema):
    id: UUID
    list: str
    email: str
    source: str
    person_id: UUID | None
    consented_at: datetime
    unsubscribed_at: datetime | None


class SubscriberFilters(Schema):
    list: str | None = None
    active: bool | None = None
    q: str | None = Field(None, max_length=100)


@router.get("/subscribers", response=PageOut[SubscriberOut], summary="Newsletter subscribers")
def subscribers(request, filters: Query[SubscriberFilters], page: Query[PageIn]):
    require(request, Perm.CONTENT)
    qs = Subscription.objects.all()
    if filters.list:
        qs = qs.filter(list=filters.list)
    if filters.active is not None:
        qs = qs.filter(unsubscribed_at__isnull=filters.active)
    if filters.q:
        qs = qs.filter(email__icontains=filters.q.strip().lower())
    return paginate(qs.order_by("-consented_at"), page)


@router.post("/subscribers/{subscription_id}/unsubscribe", response=SubscriberOut, summary="Unsubscribe someone")
def unsubscribe_someone(request, subscription_id: UUID):
    require(request, Perm.CONTENT)
    sub = get_object_or_404(Subscription, id=subscription_id)
    before = audit.snapshot(sub)
    sub = inbox.unsubscribe(inbox.unsubscribe_token(sub))
    audit.record(request, "subscription.unsubscribe", sub, before=before, after=audit.snapshot(sub))
    return sub
