"""One canonical form per email or phone, so lookups and uniqueness work."""

import phonenumbers
from django.conf import settings
from django.core.exceptions import ValidationError


def normalize_email(value: str) -> str:
    return value.strip().lower()


def normalize_phone(value: str, region: str | None = None) -> str:
    """Return the number in E.164 form (+233241234567). Local numbers use the
    default region (Ghana) unless another is given."""
    try:
        number = phonenumbers.parse(value.strip(), region or settings.PHONE_DEFAULT_REGION)
    except phonenumbers.NumberParseException as exc:
        raise ValidationError(f"Not a phone number: {value!r}") from exc
    if not phonenumbers.is_valid_number(number):
        raise ValidationError(f"Not a valid phone number: {value!r}")
    return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)
