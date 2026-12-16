import logging

from allauth.account.adapter import DefaultAccountAdapter
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction

from apps.core import mail
from apps.messaging.sms import send_sms
from apps.people.models import Person
from apps.people.normalize import normalize_phone

from . import accounts, contacts

log = logging.getLogger(__name__)


class AccountAdapter(DefaultAccountAdapter):
    """Connects allauth to our tables: a sign-up creates a person, and phone
    numbers live in contact_point."""

    def save_user(self, request, user, form, commit=True):
        data = form.cleaned_data
        user.person = Person.objects.create(
            given_name=(data.get("given_name") or "").strip(),
            family_name=(data.get("family_name") or "").strip(),
        )
        return super().save_user(request, user, form, commit=commit)

    # --- Fixed code (staging only, see settings.AUTH_FIXED_CODE) ---------------

    def generate_login_code(self) -> str:
        return settings.AUTH_FIXED_CODE or super().generate_login_code()

    def generate_email_verification_code(self) -> str:
        return settings.AUTH_FIXED_CODE or super().generate_email_verification_code()

    def generate_password_reset_code(self) -> str:
        return settings.AUTH_FIXED_CODE or super().generate_password_reset_code()

    def generate_phone_verification_code(self, *, user, phone) -> str:
        return settings.AUTH_FIXED_CODE or super().generate_phone_verification_code(user=user, phone=phone)

    def send_mail(self, template_prefix, email, context):
        if settings.AUTH_FIXED_CODE:
            log.info("Not sending %s: AUTH_FIXED_CODE is set", template_prefix)
            return
        user = context.get("user")
        person = getattr(user, "person", None) if user is not None else None
        context = {**mail.context(name=person.given_name if person else ""), **context}
        try:
            super().send_mail(template_prefix, email, context)
        except Exception:  # a failed email must not become a 500: they can ask for the code again
            log.exception("The email %s could not be sent", template_prefix)

    # --- Phone numbers (optional: added and verified after sign-up) -------------

    def clean_phone(self, phone: str) -> str:
        """Ghana numbers only: our SMS provider (Arkesel) delivers only there."""
        value = normalize_phone(phone)
        if not value.startswith("+233"):
            raise ValidationError("Only Ghana phone numbers (+233) can receive our text messages.")
        return value

    def set_phone(self, user, phone, verified):
        contacts.set_sign_in_phone(user, phone, verified=verified)

    def get_phone(self, user):
        point = contacts.sign_in_phone(user)
        return (point.value, point.is_verified) if point else None

    def set_phone_verified(self, user, phone):
        # Adding a phone after sign-up stores nothing until its code is
        # confirmed; this is where it becomes the sign-in phone.
        contacts.set_sign_in_phone(user, phone, verified=True)

    def get_user_by_phone(self, phone):
        return contacts.account_by_phone(phone)

    def send_verification_code_sms(self, user, phone, code, **kwargs):
        if settings.AUTH_FIXED_CODE:
            log.info("Not sending the verification SMS: AUTH_FIXED_CODE is set")
            return
        try:
            send_sms(phone, f"Your code is {code}. It expires in 10 minutes; don't share it.")
        except Exception:  # a failed text must not become a 500: they can ask for the code again
            log.exception("The verification SMS could not be sent")


def _provider_names(sociallogin) -> tuple[str, str]:
    fields = sociallogin.account.get_provider().extract_common_fields(sociallogin.account.extra_data) or {}
    return (fields.get("first_name") or "").strip(), (fields.get("last_name") or "").strip()


class SocialAccountAdapter(DefaultSocialAccountAdapter):
    """Sign-in with Google (and later Apple). A new sign-in becomes a person:
    the one already on file with that email and no account (e.g. imported from
    the JCF portal), or a new one with the provider's names."""

    def save_user(self, request, sociallogin, form=None):
        with transaction.atomic():
            user = sociallogin.user
            if not user.person_id:
                given, family = _provider_names(sociallogin)
                email = next((e.email for e in sociallogin.email_addresses if e.verified), "")
                person = accounts.claimable_person(email) if email else None
                if person:
                    accounts.fill_names(person, given, family)
                else:
                    person = Person.objects.create(given_name=given[:150], family_name=family[:150])
                user.person = person
            return super().save_user(request, sociallogin, form)

    def pre_social_login(self, request, sociallogin):
        if sociallogin.is_existing:
            accounts.fill_names(sociallogin.user.person, *_provider_names(sociallogin))
