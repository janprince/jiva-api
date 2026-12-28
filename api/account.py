"""The signed-in person's card, activity, data requests, downloads and
certificates (mounted at /v1/me with the profile in me.py)."""

from datetime import datetime
from uuid import UUID

from django.http import HttpResponse
from django.utils import timezone
from ninja import Field, Query, Router, Schema, Status
from ninja.errors import HttpError

from apps.certificates import pdf as certificate_pdf
from apps.certificates import services as certificates
from apps.certificates.models import Certificate
from apps.core import storage
from apps.people import activity, card
from apps.people.changes import _primary_centre
from apps.support import privacy
from apps.support.models import PrivacyKind, PrivacyRequest

router = Router(tags=["me"])


# --- Membership card -------------------------------------------------------------------------------


class StudentOut(Schema):
    level_number: int | None
    level_title: str
    lessons_done: int
    lessons_total: int


class CardOut(Schema):
    full_name: str
    membership_number: str | None = Field(description="Given once they are a member or student.")
    centre: str
    is_member: bool
    is_student: bool
    student: StudentOut | None
    status: str = Field(description="ACTIVE (a current membership) or INACTIVE.")
    photo_url: str | None = Field(description="A link that lasts five minutes.")
    qr: str = Field(description="The signed code to show as a QR; empty while inactive. Check it at "
                                "GET /v1/cards/{qr}.")
    updated_at: datetime


def _card(person) -> CardOut:
    from apps.memberships import services as memberships
    from apps.memberships.models import Program

    person = card.ensure_card(person)
    centre = _primary_centre(person)
    is_member = memberships.current_membership(person, Program.FOUNDATION) is not None
    student = card.student_summary(person)
    active = is_member or student is not None
    return CardOut(
        full_name=person.name, membership_number=person.membership_number, centre=centre.name if centre else "",
        is_member=is_member, is_student=student is not None, student=student,
        status="ACTIVE" if active else "INACTIVE",
        photo_url=storage.download_url(person.photo) if person.photo and storage.is_configured() else None,
        qr=card.code(person) if active else "", updated_at=timezone.now(),
    )


@router.get("/card", response=CardOut, summary="My membership card",
            description="A member or student gets their membership number the first time.")
def my_card(request):
    return _card(request.user.person)


@router.post("/card/new-code", response=CardOut, summary="Get a new code for my card",
             description="The old QR code stops working at once.")
def new_card_code(request):
    return _card(card.new_code(request.user.person))


# --- My activity -------------------------------------------------------------------------------------


class ActivityOut(Schema):
    id: str = Field(description="<source>:<id>")
    source: str = Field(description="event, order, learning or teaching.")
    kind: str = Field(description="registration, event, order, giving or learning.")
    occurred_at: datetime
    title: str
    route: str = Field(description="Where it opens in the app.")
    hideable: bool
    reference: str = ""
    status: str = ""
    amount: str | None = Field(None, description='e.g. "50.00".')
    currency: str = ""
    learning_kind: str = Field("", description="lesson or teaching.")
    course_title: str = ""
    starts_at: datetime | None = None


class ActivityPageOut(Schema):
    results: list[ActivityOut]
    next_before: datetime | None = Field(description="Send as `before` for older entries; null at the end.")


class ActivityFilters(Schema):
    kind: str | None = Field(None, description=", ".join(activity.KINDS))
    before: datetime | None = None


@router.get("/activity", response=ActivityPageOut, summary="My activity, newest first",
            description=f"{activity.PAGE_SIZE} at a time.")
def my_activity(request, filters: Query[ActivityFilters]):
    kind = filters.kind if filters.kind in activity.KINDS else None
    items, next_before = activity.feed(request.user.person, kind=kind, before=filters.before)
    return ActivityPageOut(results=items, next_before=next_before)


@router.get("/activity/{source}/{object_id}", response=ActivityOut, summary="One entry of my activity")
def activity_entry(request, source: str, object_id: UUID):
    item = activity.detail(request.user.person, source, object_id)
    if item is None:
        raise HttpError(404, "Not found.")
    return item


@router.post("/activity/{source}/{object_id}/hide", response={204: None}, summary="Take an entry off my activity",
             description="Finished lessons and teachings only (403 otherwise); the record stays.")
def hide_activity(request, source: str, object_id: UUID):
    try:
        found = activity.hide(request.user.person, source, object_id)
    except activity.NotHideable:
        raise HttpError(403, "This cannot be taken off.") from None
    if not found:
        raise HttpError(404, "Not found.")
    return Status(204, None)


@router.delete("/activity/{source}/{object_id}/hide", response={204: None}, summary="Put an entry back")
def unhide_activity(request, source: str, object_id: UUID):
    try:
        activity.unhide(request.user.person, source, object_id)
    except activity.NotHideable:
        raise HttpError(403, "This cannot be taken off.") from None
    return Status(204, None)


# --- Data & privacy ------------------------------------------------------------------------------------


class PrivacyRequestOut(Schema):
    id: UUID
    kind: str
    status: str = Field(description="PENDING, IN_PROGRESS, COMPLETED, DECLINED or CANCELLED.")
    created_at: datetime
    completed_at: datetime | None
    due_by: datetime = Field(description="The office answers by then.")
    grace_ends_at: datetime | None = Field(description="A deletion can be cancelled until then.")
    note: str = Field(description="Why the office declined it.")


def _privacy_out(row: PrivacyRequest | None) -> PrivacyRequestOut | None:
    if row is None:
        return None
    return PrivacyRequestOut(id=row.id, kind=row.kind, status=row.status, created_at=row.created_at,
                             completed_at=row.completed_at, due_by=row.due_by, grace_ends_at=row.grace_ends_at,
                             note=row.staff_note if row.status == "DECLINED" else "")


