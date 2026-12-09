"""
People for the office: search, records, contact details, care records,
centres and memberships.

Centre leaders see and edit only people currently affiliated with their
centre; everyone else with the permission sees everyone. Care records need
people.private. Membership changes go through apps/memberships/services.py, which
writes membership_event; every change here is also written to audit_log.
"""

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from django.db import IntegrityError, transaction
from django.db.models import Prefetch, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Field, Query, Router, Schema, Status
from ninja.errors import HttpError

from apps.community.models import Centre, CentreAffiliation
from apps.memberships import services as memberships
from apps.memberships.models import Membership, MembershipEvent, Program
from apps.people.models import CareRecord, ContactPoint, Person
from apps.people.normalize import normalize_phone
from apps.staff import audit
from apps.staff.permissions import Perm

from .base import PageIn, PageOut, paginate, require

router = Router(tags=["staff: people"])

PERSON_FIELDS = ["given_name", "family_name", "display_name", "gender", "date_of_birth", "day_of_birth",
                 "country", "residence", "hometown", "profession"]


# --- Schemas -------------------------------------------------------------------------


class PersonRowOut(Schema):
    id: UUID
    name: str
    country: str
    phone: str | None
    email: str | None
    programs: list[str] = Field(description="Programs with a current membership.")
    centres: list[str]
    has_account: bool


class ContactPointOut(Schema):
    id: UUID
    kind: str
    value: str
    label: str
    is_primary: bool
    is_verified: bool
    can_sign_in: bool


class MembershipOut(Schema):
    program: str
    status: str
    level: str | None
    member_number: str
    started_at: datetime
    expires_at: datetime | None
    source: str
    is_current: bool


class AffiliationOut(Schema):
    centre_id: UUID
    centre: str
    role: str
    is_primary: bool
    joined_at: datetime | None
    left_at: datetime | None


class AccountOut(Schema):
    id: UUID
    is_active: bool
    last_login: datetime | None


class CareRecordOut(Schema):
    father_name: str
    mother_name: str
    religion: str
    referral: str
    staff_notes: str


class PersonOut(Schema):
    id: UUID
    name: str
    given_name: str
    family_name: str
    display_name: str
    gender: str
    date_of_birth: date | None
    day_of_birth: str
    country: str
    residence: str
    hometown: str
    profession: str
    created_at: datetime
    contact_points: list[ContactPointOut]
    memberships: list[MembershipOut]
    centres: list[AffiliationOut]
    account: AccountOut | None
    care_record: CareRecordOut | None = Field(description="Only with the people.private permission.")


class PersonFields(Schema):
    given_name: str = ""
    family_name: str = ""
    display_name: str = ""
    gender: Literal["", "FEMALE", "MALE"] = ""
    date_of_birth: date | None = None
    day_of_birth: Literal["", "MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"] = ""
    country: str = Field("", max_length=2)
    residence: str = ""
    hometown: str = ""
    profession: str = ""


class ContactPointIn(Schema):
    kind: Literal["PHONE", "EMAIL"]
    value: str
    label: str = ""
    is_primary: bool = False


class PersonIn(PersonFields):
    contact_points: list[ContactPointIn] = []
    centre_id: UUID | None = Field(None, description="Required for centre leaders: one of their centres.")


class PersonPatch(Schema):
    given_name: str | None = None
    family_name: str | None = None
    display_name: str | None = None
    gender: Literal["", "FEMALE", "MALE"] | None = None
    date_of_birth: date | None = None
    day_of_birth: Literal["", "MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"] | None = None
    country: str | None = Field(None, max_length=2)
    residence: str | None = None
    hometown: str | None = None
    profession: str | None = None


class ContactPointPatch(Schema):
    label: str | None = None
    is_primary: bool | None = None


class CareRecordIn(Schema):
    father_name: str = ""
    mother_name: str = ""
    religion: str = ""
    referral: str = ""
    staff_notes: str = ""


class AffiliationIn(Schema):
    role: Literal["MEMBER", "LEADER"] = "MEMBER"
    is_primary: bool = False


class GrantIn(Schema):
    level: Literal["BEGINNER", "INTERMEDIATE", "ADVANCED"] | None = None
    expires_at: datetime | None = Field(None, description="Empty: never expires.")
    note: str = ""


class NoteIn(Schema):
    note: str = ""


class LevelIn(Schema):
    level: Literal["BEGINNER", "INTERMEDIATE", "ADVANCED"]
    note: str = ""


class MembershipEventOut(Schema):
    at: datetime
    type: str
    before: dict | None
    after: dict | None
    actor_name: str | None
    note: str


# --- Helpers -------------------------------------------------------------------------


def _visible(request, perm=Perm.PEOPLE_VIEW):
    return request.staff.people(perm)


