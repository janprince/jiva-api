"""One-time sign-in links (see models.SignInLink)."""

import hashlib
import secrets
from datetime import timedelta

from allauth.account.models import EmailAddress
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from . import contacts
from .models import Account, SignInLink

LIFETIME = timedelta(minutes=30)


class LinkGone(Exception):
    """Unknown, expired, already used, or the account is switched off."""


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create(account: Account, email: str, purpose: str) -> str:
    """Make a link and return its URL (the token is never stored)."""
    token = secrets.token_urlsafe(32)
    SignInLink.objects.create(account=account, token_hash=_hash(token), email=email, purpose=purpose,
                              expires_at=timezone.now() + LIFETIME)
    return f"{settings.SIGN_IN_LINK_URL}{token}"


def use(token: str) -> Account:
    """Spend a link once. Using it proves the email it was sent to."""
    with transaction.atomic():
        link = SignInLink.objects.select_for_update().select_related("account").filter(token_hash=_hash(token)).first()
        if link is None or link.used_at or link.expires_at <= timezone.now() or not link.account.is_active:
            raise LinkGone
        link.used_at = timezone.now()
        link.save(update_fields=["used_at", "updated_at"])
        EmailAddress.objects.filter(user=link.account, email__iexact=link.email, verified=False).update(verified=True)
        contacts.sync_emails(link.account)
        return link.account
