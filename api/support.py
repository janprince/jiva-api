"""Help for the app: how to reach the office, the FAQ and "Report a
problem". Guests may read and report; their own reports need a sign-in."""

from datetime import datetime
from uuid import UUID

from django.db.models import Case, F, IntegerField, Q, Value, When
from ninja import Field, Query, Router, Schema, Status
from ninja.errors import HttpError

from apps.community.models import Centre
from apps.core import storage
from apps.core.models import PublishStatus
from apps.people.changes import _primary_centre
from apps.support import problems
from apps.support.models import FaqCategory, FaqEntry, ProblemReport, SupportSettings

from .app import AnyBearerAuth, request_language
from .forms import limited
from .security import bearer_auth

router = Router(tags=["support"])
any_bearer = AnyBearerAuth()


class ChannelsOut(Schema):
    whatsapp: str
    email: str
    phone: str


class SocialOut(Schema):
    name: str
    url: str


class AboutOut(Schema):
    centres: int
    teachings: int
    languages: int
    website: str
    story_url: str
    social: list[SocialOut]


class MyCentreOut(Schema):
    id: UUID
    name: str
    phone: str
    email: str
    whatsapp_link: str


class SupportOut(Schema):
    channels: ChannelsOut = Field(description="A blank one is hidden.")
    office_days: list[int] = Field(description="ISO weekdays, 1 = Monday.")
    office_opens: str = Field(description="HH:MM")
    office_closes: str
    about: AboutOut
    centre: MyCentreOut | None = Field(description="The signed-in person's centre.")


@router.get("", response=SupportOut, auth=any_bearer, summary="How to reach the office, and About")
def support(request):
    from apps.content import services as content

    cfg = SupportSettings.load()
    live = content.live_items()
    centre = _primary_centre(request.user.person) if request.user.is_authenticated else None
    return SupportOut(
        channels=ChannelsOut(whatsapp=cfg.whatsapp, email=cfg.email, phone=cfg.phone),
        office_days=cfg.weekdays(), office_opens=cfg.office_opens.strftime("%H:%M"),
        office_closes=cfg.office_closes.strftime("%H:%M"),
        about=AboutOut(centres=Centre.objects.filter(is_active=True).count(), teachings=live.count(),
                       languages=max(live.exclude(language="").values("language").distinct().count(), 1),
                       website=cfg.website, story_url=cfg.story_url, social=cfg.social),
        centre=MyCentreOut(id=centre.id, name=centre.name, phone=centre.contact_phone, email=centre.contact_email,
                           whatsapp_link=centre.whatsapp_link) if centre and centre.is_active else None,
    )


# --- FAQ -------------------------------------------------------------------------------------------


class FaqOut(Schema):
    id: UUID
    category: str
    question: str
    answer: str


class FaqPageOut(Schema):
    language: str
    fallback: bool = Field(description="True when shown in English because their language has none.")
    results: list[FaqOut]


class FaqFilters(Schema):
    q: str | None = Field(None, max_length=100)
    category: str | None = Field(None, description=", ".join(FaqCategory.values))


ORDER = Case(*[When(category=v, then=Value(i)) for i, v in enumerate(FaqCategory.values)],
             default=Value(99), output_field=IntegerField())


@router.get("/faq", response=FaqPageOut, auth=None, summary="The help centre's questions",
            description="In the Accept-Language language, else English; by category, then position.")
def faq(request, filters: Query[FaqFilters]):
    language = request_language(request)
    published = FaqEntry.objects.filter(status=PublishStatus.PUBLISHED)
    fallback = False
    if language != "en" and not published.filter(language=language).exists():
        language, fallback = "en", True
    qs = published.filter(language=language)
    if filters.category:
        qs = qs.filter(category=filters.category.upper())
    if filters.q and filters.q.strip():
        q = filters.q.strip()
        qs = qs.filter(Q(question__icontains=q) | Q(answer__icontains=q))
    return FaqPageOut(language=language, fallback=fallback,
                      results=list(qs.annotate(rank=ORDER).order_by("rank", "position", "created_at")))


class SupportHelpfulIn(Schema):
    helpful: bool


@router.post("/faq/{entry_id}/helpful", response={204: None}, auth=None, summary="Was this answer helpful?")
def faq_helpful(request, entry_id: UUID, body: SupportHelpfulIn):
    limited(request, "faq_helpful", limit=60)
    column = "helpful_yes" if body.helpful else "helpful_no"
    if not FaqEntry.objects.filter(id=entry_id, status=PublishStatus.PUBLISHED).update(**{column: F(column) + 1}):
        raise HttpError(404, "Not found.")
    return Status(204, None)


# --- Report a problem ------------------------------------------------------------------------------


class ProblemIn(Schema):
    category: str = Field(..., description="BROKEN, PAYMENT, CONTENT or OTHER.")
    details: str = Field(..., max_length=2000)
    include_context: bool = Field(False, description="Keep the device details below; otherwise they are dropped.")
    app_version: str = ""
    platform: str = ""
    os_version: str = ""
    device_model: str = ""
    locale: str = ""
    screen: str = ""
    screenshot_key: str = Field("", description="From POST /support/problems/screenshot (signed in only).")


class ProblemOut(Schema):
    id: UUID
    reference: str
    category: str
    details: str
    status: str = Field(description="OPEN, IN_PROGRESS, RESOLVED or CLOSED.")
    created_at: datetime
    reply: str
    replied_at: datetime | None


@router.post("/problems", response={201: ProblemOut}, auth=any_bearer, summary="Report a problem",
             description="Guests too; limited per address. 422 codes: invalid_category, details_required, "
                         "details_too_long, invalid_screenshot.")
def report_problem(request, body: ProblemIn):
    limited(request, "problem_report", limit=10)
    person = request.user.person if request.user.is_authenticated else None
    context = body.dict() if body.include_context else None
    report = problems.report(person, category=body.category.upper(), details=body.details, context=context,
                             screenshot=body.screenshot_key)
    return Status(201, report)


class ScreenshotIn(Schema):
    content_type: str = Field(..., description="image/jpeg or image/png.")
    size_bytes: int = Field(..., ge=1, le=5 * 1024 * 1024)


class SupportUploadOut(Schema):
    key: str
    upload_url: str = Field(description="PUT the bytes here (same Content-Type, no Authorization header).")
    expires_in: int


@router.post("/problems/screenshot", response=SupportUploadOut, auth=bearer_auth,
             summary="Get a link to upload a screenshot for a report", description="503 until storage is set up.")
def screenshot_upload(request, body: ScreenshotIn):
    ext = {"image/jpeg": "jpg", "image/png": "png"}.get(body.content_type)
    if ext is None:
        raise HttpError(422, "Use a JPG or PNG screenshot.")
    if not storage.is_configured():
        raise HttpError(503, "Screenshots are not available yet.")
    limited(request, "problem_screenshot", limit=20)
    key = storage.new_key(problems.screenshot_prefix(request.user.person), f"screenshot.{ext}")
    return SupportUploadOut(key=key, upload_url=storage.upload_url(key, 15 * 60), expires_in=15 * 60)


@router.get("/problems", response=list[ProblemOut], auth=bearer_auth, summary="My reports, newest first")
def my_problems(request):
    return list(ProblemReport.objects.filter(person=request.user.person).order_by("-created_at")[:30])
