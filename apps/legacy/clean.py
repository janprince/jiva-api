"""
Tidying values from the old systems. The JCF data was typed by hand over
years: names and countries carry stray and invisible spaces ("America" is
written about twenty ways), and some phone numbers lost their country code.
"""

import re
import urllib.parse
from datetime import datetime, time
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

import phonenumbers
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.utils.text import slugify
from markdownify import markdownify

ACCRA = ZoneInfo("Africa/Accra")
_SPACES = re.compile(r"[\s ​  ﻿]+")


def text(value) -> str:
    """Trimmed, with every run of spaces (visible or not) as one space."""
    if value is None:
        return ""
    return _SPACES.sub(" ", str(value)).strip()


COUNTRIES = {
    "ghana": "GH", "ghanan": "GH", "ghanaian": "GH",
    "america": "US", "usa": "US", "us": "US", "united states": "US", "united states of america": "US",
    "uk": "GB", "u k": "GB", "united kingdom": "GB", "england": "GB", "london": "GB",
    "italy": "IT", "japan": "JP", "germany": "DE", "france": "FR", "canada": "CA", "cameroon": "CM",
    "korea": "KR", "south korea": "KR", "botswana": "BW", "qatar": "QA", "libya": "LY", "nigeria": "NG",
    "thailand": "TH", "dubai": "AE", "uae": "AE", "uae ( dubai)": "AE", "uae (dubai)": "AE",
    "united arab emirates": "AE", "kenya": "KE", "south africa": "ZA", "netherlands": "NL", "spain": "ES",
}


def country(value) -> tuple[str, str]:
    """(ISO code, "") for a known country; ("", the original) for anything
    else, such as "Ghana/ America", so staff can read what was typed."""
    raw = text(value)
    if not raw:
        return "", ""
    code = COUNTRIES.get(raw.lower())
    return (code, "") if code else ("", raw)


def choice(value, allowed) -> str:
    """'Male ', 'male' → 'MALE' when it is one of `allowed`; otherwise ''."""
    v = text(value).upper()
    return v if v in allowed else ""


def phone(value, region: str = "GH") -> tuple[str | None, bool]:
    """(the number in E.164 form or None, whether it had to be repaired).

    Repairs: a country code typed after the international prefix 00
    (+001… is +1…, +0044… is +44…), and a local number saved behind a '+'
    (+0244… is Ghana's 0244…, +07… a UK mobile). Staff should check repaired
    numbers; the import lists them.
    """
    raw = re.sub(r"[^\d+]", "", text(value))
    if not raw.strip("+0"):
        return None, False
    candidates = [(raw, region)]
    if raw.startswith("+00"):
        candidates.append(("+" + raw[3:], None))
    elif raw.startswith("+0"):
        candidates += [(raw[1:], r) for r in (region, "GB", "US")]
    elif not raw.startswith("+"):
        candidates.append(("+" + raw, None))
    for number, r in candidates:
        try:
            parsed = phonenumbers.parse(number, r)
        except phonenumbers.NumberParseException:
            continue
        if phonenumbers.is_valid_number(parsed):
            e164 = phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
            # A local number (0244…) is not a repair; a stored "+…" that changed is.
            return e164, raw.startswith("+") and e164 != raw
    return None, False


def email(value) -> str | None:
    v = text(value).lower()
    if not v:
        return None
    try:
        validate_email(v)
    except ValidationError:
        return None
    return v


def minor(amount) -> int:
    """Decimal cedis or dollars → whole pesewas or cents."""
    return int((Decimal(str(amount)) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def markdown(html) -> str:
    """The rich text of the old portal (HTML) as Markdown."""
    html = (html or "").strip()
    if not html:
        return ""
    md = markdownify(html, heading_style="ATX", bullets="-", strip=["span"])
    return re.sub(r"\n{3,}", "\n\n", md).strip()


def plain(html) -> str:
    """HTML reduced to its words, for short summaries."""
    return text(re.sub(r"<[^>]+>", " ", html or ""))


def unique_slug(value: str, taken: set[str], max_length: int = 120) -> str:
    base = slugify(value)[:max_length] or "item"
    slug, n = base, 2
    while slug in taken:
        suffix = f"-{n}"
        slug, n = base[: max_length - len(suffix)] + suffix, n + 1
    taken.add(slug)
    return slug


def youtube_id(url) -> str | None:
    """The video id of any common YouTube link."""
    u = urllib.parse.urlsplit(text(url))
    host = (u.hostname or "").removeprefix("www.").removeprefix("m.")
    if host == "youtu.be":
        return u.path.strip("/").split("/")[0] or None
    if host in ("youtube.com", "youtube-nocookie.com", "music.youtube.com"):
        if u.path == "/watch":
            return urllib.parse.parse_qs(u.query).get("v", [None])[0]
        parts = u.path.strip("/").split("/")
        if len(parts) >= 2 and parts[0] in ("embed", "shorts", "live", "v"):
            return parts[1]
    return None


def public_url(base: str, path) -> str:
    """A file's public address: paths are joined to the old site's file host."""
    path = text(path)
    if not path or path.startswith(("http://", "https://")):
        return path
    return f"{base.rstrip('/')}/{path.lstrip('/')}" if base else path


def accra(day, at: time | None) -> datetime:
    """A date and time as written in Accra (UTC+0 all year)."""
    return datetime.combine(day, at or time(0, 0), tzinfo=ACCRA)
