"""
Groups (app design 15): find a group, ask to join, belong, leave. Shared by
the app endpoints (api/groups.py) and the staff ones (api/staff/groups.py).

- Joining is always a request a leader approves; only APPROVED is membership.
- A full group takes no new requests and approves no more members.
- "Tell me when a place opens" is a follow, not a queue: it ends when they
  ask to join, or when a place opens (D-380: the notice itself waits for push).
- Leaving or being removed deletes the row, so they may ask again.
- Refusals the app acts on are ValidationErrors with a `code` (422).
"""

from datetime import datetime, timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from apps.identity.models import Account
from apps.people.models import Person

from .models import CommunityGroup, GroupMember, GroupNote, GroupWatch

MESSAGE_MAX = 255

Status = GroupMember.Status


def refuse(code: str, message: str):
    raise ValidationError(message, code=code)


def with_counts(qs):
    """Groups with `approved` (members) counted in the same query."""
    return qs.annotate(approved=Count("members", filter=Q(members__status=Status.APPROVED), distinct=True))


def member_count(group: CommunityGroup) -> int:
    if hasattr(group, "approved"):
        return group.approved
    return group.members.filter(status=Status.APPROVED).count()


def places_left(group: CommunityGroup) -> int | None:
    return None if group.capacity is None else max(group.capacity - member_count(group), 0)


def is_full(group: CommunityGroup) -> bool:
    return group.capacity is not None and member_count(group) >= group.capacity


def next_meeting(group: CommunityGroup, now: datetime | None = None) -> tuple[datetime | None, datetime | None]:
    """The next weekly meeting's start and end (in the server's zone, which
    centres keep their clocks in), or (None, None) without a day and time."""
    if not group.meeting_weekday or not group.meeting_start:
        return None, None
    now = timezone.localtime(now or timezone.now())
    day = now.date() + timedelta(days=(group.meeting_weekday - now.isoweekday()) % 7)
    start = datetime.combine(day, group.meeting_start, tzinfo=now.tzinfo)
    if start <= now:
        start += timedelta(days=7)
    end = None
    if group.meeting_end:
        end = datetime.combine(start.date(), group.meeting_end, tzinfo=start.tzinfo)
        end = end if end > start else None
    return start, end


def first_name(person: Person) -> str:
    return person.given_name or (person.name.split() or [""])[0]


# --- The person's side ------------------------------------------------------------------------


def _locked_group(group: CommunityGroup) -> CommunityGroup:
    return with_counts(CommunityGroup.objects.filter(pk=group.pk)).get()


@transaction.atomic
def ask_to_join(group: CommunityGroup, person: Person, message: str = "") -> GroupMember:
    CommunityGroup.objects.select_for_update().filter(pk=group.pk).first()  # one request at a time per group
    group = _locked_group(group)
    message = (message or "").strip()[:MESSAGE_MAX]
    m = GroupMember.objects.select_for_update().filter(group=group, person=person).first()
    if m and m.status == Status.APPROVED:
        refuse("already_member", "You are already a member of this group.")
    if m and m.status == Status.PENDING:
        refuse("already_requested", "Your request is already waiting for the leader.")
    if is_full(group):
        refuse("full", "This group is full.")
    now = timezone.now()
    if m is None:
        m = GroupMember.objects.create(group=group, person=person, message=message, requested_at=now)
    else:  # declined before: asking again
        m.status, m.message, m.requested_at = Status.PENDING, message, now
        m.decided_at, m.decided_by, m.decision_note = None, None, ""
        m.save()
    GroupWatch.objects.filter(group=group, person=person).delete()
    return m


@transaction.atomic
def withdraw(group: CommunityGroup, person: Person) -> None:
    m = GroupMember.objects.select_for_update().filter(group=group, person=person, status=Status.PENDING).first()
    if m is None:
        refuse("not_waiting", "There is no waiting request to withdraw.")
    m.delete()


@transaction.atomic
def leave(group: CommunityGroup, person: Person) -> None:
    m = GroupMember.objects.select_for_update().filter(group=group, person=person, status=Status.APPROVED).first()
    if m is None:
        refuse("not_member", "You are not a member of this group.")
    m.delete()
    place_opened(group)


def watch(group: CommunityGroup, person: Person, on: bool) -> None:
    if on:
        GroupWatch.objects.get_or_create(group=group, person=person)
    else:
        GroupWatch.objects.filter(group=group, person=person).delete()


def place_opened(group: CommunityGroup) -> int:
    """A place may have opened: those watching are done watching. Returns how
    many were watching (they are to be told once push exists, D-380)."""
    group = _locked_group(group)
    if is_full(group) or not group.is_active:
        return 0
    n, _ = GroupWatch.objects.filter(group=group).delete()
    return n


# --- Staff -----------------------------------------------------------------------------------


@transaction.atomic
def approve(m: GroupMember, staff: Account) -> GroupMember:
    m = GroupMember.objects.select_for_update().get(pk=m.pk)
    if m.status == Status.APPROVED:
        return m
    CommunityGroup.objects.select_for_update().filter(pk=m.group_id).first()
    if is_full(_locked_group(m.group)):
        refuse("full", f'"{m.group.name}" is full ({m.group.capacity} members).')
    m.status, m.decided_at, m.decided_by, m.decision_note = Status.APPROVED, timezone.now(), staff, ""
    m.save()
    GroupWatch.objects.filter(group=m.group_id, person=m.person_id).delete()
    return m


@transaction.atomic
def decline(m: GroupMember, staff: Account, note: str = "") -> GroupMember:
    m = GroupMember.objects.select_for_update().get(pk=m.pk)
    if m.status == Status.APPROVED:
        refuse("already_member", "This person is already a member; remove them instead.")
    m.status, m.decided_at, m.decided_by = Status.DECLINED, timezone.now(), staff
    m.decision_note = (note or "").strip()[:500]
    m.save()
    return m


@transaction.atomic
def remove(m: GroupMember) -> None:
    group = m.group
    m.delete()
    place_opened(group)


def post_note(group: CommunityGroup, body: str, staff: Account, author_name: str = "") -> GroupNote:
    body = (body or "").strip()
    if not body:
        raise ValidationError({"body": "Write the note first."})
    return GroupNote.objects.create(group=group, body=body[:1000], created_by=staff,
                                    author_name=(author_name or group.leader_name or "").strip()[:120])
