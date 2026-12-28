"""
A person changes their own record by asking (D-80, D-318 in the app's
decision register). Nothing they send is written until the office approves.

- Only fields whose value differs from the record are kept; a request with
  nothing left is refused.
- A field waits in one request at a time: sending it again while it waits
  is refused (other fields can go in a new request).
- The office decides each field: approve, or decline with a reason the
  person sees. Approved fields are written together, in one transaction.
- The person can withdraw what is still waiting.
- A country may be sent as its English name or its two-letter code; it is
  kept as the code.
- A centre change makes that centre their primary one; an empty centre
  means "no centre yet" and clears the primary.
- A second phone (TELEPHONE) is any other phone; empty removes it.
- A photo is uploaded to private storage first (`photo_upload`) and sent as
  its key. Approving makes it their photo (the old file is deleted); a
  declined or withdrawn photo's file is deleted. Removing one's photo needs
  no approval (`remove_photo`).
"""

from datetime import date

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.core import storage

from .models import (
    ContactPoint, Gender, Person, ProfileChange, ProfileChangeRequest, ProfileChangeStatus, ProfileField,
    ProfileRequestStatus,
)
from .countries import country_code, country_name
from .normalize import normalize_phone

Field = ProfileField
NOTE_MAX = 500


class ChangeRefused(Exception):
    pass


def _primary_phone(person: Person) -> str:
    return (person.contact_points.filter(kind=ContactPoint.Kind.PHONE).exclude(is_primary=False, label=SECOND)
            .order_by("-is_primary", "created_at").values_list("value", flat=True).first() or "")


def _second_phone_point(person: Person):
    """The phone kept beside the primary one: the one labelled "second",
    else the oldest other phone that is not for signing in."""
    phones = person.contact_points.filter(kind=ContactPoint.Kind.PHONE, is_primary=False, can_sign_in=False)
    return (phones.filter(label=SECOND).first()
            or phones.exclude(value=_primary_phone(person)).order_by("created_at").first())


SECOND = "second"
PHOTO_FOLDER = "photos"


def photo_prefix(person: Person) -> str:
    return f"{PHOTO_FOLDER}/{person.id}/"


def _primary_centre(person: Person):
    from apps.community.models import CentreAffiliation

    a = (CentreAffiliation.objects.filter(person=person, left_at__isnull=True, is_primary=True)
         .select_related("centre").first())
    return a.centre if a else None


def current_values(person: Person) -> dict[str, str]:
    """The record as a change compares it: one string per field."""
    centre = _primary_centre(person)
    return {
        Field.NAME: person.name,
        Field.GENDER: person.gender,
        Field.DATE_OF_BIRTH: person.date_of_birth.isoformat() if person.date_of_birth else "",
        Field.PROFESSION: person.profession,
        Field.RESIDENCE: person.residence,
        Field.HOMETOWN: person.hometown,
        Field.COUNTRY: person.country,
        Field.PHONE: _primary_phone(person),
        Field.TELEPHONE: getattr(_second_phone_point(person), "value", ""),
        Field.CENTRE: str(centre.id) if centre else "",
        Field.PHOTO: person.photo,
    }


def _centre_name(value: str) -> str:
    from apps.community.models import Centre

    return Centre.objects.filter(id=value).values_list("name", flat=True).first() or "" if value else ""


def _label(field: str, value: str) -> str:
    """How a centre id or a country code reads."""
    if field == Field.CENTRE:
        return _centre_name(value)
    if field == Field.COUNTRY:
        return country_name(value)
    return ""


def _clean(field: str, raw) -> str:
    """The value as it would be stored, or ValidationError naming the field."""
    from apps.community.models import Centre

    value = " ".join(str(raw or "").split())
    key = field.lower()
    if field == Field.NAME:
        if not value:
            raise ValidationError({key: ["Write your name."]})
    elif field == Field.GENDER:
        if value and value not in Gender.values:
            raise ValidationError({key: ["Choose one of the listed options."]})
    elif field == Field.DATE_OF_BIRTH:
        if value:
            try:
                born = date.fromisoformat(value)
            except ValueError:
                raise ValidationError({key: ["Write the date as YYYY-MM-DD."]}) from None
            if born > timezone.localdate():
                raise ValidationError({key: ["The date of birth is in the future."]})
    elif field == Field.COUNTRY:
        if value:
            code = country_code(value)
            if code is None:
                raise ValidationError({key: ["We do not know that country. Write its name in English."]})
            value = code
    elif field in (Field.PHONE, Field.TELEPHONE):
        if not value:
            if field == Field.TELEPHONE:
                return value
            raise ValidationError({key: ["Write a phone number."]})
        try:
            value = normalize_phone(value)
        except ValidationError:
            raise ValidationError({key: ["That is not a phone number we can use."]}) from None
    elif field == Field.CENTRE:
        if value and not Centre.objects.filter(id=_uuid_or_none(value), is_active=True).exists():
            raise ValidationError({key: ["Choose one of our centres."]})
    max_length = ProfileChange._meta.get_field("after").max_length
    if len(value) > max_length:
        raise ValidationError({key: [f"Keep it under {max_length} characters."]})
    return value


