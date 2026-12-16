from allauth.account import signals
from allauth.account.models import EmailAddress
from allauth.socialaccount import signals as social_signals
from django.db import transaction
from django.dispatch import receiver
from django.utils import timezone

from apps.core import mail

from . import accounts, contacts
from .models import Account


@receiver(signals.user_signed_up)
@receiver(signals.email_added)
@receiver(signals.email_removed)
@receiver(signals.email_changed)
@receiver(signals.email_confirmed)
def mirror_emails_to_contact_points(sender, **kwargs):
    user = kwargs.get("user") or kwargs["email_address"].user
    if kwargs.get("signal") is signals.email_confirmed and accounts.claim_on_confirmed_email(
        user, kwargs["email_address"].email
    ):
        return  # claiming synced the emails onto the person on file
    contacts.sync_emails(user)


def welcome(account: Account, email: str) -> None:
    """Send the welcome email once per account (welcomed_at), after commit."""
    if Account.objects.filter(pk=account.pk, welcomed_at__isnull=True).update(welcomed_at=timezone.now()):
        name = account.person.given_name
        transaction.on_commit(lambda: mail.send_templated("identity/email/welcome", email, {"name": name}),
                              robust=True)  # a failed email is logged; the sign-up stands


@receiver(signals.email_confirmed)
def welcome_on_first_confirmed_email(sender, email_address, **kwargs):
    welcome(email_address.user, email_address.email)


@receiver(signals.user_signed_up)
def welcome_after_provider_sign_up(sender, request, user, **kwargs):
    """A Google sign-up has no code step, so no email_confirmed: welcome here."""
    if kwargs.get("sociallogin"):
        address = EmailAddress.objects.filter(user=user, verified=True).order_by("-primary").first()
        if address:
            welcome(user, address.email)


@receiver(social_signals.social_account_added)
def provider_verified_emails(sender, request, sociallogin, **kwargs):
    """Linking Google to an existing account (by email) proves that email, as
    in production. allauth has already wiped the password if it was unverified."""
    user = sociallogin.user
    for address in sociallogin.email_addresses:
        if address.verified:
            EmailAddress.objects.filter(user=user, email__iexact=address.email, verified=False).update(verified=True)
    contacts.sync_emails(user)


@receiver(signals.password_changed)
@receiver(signals.password_set)
@receiver(signals.password_reset)
def password_chosen(sender, request, user, **kwargs):
    if user.must_change_password:
        Account.objects.filter(pk=user.pk).update(must_change_password=False)
        user.must_change_password = False
