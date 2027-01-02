"""Changes people ask for to their own record (Perm.PEOPLE_EDIT; centre
leaders see their centre's people): the queue, and a decision per field.
Approved fields are written together; a decline needs a reason the person
sees in the app."""

from datetime import datetime
from uuid import UUID

from django.db import transaction
from django.shortcuts import get_object_or_404
from ninja import Field, Query, Router, Schema
from ninja.errors import HttpError

from apps.core import storage
from apps.people import changes
from apps.people.models import ProfileChangeRequest
from apps.staff import audit
from apps.staff.permissions import Perm

from .base import PageIn, PageOut, paginate, require

router = Router(tags=["staff: people"])


class StaffProfileChangesPersonRef(Schema):
    id: UUID
    name: str


class StaffChangeOut(Schema):
    field: str
    before: str
    after: str
    before_label: str
    after_label: str
    status: str
    reason: str
    record_changed: bool = Field(description="The record no longer holds the value they saw: check before approving.")
    before_url: str | None = Field(None, description="PHOTO only: a link to the photo then (five minutes).")
    after_url: str | None = Field(None, description="PHOTO only: a link to the photo asked for (five minutes).")


class StaffChangeRequestOut(Schema):
    id: UUID
    person: StaffProfileChangesPersonRef
    status: str
    note: str
    created_at: datetime
    reviewed_by: str | None
    reviewed_at: datetime | None
    changes: list[StaffChangeOut]


def _photo_url(change, key: str) -> str | None:
    """Only while the file may still exist: the current photo, or one still waiting."""
    if change.field != "PHOTO" or not key or not storage.is_configured():
        return None
    if change.status != "PENDING" and key != change.person.photo:
        return None
    return storage.download_url(key)


def _out(req: ProfileChangeRequest) -> StaffChangeRequestOut:
    now = changes.current_values(req.person)
    return StaffChangeRequestOut(
        id=req.id, person={"id": req.person.id, "name": req.person.name}, status=req.status, note=req.note,
        created_at=req.created_at, reviewed_by=req.reviewed_by.person.name if req.reviewed_by else None,
        reviewed_at=req.reviewed_at,
        changes=[StaffChangeOut(field=c.field, before=c.before, after=c.after, before_label=c.before_label,
                                after_label=c.after_label, status=c.status, reason=c.reason,
                                record_changed=c.status == "PENDING" and now[c.field] != c.before,
                                before_url=_photo_url(c, c.before), after_url=_photo_url(c, c.after))
                 for c in req.changes.all()],
    )


def _qs(request):
    return ProfileChangeRequest.objects.filter(person__in=request.staff.people(Perm.PEOPLE_EDIT)).select_related(
        "person", "reviewed_by__person").prefetch_related("changes")


class StaffProfileChangesFilters(Schema):
    status: str | None = Field("PENDING", description="PENDING (default), APPROVED, PARTLY_APPROVED, DECLINED, "
                                                      "WITHDRAWN; empty for all.")
    person_id: UUID | None = None


@router.get("/profile-changes", response=PageOut[StaffChangeRequestOut], summary="Changes people asked for")
def list_changes(request, filters: Query[StaffProfileChangesFilters], page: Query[PageIn]):
    """Waiting requests oldest first; others newest first."""
    require(request, Perm.PEOPLE_EDIT)
    qs = _qs(request)
    if filters.status:
        qs = qs.filter(status=filters.status)
    if filters.person_id:
        qs = qs.filter(person_id=filters.person_id)
    qs = qs.order_by("created_at", "id") if filters.status == "PENDING" else qs.order_by("-created_at", "-id")
    return paginate(qs, page, _out)


@router.get("/profile-changes/{request_id}", response=StaffChangeRequestOut, summary="A change request")
def get_change(request, request_id: UUID):
    require(request, Perm.PEOPLE_EDIT)
    return _out(get_object_or_404(_qs(request), id=request_id))


class DecisionIn(Schema):
    field: str
    approve: bool
    reason: str = Field("", max_length=2000, description="Needed to decline; the person sees it.")


class StaffProfileChangesDecideIn(Schema):
    decisions: list[DecisionIn] = Field(..., min_length=1, description="Fields not named stay waiting.")


@router.post("/profile-changes/{request_id}/decide", response=StaffChangeRequestOut,
             summary="Approve or decline each field")
def decide(request, request_id: UUID, body: StaffProfileChangesDecideIn):
    require(request, Perm.PEOPLE_EDIT)
    with transaction.atomic():
        req = get_object_or_404(_qs(request), id=request_id)
        before = {"request": audit.snapshot(req), "person": audit.snapshot(req.person)}
        try:
            req = changes.decide(req, {d.field: (d.approve, d.reason) for d in body.decisions}, staff=request.user)
        except changes.ChangeRefused as e:
            raise HttpError(409, str(e)) from None
        req.person.refresh_from_db()
        audit.record(request, "profile_change.decide", req, before=before,
                     after={"request": audit.snapshot(req), "person": audit.snapshot(req.person),
                            "decisions": [d.dict() for d in body.decisions]})
    return _out(_qs(request).get(pk=req.pk))