class PrivacyOut(Schema):
    data_export: PrivacyRequestOut | None
    account_deletion: PrivacyRequestOut | None


@router.get("/privacy", response=PrivacyOut, summary="My data requests", description="The latest of each kind.")
def my_privacy(request):
    person = request.user.person
    return PrivacyOut(data_export=_privacy_out(privacy.latest(person, PrivacyKind.EXPORT)),
                      account_deletion=_privacy_out(privacy.latest(person, PrivacyKind.DELETION)))


@router.post("/privacy/data-export", response={200: PrivacyRequestOut, 201: PrivacyRequestOut},
             summary="Ask for a copy of my data", description="The office emails it. An open request is returned "
                                                               "(200) rather than doubled.")
def ask_export(request):
    row, created = privacy.ask(request.user.person, PrivacyKind.EXPORT)
    return Status(201 if created else 200, _privacy_out(row))


class DeletionIn(Schema):
    confirm: bool = Field(description="Must be true.")
    reason: str = Field("", max_length=500)


@router.post("/privacy/account-deletion", response={200: PrivacyRequestOut, 201: PrivacyRequestOut},
             summary="Ask to delete my account",
             description="Can be cancelled until `grace_ends_at`; the office completes it after that.")
def ask_deletion(request, body: DeletionIn):
    if not body.confirm:
        from django.core.exceptions import ValidationError

        raise ValidationError({"confirm": ValidationError("Confirm that you want this.", code="confirm_required")})
    row, created = privacy.ask(request.user.person, PrivacyKind.DELETION, body.reason)
    return Status(201 if created else 200, _privacy_out(row))


@router.post("/privacy/account-deletion/cancel", response=PrivacyRequestOut, summary="Cancel my deletion request",
             description="404 with none open; 409 once the office has started.")
def cancel_deletion(request):
    try:
        row = privacy.cancel_deletion(request.user.person)
    except privacy.PrivacyRefused as e:
        raise HttpError(404 if e.code == "not_found" else 409, str(e)) from None
    return _privacy_out(row)


# --- Downloads ------------------------------------------------------------------------------------------

DOWNLOAD_DAYS = 28
MAX_CHECK = 500


class DownloadsIn(Schema):
    teachings: list[str] = Field(default_factory=list, max_length=MAX_CHECK,
                                 description="Content item ids kept on the phone.")


class DownloadsOut(Schema):
    teachings: list[str] = Field(description="Those they may still keep; the app removes the rest.")
    checked: list[str] = Field(description="The kinds answered here. Kinds not listed (e.g. tracks, until music "
                                           "moves here) are neither renewed nor removed.")
    expires_in_days: int
    checked_at: datetime


@router.post("/downloads/check", response=DownloadsOut, summary="Which downloads may I keep?",
             description="Asked when a download's 28 days are up (D-123).")
def check_downloads(request, body: DownloadsIn):
    from apps.content import services as content
    from apps.memberships.services import Viewer

    ids = set()
    for raw in body.teachings:
        try:
            ids.add(UUID(str(raw)))
        except ValueError:
            continue
    viewer = Viewer.of(request.user)
    allowed = [str(item.id) for item in content.live_items().filter(id__in=ids)
               if not content.item_locked(viewer, item)] if ids else []
    return DownloadsOut(teachings=sorted(allowed), checked=["teachings"], expires_in_days=DOWNLOAD_DAYS,
                        checked_at=timezone.now())


# --- Certificates ----------------------------------------------------------------------------------------


class CertificateOut(Schema):
    code: str = Field(description="JCF-C-YYYY-NNNN")
    kind: str = Field(description="COURSE or LEVEL.")
    title: str
    context_title: str
    holder_name: str
    level: str | None
    course_slug: str | None
    issued_at: datetime
    status: str = Field(description="VALID or REVOKED.")
    revoked_at: datetime | None
    verify_url: str = Field(description="The public page the QR opens.")


class NextLevelOut(Schema):
    level: str
    number: int
    title: str
    percent: int


class CertificatesOut(Schema):
    results: list[CertificateOut]
    next_level: NextLevelOut | None = Field(description="The Inner Space level they are working on.")


def _mine(request, code: str) -> Certificate:
    found = certificates.find_code(code)
    cert = (Certificate.objects.select_related("course").filter(person=request.user.person, code=found).first()
            if found else None)
    if cert is None:
        raise HttpError(404, "Certificate not found.")
    return cert


@router.get("/certificates", response=CertificatesOut, summary="My certificates, newest first",
            description="Reading them issues any course certificate still owed.")
def my_certificates(request):
    person = request.user.person
    certificates.sync(person)
    rows = Certificate.objects.select_related("course").filter(person=person).order_by("-issued_at")
    return CertificatesOut(results=[certificates.as_json(c) for c in rows], next_level=certificates.next_level(person))


@router.get("/certificates/{code}", response=CertificateOut, summary="One of my certificates")
def my_certificate(request, code: str):
    return certificates.as_json(_mine(request, code))


@router.get("/certificates/{code}/pdf", summary="My certificate as a PDF",
            description="An A4 page (application/pdf). 410 once revoked.")
def my_certificate_pdf(request, code: str):
    cert = _mine(request, code)
    if cert.is_revoked:
        raise HttpError(410, "This certificate has been revoked.")
    response = HttpResponse(certificate_pdf.render(cert), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="Certificate-{cert.code}.pdf"'
    response["Cache-Control"] = "private, no-store"
    return response
