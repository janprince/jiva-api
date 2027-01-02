"""The signed-in person: who they are, how to reach them, what they belong to."""

from datetime import datetime
from uuid import UUID

from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Field, Router, Schema, Status
from ninja.errors import HttpError

from apps.core import storage
from apps.memberships import services as memberships
from apps.memberships.models import Membership, Program
from apps.people import changes
from apps.people.countries import country_name
from apps.people.models import ContactPoint, Person, ProfileChangeRequest

router = Router(tags=["me"])


class ContactPointOut(Schema):
    kind: str
    value: str
    is_primary: bool
    is_verified: bool
    can_sign_in: bool


class MembershipOut(Schema):
    program: str
    status: str
    level: str | None
    started_at: datetime
    expires_at: datetime | None
    is_current: bool


class PersonOut(Schema):
    id: UUID
    name: str
    given_name: str
    family_name: str
    country: str


class MeOut(Schema):
    account_id: UUID
    has_password: bool
    must_change_password: bool
    onboarded: bool = Field(..., description="Whether they finished the welcome tour (POST /v1/me/onboarding).")
    person: PersonOut
    contact_points: list[ContactPointOut]
    memberships: list[MembershipOut]
    roles: list[str]


def _membership_out(m: Membership) -> MembershipOut:
    return MembershipOut(
        program=m.program.code,
        status=m.status,
        level=m.level or None,
        started_at=m.started_at,
        expires_at=m.expires_at,
        is_current=m.is_current(),
    )


@router.get("", response=MeOut, summary="The signed-in person")
def me(request):
    account = request.user
    person = account.person
    return MeOut(
        account_id=account.id,
        has_password=account.has_usable_password(),
        must_change_password=account.must_change_password,
        onboarded=account.onboarded_at is not None,
        person=PersonOut(
            id=person.id, name=person.name, given_name=person.given_name,
            family_name=person.family_name, country=person.country,
        ),
        contact_points=[
            ContactPointOut(
                kind=p.kind, value=p.value, is_primary=p.is_primary,
                is_verified=p.is_verified, can_sign_in=p.can_sign_in,
            )
            for p in person.contact_points.order_by("kind", "-is_primary", "created_at")
        ],
        memberships=[_membership_out(m) for m in person.memberships.select_related("program").order_by("program__code")],
        roles=sorted({a.role.code for a in account.role_assignments.select_related("role")}),
    )


@router.post("/onboarding", response={204: None}, summary="Mark the welcome tour finished")
def finish_onboarding(request):
    type(request.user).objects.filter(pk=request.user.pk, onboarded_at__isnull=True).update(onboarded_at=timezone.now())
    return Status(204, None)


@router.post("/memberships/foundation", response=MembershipOut, summary="Join the foundation")
def join_foundation(request):
    """Foundation membership needs no approval. Calling this again while a
    member changes nothing."""
    return _membership_out(memberships.join_foundation(request.user.person, actor=request.user))


# --- Profile (the app's profile screens) ---------------------------------------------------------


class MeCentreRefOut(Schema):
    id: UUID
    slug: str
    name: str


class ProfileOut(Schema):
    id: UUID
    name: str
    gender: str = Field(description="FEMALE, MALE or empty.")
    date_of_birth: str = Field(description="YYYY-MM-DD or empty.")
    email: str = Field(description="The sign-in email; changed by a code to the new address, not here.")
    phone: str = Field(description="The primary phone, E.164, or empty.")
    telephone: str = Field(description="A second phone, E.164, or empty.")
    profession: str
    residence: str
    hometown: str
    country: str = Field(description="ISO 3166-1 alpha-2, or empty.")
    country_name: str = Field(description="The country in English; a change may send this or the code.")
    centre: MeCentreRefOut | None = Field(description="Their primary centre.")
    is_member: bool = Field(description="A current Foundation membership.")
    is_student: bool = Field(description="A current Inner Space membership.")
    student_level: str | None
    on_record_since: datetime
    photo_url: str | None = Field(description="A link that lasts five minutes; null without a photo.")
    photos_enabled: bool = Field(description="Whether photos can be uploaded (private file storage is set up).")
    membership_number: str | None = Field(description="JCF-M-00001, once they are a member or student.")
    leader_may_contact: bool
    show_name_in_groups: bool
    show_name_on_testimonies: bool
    pending_fields: list[str] = Field(description="Fields with a change waiting for the office.")