def _clean_photo(person: Person, raw) -> str:
    """A key from this person's own `photo_upload`; removing goes through remove_photo."""
    value = str(raw or "").strip()
    if not value:
        raise ValidationError({"photo": ["Remove your photo from your profile instead."]})
    rest = value.removeprefix(photo_prefix(person))
    if rest == value or not rest or "/" in rest or len(value) > ProfileChange._meta.get_field("after").max_length:
        raise ValidationError({"photo": ValidationError("Upload the photo first.", code="invalid_photo")})
    return value


def _delete_file_later(key: str) -> None:
    """Delete a photo from storage once the change is saved; a failure leaves
    an orphaned file, never a broken record."""
    def delete():
        try:
            storage.delete(key)
        except storage.StorageError:
            pass

    if key and storage.is_configured():
        transaction.on_commit(delete)


def _uuid_or_none(value: str):
    from uuid import UUID

    try:
        return UUID(value)
    except ValueError:
        return None


@transaction.atomic
def submit(person: Person, changes: dict[str, object], note: str = "") -> ProfileChangeRequest:
    unknown = [f for f in changes if f not in Field.values]
    if unknown:
        raise ValidationError({"changes": [f"These cannot be changed here: {', '.join(sorted(unknown))}."]})
    if len(note) > NOTE_MAX:
        raise ValidationError({"note": [f"Keep the note under {NOTE_MAX} characters."]})
    now = current_values(person)
    wanted = {}
    for field, raw in changes.items():
        value = _clean_photo(person, raw) if field == Field.PHOTO else _clean(field, raw)
        if value != now[field]:
            wanted[field] = value
    if not wanted:
        raise ValidationError({"changes": ValidationError("Nothing here differs from your record.",
                                                           code="nothing_changed")})
    waiting = set(ProfileChange.objects.filter(person=person, status=ProfileChangeStatus.PENDING, field__in=wanted)
                  .values_list("field", flat=True))
    if waiting:
        raise ValidationError({f.lower(): ValidationError("A change to this is already waiting for the office.",
                                                          code="field_pending") for f in waiting})
    req = ProfileChangeRequest.objects.create(person=person, note=note.strip())
    try:
        with transaction.atomic():
            ProfileChange.objects.bulk_create([
                ProfileChange(
                    request=req, person=person, field=field, before=now[field], after=value,
                    before_label=_label(field, now[field]), after_label=_label(field, value),
                )
                for field, value in wanted.items()
            ])
    except IntegrityError:  # the same field sent twice at once
        raise ValidationError({"changes": ValidationError("A change to this is already waiting for the office.",
                                                          code="field_pending")}) from None
    return req


def _settle(req: ProfileChangeRequest) -> None:
    """The request's status from its fields'."""
    statuses = set(req.changes.values_list("status", flat=True))
    if ProfileChangeStatus.PENDING in statuses:
        req.status = ProfileRequestStatus.PENDING
    elif statuses == {ProfileChangeStatus.WITHDRAWN}:
        req.status = ProfileRequestStatus.WITHDRAWN
    elif ProfileChangeStatus.APPROVED in statuses:
        req.status = (ProfileRequestStatus.APPROVED if statuses <= {ProfileChangeStatus.APPROVED}
                      else ProfileRequestStatus.PARTLY_APPROVED)
    else:
        req.status = ProfileRequestStatus.DECLINED
    req.save(update_fields=["status", "reviewed_by", "reviewed_at", "updated_at"])


@transaction.atomic
def withdraw(req: ProfileChangeRequest) -> ProfileChangeRequest:
    req = ProfileChangeRequest.objects.select_for_update().get(pk=req.pk)
    waiting = req.changes.filter(status=ProfileChangeStatus.PENDING)
    photos = list(waiting.filter(field=Field.PHOTO).values_list("after", flat=True))
    if not waiting.update(status=ProfileChangeStatus.WITHDRAWN):
        raise ChangeRefused("Nothing in this request is still waiting.")
    for key in photos:
        _delete_file_later(key)
    _settle(req)
    return req