def _person(request, person_id: UUID, perm=Perm.PEOPLE_VIEW) -> Person:
    require(request, perm)
    return get_object_or_404(_visible(request, perm), id=person_id)


def _detail_queryset():
    return Person.objects.select_related("account", "care_record").prefetch_related(
        "contact_points",
        Prefetch("memberships", queryset=Membership.objects.select_related("program").order_by("program__code")),
        Prefetch("centre_affiliations", queryset=CentreAffiliation.objects.select_related("centre").order_by("-is_primary", "centre__name")),
    )


def _person_out(request, person: Person) -> PersonOut:
    person = _detail_queryset().get(pk=person.pk)
    account = getattr(person, "account", None)
    return PersonOut(
        **{f: getattr(person, f) for f in PERSON_FIELDS}, id=person.id, name=person.name, created_at=person.created_at,
        contact_points=[
            ContactPointOut(id=p.id, kind=p.kind, value=p.value, label=p.label, is_primary=p.is_primary,
                            is_verified=p.is_verified, can_sign_in=p.can_sign_in)
            for p in sorted(person.contact_points.all(), key=lambda p: (p.kind, not p.is_primary, p.created_at))
        ],
        memberships=[
            MembershipOut(program=m.program.code, status=m.status, level=m.level or None, member_number=m.member_number,
                          started_at=m.started_at, expires_at=m.expires_at, source=m.source, is_current=m.is_current())
            for m in person.memberships.all()
        ],
        centres=[
            AffiliationOut(centre_id=a.centre_id, centre=a.centre.name, role=a.role, is_primary=a.is_primary,
                           joined_at=a.joined_at, left_at=a.left_at)
            for a in person.centre_affiliations.all()
        ],
        account=AccountOut(id=account.id, is_active=account.is_active, last_login=account.last_login) if account else None,
        care_record=_care_out(request, person),
    )


def _care_out(request, person: Person) -> CareRecordOut | None:
    """Staff with people.private always get a care record, empty if none was kept."""
    if not request.staff.has(Perm.PEOPLE_PRIVATE):
        return None
    care = getattr(person, "care_record", None) or CareRecord()
    return CareRecordOut(**{f: getattr(care, f) for f in CareRecordOut.model_fields})


def _add_contact_point(person: Person, body: ContactPointIn) -> ContactPoint:
    if body.is_primary:
        person.contact_points.filter(kind=body.kind, is_primary=True).update(is_primary=False)
    try:
        with transaction.atomic():
            return ContactPoint.objects.create(person=person, kind=body.kind, value=body.value,
                                               label=body.label, is_primary=body.is_primary)
    except IntegrityError:
        raise HttpError(409, f"{body.value} is already on this person's record.") from None


def _check_centre_scope(request, centre_id: UUID | None, perm=Perm.PEOPLE_EDIT) -> None:
    centres = request.staff.centres(perm)
    if centres is not None and centre_id not in centres:
        raise HttpError(403, "You can only manage people of your own centre.")


# --- People --------------------------------------------------------------------------


class PeopleFilters(Schema):
    q: str | None = Field(None, max_length=100, description="Name, phone or email.")
    centre_id: UUID | None = None
    program: str | None = Field(None, description="Only current members of this program.")
    has_account: bool | None = None


def filter_people(qs, filters: PeopleFilters):
    """The people list's filters, shared with bulk SMS audiences."""
    if filters.q:
        q = filters.q.strip()
        match = (Q(given_name__icontains=q) | Q(family_name__icontains=q) | Q(display_name__icontains=q)
                 | Q(contact_points__value__icontains=q.lower()))
        if len(q.split()) == 2:  # "Ama Mensah"
            first, last = q.split()
            match |= Q(given_name__icontains=first, family_name__icontains=last)
        try:
            match |= Q(contact_points__value=normalize_phone(q))  # "024 412 3456" finds +233244123456
        except Exception:
            pass
        qs = qs.filter(match)
    if filters.centre_id:
        qs = qs.filter(centre_affiliations__centre_id=filters.centre_id, centre_affiliations__left_at__isnull=True)
    if filters.program:
        now = timezone.now()
        qs = qs.filter(Q(memberships__expires_at__isnull=True) | Q(memberships__expires_at__gt=now),
                       memberships__program__code=filters.program, memberships__status=Membership.Status.ACTIVE)
    if filters.has_account is not None:
        qs = qs.filter(account__isnull=not filters.has_account)
    return qs.distinct()


