"""App groups (Perm.GROUPS): the groups themselves, join requests, members
and leader notes. Centre leaders reach only their centre's groups; a group
without a centre is for staff who hold the permission everywhere. Every
change is audited. The rules are in apps/community/groups.py."""

from datetime import datetime, time
from uuid import UUID

from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from ninja import Field, Query, Router, Schema, Status
from ninja.errors import HttpError

from apps.community import groups as svc
from apps.community.models import CommunityGroup, GroupKind, GroupMember, GroupMemberStatus
from apps.staff import audit
from apps.staff.permissions import Perm

from .base import PageIn, PageOut, paginate, require

router = Router(tags=["staff: groups"])

FIELDS = ("name", "description", "kind", "image_id", "centre_id", "meeting_weekday", "meeting_start", "meeting_end",
          "meeting_note", "location", "is_online", "leader_name", "whatsapp_link", "capacity", "is_active")


class Ref(Schema):
    id: UUID
    name: str


class StaffGroupOut(Schema):
    id: UUID
    name: str
    description: str
    kind: str
    image_id: UUID | None
    centre: Ref | None
    meeting_weekday: int | None
    meeting_start: time | None
    meeting_end: time | None
    meeting_note: str
    location: str
    is_online: bool
    leader_name: str
    whatsapp_link: str
    capacity: int | None
    is_active: bool
    member_count: int
    pending_count: int
    created_at: datetime


class GroupIn(Schema):
    name: str = Field(..., max_length=255)
    description: str = ""
    kind: str = Field(GroupKind.OTHER, description=", ".join(GroupKind.values))
    image_id: UUID | None = None
    centre_id: UUID | None = Field(None, description="Centre leaders must give their own centre.")
    meeting_weekday: int | None = Field(None, ge=1, le=7)
    meeting_start: time | None = None
    meeting_end: time | None = None
    meeting_note: str = ""
    location: str = ""
    is_online: bool = False
    leader_name: str = ""
    whatsapp_link: str = ""
    capacity: int | None = Field(None, ge=1)
    is_active: bool = True


class GroupPatch(Schema):
    name: str | None = Field(None, max_length=255)
    description: str | None = None
    kind: str | None = None
    image_id: UUID | None = None
    centre_id: UUID | None = None
    meeting_weekday: int | None = Field(None, ge=1, le=7)
    meeting_start: time | None = None
    meeting_end: time | None = None
    meeting_note: str | None = None
    location: str | None = None
    is_online: bool | None = None
    leader_name: str | None = None
    whatsapp_link: str | None = None
    capacity: int | None = Field(None, ge=1)
    is_active: bool | None = None


class StaffGroupsMemberOut(Schema):
    id: UUID
    person: Ref
    status: str
    message: str
    decision_note: str
    requested_at: datetime
    decided_at: datetime | None
    decided_by: str | None


class DeclineIn(Schema):
    note: str = Field("", max_length=500, description="Shown to the person in the app.")


class StaffGroupsNoteIn(Schema):
    body: str = Field(..., max_length=1000)
    author_name: str = Field("", max_length=120, description="Defaults to the group's leader name.")


class StaffGroupsNoteOut(Schema):
    id: UUID
    body: str
    author_name: str
    created_at: datetime


class StaffGroupsFilters(Schema):
    centre_id: UUID | None = None
    kind: str | None = None
    is_active: bool | None = None
    has_pending: bool | None = Field(None, description="Only groups with requests waiting.")
    q: str | None = Field(None, max_length=100)


def _scoped(request):
    centres = require(request, Perm.GROUPS).centres(Perm.GROUPS)
    qs = CommunityGroup.objects.select_related("centre").annotate(
        member_total=Count("members", filter=Q(members__status=GroupMemberStatus.APPROVED), distinct=True),
        pending_total=Count("members", filter=Q(members__status=GroupMemberStatus.PENDING), distinct=True))
    return qs if centres is None else qs.filter(centre_id__in=centres)


def _check_centre(request, centre_id) -> None:
    centres = request.staff.centres(Perm.GROUPS)
    if centres is not None and centre_id not in centres:
        raise HttpError(403, "Choose your own centre.")


def _out(g: CommunityGroup) -> dict:
    return dict(id=g.id, name=g.name, description=g.description, kind=g.kind, image_id=g.image_id,
                centre=Ref(id=g.centre.id, name=g.centre.name) if g.centre_id else None,
                meeting_weekday=g.meeting_weekday, meeting_start=g.meeting_start, meeting_end=g.meeting_end,
                meeting_note=g.meeting_note, location=g.location, is_online=g.is_online, leader_name=g.leader_name,
                whatsapp_link=g.whatsapp_link, capacity=g.capacity, is_active=g.is_active,
                member_count=g.member_total, pending_count=g.pending_total, created_at=g.created_at)


