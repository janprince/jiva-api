"""
Changing one's sign-in email (the app's profile, D-315). Email is the
identity, so the new address must prove itself: a 6-digit code goes to it,
and the code coming back changes the sign-in email at once (no office
review). Then:

- allauth's email table holds only the new address (verified, primary) and
  `contact_point` mirrors it (`contacts.sync_emails`); the old address stays
  on the person as an ordinary contact detail;
- every other session ends (`sessions.end_all_sessions(..., keep=...)`);
- the old address is told, in case it was not them;
- the change is in the audit log.
"""

import hashlib
import secrets
from datetime import timedelta

from allauth.account.models import EmailAddress
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.core import mail
from apps.people.models import ContactPoint
from apps.people.normalize import normalize_email

from . import contacts, sessions
from .models import Account, EmailChangeCode

CODE_MINUTES = 10
MAX_ATTEMPTS = 5
RESEND_SECONDS = 30


class TooManyAttempts(Exception):
    pass


def _hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def current_email(account: Account) -> str:
    address = EmailAddress.objects.filter(user=account).order_by("-primary", "id").first()
    return address.email.lower() if address else ""


def mask(email: str) -> str:
    """a••••@example.com"""
    name, _, domain = email.partition("@")
    return f"{name[:1]}{'•' * max(len(name) - 1, 1)}@{domain}"


def _clean(account: Account, raw: str) -> str:
    try:
        email = normalize_email(raw or "")
        if "@" not in email or "." not in email.rsplit("@", 1)[-1] or " " in email:
            raise ValueError
    except (ValueError, ValidationError):
        raise ValidationError({"email": ValidationError("That is not an email address we can use.",
                                                        code="invalid_value")}) from None
    if email == current_email(account):
        raise ValidationError({"email": ValidationError("This is already your sign-in email.",
                                                        code="nothing_changed")})
    if (EmailAddress.objects.filter(email__iexact=email).exclude(user=account).exists()
            or ContactPoint.objects.filter(kind=ContactPoint.Kind.EMAIL, value=email, can_sign_in=True)
            .exclude(person=account.person_id).exists()):
        raise ValidationError({"email": ValidationError("Someone else signs in with this email.",
                                                        code="email_in_use")})
    return email


def send_code(account: Account, raw: str) -> tuple[str, int]:
    """-> (the email, seconds before another code may be asked for)."""
    email = _clean(account, raw)
    now = timezone.now()
    latest = EmailChangeCode.objects.filter(account=account, used_at__isnull=True).order_by("-created_at").first()
    if latest and latest.email == email and (now - latest.created_at).total_seconds() < RESEND_SECONDS:
        return email, RESEND_SECONDS - int((now - latest.created_at).total_seconds())
    code = f"{secrets.randbelow(1_000_000):06d}"
    with transaction.atomic():
        EmailChangeCode.objects.filter(account=account, used_at__isnull=True).update(used_at=now)
        EmailChangeCode.objects.create(account=account, email=email, code_hash=_hash(code),
                                       expires_at=now + timedelta(minutes=CODE_MINUTES))
        name = account.person.given_name
        transaction.on_commit(lambda: mail.send_templated(
            "identity/email/email_change_code", email, {"name": name, "code": code, "minutes": CODE_MINUTES}),
            robust=True)
    return email, RESEND_SECONDS


def confirm(request, account: Account, raw: str, code: str) -> str:
    """Change the sign-in email if `code` is the one sent to it. -> the new email."""
    email = _clean(account, raw)
    invalid = ValidationError({"code": ValidationError("That code is not right, or it has expired.",
                                                       code="invalid_code")})
    with transaction.atomic():  # a wrong try is counted even though the request fails
        row = (EmailChangeCode.objects.select_for_update()
               .filter(account=account, email=email, used_at__isnull=True).order_by("-created_at").first())
        if row is None or row.expires_at <= timezone.now():
            raise invalid
        if row.attempts >= MAX_ATTEMPTS:
            raise TooManyAttempts
        right = secrets.compare_digest(row.code_hash, _hash((code or "").strip()))
        if not right:
            row.attempts += 1
            row.save(update_fields=["attempts", "updated_at"])
    if not right:
        raise invalid
    return _change(request, account, row, email)


@transaction.atomic
def _change(request, account: Account, row: EmailChangeCode, email: str) -> str:
    from apps.staff import audit

    if EmailChangeCode.objects.filter(pk=row.pk, used_at__isnull=True).update(used_at=timezone.now()) != 1:
        raise ValidationError({"code": ValidationError("That code is not right, or it has expired.",
                                                       code="invalid_code")})
    old = list(EmailAddress.objects.filter(user=account).values_list("email", flat=True))
    EmailAddress.objects.filter(user=account).exclude(email__iexact=email).delete()
    EmailAddress.objects.update_or_create(user=account, email=email, defaults={"verified": True, "primary": True})
    contacts.sync_emails(account)
    ended = sessions.end_all_sessions(account, keep=sessions.current_session_key(request))
    audit.record(request, "account.email_change", account, before={"emails": old},
                 after={"emails": [email], "sessions_ended": ended})
    name = account.person.given_name
    for previous in old:
        transaction.on_commit(lambda to=previous: mail.send_templated(
            "identity/email/email_changed", to, {"name": name, "new_email": mask(email)}), robust=True)
    return email