@router.get("/people", response=PageOut[PersonRowOut], summary="Find people")
def list_people(request, filters: Query[PeopleFilters], page: Query[PageIn]):
    require(request, Perm.PEOPLE_VIEW)
    qs = filter_people(_visible(request), filters)
    qs = qs.distinct().order_by("given_name", "family_name", "id").prefetch_related(
        "contact_points",
        Prefetch("memberships", queryset=Membership.objects.select_related("program")),
        Prefetch("centre_affiliations", queryset=CentreAffiliation.objects.filter(left_at__isnull=True).select_related("centre")),
    ).select_related("account")

    def row(p: Person) -> PersonRowOut:
        def primary(kind):
            points = sorted((c for c in p.contact_points.all() if c.kind == kind), key=lambda c: not c.is_primary)
            return points[0].value if points else None
        return PersonRowOut(
            id=p.id, name=p.name, country=p.country, phone=primary("PHONE"), email=primary("EMAIL"),
            programs=sorted(m.program.code for m in p.memberships.all() if m.is_current()),
            centres=[a.centre.name for a in p.centre_affiliations.all()],
            has_account=hasattr(p, "account"),
        )

    return paginate(qs, page, row)


@router.post("/people", response={201: PersonOut}, summary="Add a person")
def create_person(request, body: PersonIn):
    """For people the office records who may never sign in. Their phones and
    emails are contact details only; signing in is set up when they sign up."""
    require(request, Perm.PEOPLE_EDIT)
    _check_centre_scope(request, body.centre_id)
    with transaction.atomic():
        person = Person.objects.create(**body.dict(include=set(PERSON_FIELDS)))
        for point in body.contact_points:
            _add_contact_point(person, point)
        if body.centre_id:
            centre = get_object_or_404(Centre, id=body.centre_id)
            CentreAffiliation.objects.create(person=person, centre=centre, is_primary=True, joined_at=timezone.now())
        audit.record(request, "person.create", person, after=audit.snapshot(person))
    return Status(201, _person_out(request, person))


@router.get("/people/{person_id}", response=PersonOut, summary="A person's record")
def get_person(request, person_id: UUID):
    return _person_out(request, _person(request, person_id))


@router.patch("/people/{person_id}", response=PersonOut, summary="Edit a person")
def update_person(request, person_id: UUID, body: PersonPatch):
    person = _person(request, person_id, Perm.PEOPLE_EDIT)
    before = audit.snapshot(person)
    for field, value in body.dict(exclude_unset=True).items():
        setattr(person, field, value if value is not None or field == "date_of_birth" else "")
    person.save()
    audit.record(request, "person.update", person, before=before, after=audit.snapshot(person))
    return _person_out(request, person)


# --- Contact details --------------------------------------------------------------------


@router.post("/people/{person_id}/contact-points", response={201: PersonOut}, summary="Add a phone or email")
def add_contact_point(request, person_id: UUID, body: ContactPointIn):
    person = _person(request, person_id, Perm.PEOPLE_EDIT)
    with transaction.atomic():
        point = _add_contact_point(person, body)
        audit.record(request, "contact_point.create", point, after=audit.snapshot(point))
    return Status(201, _person_out(request, person))


@router.patch("/people/{person_id}/contact-points/{point_id}", response=PersonOut, summary="Edit a phone or email")
def update_contact_point(request, person_id: UUID, point_id: UUID, body: ContactPointPatch):
    person = _person(request, person_id, Perm.PEOPLE_EDIT)
    with transaction.atomic():
        point = get_object_or_404(person.contact_points.select_for_update(), id=point_id)
        before = audit.snapshot(point)
        if body.label is not None:
            point.label = body.label
        if body.is_primary is not None:
            if body.is_primary:
                person.contact_points.filter(kind=point.kind, is_primary=True).exclude(id=point.id).update(is_primary=False)
            point.is_primary = body.is_primary
        point.save()
        audit.record(request, "contact_point.update", point, before=before, after=audit.snapshot(point))
    return _person_out(request, person)


@router.delete("/people/{person_id}/contact-points/{point_id}", response=PersonOut, summary="Remove a phone or email")
def delete_contact_point(request, person_id: UUID, point_id: UUID):
    """A phone or email the person signs in with cannot be removed here; they
    change it themselves in the app."""
    person = _person(request, person_id, Perm.PEOPLE_EDIT)
    point = get_object_or_404(person.contact_points, id=point_id)
    if point.can_sign_in:
        raise HttpError(409, "This is what they sign in with. They can change it in the app.")
    with transaction.atomic():
        audit.record(request, "contact_point.delete", point, before=audit.snapshot(point))
        point.delete()
    return _person_out(request, person)


# --- Care record -------------------------------------------------------------------------


@router.put("/people/{person_id}/care-record", response=PersonOut, summary="Save the care record")
def save_care_record(request, person_id: UUID, body: CareRecordIn):
    person = _person(request, person_id, Perm.PEOPLE_EDIT)
    require(request, Perm.PEOPLE_PRIVATE)
    with transaction.atomic():
        record, _ = CareRecord.objects.select_for_update().get_or_create(person=person)
        before = audit.snapshot(record)
        for field, value in body.dict().items():
            setattr(record, field, value)
        record.save()
        audit.record(request, "care_record.update", record, before=before, after=audit.snapshot(record))
    return _person_out(request, person)


