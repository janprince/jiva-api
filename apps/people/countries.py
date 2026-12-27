"""Country names and codes, from the phone-number library we already ship
(it carries names in many languages). People keep a two-letter code; the
app shows and accepts a name."""

from functools import cache

import phonenumbers
from phonenumbers.geocoder import _region_display_name

# Names people write that differ from the library's English name.
ALIASES = {"UK": "GB", "ENGLAND": "GB", "BRITAIN": "GB", "GREAT BRITAIN": "GB", "USA": "US", "AMERICA": "US",
           "IVORY COAST": "CI", "COTE D'IVOIRE": "CI"}


@cache
def _codes() -> frozenset[str]:
    return frozenset(r for regions in phonenumbers.COUNTRY_CODE_TO_REGION_CODE.values() for r in regions
                     if len(r) == 2 and r != "ZZ")


def country_name(code: str, lang: str = "en") -> str:
    """The country's name, or the code itself when unknown."""
    return (_region_display_name(code, lang) or code) if code else ""


@cache
def _by_name() -> dict[str, str]:
    return {country_name(c).upper(): c for c in _codes()}


def country_code(text: str) -> str | None:
    """A two-letter code from a code or an English name; None when unknown."""
    key = " ".join(text.split()).upper().replace("’", "'")
    if key in _codes():
        return key
    return ALIASES.get(key) or _by_name().get(key)
