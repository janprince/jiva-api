"""Keeping sign-in emails and phones in `contact_point`.

Phones are stored only here (allauth reads and writes them through the
adapter). Emails are also kept by allauth in its own table, which decides email
sign-in; `sync_emails` mirrors them here after every change, so `contact_point`
always lists everything we know about how to reach a person.
"""

from django.db import transaction
from django.utils import timezone

from apps.people.models import ContactPoint
from apps.people.normalize import normalize_email, normalize_phone

from .models import Account

EMAIL, PHONE = ContactPoint.Kind.EMAIL, ContactPoint.Kind.PHONE


def sign_in_phone(account: Account) -> ContactPoint | None:
    return account.person.contact_points.filter(kind=PHONE, can_sign_in=True).first()


@transaction.atomic
def set_sign_in_phone(account: Account, phone: str, *, verified: bool) -> ContactPoint:
    value = normalize_phone(phone)
    person = account.person
    for old in person.contact_points.filter(kind=PHONE).exclude(value=value):
        if old.can_sign_in or old.is_primary:
            old.can_sign_in = old.is_primary = False
            old.save(update_fields=["can_sign_in", "is_primary", "updated_at"])
    point, _ = ContactPoint.objects.get_or_create(person=person, kind=PHONE, value=value)
    point.can_sign_in = point.is_primary = True
    point.verified_at = (point.verified_at or timezone.now()) if verified else None
    point.save()
    return point


def mark_phone_verified(account: Account, phone: str) -> None:
    account.person.contact_points.filter(kind=PHONE, value=normalize_phone(phone), verified_at=None).update(
        verified_at=timezone.now(), updated_at=timezone.now()
    )


def account_by_phone(phone: str) -> Account | None:
    try:
        value = normalize_phone(phone)
    except Exception:
        return None
    point = (
        # Only a verified phone signs in.
        ContactPoint.objects.filter(kind=PHONE, value=value, can_sign_in=True, verified_at__isnull=False)
        .select_related("person__account")
        .first()
    )
    return getattr(point.person, "account", None) if point else None


@transaction.atomic
def sync_emails(account: Account) -> None:
    from allauth.account.models import EmailAddress

    person = account.person
    known = {normalize_email(e.email): e for e in EmailAddress.objects.filter(user=account)}
    points = {p.value: p for p in person.contact_points.filter(kind=EMAIL)}
    now = timezone.now()

    # Unset flags first, so the "one primary" and "unique sign-in" rules hold at every step.
    for value, point in points.items():
        address = known.get(value)
        if point.is_primary and not (address and address.primary):
            point.is_primary = False
        if point.can_sign_in and not address:
            point.can_sign_in = False
        point.save()
    for value, address in known.items():
        point = points.get(value) or ContactPoint(person=person, kind=EMAIL, value=value)
        point.can_sign_in = True
        point.is_primary = address.primary
        point.verified_at = (point.verified_at or now) if address.verified else None
        point.save()
