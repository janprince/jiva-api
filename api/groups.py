"""Groups in the app (design 15), for anyone signed in: find a group, ask to
join, belong, leave. The rules are in apps/community/groups.py.

The chat link, the leader's latest note and the member list are for members
only; a member who switched off `show_name_in_groups` is listed without a name.
"""

from datetime import datetime
from uuid import UUID

from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Field, Query, Router, Schema, Status

from apps.community import groups as svc
from apps.community.models import CentreAffiliation, CommunityGroup, GroupKind, GroupMember, GroupWatch

from .security import signed_in_account

router = Router(tags=["groups"])

MemberStatus = GroupMember.Status


class GroupsCentreRef(Schema):
    id: UUID
    name: str


class GroupsRequestOut(Schema):
    status: str
    message: str
    requested_at: datetime
    decided_at: datetime | None
    decision_note: str = Field(description="The leader's message, on a declined request only.")


class GroupsGroupOut(Schema):
    id: UUID
    name: str
    description: str
    kind: str = Field(description=", ".join(GroupKind.values))
    image: str | None
    centre: GroupsCentreRef | None
    is_online: bool
    location: str
    meeting_weekday: int | None = Field(description="1 Monday … 7 Sunday.")
    meeting_start: str | None = Field(description="HH:MM, the centre's clock.")
    meeting_end: str | None
    meeting_note: str
    next_meeting: datetime | None
    next_meeting_end: datetime | None
    leader_name: str
    capacity: int | None
    member_count: int
    places_left: int | None
    is_full: bool
    my_status: str | None = Field(description="PENDING, APPROVED, DECLINED, or null.")
    my_request: GroupsRequestOut | None
    watching: bool


class NoteOut(Schema):
    body: str
    author_name: str
    created_at: datetime


class GroupDetailOut(GroupsGroupOut):
    member_since: datetime | None
    whatsapp_link: str | None = Field(description="Members only.")
    latest_note: NoteOut | None = Field(description="Members only.")
    similar: list[GroupsGroupOut] = Field(description="Up to three open groups of the same kind; empty for members.")


class MyGroupsOut(Schema):
    groups: list[GroupsGroupOut] = Field(description="Groups I belong to, by name.")
    requests: list[GroupsGroupOut] = Field(description="Requests waiting or declined, newest first.")


class FellowOut(Schema):
    first_name: str = Field(description="Empty when they keep their name hidden.")
    hidden: bool
    centre: str
    is_you: bool


class JoinIn(Schema):
    message: str = Field("", max_length=1000)


def _hhmm(t) -> str | None:
    return t.strftime("%H:%M") if t else None


def out(g: CommunityGroup, m: GroupMember | None = None, watching: bool = False, now=None) -> dict:
    start, end = svc.next_meeting(g, now)
    request = None
    if m is not None:
        request = GroupsRequestOut(status=m.status, message=m.message, requested_at=m.requested_at,
                             decided_at=m.decided_at,
                             decision_note=m.decision_note if m.status == MemberStatus.DECLINED else "")
    return dict(
        id=g.id, name=g.name, description=g.description, kind=g.kind,
        image=(g.image.thumbnail or None) if g.image_id else None,
        centre=GroupsCentreRef(id=g.centre.id, name=g.centre.name) if g.centre_id else None,
        is_online=g.is_online, location=g.location, meeting_weekday=g.meeting_weekday,
        meeting_start=_hhmm(g.meeting_start), meeting_end=_hhmm(g.meeting_end), meeting_note=g.meeting_note,
        next_meeting=start, next_meeting_end=end, leader_name=g.leader_name, capacity=g.capacity,
        member_count=svc.member_count(g), places_left=svc.places_left(g), is_full=svc.is_full(g),
        my_status=m.status if m else None, my_request=request, watching=watching,
    )


def _active():
    return svc.with_counts(CommunityGroup.objects.filter(is_active=True).select_related("centre", "image"))


def _person(request):
    return signed_in_account(request).person


def _mine(person) -> dict:
    return {m.group_id: m for m in GroupMember.objects.filter(person=person)}


def _watching(person) -> set:
    return set(GroupWatch.objects.filter(person=person).values_list("group_id", flat=True))


def _group(group_id: UUID) -> CommunityGroup:
    return get_object_or_404(_active(), pk=group_id)


def _fresh(group_id: UUID, person) -> dict:
    g = _group(group_id)
    m = GroupMember.objects.filter(group=g, person=person).first()
    return out(g, m, GroupWatch.objects.filter(group=g, person=person).exists())