def _member_out(m: GroupMember) -> dict:
    return dict(id=m.id, person=Ref(id=m.person.id, name=m.person.name), status=m.status, message=m.message,
                decision_note=m.decision_note, requested_at=m.requested_at, decided_at=m.decided_at,
                decided_by=m.decided_by.person.name if m.decided_by else None)


def _save(request, g: CommunityGroup, data: dict, action: str) -> dict:
    before = audit.snapshot(g)
    for name, value in data.items():
        if value is None and name not in ("image_id", "centre_id", "meeting_weekday", "meeting_start",
                                          "meeting_end", "capacity"):
            continue
        setattr(g, name, value.upper() if name == "kind" and value else value)
    _check_centre(request, g.centre_id)
    g.full_clean()
    with transaction.atomic():
        g.save()
        audit.record(request, action, g, before=before, after=audit.snapshot(g))
    return _out(_scoped(request).get(pk=g.pk))


@router.get("/groups", response=PageOut[StaffGroupOut], summary="Groups")
def list_groups(request, filters: Query[StaffGroupsFilters], page: Query[PageIn]):
    qs = _scoped(request)
    for field in ("centre_id", "kind", "is_active"):
        if (value := getattr(filters, field)) is not None:
            qs = qs.filter(**{field: value.upper() if field == "kind" else value})
    if filters.has_pending:
        qs = qs.filter(pending_total__gt=0)
    if filters.q:
        qs = qs.filter(name__icontains=filters.q.strip())
    return paginate(qs.order_by("name"), page, _out)


@router.post("/groups", response={201: StaffGroupOut}, summary="Add a group")
def create_group(request, body: GroupIn):
    _scoped(request)
    return Status(201, _save(request, CommunityGroup(), body.dict(), "community_group.create"))


@router.get("/groups/{group_id}", response=StaffGroupOut, summary="A group")
def get_group(request, group_id: UUID):
    return _out(get_object_or_404(_scoped(request), pk=group_id))


@router.patch("/groups/{group_id}", response=StaffGroupOut, summary="Edit a group")
def edit_group(request, group_id: UUID, body: GroupPatch):
    """Only the fields sent change; send `is_active: false` to hide it from the app."""
    g = get_object_or_404(_scoped(request), pk=group_id)
    return _save(request, g, body.dict(exclude_unset=True), "community_group.edit")


@router.get("/groups/{group_id}/members", response=list[StaffGroupsMemberOut], summary="Requests and members")
def group_members(request, group_id: UUID, status: str | None = Query(None, description="PENDING, APPROVED, DECLINED")):
    g = get_object_or_404(_scoped(request), pk=group_id)
    qs = g.members.select_related("person", "decided_by__person")
    if status:
        qs = qs.filter(status=status.upper())
    return [_member_out(m) for m in qs.order_by("status", "-requested_at")]


def _membership(request, member_id: UUID) -> GroupMember:
    groups = _scoped(request).values("id")
    return get_object_or_404(GroupMember.objects.select_related("group", "person"), pk=member_id, group_id__in=groups)


def _decide(request, member_id: UUID, action: str, change) -> dict:
    m = _membership(request, member_id)
    before = audit.snapshot(m)
    with transaction.atomic():
        m = change(m)
        audit.record(request, f"group_member.{action}", m, before=before, after=audit.snapshot(m))
    return _member_out(GroupMember.objects.select_related("person", "decided_by__person").get(pk=m.pk))


@router.post("/group-members/{member_id}/approve", response=StaffGroupsMemberOut, summary="Approve a request")
def approve(request, member_id: UUID):
    """422 code `full` when the group has no place."""
    return _decide(request, member_id, "approve", lambda m: svc.approve(m, request.user))


@router.post("/group-members/{member_id}/decline", response=StaffGroupsMemberOut, summary="Decline a request")
def decline(request, member_id: UUID, body: DeclineIn):
    return _decide(request, member_id, "decline", lambda m: svc.decline(m, request.user, body.note))


@router.delete("/group-members/{member_id}", response={204: None}, summary="Remove someone from a group")
def remove(request, member_id: UUID):
    """They may ask to join again."""
    m = _membership(request, member_id)
    with transaction.atomic():
        audit.record(request, "group_member.remove", m, before=audit.snapshot(m), after=None)
        svc.remove(m)
    return Status(204, None)


@router.get("/groups/{group_id}/notes", response=list[StaffGroupsNoteOut], summary="Leader notes")
def notes(request, group_id: UUID):
    return list(get_object_or_404(_scoped(request), pk=group_id).notes.all()[:50])


@router.post("/groups/{group_id}/notes", response={201: StaffGroupsNoteOut}, summary="Post a note to members")
def post_note(request, group_id: UUID, body: StaffGroupsNoteIn):
    """Members see the latest note on the group's page."""
    g = get_object_or_404(_scoped(request), pk=group_id)
    with transaction.atomic():
        note = svc.post_note(g, body.body, request.user, body.author_name)
        audit.record(request, "group_note.create", note, after=audit.snapshot(note))
    return Status(201, note)
