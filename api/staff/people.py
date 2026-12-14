"""
People for the office: search, records, contact details, care records,
centres and memberships.

Centre leaders see and edit only people currently affiliated with their
centre; everyone else with the permission sees everyone. Care records need
people.private. Membership changes go through apps/memberships/services.py, which
writes membership_event; every change here is also written to audit_log.

Foundation membership needs no approval and the inbox already lets the office
accept one, so staff who edit everyone's records (people.edit, not limited to
a centre) may also record or end it; other memberships need memberships.manage.
"""

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from allauth.socialaccount.models import SocialAccount
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Max, Prefetch, Q, Value
from django.db.models.functions import Coalesce, Concat, Lower, NullIf
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Field, Query, Router, Schema, Status
from ninja.errors import HttpError

from apps.community.models import Centre, CentreAffiliation
from apps.core.models import PublishStatus
from apps.learning.models import Lesson, LessonProgress
from apps.memberships import services as memberships
from apps.memberships.models import Membership, MembershipEvent, Program
from apps.payments import services as payments
from apps.payments.models import Purpose
from apps.people import removal
from apps.people.models import CareRecord, ContactPoint, Person
from apps.people.normalize import normalize_email, normalize_phone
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
    signs_in_with: list[str] = Field(description="PASSWORD, GOOGLE; an emailed code always works.")
    onboarded: bool = Field(description="Finished the website's welcome tour.")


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


class CareRecordIn(Schema):
    father_name: str = ""
    mother_name: str = ""
    religion: str = ""
    referral: str = ""
    staff_notes: str = ""


class PersonIn(PersonFields):
    """Needs a name: the given name, family name or display name."""

    contact_points: list[ContactPointIn] = []
    centre_id: UUID | None = Field(None, description="Required for centre leaders: one of their centres.")
    care_record: CareRecordIn | None = Field(None, description="Only with the people.private permission.")
    foundation_member: bool = Field(False, description="Also make them a Foundation member.")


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
    value: str | None = Field(None, description="Not for one they sign in with. A changed value is no longer verified.")
    label: str | None = None
    is_primary: bool | None = None


class AffiliationIn(Schema):
    role: Literal["MEMBER", "LEADER"] = "MEMBER"
    is_primary: bool = False


class GrantPaymentIn(Schema):
    provider: str = Field(..., description="CASH, MOMO or BANK")
    amount_minor: int = Field(..., gt=0)
    currency: str = "GHS"
    receipt_number: str = Field("", max_length=255)
    paid_at: datetime | None = None


class GrantIn(Schema):
    level: Literal["BEGINNER", "INTERMEDIATE", "ADVANCED"] | None = None
    expires_at: datetime | None = Field(None, description="Empty, with no months either: never expires.")
    months: int | None = Field(None, ge=1, le=120, description="Instead of expires_at: months added to the current end "
                                                              "while it is running, otherwise counted from now.")
    note: str = Field("", max_length=2000)
    payment: GrantPaymentIn | None = Field(None, description="What they paid at the office for it, if anything.")


class NoteIn(Schema):
    note: str = Field("", max_length=2000)


class LevelIn(Schema):
    level: Literal["BEGINNER", "INTERMEDIATE", "ADVANCED"]
    note: str = ""


class CourseProgressOut(Schema):
    course_id: UUID
    title: str
    lessons: int = Field(description="Published lessons in the course.")
    started: int
    completed: int
    last_at: datetime


class EventPaymentOut(Schema):
    order_id: UUID
    amount_minor: int
    currency: str
    provider: str


class MembershipEventOut(Schema):
    at: datetime
    type: str
    before: dict | None
    after: dict | None
    actor_name: str | None
    note: str
    payment: EventPaymentOut | None = Field(None, description="What was paid for it. Only for staff who see payments.")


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
        account=AccountOut(id=account.id, is_active=account.is_active, last_login=account.last_login,
                           signs_in_with=_signs_in_with(account), onboarded=account.onboarded_at is not None)
        if account else None,
        care_record=_care_out(request, person),
    )


def _care_out(request, person: Person) -> CareRecordOut | None:
    """Staff with people.private always get a care record, empty if none was kept."""
    if not request.staff.has(Perm.PEOPLE_PRIVATE):
        return None
    care = getattr(person, "care_record", None) or CareRecord()
    return CareRecordOut(**{f: getattr(care, f) for f in CareRecordOut.model_fields})