@router.get("", response=list[GroupsGroupOut], summary="Groups")
def list_groups(request, kind: str | None = Query(None, description=", ".join(GroupKind.values)),
                q: str | None = Query(None, max_length=100)):
    """Active groups by name, each with the caller's own status."""
    person = _person(request)
    rows = _active()
    if kind:
        rows = rows.filter(kind=kind.upper())
    if q and q.strip():
        rows = rows.filter(Q(name__icontains=q.strip()) | Q(centre__name__icontains=q.strip()))
    mine, watching, now = _mine(person), _watching(person), timezone.now()
    return [out(g, mine.get(g.id), g.id in watching, now) for g in rows.order_by("name")]


@router.get("/mine", response=MyGroupsOut, summary="My groups and requests")
def my_groups(request):
    person = _person(request)
    mine, now = _mine(person), timezone.now()
    groups, requests = [], []
    for g in _active().filter(id__in=mine.keys()).order_by("name"):
        m = mine[g.id]
        (groups if m.status == MemberStatus.APPROVED else requests).append(out(g, m, False, now))
    requests.sort(key=lambda r: r["my_request"].requested_at, reverse=True)
    return MyGroupsOut(groups=groups, requests=requests)


@router.get("/{group_id}", response=GroupDetailOut, summary="A group")
def get_group(request, group_id: UUID):
    person = _person(request)
    g = _group(group_id)
    m = GroupMember.objects.filter(group=g, person=person).first()
    data = out(g, m, GroupWatch.objects.filter(group=g, person=person).exists())
    member = m is not None and m.status == MemberStatus.APPROVED
    note = g.notes.first() if member else None
    similar = []
    if not member:
        mine = _mine(person)
        for other in _active().filter(kind=g.kind).exclude(pk=g.pk).order_by("name")[:12]:
            if not svc.is_full(other) and other.id not in mine:
                similar.append(out(other))
            if len(similar) == 3:
                break
    data.update(member_since=m.decided_at if member else None,
                whatsapp_link=(g.whatsapp_link or None) if member else None,
                latest_note=NoteOut(body=note.body, author_name=note.author_name, created_at=note.created_at)
                if note else None,
                similar=similar)
    return data


@router.post("/{group_id}/join", response={201: GroupsGroupOut}, summary="Ask to join")
def join(request, group_id: UUID, body: JoinIn):
    """422 codes: `already_member`, `already_requested`, `full`."""
    person = _person(request)
    svc.ask_to_join(_group(group_id), person, body.message)
    return Status(201, _fresh(group_id, person))


@router.delete("/{group_id}/join", response=GroupsGroupOut, summary="Withdraw a waiting request")
def withdraw(request, group_id: UUID):
    """422 code: `not_waiting`."""
    person = _person(request)
    svc.withdraw(_group(group_id), person)
    return _fresh(group_id, person)


@router.post("/{group_id}/leave", response=GroupsGroupOut, summary="Leave a group")
def leave(request, group_id: UUID):
    """422 code: `not_member`. They may ask to join again."""
    person = _person(request)
    svc.leave(_group(group_id), person)
    return _fresh(group_id, person)


@router.put("/{group_id}/watch", response=GroupsGroupOut, summary="Tell me when a place opens")
def watch(request, group_id: UUID):
    person = _person(request)
    svc.watch(_group(group_id), person, True)
    return _fresh(group_id, person)


@router.delete("/{group_id}/watch", response=GroupsGroupOut, summary="Stop waiting for a place")
def unwatch(request, group_id: UUID):
    person = _person(request)
    svc.watch(_group(group_id), person, False)
    return _fresh(group_id, person)


@router.get("/{group_id}/members", response=list[FellowOut], summary="Fellow members")
def members(request, group_id: UUID):
    """Members only (404 otherwise): first names and centres, by name."""
    person = _person(request)
    g = _group(group_id)
    get_object_or_404(GroupMember, group=g, person=person, status=MemberStatus.APPROVED)
    rows = list(GroupMember.objects.filter(group=g, status=MemberStatus.APPROVED).select_related("person")
                .order_by("person__given_name", "person__display_name"))
    centres = dict(CentreAffiliation.objects.filter(person_id__in=[m.person_id for m in rows], is_primary=True,
                                                     left_at__isnull=True).values_list("person_id", "centre__name"))
    return [FellowOut(first_name=svc.first_name(m.person) if m.person.show_name_in_groups else "",
                      hidden=not m.person.show_name_in_groups, centre=centres.get(m.person_id, ""),
                      is_you=m.person_id == person.id) for m in rows]
