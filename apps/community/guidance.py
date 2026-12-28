"""
Guidance requests (app design 12): a person writes privately to the master
for guidance or prayer, and the reply comes back in the app.

- Only the writer and staff with Perm.GUIDANCE ever read a thread. Nothing
  here logs a title or a message body.
- Replies are signed as the master's; staff names never reach the app.
- A person may have five open requests at once. Withdrawing is possible until
  a reply arrives; "Thank you, close" once one has.
- Refusals the app acts on are ValidationErrors with a `code` (422).
"""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.identity.models import Account
from apps.people.models import Person

from .models import (GUIDANCE_BODY_MAX, GUIDANCE_TITLE_MAX, ClosedBy, GuidanceCategory, GuidanceMessage,
                     GuidanceRequest)

MAX_OPEN = 5
Status = GuidanceRequest.Status
Author = GuidanceMessage.Author


def refuse(code: str, message: str):
    raise ValidationError(message, code=code)


def reply_days() -> int:
    """The reply time promised in the app, in days."""
    return int(getattr(settings, "GUIDANCE_REPLY_DAYS", 14))


def active_categories():
    return GuidanceCategory.objects.filter(is_active=True)


def _body(body: str) -> str:
    body = (body or "").strip()
    if not body:
        refuse("body_required", "Write your request first.")
    if len(body) > GUIDANCE_BODY_MAX:
        refuse("body_too_long", "Your request is too long.")
    return body


def _new_reference(skip: int = 0) -> str:
    year = timezone.localdate().year
    n = GuidanceRequest.objects.filter(reference__startswith=f"G-{year}-").count() + 1 + skip
    return f"G-{year}-{n:04d}"


def create(person: Person, *, kind: str, title: str, body: str, category: GuidanceCategory | None = None,
           follow_up_of: GuidanceRequest | None = None) -> GuidanceRequest:
    if kind not in GuidanceRequest.Kind.values:
        refuse("bad_kind", "Unknown kind of request.")
    title = (title or "").strip()
    if not title:
        refuse("title_required", "Give your request a short title.")
    if len(title) > GUIDANCE_TITLE_MAX:
        refuse("title_too_long", "The title is too long.")
    body = _body(body)
    if category is not None and not category.is_active:
        category = None
    if follow_up_of is not None and follow_up_of.person_id != person.pk:
        follow_up_of = None
    for attempt in range(5):  # two requests at once may pick the same reference
        try:
            with transaction.atomic():
                Person.objects.select_for_update().filter(pk=person.pk).first()  # one at a time per person
                if GuidanceRequest.objects.filter(person=person, status__in=GuidanceRequest.OPEN).count() >= MAX_OPEN:
                    refuse("too_many", "You have several requests waiting. Please wait for a reply first.")
                r = GuidanceRequest.objects.create(person=person, kind=kind, title=title, category=category,
                                                   follow_up_of=follow_up_of, reference=_new_reference(attempt))
                GuidanceMessage.objects.create(request=r, author=Author.MEMBER, body=body)
                return r
        except IntegrityError:
            if attempt == 4:
                raise
    raise AssertionError("unreachable")


def _locked(r: GuidanceRequest) -> GuidanceRequest:
    return GuidanceRequest.objects.select_for_update().get(pk=r.pk)


@transaction.atomic
def add(r: GuidanceRequest, body: str) -> GuidanceMessage:
    """"Add something to this request", while it is open."""
    r = _locked(r)
    if not r.is_open:
        refuse("closed", "This request is no longer open. Ask a follow-up instead.")
    m = GuidanceMessage.objects.create(request=r, author=Author.MEMBER, body=_body(body))
    r.save(update_fields=["updated_at"])
    return m


@transaction.atomic
def withdraw(r: GuidanceRequest) -> GuidanceRequest:
    r = _locked(r)
    if not r.is_open:
        refuse("not_open", "Only a request still waiting can be withdrawn.")
    r.status, r.closed_at, r.closed_by = Status.WITHDRAWN, timezone.now(), ClosedBy.MEMBER
    r.save()
    return r


@transaction.atomic
def close(r: GuidanceRequest, helpful: bool | None = None) -> GuidanceRequest:
    r = _locked(r)
    if r.status != Status.ANSWERED:
        refuse("not_answered", "Only an answered request can be closed.")
    r.status, r.closed_at, r.closed_by = Status.CLOSED, timezone.now(), ClosedBy.MEMBER
    if helpful is not None:
        r.helpful = helpful
    r.save()
    return r


def set_helpful(r: GuidanceRequest, helpful: bool) -> GuidanceRequest:
    if r.status not in (Status.ANSWERED, Status.CLOSED):
        refuse("not_answered", "There is no reply yet.")
    r.helpful = helpful
    r.save(update_fields=["helpful", "updated_at"])
    return r


def mark_read(r: GuidanceRequest, *, by_staff: bool) -> int:
    """The other side's letters are read."""
    author = Author.MEMBER if by_staff else Author.STAFF
    return r.messages.filter(author=author, read_at__isnull=True).update(read_at=timezone.now())


# --- Staff -----------------------------------------------------------------------------------


@transaction.atomic
def with_master(r: GuidanceRequest, staff: Account) -> GuidanceRequest:
    r = _locked(r)
    if r.status == Status.SENT:
        r.status, r.with_master_at = Status.WITH_MASTER, timezone.now()
        r.assigned_to = r.assigned_to or staff
        r.save()
    return r


@transaction.atomic
def reply(r: GuidanceRequest, staff: Account, body: str, suggested_item=None) -> GuidanceMessage:
    """The answer: the request is ANSWERED (D-380: the writer is told once push exists)."""
    r = _locked(r)
    if r.status == Status.WITHDRAWN:
        refuse("withdrawn", "The writer withdrew this request.")
    m = GuidanceMessage.objects.create(request=r, author=Author.STAFF, staff=staff, body=_body(body),
                                       suggested_item=suggested_item)
    now = timezone.now()
    r.status, r.answered_at, r.closed_at, r.closed_by = Status.ANSWERED, now, None, ""
    r.with_master_at = r.with_master_at or now
    r.assigned_to = r.assigned_to or staff
    r.save()
    return m


@transaction.atomic
def staff_close(r: GuidanceRequest) -> GuidanceRequest:
    r = _locked(r)
    if r.status in (Status.CLOSED, Status.WITHDRAWN):
        refuse("not_open", "This request is already closed.")
    r.status, r.closed_at, r.closed_by = Status.CLOSED, timezone.now(), ClosedBy.STAFF
    r.save()
    return r
