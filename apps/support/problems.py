""""Report a problem" (D-325): anyone may report, guests included; the
office answers from the staff inbox and the sender reads the answer in the
app (and by email when we know their address)."""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.core import mail, storage
from apps.people.models import Person, next_number

from .models import ProblemCategory, ProblemReport, ProblemStatus

DETAILS_MAX = 1000
CONTEXT_FIELDS = ("app_version", "platform", "os_version", "device_model", "locale", "screen")
SCREENSHOT_FOLDER = "problem-screenshots"


def screenshot_prefix(person: Person) -> str:
    return f"{SCREENSHOT_FOLDER}/{person.id}/"


@transaction.atomic
def report(person: Person | None, *, category: str, details: str, context: dict | None = None,
           screenshot: str = "") -> ProblemReport:
    details = (details or "").strip()
    errors = {}
    if category not in ProblemCategory.values:
        errors["category"] = ValidationError("Choose one of the listed options.", code="invalid_category")
    if not details:
        errors["details"] = ValidationError("Tell us what happened.", code="details_required")
    elif len(details) > DETAILS_MAX:
        errors["details"] = ValidationError(f"Keep it under {DETAILS_MAX} characters.", code="details_too_long")
    if screenshot:
        rest = screenshot.removeprefix(screenshot_prefix(person)) if person else screenshot
        if person is None or rest == screenshot or not rest or "/" in rest:
            errors["screenshot"] = ValidationError("Upload the screenshot first.", code="invalid_screenshot")
    if errors:
        raise ValidationError(errors)
    values = {}
    for field in CONTEXT_FIELDS if context is not None else ():
        limit = ProblemReport._meta.get_field(field).max_length
        values[field] = str(context.get(field) or "").strip()[:limit]
    return ProblemReport.objects.create(
        person=person, reference=f"JCF-PR-{next_number('problem_report'):06d}", category=category,
        details=details, screenshot=screenshot, **values)


def _email_of(person: Person | None) -> str:
    if person is None:
        return ""
    from apps.people.models import ContactPoint

    return (person.contact_points.filter(kind=ContactPoint.Kind.EMAIL)
            .order_by("-can_sign_in", "-is_primary", "created_at").values_list("value", flat=True).first() or "")


@transaction.atomic
def answer(report: ProblemReport, *, staff, reply: str | None, status: str | None) -> ProblemReport:
    """A new or changed reply is emailed to the sender (when known)."""
    report = ProblemReport.objects.select_for_update(of=("self",)).select_related("person").get(pk=report.pk)
    fields = []
    reply = (reply or "").strip()
    replied = bool(reply) and reply != report.reply
    if replied:
        report.reply, report.replied_by, report.replied_at = reply, staff, timezone.now()
        fields += ["reply", "replied_by", "replied_at"]
    if status:
        if status not in ProblemStatus.values:
            raise ValidationError({"status": "Choose one of: " + ", ".join(ProblemStatus.values) + "."})
        if status != report.status:
            report.status = status
            fields.append("status")
    if fields:
        report.save(update_fields=[*fields, "updated_at"])
    to = _email_of(report.person)
    if replied and to:
        ctx = {"name": report.person.given_name, "reference": report.reference, "reply": reply}
        transaction.on_commit(lambda: mail.send_templated("support/email/problem_reply", to, ctx), robust=True)
    return report


def screenshot_url(report: ProblemReport) -> str | None:
    if not report.screenshot or not storage.is_configured():
        return None
    return storage.download_url(report.screenshot, filename=f"{report.reference}.jpg")
