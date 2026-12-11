"""
Editing what the platform publishes: courses, lessons, practices, content,
tags, media, events, campaigns, website blocks and centres.

Each kind of record gets the same five endpoints from `editable(...)`:
list (filters, pages), get, create, edit (only the fields sent), delete.

- Every write is checked with the model's own validation (`full_clean`), so
  choices, unique slugs and the database's rules come back as 422 with the
  fields at fault, not as server errors.
- Only drafts can be deleted. Anything that was published is archived instead
  (set its status), so progress, saved items and links keep working.
- Every write is recorded in audit_log.
"""

import types
from collections.abc import Callable
from uuid import UUID

from django.db import IntegrityError, models, transaction
from django.db.models import ProtectedError
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import ModelSchema, Query, Router, Schema, Status
from ninja.errors import HttpError
from pydantic import create_model

from apps.community.models import Centre
from apps.content.models import TeachingTopic, Campaign, CampaignImage, ContentItem, ContentMedia, ContentTag, Event, EventRsvp, SiteBlock, Tag
from apps.learning.models import Course, Lesson, LessonMedia, LessonPractice, Practice
from apps.media.models import MediaAsset
from apps.office.models import DigitalResource, VolunteerOpportunity
from apps.payments.models import Price
from apps.staff import audit
from apps.staff.permissions import Perm

from .base import PageIn, PageOut, paginate, require

router = Router(tags=["staff: publishing"])

READ_ONLY = ["id", "created_at", "updated_at", "legacy_id"]


def _schemas(model: type[models.Model]):
    """Request and response schemas for `model`, named Staff<Model>In/Patch/Out."""

    def make(suffix: str, **meta_attrs):
        class_name = f"Staff{model.__name__}{suffix}"
        meta = type("Meta", (), {"model": model, "__qualname__": f"{class_name}.Meta", **meta_attrs})

        def body(ns):
            ns.update({"__module__": __name__, "__qualname__": class_name, "Meta": meta})

        return types.new_class(class_name, (ModelSchema,), exec_body=body)

    read_only = [f.name for f in model._meta.concrete_fields if f.name in READ_ONLY]
    return (
        make("In", exclude=read_only),
        make("Patch", exclude=read_only, fields_optional="__all__"),
        make("Out", fields="__all__"),
    )


def _apply(obj: models.Model, data: dict) -> None:
    """Set fields from a request body. Foreign keys arrive as ids; an empty
    value for a text column means its default (usually "")."""
    for name, value in data.items():
        field = obj._meta.get_field(name)
        if value is None and not field.null:
            value = field.get_default()
        setattr(obj, field.attname, value)


def _save(obj: models.Model, prepare: Callable | None) -> None:
    if prepare:
        prepare(obj)
    obj.full_clean()  # ValidationError → 422 (see api/v1.py)
    try:
        with transaction.atomic():
            obj.save()
    except IntegrityError as e:
        raise HttpError(409, f"This conflicts with an existing record: {e.__cause__ or e}") from None


def editable(
    path: str,
    model: type[models.Model],
    *,
    perms: tuple[Perm, ...],
    filters: dict[str, str] | None = None,
    search: tuple[str, ...] = (),
    ordering: tuple[str, ...] = ("-created_at",),
    select: tuple[str, ...] = (),
    prepare: Callable[[models.Model], None] | None = None,
    drafts_only_delete: bool = True,
    any_staff_reads: bool = False,
) -> None:
    """Register list, get, create, edit and delete for `model` at `path`.
    `filters` maps query parameter names to model lookups. With
    `any_staff_reads`, every staff role may list and open them; `perms` still
    guard changes."""
    In, Patch, Out = _schemas(model)
    name = model._meta.db_table
    filters = dict(filters or {})
    filter_fields = {key: (str | None, None) for key in filters}
    if search:
        filter_fields["q"] = (str | None, None)
    Filters = create_model(f"Staff{model.__name__}Filters", __base__=Schema, **filter_fields)

    def queryset():
        return model.objects.select_related(*select).order_by(*ordering)

    def get(object_id):
        return get_object_or_404(queryset(), id=object_id)

    def can_read(request):
        if not any_staff_reads:
            require(request, *perms)

    @router.get(path, response=PageOut[Out], operation_id=f"staff_{name}_list", by_alias=True, summary=f"List {name}")
    def list_(request, page: Query[PageIn], query: Query[Filters]):
        can_read(request)
        qs = queryset()
        for key, value in query.dict().items():
            if value is None:
                continue
            if key == "q":
                q = models.Q()
                for field in search:
                    q |= models.Q(**{f"{field}__icontains": value})
                qs = qs.filter(q)
            else:
                qs = qs.filter(**{filters[key]: value})
        return paginate(qs, page)

    @router.get(f"{path}/{{object_id}}", response=Out, operation_id=f"staff_{name}_get", by_alias=True, summary=f"Get one {name}")
    def get_(request, object_id: UUID):
        can_read(request)
        return get(object_id)

    @router.post(path, response={201: Out}, operation_id=f"staff_{name}_create", by_alias=True, summary=f"Create {name}")
    def create_(request, body: In):
        require(request, *perms)
        obj = model()
        _apply(obj, body.model_dump(exclude_unset=True))
        with transaction.atomic():
            _save(obj, prepare)
            audit.record(request, f"{name}.create", obj, after=audit.snapshot(obj))
        return Status(201, obj)

    @router.patch(f"{path}/{{object_id}}", response=Out, operation_id=f"staff_{name}_update", by_alias=True, summary=f"Edit {name}")
    def update_(request, object_id: UUID, body: Patch):
        require(request, *perms)
        with transaction.atomic():
            obj = get(object_id)
            before = audit.snapshot(obj)
            _apply(obj, body.model_dump(exclude_unset=True))
            _save(obj, prepare)
            audit.record(request, f"{name}.update", obj, before=before, after=audit.snapshot(obj))
        return obj

    @router.delete(f"{path}/{{object_id}}", response={204: None}, operation_id=f"staff_{name}_delete",
                   summary=f"Delete {name}")
    def delete_(request, object_id: UUID):
        require(request, *perms)
        obj = get(object_id)
        if drafts_only_delete and getattr(obj, "status", "DRAFT") != "DRAFT":
            raise HttpError(409, "Only drafts can be deleted. Archive it instead by changing its status.")
        before = audit.snapshot(obj)
        try:
            with transaction.atomic():
                audit.record(request, f"{name}.delete", obj, before=before)
                obj.delete()
        except (ProtectedError, IntegrityError):
            raise HttpError(409, "Other records still use this, so it cannot be deleted.") from None
        return Status(204, None)


