"""The Foundation Service Team (Perm.SERVICE_TEAM): units, members and their
journey, and country representatives. Which roles a unit allows is changed
only by those who manage staff roles (Perm.TEAM)."""

from datetime import date, datetime
from uuid import UUID

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from ninja import Field, Query, Router, Schema, Status
from ninja.errors import HttpError

from apps.people.models import Person
from apps.service import rules
from apps.service.models import (
    EntryKind, Representative, ServiceEntry, ServiceMember, ServiceMemberUnit, ServiceStatus, ServiceType, ServiceUnit,
)
from apps.staff import audit
from apps.staff.models import Role
from apps.staff.permissions import Perm

from .base import PageIn, PageOut, paginate, require

router = Router(tags=["staff: service team"])
SERVICE = Perm.SERVICE_TEAM


# --- Units -------------------------------------------------------------------------------


class UnitIn(Schema):
    name: str = Field(..., min_length=1, max_length=120)
    description: str = Field("", max_length=255)
    icon: str = Field("", max_length=30)
    lead_id: UUID | None = Field(None, description="A service member.")
    allowed_roles: list[str] = Field(default_factory=list, description="Only Admins (Perm.TEAM) may set this.")
    is_active: bool = True


class UnitPatch(Schema):
    name: str | None = Field(None, min_length=1, max_length=120)
    description: str | None = Field(None, max_length=255)
    icon: str | None = Field(None, max_length=30)
    lead_id: UUID | None = None
    allowed_roles: list[str] | None = None
    is_active: bool | None = None


class UnitOut(Schema):
    id: UUID
    name: str
    description: str
    icon: str
    lead: dict | None
    allowed_roles: list[str]
    is_active: bool
    members: int


def _unit_out(u: ServiceUnit) -> UnitOut:
    count = ServiceMember.objects.filter(Q(unit=u) | Q(other_units__unit=u), ~Q(status=ServiceStatus.INACTIVE)) \
        .distinct().count()
    return UnitOut(id=u.id, name=u.name, description=u.description, icon=u.icon,
                   lead={"id": u.lead.id, "name": u.lead.person.name} if u.lead else None,
                   allowed_roles=u.allowed_roles, is_active=u.is_active, members=count)


def _apply_unit(request, unit: ServiceUnit, fields: dict) -> None:
    if "allowed_roles" in fields and fields["allowed_roles"] is not None \
            and set(fields["allowed_roles"]) != set(unit.allowed_roles or []):
        require(request, Perm.TEAM)
        known = set(Role.objects.values_list("code", flat=True))
        if unknown := set(fields["allowed_roles"]) - known:
            raise HttpError(422, f"Unknown roles: {', '.join(sorted(unknown))}.")
        unit.allowed_roles = sorted(set(fields["allowed_roles"]))
    if "lead_id" in fields:
        unit.lead = get_object_or_404(ServiceMember, id=fields["lead_id"]) if fields["lead_id"] else None
    for f in ("name", "description", "icon", "is_active"):
        if fields.get(f) is not None:
            setattr(unit, f, fields[f].strip() if isinstance(fields[f], str) else fields[f])


@router.get("/service/units", response=list[UnitOut], summary="Service units")
def list_units(request):
    require(request, SERVICE)
    return [_unit_out(u) for u in ServiceUnit.objects.select_related("lead__person")]


@router.post("/service/units", response={201: UnitOut}, summary="Add a service unit")
def create_unit(request, body: UnitIn):
    require(request, SERVICE)
    unit = ServiceUnit()
    _apply_unit(request, unit, body.dict())
    try:
        with transaction.atomic():
            unit.save()
            audit.record(request, "service_unit.create", unit, after=audit.snapshot(unit))
    except IntegrityError:
        raise HttpError(409, "There is already a unit with this name.") from None
    return Status(201, _unit_out(unit))


