"""
What the mobile app asks before anything else, and public checks anyone can
make: the start-up check (version, maintenance, session), the legal
documents, and checking a membership card or certificate by its code.
"""

from datetime import UTC, datetime

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from ninja import Field, Router, Schema
from ninja.errors import HttpError

from apps.certificates import services as certificates
from apps.certificates.models import Certificate
from apps.core.models import PublishStatus
from apps.people import card
from apps.people.changes import _primary_centre
from apps.support.models import LegalDocument, LegalKind

from .forms import limited
from .security import OptionalBearerAuth

router = Router(tags=["app"])
public_router = Router(tags=["app"])


class AnyBearerAuth(OptionalBearerAuth):
    """A valid token signs the caller in; a missing, expired or invalid one
    is simply a guest, so an app with a stale token still learns it must
    sign in again (rather than a 401)."""

    def __call__(self, request):
        try:
            result = super().__call__(request)
        except Exception:
            result = None
        if not result:
            request.user = AnonymousUser()
            return request.user
        return result


def request_language(request) -> str:
    first = request.headers.get("Accept-Language", "").split(",")[0].split(";")[0].strip()
    return first[:2].lower() if len(first) >= 2 and first[:2].isalpha() else "en"


def parse_version(raw: str) -> tuple[int, int, int]:
    """'1.4.2+87' → (1, 4, 2). Anything unreadable sorts lowest, so a bad
    header is never new enough."""
    head = str(raw or "").split("+")[0].split("-")[0]
    parts = []
    for chunk in head.split(".")[:3]:
        digits = "".join(c for c in chunk if c.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple((parts + [0, 0, 0])[:3])


class MaintenanceOut(Schema):
    enabled: bool
    title: str | None
    message: str | None
    allow_offline: bool
    expected_back: datetime | None


class VersionOut(Schema):
    minimum_supported: str
    latest: str
    update_required: bool = Field(description="From the X-App-Version header.")
    store_url: str | None = Field(description="For the X-Platform header (ios or android).")


class SessionOut(Schema):
    authenticated: bool = Field(description="From the token this request sent, if any, checked here.")
    user_type: str = Field(description="guest, contact (signed in, no membership), member (Foundation) or "
                                       "student (Inner Space).")


class BootstrapOut(Schema):
    server_time: datetime
    maintenance: MaintenanceOut
    version: VersionOut
    session: SessionOut
    initial_route: str = Field(description="A hint; the app checks it against its own list.")


def _expected_back() -> datetime | None:
    value = parse_datetime(settings.APP_MAINTENANCE_UNTIL or "")
    if value is not None and timezone.is_naive(value):
        value = value.replace(tzinfo=UTC)
    return value


@router.get("/bootstrap", response=BootstrapOut, auth=AnyBearerAuth(), summary="The app's start-up check",
            description="Set by the deploy (APP_* settings), not the console.")
def bootstrap(request):
    from apps.memberships import services as memberships
    from apps.memberships.models import Program

    client = request.headers.get("X-App-Version", "")
    platform = request.headers.get("X-Platform", "").lower()
    user = request.user
    if not user.is_authenticated:
        user_type = "guest"
    elif memberships.current_membership(user.person, Program.INNER_SPACE):
        user_type = "student"
    elif memberships.current_membership(user.person, Program.FOUNDATION):
        user_type = "member"
    else:
        user_type = "contact"
    return BootstrapOut(
        server_time=timezone.now(),
        maintenance=MaintenanceOut(
            enabled=settings.APP_MAINTENANCE, title=settings.APP_MAINTENANCE_TITLE or None,
            message=settings.APP_MAINTENANCE_MESSAGE or None,
            allow_offline=settings.APP_MAINTENANCE_ALLOW_OFFLINE, expected_back=_expected_back()),
        version=VersionOut(
            minimum_supported=settings.APP_MINIMUM_VERSION, latest=settings.APP_LATEST_VERSION,
            update_required=bool(client) and parse_version(client) < parse_version(settings.APP_MINIMUM_VERSION),
            store_url=settings.APP_STORE_URLS.get(platform) or None),
        session=SessionOut(authenticated=user.is_authenticated, user_type=user_type),
        initial_route="/home",
    )


class LegalOut(Schema):
    kind: str = Field(description="terms or privacy.")
    version: str
    language: str
    language_fallback: bool = Field(description="True when shown in English because their language has none.")
    title: str
    body: str = Field(description="Markdown.")
    effective_from: datetime
    updated_at: datetime


def _published(kind: str, language: str):
    return (LegalDocument.objects.filter(kind=kind, language=language, status=PublishStatus.PUBLISHED,
                                         effective_from__lte=timezone.now())
            .order_by("-effective_from", "-created_at").first())


@router.get("/legal/{kind}", response=LegalOut, auth=None, summary="The Terms of Use or Privacy Policy in force",
            description="In the Accept-Language language, else English. 404 when none is published: the app "
                        "never shows text of its own.")
def legal(request, kind: str):
    code = kind.upper()
    if code not in LegalKind.values:
        raise HttpError(404, "Unknown document.")
    language = request_language(request)
    doc = _published(code, language)
    fallback = False
    if doc is None and language != "en":
        doc, fallback = _published(code, "en"), True
    if doc is None:
        raise HttpError(404, "This document has not been published yet.")
    return LegalOut(kind=doc.kind.lower(), version=doc.version, language=doc.language, language_fallback=fallback,
                    title=doc.title, body=doc.body, effective_from=doc.effective_from, updated_at=doc.updated_at)


# --- Public checks ------------------------------------------------------------------------------


class CardCheckOut(Schema):
    status: str = Field(description="VALID, or REPLACED for a code the member has since renewed.")
    name: str
    membership_number: str | None
    centre: str
    is_member: bool
    is_student: bool


@public_router.get("/cards/{code}", response=CardCheckOut, summary="Check a membership card's QR code",
                   description="Public, limited per address. 404 for a code we never made.")
def check_card(request, code: str):
    from apps.memberships import services as memberships
    from apps.memberships.models import Program

    limited(request, "card_check", limit=60)
    person, status = card.verify(code)
    if status == "invalid":
        raise HttpError(404, "Not a card we know.")
    if person is None:
        return CardCheckOut(status="REPLACED", name="", membership_number=None, centre="", is_member=False,
                            is_student=False)
    centre = _primary_centre(person)
    return CardCheckOut(
        status="VALID", name=person.name, membership_number=person.membership_number,
        centre=centre.name if centre else "",
        is_member=memberships.current_membership(person, Program.FOUNDATION) is not None,
        is_student=memberships.current_membership(person, Program.INNER_SPACE) is not None)


class CertificateCheckOut(Schema):
    code: str
    status: str = Field(description="VALID or REVOKED.")
    holder_name: str
    title: str
    context_title: str
    issued_at: datetime


@public_router.get("/certificates/verify/{code}", response=CertificateCheckOut, summary="Check a certificate",
                   description="Public, limited per address: the name, what it is for, the date and whether it is "
                               "valid (D-169). 404 for an unknown code.")
def check_certificate(request, code: str):
    limited(request, "certificate_check", limit=60)
    found = certificates.find_code(code)
    if not found:
        raise HttpError(404, "Certificate not found.")
    return certificates.public_json(get_object_or_404(Certificate, code=found))