def _stamp_publication(item: ContentItem) -> None:
    """Publishing without a time publishes now."""
    if item.status == ContentItem.Status.PUBLISHED and item.published_at is None:
        item.published_at = timezone.now()


LEARNING, CONTENT = (Perm.LEARNING,), (Perm.CONTENT,)

# Learning
editable("/courses", Course, perms=LEARNING, filters={"status": "status", "program": "program__code", "type": "type"},
         search=("title", "slug"), ordering=("position", "title"), select=("program",))
editable("/lessons", Lesson, perms=LEARNING, filters={"course_id": "course_id", "status": "status"},
         search=("title",), ordering=("course_id", "position"))
editable("/lesson-media", LessonMedia, perms=LEARNING, filters={"lesson_id": "lesson_id"},
         ordering=("lesson_id", "language"), drafts_only_delete=False)
editable("/practices", Practice, perms=LEARNING, filters={"status": "status"}, search=("title", "slug"), ordering=("title",))
editable("/lesson-practices", LessonPractice, perms=LEARNING, filters={"lesson_id": "lesson_id"},
         ordering=("lesson_id", "position"), drafts_only_delete=False)

# Media, shared by learning and content
editable("/media", MediaAsset, perms=(Perm.LEARNING, Perm.CONTENT),
         filters={"kind": "kind", "provider": "provider", "provider_id": "provider_id"},
         search=("title", "provider_id"), drafts_only_delete=False)

# Content
editable("/content-items", ContentItem, perms=CONTENT,
         filters={"channel": "channel__code", "type": "type", "status": "status"},
         search=("title", "slug"), ordering=("-published_at", "-created_at"), select=("channel",),
         prepare=_stamp_publication)
editable("/content-media", ContentMedia, perms=CONTENT, filters={"content_item_id": "content_item_id"},
         ordering=("content_item_id", "position"), drafts_only_delete=False)
editable("/tags", Tag, perms=CONTENT, search=("name", "slug"), ordering=("name",), drafts_only_delete=False)
editable("/content-tags", ContentTag, perms=CONTENT, filters={"content_item_id": "content_item_id", "tag_id": "tag_id"},
         drafts_only_delete=False)
editable("/site-blocks", SiteBlock, perms=CONTENT, filters={"site": "site", "kind": "kind", "status": "status"},
         search=("title",), ordering=("site", "kind", "position"))

# Events, campaigns, centres
editable("/events", Event, perms=(Perm.EVENTS,), filters={"status": "status", "centre_id": "centre_id"},
         search=("title", "slug", "location"), ordering=("-starts_at",))
editable("/campaigns", Campaign, perms=(Perm.CAMPAIGNS,), filters={"status": "status", "type": "type"},
         search=("title", "slug"), ordering=("position", "-created_at"))
# Membership prices. A price that orders use cannot be deleted: switch it off
# (is_active) and add the new one.
editable("/prices", Price, perms=(Perm.PAYMENTS,), filters={"program": "program__code", "currency": "currency"},
         ordering=("program__code", "currency", "-created_at"), select=("program",), drafts_only_delete=False)
# The website team's lists
editable("/teaching-topics", TeachingTopic, perms=CONTENT, filters={"status": "status", "format": "format"},
         search=("topic", "description"), ordering=("topic",), drafts_only_delete=False)
editable("/resources", DigitalResource, perms=CONTENT, any_staff_reads=True,
         filters={"category": "category", "audience": "audience", "is_active": "is_active"},
         search=("title", "description", "url"), ordering=("position", "title"), drafts_only_delete=False)
editable("/volunteer-opportunities", VolunteerOpportunity, perms=CONTENT, filters={"is_active": "is_active"},
         search=("title",), drafts_only_delete=False)
editable("/campaign-images", CampaignImage, perms=(Perm.CAMPAIGNS,), filters={"campaign_id": "campaign_id"},
         ordering=("position", "created_at"), drafts_only_delete=False)
editable("/centres", Centre, perms=(Perm.CENTRES,), search=("name", "city"), ordering=("name",), drafts_only_delete=False)


# --- Event answers ---------------------------------------------------------------------------


class RsvpRowOut(Schema):
    person_id: UUID
    name: str
    status: str
    answered_at: str


@router.get("/events/{object_id}/rsvps", response=list[RsvpRowOut], summary="Who answered an event")
def event_rsvps(request, object_id: UUID):
    require(request, Perm.EVENTS)
    event = get_object_or_404(Event, id=object_id)
    rows = EventRsvp.objects.filter(event=event).select_related("person").order_by("status", "created_at")
    return [RsvpRowOut(person_id=r.person_id, name=r.person.name, status=r.status, answered_at=r.updated_at.isoformat())
            for r in rows]
