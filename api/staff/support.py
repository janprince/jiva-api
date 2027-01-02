"""The app's help and data-rights side, run by the office:

- FAQ entries and legal documents (Perm.CONTENT, plain editing),
- how to reach the office and About (Perm.CONTENT),
- problem reports, a staff inbox (Perm.INBOX),
- data exports and account deletions (Perm.PEOPLE_PRIVATE),
- certificates: issue a level, revoke, restore (Perm.LEARNING or Perm.MEMBERSHIPS),
- a person's membership card (Perm.PEOPLE_EDIT, centre leaders for their centre).
"""

from datetime import datetime, time
from uuid import UUID

from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from ninja import Field, Query, Router, Schema, Status
from ninja.errors import HttpError

from apps.certificates import services as certificates
from apps.certificates.models import Certificate
from apps.people import card
from apps.staff import audit
from apps.staff.permissions import Perm
from apps.support import privacy, problems
from apps.support.models import FaqEntry, LegalDocument, PrivacyRequest, ProblemReport, SupportSettings

from .base import PageIn, PageOut, paginate, require
from .publishing import editable

router = Router(tags=["staff: app support"])

editable("/faq-entries", FaqEntry, perms=(Perm.CONTENT,),
         filters={"status": "status", "language": "language", "category": "category"},
         search=("question", "answer"), ordering=("language", "category", "position", "created_at"))
editable("/legal-documents", LegalDocument, perms=(Perm.CONTENT,),
         filters={"kind": "kind", "language": "language", "status": "status"},
         search=("title", "version"), ordering=("kind", "language", "-effective_from"))


# --- Support settings ---------------------------------------------------------------------------------


class SupportSettingsOut(Schema):
    whatsapp: str
    email: str
    phone: str
    office_days: str
    office_opens: time
    office_closes: time
    website: str
    story_url: str
    social: list[dict]
    updated_at: datetime


class SupportSettingsIn(Schema):
    whatsapp: str | None = Field(None, max_length=20)
    email: str | None = Field(None, max_length=254)
    phone: str | None = Field(None, max_length=20)
    office_days: str | None = Field(None, max_length=20, description="e.g. 1,2,3,4,5 (1 = Monday).")
    office_opens: time | None = None
    office_closes: time | None = None
    website: str | None = Field(None, max_length=200)
    story_url: str | None = Field(None, max_length=200)
    social: list[dict] | None = Field(None, description='[{"name": "...", "url": "..."}]')


@router.get("/support-settings", response=SupportSettingsOut, summary="How the app says to reach the office")
def get_support_settings(request):
    require(request, Perm.CONTENT)
    return SupportSettings.load()


@router.patch("/support-settings", response=SupportSettingsOut, summary="Change how to reach the office",
              description="Only the fields sent change; a blank channel is hidden in the app.")
def edit_support_settings(request, body: SupportSettingsIn):
    require(request, Perm.CONTENT)
    with transaction.atomic():
        cfg = SupportSettings.load()
        before = audit.snapshot(cfg)
        for name, value in body.dict(exclude_unset=True).items():
            if value is not None:
                setattr(cfg, name, value)
        cfg.full_clean()
        cfg.save()
        audit.record(request, "support_settings.update", cfg, before=before, after=audit.snapshot(cfg))
    return cfg


# --- Problem reports ---------------------------------------------------------------------------------


class StaffSupportPersonRef(Schema):
    id: UUID
    name: str


class StaffProblemOut(Schema):
    id: UUID
    reference: str
    person: StaffSupportPersonRef | None = Field(description="Null for a guest.")
    category: str
    details: str
    status: str
    app_version: str
    platform: str
    os_version: str
    device_model: str
    locale: str
    screen: str
    has_screenshot: bool
    screenshot_url: str | None = Field(None, description="On one report only: a link that lasts five minutes.")
    reply: str
    replied_by: str | None
    replied_at: datetime | None
    created_at: datetime


