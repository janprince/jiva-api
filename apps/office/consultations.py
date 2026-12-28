"""
Consultation rules: the public booking form, booking, and the texts.

The booking form is public, so nothing it sends may change a record the
office already keeps. A guest is matched to an existing person only on the
same name and phone (families often share one phone); a match is linked, never
edited. Anyone else becomes a new person with the details they gave. A signed-
in person is simply themselves.
"""

import logging
from dataclasses import dataclass
from datetime import date, datetime

from django.db import transaction
from django.utils import timezone

from apps.community.models import Centre
from apps.identity.models import Account
from apps.messaging import sms
from apps.people.models import CareRecord, ContactPoint, Person

from . import bookings
from .models import Consultation, ConsultationActor, ConsultationEventKind, ConsultationMode, ConsultationSource, HeardFrom

log = logging.getLogger(__name__)
Status = Consultation.Status
MODE_WORDS = {ConsultationMode.ONSITE: "in person", ConsultationMode.REMOTE: "by phone or video"}


class ConsultationRefused(Exception):
    pass


@dataclass
class BookingForm:
    full_name: str
    phone: str  # E.164
    profession: str
    hometown: str
    religion: str
    residence: str
    email: str = ""
    date_of_birth: date | None = None
    day_of_birth: str = ""
    heard_from: str = ""
    heard_detail: str = ""
    preferred_mode: str = ""
    note: str = ""


def tidy(value) -> str:
    return " ".join(str(value or "").split())


def main_phone(person: Person) -> str | None:
    point = (person.contact_points.filter(kind=ContactPoint.Kind.PHONE)
             .order_by("-is_primary", "-verified_at", "created_at").first())
    return point.value if point else None


def _match(name: str, phone: str) -> Person | None:
    candidates = Person.objects.filter(contact_points__kind=ContactPoint.Kind.PHONE,
                                       contact_points__value=phone).distinct().order_by("created_at")
    return next((p for p in candidates if p.name.lower() == name.lower()), None)


def _new_person(form: BookingForm) -> Person:
    first, _, rest = form.full_name.partition(" ")
    person = Person.objects.create(
        display_name=form.full_name[:255], given_name=first[:150], family_name=rest[:150],
        date_of_birth=form.date_of_birth, day_of_birth="" if form.date_of_birth else form.day_of_birth,
        profession=form.profession[:255], hometown=form.hometown[:255], residence=form.residence[:255],
    )
    ContactPoint.objects.create(person=person, kind=ContactPoint.Kind.PHONE, value=form.phone, is_primary=True)
    if form.email:
        ContactPoint.objects.create(person=person, kind=ContactPoint.Kind.EMAIL, value=form.email, is_primary=True)
    religion = "" if form.religion.upper() in ("N/A", "NA", "NONE") else form.religion
    referral = " - ".join(p for p in (HeardFrom(form.heard_from).label if form.heard_from else "",
                                       form.heard_detail) if p)
    if religion or referral:
        CareRecord.objects.create(person=person, religion=religion[:255], referral=referral[:255])
    return person


@transaction.atomic
def submit_request(form: BookingForm, account: Account | None = None) -> tuple[Consultation, bool]:
    """(consultation, created). A repeat while the first is still waiting
    returns the first."""
    form.full_name = tidy(form.full_name)
    for field in ("profession", "hometown", "religion", "residence", "heard_detail"):
        setattr(form, field, tidy(getattr(form, field)))
    form.email = (form.email or "").strip().lower()
    created_person = False
    if account is not None:
        person = account.person
    else:
        person = _match(form.full_name, form.phone)
        if person is None:
            person, created_person = _new_person(form), True
    Person.objects.select_for_update().filter(pk=person.pk).first()  # one request at a time per person
    pending = Consultation.objects.filter(person=person, status=Status.REQUESTED, requested_start__isnull=True).first()
    if pending:
        return pending, False
    submitted = {k: (v.isoformat() if isinstance(v, date) else v) for k, v in form.__dict__.items() if v}
    consultation = Consultation.objects.create(
        person=person, status=Status.REQUESTED, preferred_mode=form.preferred_mode, heard_from=form.heard_from,
        heard_detail=form.heard_detail[:255], note=form.note.strip(), submitted=submitted,
        created_person=created_person, requested_at=timezone.now(), source=ConsultationSource.FORM,
    )
    return consultation, True


