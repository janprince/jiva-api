"""Level-up requests from students (Perm.MEMBERSHIPS): the queue, approve
(raises the level; never lowers it) and decline. The student is emailed."""

from datetime import datetime
from uuid import UUID

from django.db import transaction
from django.db.models import OuterRef, Subquery
from django.shortcuts import get_object_or_404
from ninja import Field, Query, Router, Schema
from ninja.errors import HttpError

from apps.memberships import access_requests as rules, services
from apps.memberships.access_requests import AccessRequestRefused
from apps.memberships.models import AccessRequest, Membership
from apps.staff import audit
from apps.staff.permissions import Perm

from .base import PageIn, PageOut, paginate, require

router = Router(tags=["staff: memberships"])


class StudentRef(Schema):
    id: UUID
    name: str


class RequestedCourseRef(Schema):
    id: UUID
    slug: str
    title: str


class AccessRequestOut(Schema):
    id: UUID
    person: StudentRef
    program: str
    requested_level: str
    current_level: str
    course: RequestedCourseRef | None
    approval_refusal: str | None = None
    message: str
    status: str
    decided_by: str | None
    decided_at: datetime | None
    decision_note: str
    created_at: datetime


def _out(r: AccessRequest) -> AccessRequestOut:
    refusal = None
    if r.status == AccessRequest.Status.PENDING:
        refusal = rules.approval_refusal(r.requested_level, r.active_level)
    return AccessRequestOut(
        approval_refusal=refusal,
        id=r.id, person={"id": r.person.id, "name": r.person.name}, program=r.program.code,
        requested_level=r.requested_level, current_level=r.current_level,
        course={"id": r.course.id, "slug": r.course.slug, "title": r.course.title} if r.course else None,
        message=r.message, status=r.status, decided_by=r.decided_by.person.name if r.decided_by else None,
        decided_at=r.decided_at, decision_note=r.decision_note, created_at=r.created_at)


def _qs(request):
    people = request.staff.people(Perm.MEMBERSHIPS)
    active = Membership.objects.filter(person_id=OuterRef("person_id"), program_id=OuterRef("program_id"))
    active = services.current_memberships(active)
    return AccessRequest.objects.filter(person__in=people).select_related(
        "person", "program", "course", "decided_by__person").annotate(
            active_level=Subquery(active.values("level")[:1]))


class Filters(Schema):
    status: str | None = Field("PENDING", description="PENDING (default), APPROVED or DECLINED; empty for all.")
    program: str | None = None
    person_id: UUID | None = None


@router.get("/access-requests", response=PageOut[AccessRequestOut], summary="Level-up requests")
def list_requests(request, filters: Query[Filters], page: Query[PageIn]):
    """Waiting requests oldest first; decided ones newest first."""
    require(request, Perm.MEMBERSHIPS)
    qs = _qs(request)
    if filters.status:
        qs = qs.filter(status=filters.status)
    if filters.program:
        qs = qs.filter(program__code=filters.program)
    if filters.person_id:
        qs = qs.filter(person_id=filters.person_id)
    qs = qs.order_by("created_at", "id") if filters.status == "PENDING" else qs.order_by("-created_at", "-id")
    return paginate(qs, page, _out)


class DecideIn(Schema):
    note: str = Field("", max_length=2000, description="Included in the email to the student.")


@transaction.atomic
def _decide(request, request_id: UUID, action: str, change) -> AccessRequestOut:
    require(request, Perm.MEMBERSHIPS)
    req = get_object_or_404(_qs(request).select_for_update(of=("self",)), id=request_id)
    before = audit.snapshot(req)
    try:
        req = change(req)
    except AccessRequestRefused as e:
        raise HttpError(409, str(e)) from None
    audit.record(request, f"access_request.{action}", req, before=before, after=audit.snapshot(req))
    return _out(_qs(request).get(pk=req.pk))


@router.post("/access-requests/{request_id}/approve", response=AccessRequestOut, summary="Approve: raise the level")
def approve(request, request_id: UUID, body: DecideIn):
    return _decide(request, request_id, "approve", lambda r: rules.approve(r, staff=request.user, note=body.note))


@router.post("/access-requests/{request_id}/decline", response=AccessRequestOut, summary="Decline")
def decline(request, request_id: UUID, body: DecideIn):
    return _decide(request, request_id, "decline", lambda r: rules.decline(r, staff=request.user, note=body.note))