def _problem_out(r: ProblemReport, with_link: bool = False) -> dict:
    return dict(
        id=r.id, reference=r.reference, person={"id": r.person.id, "name": r.person.name} if r.person else None,
        category=r.category, details=r.details, status=r.status, app_version=r.app_version, platform=r.platform,
        os_version=r.os_version, device_model=r.device_model, locale=r.locale, screen=r.screen,
        has_screenshot=bool(r.screenshot), screenshot_url=problems.screenshot_url(r) if with_link else None,
        reply=r.reply, replied_by=r.replied_by.person.name if r.replied_by else None, replied_at=r.replied_at,
        created_at=r.created_at)


def _problems():
    return ProblemReport.objects.select_related("person", "replied_by__person")


class ProblemFilters(Schema):
    status: str | None = Field(None, description="OPEN, IN_PROGRESS, RESOLVED, CLOSED")
    category: str | None = None
    q: str | None = Field(None, max_length=100, description="Reference or words in the details.")


@router.get("/problem-reports", response=PageOut[StaffProblemOut], summary="Problems reported in the app",
            description="Newest first.")
def list_problems(request, filters: Query[ProblemFilters], page: Query[PageIn]):
    require(request, Perm.INBOX)
    qs = _problems()
    if filters.status:
        qs = qs.filter(status=filters.status)
    if filters.category:
        qs = qs.filter(category=filters.category)
    if filters.q:
        qs = qs.filter(Q(reference__icontains=filters.q.strip()) | Q(details__icontains=filters.q.strip()))
    return paginate(qs.order_by("-created_at"), page, _problem_out)


@router.get("/problem-reports/{report_id}", response=StaffProblemOut, summary="One problem report")
def get_problem(request, report_id: UUID):
    require(request, Perm.INBOX)
    return _problem_out(get_object_or_404(_problems(), id=report_id), with_link=True)


class AnswerIn(Schema):
    reply: str | None = Field(None, max_length=4000, description="Emailed to them when new or changed.")
    status: str | None = Field(None, description="OPEN, IN_PROGRESS, RESOLVED or CLOSED.")


@router.post("/problem-reports/{report_id}/answer", response=StaffProblemOut, summary="Reply and/or set the status")
def answer_problem(request, report_id: UUID, body: AnswerIn):
    require(request, Perm.INBOX)
    with transaction.atomic():
        report = get_object_or_404(ProblemReport, id=report_id)
        before = audit.snapshot(report)
        report = problems.answer(report, staff=request.user, reply=body.reply, status=body.status)
        audit.record(request, "problem_report.answer", report, before=before, after=audit.snapshot(report))
    return _problem_out(_problems().get(pk=report.pk), with_link=True)


# --- Data requests ----------------------------------------------------------------------------------


class StaffPrivacyOut(Schema):
    id: UUID
    person: StaffSupportPersonRef
    kind: str
    status: str
    reason: str
    staff_note: str
    handled_by: str | None
    created_at: datetime
    due_by: datetime
    grace_ends_at: datetime | None = Field(description="A deletion cannot be started before then.")
    completed_at: datetime | None


def _privacy_out(r: PrivacyRequest) -> dict:
    return dict(id=r.id, person={"id": r.person.id, "name": r.person.name}, kind=r.kind, status=r.status,
                reason=r.reason, staff_note=r.staff_note, handled_by=r.handled_by.person.name if r.handled_by else None,
                created_at=r.created_at, due_by=r.due_by, grace_ends_at=r.grace_ends_at, completed_at=r.completed_at)


def _privacy_qs():
    return PrivacyRequest.objects.select_related("person", "handled_by__person")


class PrivacyFilters(Schema):
    kind: str | None = Field(None, description="EXPORT or DELETION")
    status: str | None = Field("OPEN", description="OPEN (default: PENDING and IN_PROGRESS), or one status; "
                                                   "empty for all.")


@router.get("/privacy-requests", response=PageOut[StaffPrivacyOut], summary="Data exports and account deletions",
            description="Oldest first, so the most urgent come first.")
def list_privacy(request, filters: Query[PrivacyFilters], page: Query[PageIn]):
    require(request, Perm.PEOPLE_PRIVATE)
    qs = _privacy_qs()
    if filters.kind:
        qs = qs.filter(kind=filters.kind)
    if filters.status == "OPEN":
        qs = qs.filter(status__in=["PENDING", "IN_PROGRESS"])
    elif filters.status:
        qs = qs.filter(status=filters.status)
    return paginate(qs.order_by("created_at"), page, _privacy_out)