# --- Booking -------------------------------------------------------------------------


def _book(c: Consultation, mode: str, day: date, staff: Account, start: datetime | None = None,
          centre: Centre | None = None) -> None:
    if mode not in ConsultationMode.values:
        raise ConsultationRefused("Choose in person or remote.")
    if start is not None:
        if timezone.is_naive(start):
            start = timezone.make_aware(start)
        day = timezone.localdate(start)
    c.status, c.mode, c.scheduled_for, c.handled_by, c.starts_at = Status.SCHEDULED, mode, day, staff, start
    # The office's own booking settles whatever was asked for or suggested.
    c.requested_start, c.proposed_start, c.proposal_note, c.answer_by = None, None, "", None
    if mode == ConsultationMode.REMOTE:
        c.centre = None
    elif centre is not None:
        c.centre = centre


@transaction.atomic
def book(person: Person, *, mode: str, day: date, staff: Account, staff_note: str = "",
         start: datetime | None = None, centre: Centre | None = None) -> Consultation:
    c = Consultation(person=person, staff_note=staff_note.strip())
    _book(c, mode, day, staff, start, centre)
    c.save()
    bookings.record(c, ConsultationEventKind.CONFIRMED, ConsultationActor.OFFICE, staff, c.starts_at)
    return c


@transaction.atomic
def schedule(c: Consultation, *, mode: str, day: date, staff: Account, start: datetime | None = None,
             centre: Centre | None = None) -> tuple[Consultation, bool]:
    """Book a requested consultation, or move a booked one, on a day or at a
    time. (c, rescheduled)."""
    c = Consultation.objects.select_for_update(of=("self",)).get(pk=c.pk)
    if c.status not in Consultation.ACTIVE:
        raise ConsultationRefused("This consultation is closed.")
    was = (c.status, c.scheduled_for, c.mode, c.starts_at)
    _book(c, mode, day, staff, start, centre)
    rescheduled = was[0] == Status.SCHEDULED and (was[1], was[2], was[3]) != (c.scheduled_for, c.mode, c.starts_at)
    c.save()
    kind = ConsultationEventKind.RESCHEDULED if was[0] == Status.SCHEDULED else ConsultationEventKind.CONFIRMED
    bookings.record(c, kind, ConsultationActor.OFFICE, staff, c.starts_at)
    return c, rescheduled


@transaction.atomic
def mark_done(c: Consultation, *, staff: Account) -> Consultation:
    c = Consultation.objects.select_for_update().get(pk=c.pk)
    if c.status != Status.SCHEDULED:
        raise ConsultationRefused("Only a booked consultation can be marked done.")
    c.status, c.done_at, c.handled_by = Status.DONE, timezone.now(), staff
    c.save(update_fields=["status", "done_at", "handled_by", "updated_at"])
    bookings.record(c, ConsultationEventKind.COMPLETED, ConsultationActor.OFFICE, staff)
    return c


@transaction.atomic
def cancel(c: Consultation, *, staff: Account, note: str = "") -> Consultation:
    c = Consultation.objects.select_for_update().get(pk=c.pk)
    if c.status not in Consultation.ACTIVE:
        raise ConsultationRefused("This consultation is already closed.")
    if note.strip():
        c.staff_note = "\n".join(p for p in (c.staff_note, note.strip()) if p)
    c.save(update_fields=["staff_note", "updated_at"])
    return bookings._cancel(c, ConsultationActor.OFFICE, Consultation.CancelReason.OFFICE, staff=staff)