# --- Centres -------------------------------------------------------------------------------


@router.put("/people/{person_id}/centres/{centre_id}", response=PersonOut, summary="Add to a centre or change their role there")
def set_affiliation(request, person_id: UUID, centre_id: UUID, body: AffiliationIn):
    require(request, Perm.PEOPLE_EDIT)
    _check_centre_scope(request, centre_id)
    # A centre leader may add someone from outside their centre to it.
    person = get_object_or_404(Person, id=person_id) if request.staff.centres(Perm.PEOPLE_EDIT) is not None \
        else _person(request, person_id, Perm.PEOPLE_EDIT)
    centre = get_object_or_404(Centre, id=centre_id)
    with transaction.atomic():
        a = CentreAffiliation.objects.select_for_update().filter(person=person, centre=centre).first()
        before = audit.snapshot(a)
        a = a or CentreAffiliation(person=person, centre=centre)
        if a.left_at is not None or a.joined_at is None:
            a.joined_at, a.left_at = timezone.now(), None
        if body.is_primary:
            person.centre_affiliations.filter(is_primary=True).exclude(pk=a.pk).update(is_primary=False)
        a.role, a.is_primary = body.role, body.is_primary
        a.save()
        audit.record(request, "centre_affiliation.update" if before else "centre_affiliation.create", a,
                     before=before, after=audit.snapshot(a))
    return _person_out(request, person)


@router.delete("/people/{person_id}/centres/{centre_id}", response=PersonOut, summary="Record that they left a centre")
def end_affiliation(request, person_id: UUID, centre_id: UUID):
    """Kept with a leaving date, not deleted, so the history stays."""
    require(request, Perm.PEOPLE_EDIT)
    _check_centre_scope(request, centre_id)
    person = _person(request, person_id, Perm.PEOPLE_EDIT)
    a = get_object_or_404(CentreAffiliation, person=person, centre_id=centre_id, left_at__isnull=True)
    before = audit.snapshot(a)
    a.left_at, a.is_primary = timezone.now(), False
    a.save()
    audit.record(request, "centre_affiliation.end", a, before=before, after=audit.snapshot(a))
    return _person_out(request, person)


# --- Memberships ------------------------------------------------------------------------------


def _membership_change(request, person_id: UUID, program: str, action: str, change) -> PersonOut:
    require(request, Perm.MEMBERSHIPS)
    person = _person(request, person_id, Perm.MEMBERSHIPS)
    get_object_or_404(Program, code=program)
    with transaction.atomic():
        before = audit.snapshot(Membership.objects.filter(person=person, program__code=program).first())
        try:
            m = change(person)
        except memberships.MembershipError as e:
            raise HttpError(409, str(e)) from None
        audit.record(request, f"membership.{action}", m, before=before, after=audit.snapshot(m))
    return _person_out(request, person)


@router.post("/people/{person_id}/memberships/{program}/grant", response=PersonOut, summary="Grant or renew a membership")
def grant_membership(request, person_id: UUID, program: str, body: GrantIn):
    """A renewal keeps the Inner Space level unless a new one is given."""
    return _membership_change(request, person_id, program, "grant", lambda person: memberships.grant(
        person, program, source=Membership.Source.OFFICE, actor=request.user,
        level=body.level, expires_at=body.expires_at, note=body.note,
    ))


@router.post("/people/{person_id}/memberships/{program}/revoke", response=PersonOut, summary="End a membership now")
def revoke_membership(request, person_id: UUID, program: str, body: NoteIn):
    return _membership_change(request, person_id, program, "revoke", lambda person: memberships.revoke(
        person, program, actor=request.user, note=body.note,
    ))


@router.post("/people/{person_id}/memberships/{program}/level", response=PersonOut, summary="Change the level")
def change_level(request, person_id: UUID, program: str, body: LevelIn):
    return _membership_change(request, person_id, program, "level", lambda person: memberships.change_level(
        person, program, body.level, actor=request.user, note=body.note,
    ))


@router.get("/people/{person_id}/memberships/{program}/history", response=list[MembershipEventOut],
            summary="Every change to a membership, oldest first")
def membership_history(request, person_id: UUID, program: str):
    person = _person(request, person_id, Perm.PEOPLE_VIEW)
    events = MembershipEvent.objects.filter(membership__person=person, membership__program__code=program) \
        .select_related("actor__person").order_by("created_at")
    return [MembershipEventOut(at=e.created_at, type=e.type, before=e.before, after=e.after,
                               actor_name=e.actor.person.name if e.actor else None, note=e.note) for e in events]
