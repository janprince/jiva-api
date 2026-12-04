from allauth.account import signals
from django.dispatch import receiver

from . import contacts


@receiver(signals.user_signed_up)
@receiver(signals.email_added)
@receiver(signals.email_removed)
@receiver(signals.email_changed)
@receiver(signals.email_confirmed)
def mirror_emails_to_contact_points(sender, **kwargs):
    user = kwargs.get("user") or kwargs["email_address"].user
    contacts.sync_emails(user)