@router.patch("/service/units/{unit_id}", response=UnitOut, summary="Edit a service unit")
def update_unit(request, unit_id: UUID, body: UnitPatch):
    require(request, SERVICE)
    try:
        with transaction.atomic():
            unit = get_object_or_404(ServiceUnit.objects.select_for_update(of=("self",)), id=unit_id)
            before = audit.snapshot(unit)
            _apply_unit(request, unit, body.dict(exclude_unset=True))
            unit.save()
            audit.record(request, "service_unit.update", unit, before=before, after=audit.snapshot(unit))
    except IntegrityError:
        raise HttpError(409, "There is already a unit with this name.") from None
    return _unit_out(ServiceUnit.objects.select_related("lead__person").get(pk=unit.pk))


# --- Members -----------------------------------------------------------------------------


class MemberFields(Schema):
    title: str | None = Field(None, max_length=255)
    type: str | None = Field(None, description=", ".join(ServiceType.values))
    status: str | None = Field(None, description=", ".join(ServiceStatus.values))
    unit_id: UUID | None = None
    other_unit_ids: list[UUID] | None = None
    started_on: date | None = None
    ended_on: date | None = None
    duties: str | None = Field(None, max_length=5000)
    availability: str | None = Field(None, max_length=255)
    skills: str | None = Field(None, max_length=255)
    allowance_minor: int | None = Field(None, ge=0, description="Monthly, in minor units (pesewas, pence).")
    allowance_currency: str | None = Field(None, max_length=3)
    emergency_name: str | None = Field(None, max_length=255)
    emergency_phone: str | None = Field(None, max_length=20)
    notes: str | None = Field(None, max_length=5000)


class MemberIn(MemberFields):
    person_id: UUID


class MemberRow(Schema):
    id: UUID
    person: dict
    title: str
    type: str
    status: str
    unit: dict | None
    other_units: list[dict]
    started_on: date | None
    ended_on: date | None
    concerns: list[str]


class EntryOut(Schema):
    id: UUID
    kind: str
    occurred_on: date
    text: str
    recorded_by: str | None
    created_at: datetime


class MemberOut(MemberRow):
    duties: str
    availability: str
    skills: str
    allowance_minor: int | None
    allowance_currency: str
    emergency_name: str
    emergency_phone: str
    notes: str
    staff_roles: list[str]
    journey: list[EntryOut]


def _ref(unit):
    return {"id": unit.id, "name": unit.name} if unit else None


def _row(m: ServiceMember) -> dict:
    return dict(id=m.id, person={"id": m.person.id, "name": m.person.name}, title=m.title, type=m.type,
                status=m.status, unit=_ref(m.unit), other_units=[_ref(u.unit) for u in m.other_units.all()],
                started_on=m.started_on, ended_on=m.ended_on, concerns=rules.concerns(m))


def _entry_out(e: ServiceEntry) -> EntryOut:
    return EntryOut(id=e.id, kind=e.kind, occurred_on=e.occurred_on, text=e.text,
                    recorded_by=e.recorded_by.person.name if e.recorded_by else None, created_at=e.created_at)


def _member_out(m: ServiceMember) -> MemberOut:
    from apps.staff.models import RoleAssignment

    m = _members().get(pk=m.pk)
    roles = sorted(set(RoleAssignment.objects.filter(account__person=m.person).values_list("role__code", flat=True)))
    return MemberOut(**_row(m), duties=m.duties, availability=m.availability, skills=m.skills,
                     allowance_minor=m.allowance_minor, allowance_currency=m.allowance_currency,
                     emergency_name=m.emergency_name, emergency_phone=m.emergency_phone, notes=m.notes,
                     staff_roles=roles, journey=[_entry_out(e) for e in m.journey.select_related("recorded_by__person")])


def _members():
    return ServiceMember.objects.select_related("person", "unit").prefetch_related("other_units__unit")


