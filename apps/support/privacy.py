"""
Data rights (D-326, D-327): "Download my data" and "Delete my account".

- Asking twice while a request is open returns the open one.
- A deletion waits out a grace period (DELETION_GRACE_DAYS): until then the
  person can cancel it and the office cannot start it. Once the office has
  started, it can no longer be cancelled from the app.
- The office completes, or declines with a note the person sees, within
  REQUEST_DAYS.
- Completing an export emails the person a JSON file of what we hold about
  them. Completing a deletion closes the app account: switched off, signed
  out everywhere, sign-in emails and Google links removed, photo deleted.
  The person's record, payments and history stay, as the law requires; the
  office archives or anonymises the record by hand.
"""

import json
from datetime import date, datetime
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.core import mail
from apps.people.models import ContactPoint, Person

from .models import OPEN_PRIVACY, PrivacyKind, PrivacyRequest, PrivacyStatus

REASON_MAX = 500


class PrivacyRefused(Exception):
    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.code = code


def latest(person: Person, kind: str) -> PrivacyRequest | None:
    return (PrivacyRequest.objects.filter(person=person, kind=kind).exclude(status=PrivacyStatus.CANCELLED)
            .order_by("-created_at").first())


@transaction.atomic
def ask(person: Person, kind: str, reason: str = "") -> tuple[PrivacyRequest, bool]:
    """-> (request, created)."""
    Person.objects.select_for_update().filter(pk=person.pk).first()  # a double tap makes one
    open_row = PrivacyRequest.objects.filter(person=person, kind=kind, status__in=OPEN_PRIVACY).first()
    if open_row:
        return open_row, False
    return PrivacyRequest.objects.create(person=person, kind=kind, reason=(reason or "").strip()[:REASON_MAX]), True


@transaction.atomic
def cancel_deletion(person: Person) -> PrivacyRequest:
    Person.objects.select_for_update().filter(pk=person.pk).first()
    row = latest(person, PrivacyKind.DELETION)
    if row is None or not row.is_open:
        raise PrivacyRefused("There is no deletion request to cancel.", "not_found")
    if row.status != PrivacyStatus.PENDING:
        raise PrivacyRefused("The office has already started deleting your account.", "not_cancellable")
    row.status = PrivacyStatus.CANCELLED
    row.save(update_fields=["status", "updated_at"])
    return row


def _email_of(person: Person) -> str:
    return (person.contact_points.filter(kind=ContactPoint.Kind.EMAIL)
            .order_by("-can_sign_in", "-is_primary", "created_at").values_list("value", flat=True).first() or "")


def _check_open(row: PrivacyRequest) -> None:
    if not row.is_open:
        raise PrivacyRefused("This request is already closed.", "not_open")


def _check_grace(row: PrivacyRequest) -> None:
    if row.grace_ends_at and timezone.now() < row.grace_ends_at:
        raise PrivacyRefused(f"They can still cancel until {row.grace_ends_at:%d %b %Y}; wait until then.",
                             "in_grace_period")


@transaction.atomic
def start(row: PrivacyRequest, *, staff) -> PrivacyRequest:
    row = PrivacyRequest.objects.select_for_update().get(pk=row.pk)
    _check_open(row)
    _check_grace(row)
    row.status, row.handled_by = PrivacyStatus.IN_PROGRESS, staff
    row.save(update_fields=["status", "handled_by", "updated_at"])
    return row


@transaction.atomic
def decline(row: PrivacyRequest, *, staff, note: str) -> PrivacyRequest:
    row = PrivacyRequest.objects.select_for_update().select_related("person").get(pk=row.pk)
    _check_open(row)
    if not (note or "").strip():
        raise ValidationError({"note": ["Say why, so they know what to do."]})
    row.status, row.handled_by, row.staff_note = PrivacyStatus.DECLINED, staff, note.strip()
    row.save(update_fields=["status", "handled_by", "staff_note", "updated_at"])
    to, ctx = _email_of(row.person), {"name": row.person.given_name, "what": row.get_kind_display(),
                                      "note": row.staff_note}
    if to:
        transaction.on_commit(lambda: mail.send_templated("support/email/privacy_declined", to, ctx), robust=True)
    return row