def _signs_in_with(account) -> list[str]:
    google = SocialAccount.objects.filter(user=account, provider="google").exists()
    return [m for m, on in (("PASSWORD", account.has_usable_password()), ("GOOGLE", google)) if on]


def _clean(obj) -> None:
    """Whitespace off, then the model's own rules (lengths, choices): 422 with the field at fault."""
    for f in obj._meta.concrete_fields:
        if isinstance(value := getattr(obj, f.attname), str):
            setattr(obj, f.attname, value.strip())
    obj.clean_fields()


def _clean_person(person: Person) -> None:
    _clean(person)
    if not person.name:
        raise HttpError(422, "Write their name.")
    if person.date_of_birth and person.date_of_birth > timezone.localdate():
        raise HttpError(422, "The date of birth is in the future.")
    person.country = person.country.upper()


def _contact_value(kind: str, value: str) -> str:
    if kind == ContactPoint.Kind.PHONE:
        return normalize_phone(value)
    value = normalize_email(value)
    validate_email(value)
    return value


def _save_contact_point(point: ContactPoint) -> ContactPoint:
    _clean(point)
    if point.is_primary:
        point.person.contact_points.filter(kind=point.kind, is_primary=True).exclude(pk=point.pk).update(is_primary=False)
    try:
        with transaction.atomic():
            point.save()
    except IntegrityError:
        raise HttpError(409, f"{point.value} is already on this person's record.") from None
    return point


def _add_contact_point(person: Person, body: ContactPointIn) -> ContactPoint:
    return _save_contact_point(ContactPoint(person=person, kind=body.kind, value=_contact_value(body.kind, body.value),
                                            label=body.label, is_primary=body.is_primary))


def _refuse_twice(person: Person, phones: set[str]) -> None:
    """The old office's rule: one record per name and phone. Families share
    phones, so the phone alone is fine. Forms match on the same pair."""
    others = Person.objects.filter(contact_points__kind=ContactPoint.Kind.PHONE, contact_points__value__in=phones)
    if any(o.name.lower() == person.name.lower() for o in others):
        raise HttpError(409, f"{person.name} is already in People with this phone number.")


def _save_care_record(request, person: Person, body: CareRecordIn) -> None:
    """Saving it unchanged (or still empty) records nothing."""
    existing = CareRecord.objects.filter(person=person).first() or CareRecord()
    if all(getattr(existing, field) == value.strip() for field, value in body.dict().items()):
        return
    record, _ = CareRecord.objects.select_for_update().get_or_create(person=person)
    before = audit.snapshot(record)
    for field, value in body.dict().items():
        setattr(record, field, value)
    _clean(record)
    record.save()
    audit.record(request, "care_record.update", record, before=before, after=audit.snapshot(record))


def _may_change_membership(request, program: str) -> bool:
    staff = request.staff
    return staff.has(Perm.MEMBERSHIPS) or (
        program == Program.FOUNDATION and staff.has(Perm.PEOPLE_EDIT) and staff.centres(Perm.PEOPLE_EDIT) is None)


def _check_centre_scope(request, centre_id: UUID | None, perm=Perm.PEOPLE_EDIT) -> None:
    centres = request.staff.centres(perm)
    if centres is not None and centre_id not in centres:
        raise HttpError(403, "You can only manage people of your own centre.")


# --- People --------------------------------------------------------------------------


class PeopleFilters(Schema):
    q: str | None = Field(None, max_length=100, description="Name, phone or email.")
    centre_id: UUID | None = None
    program: str | None = Field(None, description="Only current members of this program.")
    level: Literal["BEGINNER", "INTERMEDIATE", "ADVANCED"] | None = Field(None, description="With program: at this level.")
    ended: bool = Field(False, description="With program: those whose membership has ended instead.")
    has_account: bool | None = None


def filter_people(qs, filters: PeopleFilters):
    """The people list's filters, shared with bulk SMS audiences."""
    if filters.q:
        q = filters.q.strip()
        match = Q(contact_points__value__icontains=q.lower())
        if words := q.split():  # "Ama Mensah", "mensah ama": every word somewhere in their names
            names = Q()
            for word in words:
                names &= Q(given_name__icontains=word) | Q(family_name__icontains=word) | Q(display_name__icontains=word)
            match |= names
        try:
            match |= Q(contact_points__value=normalize_phone(q))  # "024 412 3456" finds +233244123456
        except Exception:
            pass
        qs = qs.filter(match)
    if filters.centre_id:
        qs = qs.filter(centre_affiliations__centre_id=filters.centre_id, centre_affiliations__left_at__isnull=True)
    if filters.program:
        now = timezone.now()
        mine = Membership.objects.filter(program__code=filters.program)
        if filters.level:
            mine = mine.filter(level=filters.level)
        current = Q(status=Membership.Status.ACTIVE) & (Q(expires_at__isnull=True) | Q(expires_at__gt=now))
        mine = mine.exclude(current) if filters.ended else mine.filter(current)
        qs = qs.filter(id__in=mine.values("person_id"))
    if filters.has_account is not None:
        qs = qs.filter(account__isnull=not filters.has_account)
    return qs.distinct()


