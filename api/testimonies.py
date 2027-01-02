"""Testimonies (app design 17). Anyone may read what is published; signed-in
people share their own and follow them through moderation. An anonymous
testimony never carries the writer's name; the writer's contact details are
never in a response. The rules are in apps/community/testimonies.py."""

from datetime import datetime
from uuid import UUID

from django.shortcuts import get_object_or_404
from ninja import Field, Query, Router, Schema, Status

from apps.community import testimonies as svc
from apps.community.models import NameDisplay, Testimony, TestimonyTheme

from .security import bearer_auth, optional_bearer_auth, signed_in_account

router = Router(tags=["testimonies"], auth=bearer_auth)

PAGE = 30
TestimonyStatus = Testimony.Status


class PublicOut(Schema):
    id: UUID
    title: str
    body: str
    theme: str = Field(description=", ".join(TestimonyTheme.values))
    author_name: str | None = Field(description="Null when anonymous.")
    anonymous: bool
    centre: str
    published_at: datetime | None
    health_note: bool = Field(description='Show "A personal experience, not medical advice".')


class TestimoniesFeedOut(Schema):
    results: list[PublicOut]
    next_page: int | None


class MineOut(PublicOut):
    status: str = Field(description=", ".join(TestimonyStatus.values))
    name_display: str = Field(description=", ".join(NameDisplay.values))
    website_consent: bool
    submitted_at: datetime
    suggested_body: str = Field(description="The editor's version, while waiting for the writer.")
    editor_note: str
    decline_reason: str
    can_withdraw: bool


class TestimoniesNewIn(Schema):
    title: str = Field("", max_length=1000)
    body: str = Field("", max_length=20000)
    theme: str = ""
    name_display: str | None = Field(None, description="SHORT, FULL or ANONYMOUS; default from the privacy switch.")
    website_consent: bool = False
    consent: bool = Field(False, description="Must be true: agreement to publication in the app.")


def public(t: Testimony) -> dict:
    anonymous = t.name_display == NameDisplay.ANONYMOUS
    return dict(id=t.id, title=t.title, body=t.body, theme=t.theme, author_name=None if anonymous else t.author_name,
                anonymous=anonymous, centre=t.centre.name if t.centre_id else "",
                published_at=t.published_at, health_note=t.health_note)


def mine(t: Testimony) -> dict:
    suggested = t.status == TestimonyStatus.CHANGES_SUGGESTED
    return dict(public(t), author_name=t.author_name, status=t.status, name_display=t.name_display,
                website_consent=t.website_consent, submitted_at=t.created_at,
                suggested_body=t.suggested_body if suggested else "", editor_note=t.editor_note if suggested else "",
                decline_reason=t.decline_reason if t.status == TestimonyStatus.DECLINED else "",
                can_withdraw=t.status not in svc.CLOSED)


def _published():
    return Testimony.objects.filter(status=TestimonyStatus.PUBLISHED).select_related("centre").order_by("-published_at", "-id")


def _own(request, testimony_id: UUID) -> Testimony:
    return get_object_or_404(Testimony.objects.select_related("centre"), pk=testimony_id,
                             person=signed_in_account(request).person)


@router.get("", response=TestimoniesFeedOut, auth=optional_bearer_auth, summary="Published testimonies")
def feed(request, theme: str | None = Query(None, description=", ".join(TestimonyTheme.values)),
         page: int = Query(1, ge=1)):
    """Newest first, 30 a page."""
    rows = _published()
    if theme:
        rows = rows.filter(theme=theme.upper())
    start = (page - 1) * PAGE
    chunk = list(rows[start:start + PAGE + 1])
    return TestimoniesFeedOut(results=[public(t) for t in chunk[:PAGE]], next_page=page + 1 if len(chunk) > PAGE else None)


@router.post("", response={201: MineOut}, summary="Share a testimony")
def submit(request, body: TestimoniesNewIn):
    """422 codes: `consent_required`, `bad_title`, `bad_body`, `bad_name`."""
    t = svc.submit(signed_in_account(request).person, title=body.title, body=body.body, theme=body.theme,
                   name_display=body.name_display, website_consent=body.website_consent, consent=body.consent)
    return Status(201, mine(_own(request, t.id)))


@router.get("/mine", response=list[MineOut], summary="My testimonies")
def my_testimonies(request):
    """Every status, newest first."""
    rows = Testimony.objects.filter(person=signed_in_account(request).person).select_related("centre")
    return [mine(t) for t in rows.order_by("-created_at")]


@router.get("/mine/{testimony_id}", response=MineOut, summary="One of my testimonies")
def my_testimony(request, testimony_id: UUID):
    return mine(_own(request, testimony_id))


def _act(request, testimony_id: UUID, action) -> dict:
    action(_own(request, testimony_id))
    return mine(_own(request, testimony_id))


@router.post("/mine/{testimony_id}/approve-edit", response=MineOut, summary="Accept the editor's version")
def approve_edit(request, testimony_id: UUID):
    """It goes live. 422 code `no_suggestion` without one."""
    return _act(request, testimony_id, svc.approve_edit)


@router.post("/mine/{testimony_id}/keep-original", response=MineOut, summary="Keep my version")
def keep_original(request, testimony_id: UUID):
    """Back to the editor. 422 code `no_suggestion` without one."""
    return _act(request, testimony_id, svc.keep_original)


@router.post("/mine/{testimony_id}/withdraw", response=MineOut, summary="Withdraw my testimony")
def withdraw(request, testimony_id: UUID):
    """At any time, also after publishing. 422 code `closed` once declined."""
    return _act(request, testimony_id, svc.withdraw)


@router.get("/{testimony_id}", response=PublicOut, auth=optional_bearer_auth, summary="A published testimony")
def get_testimony(request, testimony_id: UUID):
    return public(get_object_or_404(_published(), pk=testimony_id))
