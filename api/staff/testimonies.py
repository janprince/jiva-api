"""Testimonies shared in the app (Perm.CONTENT, the website team): review,
suggest a shorter version (it goes live only when the writer approves it),
publish the writer's own words, or decline with a reason the writer sees.
Every decision is audited. The rules are in apps/community/testimonies.py."""

from datetime import datetime
from uuid import UUID

from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from ninja import Field, Query, Router, Schema

from apps.community import testimonies as svc
from apps.community.models import Testimony, TestimonyStatus
from apps.staff import audit
from apps.staff.permissions import Perm

from .base import PageIn, PageOut, paginate, require

router = Router(tags=["staff: testimonies"])


class StaffTestimoniesRef(Schema):
    id: UUID
    name: str


class StaffTestimonyOut(Schema):
    id: UUID
    person: StaffTestimoniesRef | None
    centre: StaffTestimoniesRef | None
    title: str
    body: str
    theme: str
    status: str
    name_display: str
    author_name: str = Field(description="As shown in the app.")
    website_consent: bool = Field(description="May also be used on the website and in print.")
    suggested_body: str
    editor_note: str
    writer_kept_original: bool
    decline_reason: str
    health_note: bool
    published_at: datetime | None
    reviewed_by: str | None
    created_at: datetime


class StaffTestimoniesFilters(Schema):
    status: str | None = Field(None, description=", ".join(TestimonyStatus.values))
    theme: str | None = None
    website_consent: bool | None = None
    q: str | None = Field(None, max_length=100, description="Title or the shown name.")


class SuggestIn(Schema):
    body: str = Field(..., max_length=20000, description="The shorter version, for the writer to approve.")
    note: str = Field("", max_length=500, description="Shown to the writer.")


class PublishIn(Schema):
    health_note: bool | None = Field(None, description='Show "A personal experience, not medical advice".')


class StaffTestimoniesDeclineIn(Schema):
    reason: str = Field("", max_length=500, description="Shown to the writer.")


def _qs():
    return Testimony.objects.select_related("person", "centre", "reviewed_by__person")


def _out(t: Testimony) -> dict:
    return dict(id=t.id, person=StaffTestimoniesRef(id=t.person.id, name=t.person.name) if t.person_id else None,
                centre=StaffTestimoniesRef(id=t.centre.id, name=t.centre.name) if t.centre_id else None, title=t.title, body=t.body,
                theme=t.theme, status=t.status, name_display=t.name_display, author_name=t.author_name,
                website_consent=t.website_consent, suggested_body=t.suggested_body, editor_note=t.editor_note,
                writer_kept_original=t.writer_kept_original, decline_reason=t.decline_reason,
                health_note=t.health_note, published_at=t.published_at,
                reviewed_by=t.reviewed_by.person.name if t.reviewed_by_id else None, created_at=t.created_at)


@router.get("/testimonies", response=PageOut[StaffTestimonyOut], summary="Testimonies from the app")
def list_testimonies(request, filters: Query[StaffTestimoniesFilters], page: Query[PageIn]):
    """Waiting ones (SUBMITTED, IN_REVIEW) oldest first; otherwise newest first."""
    require(request, Perm.CONTENT)
    qs = _qs()
    if filters.status:
        qs = qs.filter(status=filters.status.upper())
    if filters.theme:
        qs = qs.filter(theme=filters.theme.upper())
    if filters.website_consent is not None:
        qs = qs.filter(website_consent=filters.website_consent)
    if filters.q:
        q = filters.q.strip()
        qs = qs.filter(Q(title__icontains=q) | Q(author_name__icontains=q))
    waiting = (filters.status or "").upper() in (TestimonyStatus.SUBMITTED, TestimonyStatus.IN_REVIEW)
    return paginate(qs.order_by("created_at" if waiting else "-created_at"), page, _out)


@router.get("/testimonies/{testimony_id}", response=StaffTestimonyOut, summary="A testimony")
def get_testimony(request, testimony_id: UUID):
    require(request, Perm.CONTENT)
    return _out(get_object_or_404(_qs(), pk=testimony_id))


def _act(request, testimony_id: UUID, action: str, change) -> dict:
    require(request, Perm.CONTENT)
    t = get_object_or_404(Testimony, pk=testimony_id)
    before = audit.snapshot(t)
    with transaction.atomic():
        t = change(t)
        audit.record(request, f"testimony.{action}", t, before=before, after=audit.snapshot(t))
    return _out(_qs().get(pk=t.pk))


@router.post("/testimonies/{testimony_id}/review", response=StaffTestimonyOut, summary="Start reviewing")
def review(request, testimony_id: UUID):
    return _act(request, testimony_id, "review", lambda t: svc.start_review(t, request.user))


@router.post("/testimonies/{testimony_id}/suggest", response=StaffTestimonyOut, summary="Suggest a shorter version")
def suggest(request, testimony_id: UUID, body: SuggestIn):
    """The writer approves it (it goes live) or keeps their own; it is not
    shown meanwhile. 422 codes: `no_change`, `closed`."""
    return _act(request, testimony_id, "suggest", lambda t: svc.suggest_edit(t, request.user, body.body, body.note))


@router.post("/testimonies/{testimony_id}/publish", response=StaffTestimonyOut, summary="Publish")
def publish(request, testimony_id: UUID, body: PublishIn):
    """The writer's own words. 422 codes: `awaiting_writer` (an edit is
    waiting for them), `closed`."""
    return _act(request, testimony_id, "publish", lambda t: svc.publish(t, request.user, body.health_note))


@router.post("/testimonies/{testimony_id}/decline", response=StaffTestimonyOut, summary="Decline")
def decline(request, testimony_id: UUID, body: StaffTestimoniesDeclineIn):
    """Also takes down a published one. 422 code `closed`."""
    return _act(request, testimony_id, "decline", lambda t: svc.decline(t, request.user, body.reason))