@router.get("/people", response=PageOut[PersonRowOut], summary="Find people")
def list_people(request, filters: Query[PeopleFilters], page: Query[PageIn]):
    require(request, Perm.PEOPLE_VIEW)
    qs = filter_people(_visible(request), filters)
    # By the name they are shown with: imported people have only a display name.
    qs = qs.annotate(sort_name=Lower(Coalesce(NullIf("display_name", Value("")), Concat(F("given_name"), Value(" "), F("family_name"))))) \
        .distinct().order_by("sort_name", "id").prefetch_related(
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
    if body.care_record:
        require(request, Perm.PEOPLE_PRIVATE)
    if body.foundation_member and not _may_change_membership(request, Program.FOUNDATION):
        raise HttpError(403, "Your role does not allow this.")
    person = Person(**body.dict(include=set(PERSON_FIELDS)))
    _clean_person(person)
    _refuse_twice(person, {_contact_value(p.kind, p.value) for p in body.contact_points if p.kind == "PHONE"})
    with transaction.atomic():
        person.save()
        for point in body.contact_points:
            _add_contact_point(person, point)
        if body.care_record:
            _save_care_record(request, person, body.care_record)
        if body.centre_id:
            centre = get_object_or_404(Centre, id=body.centre_id)
            CentreAffiliation.objects.create(person=person, centre=centre, is_primary=True, joined_at=timezone.now())
        audit.record(request, "person.create", person, after=audit.snapshot(person))
        if body.foundation_member:
            m = memberships.join_foundation(person, actor=request.user, source=Membership.Source.OFFICE)
            audit.record(request, "membership.grant", m, after=audit.snapshot(m))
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
    _clean_person(person)
    with transaction.atomic():
        person.save()
        audit.record(request, "person.update", person, before=before, after=audit.snapshot(person))
    return _person_out(request, person)


@router.delete("/people/{person_id}", response={204: None}, summary="Delete someone added by mistake")
def delete_person(request, person_id: UUID):
    """Cannot be undone. Their contact details, care record, inquiries, centres
    and Foundation membership go too; `409` says what else they have (an
    account, payments, consultations, files…) when they can't be deleted."""
    person = _person(request, person_id, Perm.PEOPLE_EDIT)
    if request.staff.centres(Perm.PEOPLE_EDIT) is not None:
        raise HttpError(403, "Ask the office to delete someone.")
    try:
        with transaction.atomic():
            for inquiry in person.inquiries.all():
                audit.record(request, "inquiry.delete", inquiry, before=audit.snapshot(inquiry))
            audit.record(request, "person.delete", person, before=audit.snapshot(person))
            removal.remove(person)
    except removal.RemovalRefused as e:
        raise HttpError(409, str(e)) from None
    return Status(204, None)


@router.get("/people/{person_id}/learning", response=list[CourseProgressOut], summary="Courses they have started")
def person_learning(request, person_id: UUID):
    """How far they are in each Inner Space course, latest first."""
    person = _person(request, person_id, Perm.MEMBERSHIPS)
    rows = LessonProgress.objects.filter(account__person=person, lesson__status=PublishStatus.PUBLISHED) \
        .values("lesson__course_id", "lesson__course__title") \
        .annotate(started=Count("id"), completed=Count("completed_at"), last_at=Max("updated_at")).order_by("-last_at")
    totals = dict(Lesson.objects.filter(course__in=[r["lesson__course_id"] for r in rows], status=PublishStatus.PUBLISHED)
                  .order_by().values_list("course_id").annotate(n=Count("id")))
    return [CourseProgressOut(course_id=r["lesson__course_id"], title=r["lesson__course__title"],
                              lessons=totals.get(r["lesson__course_id"], 0), started=r["started"],
                              completed=r["completed"], last_at=r["last_at"]) for r in rows]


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
        if body.value is not None and (value := _contact_value(point.kind, body.value)) != point.value:
            if point.can_sign_in:
                raise HttpError(409, "This is what they sign in with. They can change it in the app.")
            point.value, point.verified_at = value, None
        if body.label is not None:
            point.label = body.label
        if body.is_primary is not None:
            point.is_primary = body.is_primary
        _save_contact_point(point)
        audit.record(request, "contact_point.update", point, before=before, after=audit.snapshot(point))
    return _person_out(request, person)


@router.delete("/people/{person_id}/contact-points/{point_id}", response=PersonOut, summary="Remove a phone or email")
def delete_contact_point(request, person_id: UUID, point_id: UUID):
    """A phone or email the person signs in with cannot be removed here; they
    change it themselves in the app. When it was the main one, the next one
    becomes main: the one messages would go to anyway."""
    person = _person(request, person_id, Perm.PEOPLE_EDIT)
    point = get_object_or_404(person.contact_points, id=point_id)
    if point.can_sign_in:
        raise HttpError(409, "This is what they sign in with. They can change it in the app.")
    with transaction.atomic():
        audit.record(request, "contact_point.delete", point, before=audit.snapshot(point))
        point.delete()
        if point.is_primary and (heir := person.contact_points.filter(kind=point.kind)
                                 .order_by(F("verified_at").asc(nulls_last=True), "created_at").first()):
            before = audit.snapshot(heir)
            heir.is_primary = True
            heir.save(update_fields=["is_primary", "updated_at"])
            audit.record(request, "contact_point.update", heir, before=before, after=audit.snapshot(heir))
    return _person_out(request, person)


# --- Care record -------------------------------------------------------------------------


@router.put("/people/{person_id}/care-record", response=PersonOut, summary="Save the care record")
def save_care_record(request, person_id: UUID, body: CareRecordIn):
    person = _person(request, person_id, Perm.PEOPLE_EDIT)
    require(request, Perm.PEOPLE_PRIVATE)
    with transaction.atomic():
        _save_care_record(request, person, body)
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
    if not _may_change_membership(request, program):
        raise HttpError(403, "Your role does not allow this.")
    person = _person(request, person_id, Perm.MEMBERSHIPS if request.staff.has(Perm.MEMBERSHIPS) else Perm.PEOPLE_EDIT)
    get_object_or_404(Program, code=program)
    with transaction.atomic():
        before = audit.snapshot(Membership.objects.filter(person=person, program__code=program).first())
        try:
            m = change(person)
        except (memberships.MembershipError, payments.CheckoutRefused) as e:
            raise HttpError(409, str(e)) from None
        audit.record(request, f"membership.{action}", m, before=before, after=audit.snapshot(m))
    return _person_out(request, person)


@router.post("/people/{person_id}/memberships/{program}/grant", response=PersonOut, summary="Grant or renew a membership")
def grant_membership(request, person_id: UUID, program: str, body: GrantIn):
    """A renewal keeps the Inner Space level unless a new one is given. With
    neither `expires_at` nor `months` it never expires. With `payment`, what
    they paid the office is recorded too, as the payment behind it."""
    if body.expires_at and body.months:
        raise HttpError(422, "Send months or expires_at, not both.")
    if body.expires_at and body.expires_at <= timezone.now():
        raise HttpError(422, "Choose an end date that hasn’t passed.")
    terms = dict(level=body.level, expires_at=body.expires_at, months=body.months, note=body.note.strip())
    paid = body.payment
    if paid is None:
        return _membership_change(request, person_id, program, "grant", lambda person: memberships.grant(
            person, program, source=Membership.Source.OFFICE, actor=request.user, **terms))
    require(request, Perm.PAYMENTS)

    def grant_paid(person):
        order = payments.record_office_payment(
            staff=request.user, purpose=Purpose.MEMBERSHIP, person=person, program=Program.objects.get(code=program),
            terms=payments.Terms(**terms), provider=paid.provider, amount_minor=paid.amount_minor,
            currency=paid.currency, receipt_number=paid.receipt_number, paid_at=paid.paid_at)
        audit.record(request, "order.record_payment", order, after=audit.snapshot(order))
        return Membership.objects.get(person=person, program__code=program)

    return _membership_change(request, person_id, program, "grant", grant_paid)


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
        .select_related("actor__person", "transaction").order_by("created_at")
    money = request.staff.has(Perm.PAYMENTS)
    return [MembershipEventOut(at=e.created_at, type=e.type, before=e.before, after=e.after,
                               actor_name=e.actor.person.name if e.actor else None, note=e.note,
                               payment=EventPaymentOut.from_orm(e.transaction) if money and e.transaction else None)
            for e in events]