def _apply(person: Person, change: ProfileChange) -> None:
    from apps.community.models import CentreAffiliation

    value = change.after
    match change.field:
        case Field.NAME:
            *given, family = value.split(" ")
            person.given_name, person.family_name = (" ".join(given), family) if given else (family, "")
            person.display_name = ""
        case Field.GENDER:
            person.gender = value
        case Field.DATE_OF_BIRTH:
            person.date_of_birth = date.fromisoformat(value) if value else None
        case Field.PROFESSION:
            person.profession = value
        case Field.RESIDENCE:
            person.residence = value
        case Field.HOMETOWN:
            person.hometown = value
        case Field.COUNTRY:
            person.country = value
        case Field.PHONE:
            phones = person.contact_points.filter(kind=ContactPoint.Kind.PHONE)
            point = phones.filter(value=value).first()
            phones.exclude(value=value).filter(is_primary=True).update(is_primary=False)
            if point is None:
                ContactPoint.objects.create(person=person, kind=ContactPoint.Kind.PHONE, value=value, is_primary=True)
            elif not point.is_primary:
                point.is_primary = True
                point.save(update_fields=["is_primary", "updated_at"])
        case Field.TELEPHONE:
            old = _second_phone_point(person)
            if old is not None and old.value != value:
                old.delete()
            if value:
                point, _ = ContactPoint.objects.get_or_create(person=person, kind=ContactPoint.Kind.PHONE, value=value)
                if not point.is_primary and point.label != SECOND:
                    point.label = SECOND
                    point.save(update_fields=["label", "updated_at"])
        case Field.PHOTO:
            _delete_file_later(person.photo)
            person.photo = value
        case Field.CENTRE:
            CentreAffiliation.objects.filter(person=person, is_primary=True).update(is_primary=False)
            if value:
                a, _ = CentreAffiliation.objects.get_or_create(person=person, centre_id=value)
                if a.left_at is not None or a.joined_at is None:
                    a.joined_at, a.left_at = timezone.now(), None
                a.is_primary = True
                a.save()


@transaction.atomic
def decide(req: ProfileChangeRequest, decisions: dict[str, tuple[bool, str]], *, staff) -> ProfileChangeRequest:
    """`decisions`: field → (approve, reason). A decline needs a reason.
    Fields not named stay waiting."""
    req = ProfileChangeRequest.objects.select_for_update().select_related("person").get(pk=req.pk)
    person = Person.objects.select_for_update().get(pk=req.person_id)
    waiting = {c.field: c for c in req.changes.filter(status=ProfileChangeStatus.PENDING)}
    if not waiting:
        raise ChangeRefused("Nothing in this request is still waiting.")
    for field, (approve, reason) in decisions.items():
        if field not in waiting:
            raise ChangeRefused(f"{Field(field).label if field in Field.values else field} is not waiting here.")
        if not approve and not reason.strip():
            raise ValidationError({field.lower(): ["Say why, so they know what to do."]})
    for field, (approve, reason) in decisions.items():
        change = waiting[field]
        if approve:
            if field == Field.CENTRE and change.after:
                _clean(field, change.after)  # the centre may have closed since
            _apply(person, change)
        elif field == Field.PHOTO:
            _delete_file_later(change.after)
        change.status = ProfileChangeStatus.APPROVED if approve else ProfileChangeStatus.DECLINED
        change.reason = "" if approve else reason.strip()
        change.save(update_fields=["status", "reason", "updated_at"])
    person.full_clean(exclude=["legacy_id"])
    person.save()
    req.reviewed_by, req.reviewed_at = staff, timezone.now()
    _settle(req)
    return req


def pending_fields(person: Person) -> list[str]:
    return sorted(ProfileChange.objects.filter(person=person, status=ProfileChangeStatus.PENDING)
                  .values_list("field", flat=True))


@transaction.atomic
def remove_photo(person: Person) -> Person:
    """Taking one's photo down needs no approval (D-316); a photo still
    waiting is withdrawn too."""
    person = Person.objects.select_for_update().get(pk=person.pk)
    for change in ProfileChange.objects.filter(person=person, field=Field.PHOTO, status=ProfileChangeStatus.PENDING):
        change.status = ProfileChangeStatus.WITHDRAWN
        change.save(update_fields=["status", "updated_at"])
        _delete_file_later(change.after)
        _settle(change.request)
    if person.photo:
        _delete_file_later(person.photo)
        person.photo = ""
        person.save(update_fields=["photo", "updated_at"])
    return person