def _apply_member(m: ServiceMember, fields: dict) -> list[UUID] | None:
    errors = {}
    if fields.get("type") and fields["type"] not in ServiceType.values:
        errors["type"] = ["Choose full-time, part-time or volunteer."]
    if fields.get("status") and fields["status"] not in ServiceStatus.values:
        errors["status"] = ["Choose active, on leave or service ended."]
    if errors:
        from django.core.exceptions import ValidationError

        raise ValidationError(errors)
    if "unit_id" in fields:
        m.unit = get_object_or_404(ServiceUnit, id=fields["unit_id"]) if fields["unit_id"] else None
    for f, value in fields.items():
        if f in ("unit_id", "other_unit_ids", "person_id") or value is None:
            continue
        setattr(m, f, value.strip().upper() if f == "allowance_currency" else value)
    if "allowance_minor" in fields and fields["allowance_minor"] is None:
        m.allowance_minor, m.allowance_currency = None, ""
    if m.status == ServiceStatus.INACTIVE and not m.ended_on:
        from django.utils import timezone

        m.ended_on = timezone.localdate()
    return fields.get("other_unit_ids")


def _set_other_units(m: ServiceMember, unit_ids: list[UUID] | None) -> None:
    if unit_ids is None:
        return
    wanted = set(unit_ids) - ({m.unit_id} if m.unit_id else set())
    units = list(ServiceUnit.objects.filter(id__in=wanted))
    if len(units) != len(wanted):
        raise HttpError(404, "One of the units was not found.")
    ServiceMemberUnit.objects.filter(member=m).exclude(unit_id__in=wanted).delete()
    for unit in units:
        ServiceMemberUnit.objects.get_or_create(member=m, unit=unit)


class MemberFilters(Schema):
    status: str | None = None
    type: str | None = None
    unit_id: UUID | None = None
    q: str | None = Field(None, max_length=100)
    concerns: bool | None = Field(None, description="Only members flagged for review.")


@router.get("/service/members", response=PageOut[MemberRow], summary="The service team")
def list_members(request, filters: Query[MemberFilters], page: Query[PageIn]):
    require(request, SERVICE)
    qs = _members()
    if filters.status:
        qs = qs.filter(status=filters.status)
    if filters.type:
        qs = qs.filter(type=filters.type)
    if filters.unit_id:
        qs = qs.filter(Q(unit_id=filters.unit_id) | Q(other_units__unit_id=filters.unit_id)).distinct()
    if filters.q:
        q = filters.q.strip()
        qs = qs.filter(Q(person__display_name__icontains=q) | Q(person__given_name__icontains=q)
                       | Q(person__family_name__icontains=q) | Q(title__icontains=q))
    qs = qs.order_by("person__display_name", "person__given_name")
    if filters.concerns:
        flagged = [m for m in qs.filter(person__account__role_assignments__isnull=False).distinct()
                   if rules.concerns(m)]
        start = (page.page - 1) * page.size
        return {"items": [_row(m) for m in flagged[start:start + page.size]], "total": len(flagged),
                "page": page.page, "size": page.size}
    return paginate(qs, page, _row)


@router.post("/service/members", response={201: MemberOut}, summary="Add someone to the service team")
def create_member(request, body: MemberIn):
    require(request, SERVICE)
    person = get_object_or_404(Person, id=body.person_id)
    with transaction.atomic():
        if ServiceMember.objects.filter(person=person).exists():
            raise HttpError(409, "They are already on the service team.")
        m = ServiceMember(person=person)
        others = _apply_member(m, body.dict(exclude_unset=True))
        m.full_clean()
        m.save()
        _set_other_units(m, others)
        audit.record(request, "service_member.create", m, after=audit.snapshot(m))
    return Status(201, _member_out(m))


@router.get("/service/members/{member_id}", response=MemberOut, summary="A service member and their journey")
def get_member(request, member_id: UUID):
    require(request, SERVICE)
    return _member_out(get_object_or_404(ServiceMember, id=member_id))


