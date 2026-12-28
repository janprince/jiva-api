"""A programme's registration questions (`programme.form_schema`).

A field: {"name", "label", "type", "required", "options", "per_person",
"prefill", "help"}.

- type: text, textarea, number, email, phone, yes_no, choice (default text;
  an unknown type is read as text so an older app keeps working).
- options: the choices of a `choice` field.
- per_person: asked of every participant; otherwise once per registration.
- prefill: a field of the person's record the app starts the answer from
  (full_name, phone, email, residence, country, profession, gender).

`validate_answers` is what registering runs: the cleaned answers and the
errors by field name (codes: required, invalid, choice).
"""

import re

from apps.people.models import ContactPoint, Person

TYPES = ("text", "textarea", "number", "email", "phone", "yes_no", "choice")
PREFILL_FIELDS = ("full_name", "phone", "email", "residence", "country", "profession", "gender")

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PHONE = re.compile(r"^\+?[0-9 ()\-]{6,20}$")
_YES = ("yes", "true", "1", "on")
_NO = ("no", "false", "0", "off")


def fields(schema, per_person: bool | None = None) -> list[dict]:
    out = []
    for field in schema or []:
        if not isinstance(field, dict) or not str(field.get("name") or "").strip():
            continue
        if per_person is not None and bool(field.get("per_person")) != per_person:
            continue
        out.append(field)
    return out


def field_type(field: dict) -> str:
    kind = str(field.get("type") or "text").strip().lower()
    return kind if kind in TYPES else "text"


def _empty(value) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def clean_value(field: dict, value):
    """(cleaned value, error code or None)."""
    kind = field_type(field)
    if _empty(value):
        return ("", "required") if field.get("required") else ("", None)
    if kind == "yes_no":
        if isinstance(value, bool):
            return value, None
        text = str(value).strip().lower()
        if text in _YES:
            return True, None
        if text in _NO:
            return False, None
        return value, "invalid"
    text = str(value).strip()
    if kind == "number":
        try:
            number = float(text)
        except ValueError:
            return text, "invalid"
        return (int(number) if number.is_integer() else number), None
    if kind == "email":
        return (text, None) if _EMAIL.match(text) else (text, "invalid")
    if kind == "phone":
        return (text, None) if _PHONE.match(text) else (text, "invalid")
    if kind == "choice":
        options = [str(o) for o in field.get("options") or []]
        return (text, None) if not options or text in options else (text, "choice")
    return text[: 2000 if kind == "textarea" else 500], None


def validate_answers(schema, answers, per_person: bool = False) -> tuple[dict, dict]:
    answers = answers if isinstance(answers, dict) else {}
    cleaned, errors = {}, {}
    for field in fields(schema, per_person=per_person):
        name = field["name"]
        value, error = clean_value(field, answers.get(name))
        if error:
            errors[name] = error
        elif not _empty(value) or isinstance(value, bool):
            cleaned[name] = value
    return cleaned, errors


def _point(person: Person, kind: str) -> str:
    point = (person.contact_points.filter(kind=kind)
             .order_by("-is_primary", "-verified_at", "created_at").first())
    return point.value if point else ""


def contact_details(person: Person) -> dict:
    return {"full_name": person.name, "phone": _point(person, ContactPoint.Kind.PHONE),
            "email": _point(person, ContactPoint.Kind.EMAIL)}


def prefill(schema, person: Person | None) -> dict:
    """The booker's starting answers: their latest registration's answers to
    questions of the same name, then the record fields named by `prefill`."""
    if person is None:
        return {}
    from .models import ProgrammeRegistration

    names = {f["name"] for f in fields(schema)}
    out = {}
    latest = (ProgrammeRegistration.objects.filter(person=person).order_by("-created_at")
              .prefetch_related("participants").first())
    if latest is not None:
        first = next((p.answers for p in latest.participants.all() if p.position == 1), {}) or {}
        for source in (latest.answers or {}, first):
            for key, value in source.items():
                if key in names and not _empty(value):
                    out[key] = value
    record = {**contact_details(person), "residence": person.residence, "country": person.country,
              "profession": person.profession, "gender": person.gender}
    for field in fields(schema):
        source = field.get("prefill")
        if source in PREFILL_FIELDS and not _empty(str(record.get(source) or "")):
            out[field["name"]] = str(record[source])
    return out