@router.get("/privacy-requests/{request_id}", response=StaffPrivacyOut, summary="One data request")
def get_privacy(request, request_id: UUID):
    require(request, Perm.PEOPLE_PRIVATE)
    return _privacy_out(get_object_or_404(_privacy_qs(), id=request_id))


class StaffSupportNoteIn(Schema):
    note: str = Field("", max_length=2000)


def _decide_privacy(request, request_id: UUID, action: str, change) -> dict:
    require(request, Perm.PEOPLE_PRIVATE)
    try:
        with transaction.atomic():
            row = get_object_or_404(PrivacyRequest, id=request_id)
            before = audit.snapshot(row)
            row = change(row)
            audit.record(request, f"privacy_request.{action}", row, before=before, after=audit.snapshot(row))
    except privacy.PrivacyRefused as e:
        raise HttpError(409, str(e)) from None
    return _privacy_out(_privacy_qs().get(pk=row.pk))


@router.post("/privacy-requests/{request_id}/start", response=StaffPrivacyOut, summary="Mark as being worked on",
             description="409 for a deletion still in its grace period.")
def start_privacy(request, request_id: UUID):
    return _decide_privacy(request, request_id, "start", lambda r: privacy.start(r, staff=request.user))


@router.post("/privacy-requests/{request_id}/complete", response=StaffPrivacyOut, summary="Complete the request",
             description="An export is emailed to them as a JSON file. A deletion closes their app account: "
                         "switched off, signed out everywhere, sign-in emails and Google links and the photo "
                         "removed; their record, payments and history stay (archive or anonymise them by hand).")
def complete_privacy(request, request_id: UUID, body: StaffSupportNoteIn):
    return _decide_privacy(request, request_id, "complete",
                           lambda r: privacy.complete(r, staff=request.user, note=body.note))


@router.post("/privacy-requests/{request_id}/decline", response=StaffPrivacyOut, summary="Decline, saying why",
             description="They are emailed the note.")
def decline_privacy(request, request_id: UUID, body: StaffSupportNoteIn):
    return _decide_privacy(request, request_id, "decline",
                           lambda r: privacy.decline(r, staff=request.user, note=body.note))


# --- Certificates -------------------------------------------------------------------------------------


class StaffCertificateOut(Schema):
    id: UUID
    code: str
    person: StaffSupportPersonRef
    kind: str
    title: str
    context_title: str
    holder_name: str
    level: str
    course_id: UUID | None
    issued_at: datetime
    issued_by: str | None
    revoked_at: datetime | None
    revoked_reason: str


def _cert_out(c: Certificate) -> dict:
    return dict(id=c.id, code=c.code, person={"id": c.person.id, "name": c.person.name}, kind=c.kind, title=c.title,
                context_title=c.context_title, holder_name=c.holder_name, level=c.level, course_id=c.course_id,
                issued_at=c.issued_at, issued_by=c.issued_by.person.name if c.issued_by else None,
                revoked_at=c.revoked_at, revoked_reason=c.revoked_reason)


def _certs():
    return Certificate.objects.select_related("person", "issued_by__person")


CERT_PERMS = (Perm.LEARNING, Perm.MEMBERSHIPS)


class CertificateFilters(Schema):
    person_id: UUID | None = None
    kind: str | None = None
    q: str | None = Field(None, max_length=100, description="Code or holder's name.")


@router.get("/certificates", response=PageOut[StaffCertificateOut], summary="Certificates issued",
            description="Newest first.")
def list_certificates(request, filters: Query[CertificateFilters], page: Query[PageIn]):
    require(request, *CERT_PERMS)
    qs = _certs()
    if filters.person_id:
        qs = qs.filter(person_id=filters.person_id)
    if filters.kind:
        qs = qs.filter(kind=filters.kind)
    if filters.q:
        qs = qs.filter(Q(code__icontains=filters.q.strip()) | Q(holder_name__icontains=filters.q.strip()))
    return paginate(qs.order_by("-issued_at"), page, _cert_out)


