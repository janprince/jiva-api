from allauth.account.adapter import DefaultAccountAdapter

from apps.people.models import Person

from . import contacts
from .sms import send_sms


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

    # --- Phone numbers ---------------------------------------------------------

    def set_phone(self, user, phone, verified):
        contacts.set_sign_in_phone(user, phone, verified=verified)

    def get_phone(self, user):
        point = contacts.sign_in_phone(user)
        return (point.value, point.is_verified) if point else None

    def set_phone_verified(self, user, phone):
        contacts.mark_phone_verified(user, phone)

    def get_user_by_phone(self, phone):
        return contacts.account_by_phone(phone)

    def send_verification_code_sms(self, user, phone, code, **kwargs):
        send_sms(phone, f"Your JIVA code is {code}. It expires in a few minutes; don't share it.")