def _profile(person: Person) -> ProfileOut:
    values = changes.current_values(person)
    centre = changes._primary_centre(person)
    email = (person.contact_points.filter(kind=ContactPoint.Kind.EMAIL)
             .order_by("-can_sign_in", "-is_primary", "created_at").values_list("value", flat=True).first())
    student = memberships.current_membership(person, Program.INNER_SPACE)
    photo = storage.download_url(person.photo) if person.photo and storage.is_configured() else None
    return ProfileOut(
        id=person.id, name=values[changes.Field.NAME], gender=person.gender,
        date_of_birth=values[changes.Field.DATE_OF_BIRTH], email=email or "", phone=values[changes.Field.PHONE],
        telephone=values[changes.Field.TELEPHONE], membership_number=person.membership_number,
        profession=person.profession, residence=person.residence, hometown=person.hometown, country=person.country,
        country_name=country_name(person.country),
        centre=MeCentreRefOut(id=centre.id, slug=centre.slug, name=centre.name) if centre else None,
        is_member=memberships.current_membership(person, Program.FOUNDATION) is not None,
        is_student=student is not None, student_level=(student.level or None) if student else None,
        on_record_since=person.created_at, photo_url=photo, photos_enabled=storage.is_configured(),
        leader_may_contact=person.leader_may_contact, show_name_in_groups=person.show_name_in_groups,
        show_name_on_testimonies=person.show_name_on_testimonies, pending_fields=changes.pending_fields(person),
    )


@router.get("/profile", response=ProfileOut, summary="My profile")
def profile(request):
    return _profile(request.user.person)


class MePreferencesIn(Schema):
    leader_may_contact: bool | None = None
    show_name_in_groups: bool | None = None
    show_name_on_testimonies: bool | None = None


@router.patch("/preferences", response=ProfileOut, summary="Change my privacy switches",
              description="Each changes at once; no office review.")
def set_preferences(request, body: MePreferencesIn):
    person = request.user.person
    fields = body.dict(exclude_none=True)
    for name, value in fields.items():
        setattr(person, name, value)
    if fields:
        person.save(update_fields=[*fields, "updated_at"])
    return _profile(person)


class ChangeOut(Schema):
    field: str
    before: str
    after: str
    before_label: str = Field(description="A centre or country name.")
    after_label: str = Field(description="A centre or country name.")
    status: str = Field(description="PENDING, APPROVED, DECLINED or WITHDRAWN.")
    reason: str = Field(description="Why the office declined it.")


class ChangeRequestOut(Schema):
    id: UUID
    status: str = Field(description="PENDING, APPROVED, PARTLY_APPROVED, DECLINED or WITHDRAWN.")
    note: str
    created_at: datetime
    reviewed_at: datetime | None
    changes: list[ChangeOut]


def change_request_out(req: ProfileChangeRequest) -> ChangeRequestOut:
    return ChangeRequestOut(
        id=req.id, status=req.status, note=req.note, created_at=req.created_at, reviewed_at=req.reviewed_at,
        changes=[ChangeOut(field=c.field, before=c.before, after=c.after, before_label=c.before_label,
                           after_label=c.after_label, status=c.status, reason=c.reason)
                 for c in req.changes.all()],
    )


@router.get("/changes", response=list[ChangeRequestOut], summary="My change requests", description="Newest first.")
def list_changes(request):
    reqs = request.user.person.profile_change_requests.prefetch_related("changes").order_by("-created_at")[:50]
    return [change_request_out(r) for r in reqs]