@transaction.atomic
def complete(row: PrivacyRequest, *, staff, note: str = "") -> PrivacyRequest:
    row = PrivacyRequest.objects.select_for_update().select_related("person").get(pk=row.pk)
    _check_open(row)
    if row.kind == PrivacyKind.DELETION:
        _check_grace(row)
    person = row.person
    to, name = _email_of(person), person.given_name
    if row.kind == PrivacyKind.EXPORT:
        if not to:
            raise PrivacyRefused("They have no email address to send it to.", "no_email")
        data = json.dumps(export(person), indent=2, ensure_ascii=False, default=_json)
        filename = f"my-data-{timezone.localdate():%Y-%m-%d}.json"
        transaction.on_commit(lambda: mail.send_templated(
            "support/email/data_export", to, {"name": name},
            attachments=[(filename, data, "application/json")]), robust=True)
    else:
        close_account(person)
        if to:
            transaction.on_commit(lambda: mail.send_templated("support/email/account_deleted", to, {"name": name}),
                                  robust=True)
    row.status, row.handled_by, row.completed_at = PrivacyStatus.COMPLETED, staff, timezone.now()
    if (note or "").strip():
        row.staff_note = note.strip()
    row.save(update_fields=["status", "handled_by", "completed_at", "staff_note", "updated_at"])
    return row


def close_account(person: Person) -> None:
    """The app account stops: no sign-in, no sessions, no photo."""
    from allauth.account.models import EmailAddress
    from allauth.socialaccount.models import SocialAccount

    from apps.identity import contacts, sessions
    from apps.people import changes

    account = getattr(person, "account", None)
    changes.remove_photo(person)
    if account is None:
        return
    account.is_active = False
    account.set_unusable_password()
    account.save(update_fields=["is_active", "password", "updated_at"])
    EmailAddress.objects.filter(user=account).delete()
    SocialAccount.objects.filter(user=account).delete()
    contacts.sync_emails(account)
    sessions.end_all_sessions(account)


def _json(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    return str(value)


def _rows(qs, fields: tuple[str, ...]) -> list[dict]:
    return [dict(zip(fields, row)) for row in qs.values_list(*fields)]


def export(person: Person) -> dict:
    """What we hold about `person`, in plain words a person can read. Staff
    notes (care record) are left out: they are the office's own record."""
    from apps.community.models import CentreAffiliation
    from apps.content.models import EventRsvp
    from apps.memberships.models import Membership
    from apps.payments.models import Order

    from .models import ProblemReport

    account = getattr(person, "account", None)
    data: dict = {
        "exported_at": timezone.now(),
        "person": {f: getattr(person, f) for f in (
            "given_name", "family_name", "display_name", "gender", "date_of_birth", "day_of_birth", "country",
            "residence", "hometown", "profession", "membership_number", "leader_may_contact",
            "show_name_in_groups", "show_name_on_testimonies", "created_at")},
        "contact_details": _rows(person.contact_points.all(), ("kind", "value", "label", "is_primary",
                                                                "can_sign_in", "verified_at")),
        "centres": _rows(CentreAffiliation.objects.filter(person=person),
                         ("centre__name", "is_primary", "joined_at", "left_at")),
        "memberships": _rows(Membership.objects.filter(person=person),
                             ("program__name", "status", "level", "started_at", "expires_at")),
        "payments": _rows(Order.objects.filter(person=person),
                          ("reference", "purpose", "amount_minor", "currency", "status", "paid_at", "created_at")),
        "event_answers": _rows(EventRsvp.objects.filter(person=person), ("event__title", "status", "created_at")),
        "profile_change_requests": _rows(person.profile_change_requests.all(), ("status", "note", "created_at")),
        "problem_reports": _rows(ProblemReport.objects.filter(person=person),
                                 ("reference", "category", "details", "status", "reply", "created_at")),
        "privacy_requests": _rows(person.privacy_requests.all(), ("kind", "status", "reason", "created_at")),
    }
    if account is not None:
        from apps.content.models import ContentProgress
        from apps.learning.models import LessonProgress

        data["account"] = {"language": account.language, "timezone": account.timezone,
                           "created_at": account.created_at, "last_login": account.last_login}
        data["lessons"] = _rows(LessonProgress.objects.filter(account=account),
                                ("lesson__course__title", "lesson__title", "position_sec", "completed_at"))
        data["teachings"] = _rows(ContentProgress.objects.filter(account=account),
                                  ("content_item__title", "position_sec", "completed_at"))
    return data