@transaction.atomic
def reopen(c: Consultation, *, staff: Account) -> Consultation:
    """Put a request closed without a booking back in the queue."""
    Person.objects.select_for_update().filter(pk=c.person_id).first()  # as submit_request: one waiting each
    c = Consultation.objects.select_for_update().get(pk=c.pk)
    if c.status != Status.CANCELLED or c.requested_at is None or c.scheduled_for:
        raise ConsultationRefused("Only a request that was closed without a date can be reopened.")
    if Consultation.objects.filter(person=c.person_id, status=Status.REQUESTED, requested_start__isnull=True).exists():
        raise ConsultationRefused("This person already has another request waiting.")
    c.status, c.handled_by = Status.REQUESTED, staff
    c.cancelled_by, c.cancel_reason, c.cancel_note, c.cancelled_at = "", "", "", None
    c.save(update_fields=["status", "handled_by", "cancelled_by", "cancel_reason", "cancel_note", "cancelled_at",
                          "updated_at"])
    return c


def removable(c: Consultation) -> bool:
    """Spam can be removed with the person it made, but only while nothing else
    in any table points at that person (their own contact details and care
    record came from the same form)."""
    if c.status != Status.REQUESTED or not c.created_person:
        return False
    for rel in Person._meta.get_fields(include_hidden=True):
        if not (rel.auto_created and not rel.concrete and (rel.one_to_many or rel.one_to_one)):
            continue
        if rel.related_model in (ContactPoint, CareRecord):
            continue
        others = rel.related_model._base_manager.filter(**{rel.field.name: c.person_id})
        if rel.related_model is Consultation:
            others = others.exclude(pk=c.pk)
        if others.exists():
            return False
    return True


@transaction.atomic
def remove_spam(c: Consultation) -> None:
    person = Person.objects.select_for_update().get(pk=c.person_id)
    c = Consultation.objects.select_for_update().get(pk=c.pk)
    if not removable(c):
        raise ConsultationRefused("This can't be removed: the person was already on file, or has been used since. "
                                  "Close the request instead.")
    c.delete()
    person.delete()


# --- Texts ---------------------------------------------------------------------------


def booking_message(c: Consultation, rescheduled: bool = False) -> str:
    """Plain GSM characters (no curly quotes or long dashes) so it stays one SMS."""
    first = (c.person.given_name or c.person.name.split(" ")[0] or "there").strip()
    when = f"{c.scheduled_for:%A}, {c.scheduled_for.day} {c.scheduled_for:%B %Y}"
    if c.starts_at:
        local = timezone.localtime(c.starts_at)
        when += f" at {local.strftime('%I').lstrip('0') or '12'}:{local:%M} {local:%p}"
    how = MODE_WORDS.get(c.mode, "")
    verb = "has been moved to" if rescheduled else "is on"
    return (f"Dear {first}, your consultation with Dr. Baffour Jan {verb} {when}"
            f"{f' ({how})' if how else ''}. See you then. - Jan Cosmic Foundation")


def text_booking(c: Consultation, rescheduled: bool = False) -> tuple[bool, str]:
    """Text the date to the person. Never raises: (sent, a note for staff)."""
    if c.status != Status.SCHEDULED:
        return False, "No SMS sent: the consultation is not booked."
    if c.scheduled_for < timezone.localdate():
        return False, "No SMS sent: the date has already passed."
    phone = main_phone(c.person)
    if not phone or not sms.is_ghana(phone):
        return False, "No SMS sent: there is no Ghana phone number for this person."
    try:
        sms.send_sms(phone, booking_message(c, rescheduled))
    except sms.SMSNotSent as exc:
        return False, f"The SMS was not sent: {exc}"
    Consultation.objects.filter(pk=c.pk).update(sms_sent_at=timezone.now())
    return True, f"SMS sent to {phone}."