class ChangeRequestIn(Schema):
    changes: dict[str, str | None] = Field(
        description="Field → new value. Fields: NAME, GENDER, DATE_OF_BIRTH, PROFESSION, RESIDENCE, HOMETOWN, "
                    "COUNTRY, PHONE, TELEPHONE (a second phone; empty removes it), CENTRE (a centre's id; empty "
                    "for no centre), PHOTO (the key from POST /me/photo/upload). Unchanged fields are dropped.")
    note: str = ""


@router.post("/changes", response={201: ChangeRequestOut}, summary="Ask the office to change my record",
             description="422 names a field that is invalid or already waiting.")
def submit_changes(request, body: ChangeRequestIn):
    req = changes.submit(request.user.person, body.changes, body.note)
    return Status(201, change_request_out(req))


@router.post("/changes/{request_id}/withdraw", response=ChangeRequestOut, summary="Withdraw what is still waiting")
def withdraw_changes(request, request_id: UUID):
    req = get_object_or_404(ProfileChangeRequest, id=request_id, person=request.user.person)
    try:
        req = changes.withdraw(req)
    except changes.ChangeRefused as e:
        raise HttpError(409, str(e)) from None
    return change_request_out(req)


# --- Sign-in email: a code to the new address --------------------------------------------------


class MeEmailIn(Schema):
    email: str = Field(..., max_length=254)


class EmailCodeOut(Schema):
    masked_destination: str
    retry_after: int = Field(description="Seconds before another code may be asked for.")


@router.post("/email/code", response=EmailCodeOut, summary="Send a code to the email I want to sign in with",
             description="422 codes: invalid_value, nothing_changed, email_in_use. 429 when asked too often.")
def email_code(request, body: MeEmailIn):
    from apps.identity import email_change

    from .forms import limited

    limited(request, "email_change_code", limit=10)
    email, retry_after = email_change.send_code(request.user, body.email)
    return EmailCodeOut(masked_destination=email_change.mask(email), retry_after=retry_after)


class EmailConfirmIn(Schema):
    email: str = Field(..., max_length=254)
    code: str = Field(..., max_length=12)


@router.post("/email/confirm", response=ProfileOut, summary="Confirm the code: my sign-in email changes now",
             description="Signs out every other device, tells the old address and is audited. 422 code "
                         "`invalid_code`; 429 after five wrong tries (ask for a new code).")
def email_confirm(request, body: EmailConfirmIn):
    from apps.identity import email_change

    try:
        email_change.confirm(request, request.user, body.email, body.code)
    except email_change.TooManyAttempts:
        raise HttpError(429, "Too many wrong codes. Ask for a new one.") from None
    return _profile(Person.objects.get(pk=request.user.person_id))


# --- Photo: uploaded straight to private storage, then asked for ---------------------------------

PHOTO_TYPES = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/heic": "heic"}
PHOTO_MAX_BYTES = 5 * 1024 * 1024


class PhotoUploadIn(Schema):
    content_type: str = Field(..., description="image/jpeg, image/png, image/webp or image/heic.")
    size_bytes: int = Field(..., ge=1, le=PHOTO_MAX_BYTES)


class MeUploadOut(Schema):
    key: str
    upload_url: str = Field(description="PUT the bytes here (same Content-Type, no Authorization header).")
    expires_in: int


@router.post("/photo/upload", response=MeUploadOut, summary="Get a link to upload a new photo",
             description="Then send the key as PHOTO in POST /me/changes; the office approves it. 503 until "
                         "file storage is set up.")
def photo_upload(request, body: PhotoUploadIn):
    ext = PHOTO_TYPES.get(body.content_type)
    if ext is None:
        raise HttpError(422, "Use a JPG, PNG, WebP or HEIC photo.")
    if not storage.is_configured():
        raise HttpError(503, "Photos are not available yet.")
    key = storage.new_key(changes.photo_prefix(request.user.person), f"photo.{ext}")
    return MeUploadOut(key=key, upload_url=storage.upload_url(key, 15 * 60), expires_in=15 * 60)


@router.delete("/photo", response=ProfileOut, summary="Remove my photo now",
               description="No approval needed; a photo still waiting is withdrawn too.")
def remove_photo(request):
    return _profile(changes.remove_photo(request.user.person))