@router.patch("/service/members/{member_id}", response=MemberOut, summary="Edit a service member")
def update_member(request, member_id: UUID, body: MemberFields):
    """Changes to commitment, units, status or allowance are added to their
    journey automatically."""
    require(request, SERVICE)
    with transaction.atomic():
        m = get_object_or_404(_members().select_for_update(of=("self",)), id=member_id)
        before, watched = audit.snapshot(m), rules.state(m)
        others = _apply_member(m, body.dict(exclude_unset=True))
        m.full_clean()
        m.save()
        _set_other_units(m, others)
        m = _members().get(pk=m.pk)
        rules.record_changes(m, watched, staff=request.user)
        audit.record(request, "service_member.update", m, before=before, after=audit.snapshot(m))
    return _member_out(m)


class EntryIn(Schema):
    kind: str = Field(..., description="MILESTONE, APPRECIATION, CHECK_IN, TRAINING or NOTE")
    occurred_on: date
    text: str = Field(..., min_length=1, max_length=5000)


@router.post("/service/members/{member_id}/journey", response={201: EntryOut}, summary="Add to someone's journey")
def add_entry(request, member_id: UUID, body: EntryIn):
    require(request, SERVICE)
    m = get_object_or_404(ServiceMember, id=member_id)
    if body.kind not in EntryKind.values or body.kind == EntryKind.CHANGE:
        raise HttpError(422, "Changes are recorded automatically; choose another kind.")
    with transaction.atomic():
        e = ServiceEntry.objects.create(member=m, kind=body.kind, occurred_on=body.occurred_on, text=body.text.strip(),
                                        recorded_by=request.user)
        audit.record(request, "service_entry.create", e, after=audit.snapshot(e))
    return Status(201, _entry_out(ServiceEntry.objects.select_related("recorded_by__person").get(pk=e.pk)))


# --- Representatives -----------------------------------------------------------------------


class RepresentativeIn(Schema):
    person_id: UUID
    country: str = Field("", max_length=2)
    region: str = Field("", max_length=255)


class RepresentativePatch(Schema):
    country: str | None = Field(None, max_length=2)
    region: str | None = Field(None, max_length=255)


class RepresentativeOut(Schema):
    id: UUID
    person: dict
    country: str
    region: str


def _rep_out(r: Representative) -> RepresentativeOut:
    return RepresentativeOut(id=r.id, person={"id": r.person.id, "name": r.person.name}, country=r.country,
                             region=r.region)


@router.get("/service/representatives", response=list[RepresentativeOut], summary="Country representatives")
def list_representatives(request):
    require(request, SERVICE)
    return [_rep_out(r) for r in Representative.objects.select_related("person").order_by("country", "region")]


@router.post("/service/representatives", response={201: RepresentativeOut}, summary="Add a representative")
def create_representative(request, body: RepresentativeIn):
    require(request, SERVICE)
    person = get_object_or_404(Person, id=body.person_id)
    with transaction.atomic():
        if Representative.objects.filter(person=person).exists():
            raise HttpError(409, "They are already a representative.")
        r = Representative.objects.create(person=person, country=body.country.upper(), region=body.region.strip())
        audit.record(request, "representative.create", r, after=audit.snapshot(r))
    return Status(201, _rep_out(r))


@router.patch("/service/representatives/{rep_id}", response=RepresentativeOut, summary="Edit a representative")
def update_representative(request, rep_id: UUID, body: RepresentativePatch):
    require(request, SERVICE)
    with transaction.atomic():
        r = get_object_or_404(Representative.objects.select_related("person"), id=rep_id)
        before = audit.snapshot(r)
        if body.country is not None:
            r.country = body.country.upper()
        if body.region is not None:
            r.region = body.region.strip()
        r.save()
        audit.record(request, "representative.update", r, before=before, after=audit.snapshot(r))
    return _rep_out(r)


@router.delete("/service/representatives/{rep_id}", response={204: None}, summary="Remove a representative")
def delete_representative(request, rep_id: UUID):
    require(request, SERVICE)
    with transaction.atomic():
        r = get_object_or_404(Representative, id=rep_id)
        audit.record(request, "representative.delete", r, before=audit.snapshot(r))
        r.delete()
    return Status(204, None)
