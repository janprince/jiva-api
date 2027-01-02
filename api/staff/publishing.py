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
- A record with an address (`slug`) gets one from its title when none is sent.
- Lessons, practices and content are saved together with their videos,
  practices and topics (attached.py).
"""

import types
from collections.abc import Callable
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import IntegrityError, models, transaction
from django.db.models import F, ProtectedError
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.text import slugify
from ninja import ModelSchema, Query, Router, Schema, Status
from ninja.errors import HttpError
from pydantic import create_model

from apps.community.models import Centre, GuidanceCategory, ServiceTime
from apps.content.models import TeachingTopic, Campaign, CampaignImage, ContentItem, ContentMedia, ContentTag, Event, EventRsvp, Inspiration, ShareTemplate, SiteBlock, Tag
from apps.learning.models import Course, Lesson, LessonMedia, LessonPractice, Practice
from apps.media.models import MediaAsset
from apps.office.models import ConsultationHours, DigitalResource, VolunteerOpportunity
from apps.payments.models import Currency, Order, Price
from apps.staff import audit
from apps.staff.permissions import Perm

from . import attached
from .attached import Attached
from .base import PageIn, PageOut, paginate, require

router = Router(tags=["staff: publishing"])

READ_ONLY = ["id", "created_at", "updated_at", "legacy_id"]
# Required columns the API fills in when they are left out.
FILLED_IN = {Lesson: ("slug", "position")}


def _schemas(model: type[models.Model]):
    """Request and response schemas for `model`, named Staff<Model>In/Patch/Out."""

    def make(suffix: str, **meta_attrs):
        class_name = f"Staff{model.__name__}{suffix}"
        meta = type("Meta", (), {"model": model, "__qualname__": f"{class_name}.Meta", **meta_attrs})

        def body(ns):
            ns.update({"__module__": __name__, "__qualname__": class_name, "Meta": meta})

        return types.new_class(class_name, (ModelSchema,), exec_body=body)

    names = {f.name for f in model._meta.concrete_fields}
    read_only = [name for name in READ_ONLY if name in names]
    optional = [name for name in FILLED_IN.get(model, ("slug",)) if name in names]
    patch = make("Patch", exclude=read_only, fields_optional="__all__")
    # An edit changes only the fields sent, so a field left out keeps its
    # value: no defaults here, or clients built from the OpenAPI document
    # would think they must send them (and could reset them by doing so).
    for field in patch.model_fields.values():
        field.default = None
    patch.model_rebuild(force=True)
    return (
        make("In", exclude=read_only, **({"fields_optional": optional} if optional else {})),
        patch,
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


def _fill_slug(obj: models.Model) -> None:
    """An address from the title, with a number when another record has it."""
    if getattr(obj, "slug", None) != "":
        return
    size = obj._meta.get_field("slug").max_length
    source = getattr(obj, "slug_source", None) or getattr(obj, "title", "") or getattr(obj, "name", "")
    base = slugify(source)[:size].strip("-") or "untitled"
    slug, n = base, 2
    others = type(obj)._base_manager.exclude(pk=obj.pk)
    if isinstance(obj, Lesson):
        others = others.filter(course_id=obj.course_id)
    elif isinstance(obj, ContentItem):
        others = others.filter(channel_id=obj.channel_id)
    while others.filter(slug=slug).exists():
        slug, n = f"{base[:size - len(str(n)) - 1]}-{n}", n + 1
    obj.slug = slug


def _save(obj: models.Model, prepare: Callable | None) -> None:
    _fill_slug(obj)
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
    any_staff_reads: dict | None = None,
    add_perms: tuple[Perm, ...] = (),
    extra: Attached | None = None,
    where: dict | None = None,
) -> None:
    """Register list, get, create, edit and delete for `model` at `path`.
    `filters` maps query parameter names to model lookups. With
    `any_staff_reads`, every staff role may list and open those it matches;
    `perms` still guard the rest and changes. `add_perms` may also create, but not change or delete. `extra`
    is edited together with the record, and comes back with one record but not in lists. `where` limits every
    endpoint to the records it matches (e.g. leaves people's own records out)."""
    In, Patch, Out = _schemas(model)
    Detail = Out
    if extra:
        In = create_model(In.__name__, __base__=In, **extra.inputs)
        Patch = create_model(Patch.__name__, __base__=Patch, **extra.inputs)
        Detail = create_model(f"Staff{model.__name__}Detail", __base__=Out, **extra.outputs)
    name = model._meta.db_table
    filters = dict(filters or {})
    filter_fields = {key: (str | None, None) for key in filters}
    if search:
        filter_fields["q"] = (str | None, None)
    Filters = create_model(f"Staff{model.__name__}Filters", __base__=Schema, **filter_fields)

    def queryset():
        return model.objects.filter(**(where or {})).select_related(*select).order_by(*ordering)

    def get(object_id):
        return get_object_or_404(queryset(), id=object_id)

    def readable(request):
        if any_staff_reads is not None and not any(request.staff.has(p) for p in perms):
            return queryset().filter(**any_staff_reads)
        require(request, *perms)
        return queryset()

    def detail(obj):
        for key, value in (extra.read(obj) if extra else {}).items():
            setattr(obj, key, value)
        return obj

    def split(body):
        data, full = body.model_dump(exclude_unset=True), body.model_dump()
        more = {key: full[key] for key in (extra.inputs if extra else ()) if key in data}
        return {key: value for key, value in data.items() if key not in more}, more

    @router.get(path, response=PageOut[Out], operation_id=f"staff_{name}_list", by_alias=True, summary=f"List {name}")
    def list_(request, page: Query[PageIn], query: Query[Filters]):
        qs = readable(request)
        for key, value in query.dict().items():
            if value is None:
                continue
            if key == "q":
                q = models.Q()
                for field in search:
                    q |= models.Q(**{f"{field}__icontains": value})
                qs = qs.filter(q)
            else:
                lookup = filters[key]
                value = {"true": True, "false": False}.get(value, value)
                qs = qs.filter(**{lookup: value.split(",") if lookup.endswith("__in") else value})
        return paginate(qs, page)

    @router.get(f"{path}/{{object_id}}", response=Detail, operation_id=f"staff_{name}_get", by_alias=True, summary=f"Get one {name}")
    def get_(request, object_id: UUID):
        return detail(get_object_or_404(readable(request), id=object_id))

    @router.post(path, response={201: Detail}, operation_id=f"staff_{name}_create", by_alias=True, summary=f"Create {name}")
    def create_(request, body: In):
        require(request, *perms, *add_perms)
        obj = model()
        data, more = split(body)
        _apply(obj, data)
        with transaction.atomic():
            _save(obj, prepare)
            audit.record(request, f"{name}.create", obj, after=audit.snapshot(obj))
            if more:
                extra.write(request, obj, more)
        return Status(201, detail(obj))

    @router.patch(f"{path}/{{object_id}}", response=Detail, operation_id=f"staff_{name}_update", by_alias=True, summary=f"Edit {name}")
    def update_(request, object_id: UUID, body: Patch):
        require(request, *perms)
        with transaction.atomic():
            obj = get(object_id)
            before = audit.snapshot(obj)
            data, more = split(body)
            _apply(obj, data)
            _save(obj, prepare)
            after = audit.snapshot(obj)
            if after != before:
                audit.record(request, f"{name}.update", obj, before=before, after=after)
            if more:
                extra.write(request, obj, more)
        return detail(obj)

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


def _check_content(item: ContentItem) -> None:
    """Publishing without a time publishes now. A button needs somewhere to
    go, and nothing is taken down before it is shown."""
    if item.status == ContentItem.Status.PUBLISHED and item.published_at is None:
        item.published_at = timezone.now()
    if item.link_label and not item.link_url:
        raise ValidationError({"link_url": "Add the address the button opens."})
    if item.ends_at and item.published_at and item.ends_at <= item.published_at:
        raise ValidationError({"ends_at": "The end must come after the start."})


def _check_event(event: Event) -> None:
    if event.ends_at and event.ends_at < event.starts_at:
        raise ValidationError({"ends_at": "The end must come after the start."})


def _check_campaign(campaign: Campaign) -> None:
    """A goal is measured in one currency, the one its gifts are counted in."""
    if campaign.currency not in Currency.values:
        raise ValidationError({"currency": f"Choose a currency: {', '.join(Currency.values)}."})
    if campaign.type == Campaign.Type.ONGOING:
        campaign.goal_amount_minor = 0
    elif not campaign.goal_amount_minor and campaign.status == Campaign.Status.ACTIVE:
        raise ValidationError({"goal_amount_minor": "Add the amount to raise, or choose an ongoing campaign."})
    was = Campaign.objects.filter(pk=campaign.pk).values_list("currency", flat=True).first()
    if was and was != campaign.currency and Order.objects.filter(campaign=campaign, currency=was, paid_at__isnull=False).exists():
        raise ValidationError({"currency": f"People have already given in {was}, so the goal stays in {was}."})


def _validate_practice(practice: Practice) -> None:
    if practice.status == Practice.Status.PUBLISHED and not practice.instructions.strip():
        raise ValidationError({"instructions": "Add instructions before publishing the practice."})


def _place_lesson(lesson: Lesson) -> None:
    """A lesson without a position goes to the end of its course."""
    if lesson.position is None:
        last = Lesson.objects.filter(course_id=lesson.course_id).aggregate(n=models.Max("position"))["n"]
        lesson.position = (last or 0) + 1


LEARNING, CONTENT = (Perm.LEARNING,), (Perm.CONTENT,)

# Learning
editable("/courses", Course, perms=LEARNING, filters={"status": "status", "program": "program__code", "type": "type"},
         search=("title", "slug"), ordering=("position", "title"), select=("program",))
editable("/lessons", Lesson, perms=LEARNING, filters={"course_id": "course_id", "status": "status"},
         search=("title", "course__title"), ordering=("course_id", "position", "id"), prepare=_place_lesson,
         extra=attached.LESSON)
editable("/lesson-media", LessonMedia, perms=LEARNING, filters={"lesson_id": "lesson_id"},
         ordering=("lesson_id", "language"), drafts_only_delete=False)
editable("/practices", Practice, perms=LEARNING, filters={"status": "status"}, search=("title", "slug"),
         ordering=("title",), prepare=_validate_practice, extra=attached.PRACTICE)
editable("/lesson-practices", LessonPractice, perms=LEARNING, filters={"lesson_id": "lesson_id", "practice_id": "practice_id"},
         ordering=("lesson_id", "position"), drafts_only_delete=False)

# Media, shared by learning and content. Those who only edit events or
# campaigns may add photos and choose from the ones there are.
editable("/media", MediaAsset, perms=(Perm.LEARNING, Perm.CONTENT), any_staff_reads={"kind": "IMAGE"},
         add_perms=(Perm.EVENTS, Perm.CAMPAIGNS),
         filters={"kind": "kind", "provider": "provider", "provider_id": "provider_id", "status": "status", "ids": "id__in"},
         search=("title", "provider_id"), drafts_only_delete=False)

# Content
editable("/content-items", ContentItem, perms=CONTENT,
         filters={"channel": "channel__code", "type": "type", "types": "type__in", "status": "status",
                  "tag_id": "content_tags__tag_id"},
         search=("title", "slug"), ordering=("-published_at", "-created_at"), select=("channel",),
         prepare=_check_content, extra=attached.CONTENT_ITEM)
editable("/content-media", ContentMedia, perms=CONTENT, filters={"content_item_id": "content_item_id"},
         ordering=("content_item_id", "position"), drafts_only_delete=False)
editable("/inspirations", Inspiration, perms=CONTENT, filters={"status": "status"}, search=("quote", "title"),
         ordering=("-date",))
editable("/share-templates", ShareTemplate, perms=CONTENT, filters={"enabled": "enabled"}, ordering=("position", "code"),
         drafts_only_delete=False)
editable("/tags", Tag, perms=CONTENT, search=("name", "slug"), ordering=("name",), drafts_only_delete=False)
editable("/content-tags", ContentTag, perms=CONTENT, filters={"content_item_id": "content_item_id", "tag_id": "tag_id"},
         drafts_only_delete=False)
editable("/site-blocks", SiteBlock, perms=CONTENT, filters={"site": "site", "kind": "kind", "status": "status"},
         search=("title", "subtitle"), ordering=("site", "kind", "position", F("occurred_on").desc(nulls_last=True), "title"))

# The weekly hours the app's consultation times are cut from (no centre: video).
editable("/consultation-hours", ConsultationHours, perms=(Perm.CONSULTATIONS,),
         filters={"centre_id": "centre_id", "video": "centre__isnull", "is_active": "is_active"},
         ordering=("centre__name", "weekday", "starts"), select=("centre",), drafts_only_delete=False)

# Events, campaigns, centres
editable("/events", Event, perms=(Perm.EVENTS,), filters={"status": "status", "centre_id": "centre_id"},
         search=("title", "slug", "location"), ordering=("-starts_at",), prepare=_check_event)
editable("/campaigns", Campaign, perms=(Perm.CAMPAIGNS,), filters={"status": "status", "type": "type"},
         search=("title", "slug"), ordering=("position", "-created_at"), prepare=_check_campaign, extra=attached.CAMPAIGN)
# Membership prices. A price that orders use cannot be deleted: switch it off
# (is_active) and add the new one.
editable("/prices", Price, perms=(Perm.PAYMENTS,), filters={"program": "program__code", "currency": "currency"},
         ordering=("program__code", "currency", "-created_at"), select=("program",), drafts_only_delete=False)
# The website team's lists
editable("/teaching-topics", TeachingTopic, perms=CONTENT, filters={"status": "status", "format": "format"},
         search=("topic", "description"), ordering=("topic",), drafts_only_delete=False)
editable("/resources", DigitalResource, perms=CONTENT, any_staff_reads={"is_active": True},
         filters={"category": "category", "audience": "audience", "is_active": "is_active"},
         search=("title", "description", "url"), ordering=("position", "title"), drafts_only_delete=False)
editable("/volunteer-opportunities", VolunteerOpportunity, perms=CONTENT, filters={"is_active": "is_active"},
         search=("title",), drafts_only_delete=False)
editable("/campaign-images", CampaignImage, perms=(Perm.CAMPAIGNS,), filters={"campaign_id": "campaign_id"},
         ordering=("position", "created_at"), drafts_only_delete=False)
editable("/centres", Centre, perms=(Perm.CENTRES,), search=("name", "city"), ordering=("name",), drafts_only_delete=False)
# A centre's regular weekly sittings, shown on its page in the app and websites.
editable("/centre-service-times", ServiceTime, perms=(Perm.CENTRES,), filters={"centre_id": "centre_id"},
         search=("title",), ordering=("centre__name", "weekday", "starts_at"), drafts_only_delete=False)
# What guidance requests can be about, shown when writing one in the app.
editable("/guidance-categories", GuidanceCategory, perms=(Perm.GUIDANCE,), filters={"is_active": "is_active"},
         search=("name",), ordering=("position", "name"), drafts_only_delete=False)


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