class StaffSupportIssueIn(Schema):
    person_id: UUID
    level: str | None = Field(None, description="BEGINNER, INTERMEDIATE or ADVANCED: a level certificate.")
    course_id: UUID | None = Field(None, description="Or a course (usually issued when they finish it).")


@router.post("/certificates", response={201: StaffCertificateOut}, summary="Issue a certificate",
             description="Send `level` or `course_id`. 409 when they already have one for it.")
def issue_certificate(request, body: StaffSupportIssueIn):
    from apps.learning.models import Course
    from apps.people.models import Person

    require(request, *CERT_PERMS)
    person = get_object_or_404(Person, id=body.person_id)
    if bool(body.level) == bool(body.course_id):
        raise HttpError(422, "Send a level or a course.")
    try:
        with transaction.atomic():
            if body.level:
                cert = certificates.issue_level(person, body.level, staff=request.user)
            else:
                course = get_object_or_404(Course, id=body.course_id)
                cert = certificates.issue_course(person, course, staff=request.user)
            audit.record(request, "certificate.issue", cert, after=audit.snapshot(cert))
    except certificates.CertificateRefused as e:
        raise HttpError(409, str(e)) from None
    return Status(201, _cert_out(_certs().get(pk=cert.pk)))


class RevokeIn(Schema):
    reason: str = Field("", max_length=255, description="For staff; the public check only says revoked.")


def _change_cert(request, certificate_id: UUID, action: str, change) -> dict:
    require(request, *CERT_PERMS)
    try:
        with transaction.atomic():
            cert = get_object_or_404(Certificate, id=certificate_id)
            before = audit.snapshot(cert)
            cert = change(cert)
            audit.record(request, f"certificate.{action}", cert, before=before, after=audit.snapshot(cert))
    except certificates.CertificateRefused as e:
        raise HttpError(409, str(e)) from None
    return _cert_out(_certs().get(pk=cert.pk))


@router.post("/certificates/{certificate_id}/revoke", response=StaffCertificateOut, summary="Revoke a certificate",
             description="Its holder still sees it, marked revoked; the PDF is no longer given.")
def revoke_certificate(request, certificate_id: UUID, body: RevokeIn):
    return _change_cert(request, certificate_id, "revoke", lambda c: certificates.revoke(c, body.reason))


@router.post("/certificates/{certificate_id}/restore", response=StaffCertificateOut, summary="Undo a revocation")
def restore_certificate(request, certificate_id: UUID):
    return _change_cert(request, certificate_id, "restore", certificates.restore)


# --- Membership cards ---------------------------------------------------------------------------------


class StaffCardOut(Schema):
    person_id: UUID
    name: str
    membership_number: str | None
    eligible: bool = Field(description="A current Foundation or Inner Space membership.")


def _card_out(person) -> StaffCardOut:
    return StaffCardOut(person_id=person.id, name=person.name, membership_number=person.membership_number,
                        eligible=card.eligible(person))


@router.get("/people/{person_id}/card", response=StaffCardOut, summary="A person's membership card",
            description="Gives the membership number if they are eligible and have none yet.")
def person_card(request, person_id: UUID):
    require(request, Perm.PEOPLE_VIEW)
    person = get_object_or_404(request.staff.people(Perm.PEOPLE_VIEW), id=person_id)
    with transaction.atomic():
        before = audit.snapshot(person)
        person = card.ensure_card(person)
        if person.membership_number != before["membership_number"]:
            audit.record(request, "person.card_number", person, before={"membership_number": None},
                         after={"membership_number": person.membership_number})
    return _card_out(person)


@router.post("/people/{person_id}/card/new-code", response=StaffCardOut, summary="Stop a card's QR code working",
             description="For a lost or misused card; they get a new code in the app.")
def person_card_new_code(request, person_id: UUID):
    require(request, Perm.PEOPLE_EDIT)
    person = get_object_or_404(request.staff.people(Perm.PEOPLE_EDIT), id=person_id)
    with transaction.atomic():
        person = card.new_code(person)
        audit.record(request, "person.card_new_code", person)
    return _card_out(person)
