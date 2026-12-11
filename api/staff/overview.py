"""The portal's first page: what is waiting on staff and what is coming up.
Each section appears only for roles that may act on it."""

from datetime import timedelta

from django.db.models import Count, Q, Sum
from django.utils import timezone
from ninja import Router, Schema

from apps.content.models import ContentItem, Event
from apps.memberships.models import AccessRequest
from apps.office.models import Consultation, Request, RequestStatus
from apps.payments.models import Transaction
from apps.staff.permissions import Perm

router = Router(tags=["staff: overview"])


class Money(Schema):
    currency: str
    amount_minor: int
    count: int


class OverviewOut(Schema):
    inbox_new: dict[str, int] | None = None
    consultations_requested: int | None = None
    consultations_this_week: int | None = None
    access_requests_pending: int | None = None
    people: int | None = None
    received_30_days: list[Money] | None = None
    upcoming_events: int | None = None
    drafts: int | None = None


@router.get("/overview", response=OverviewOut, exclude_none=True, summary="What is waiting and coming up")
def overview(request):
    """Sections the caller's role can't act on are left out. Money is grouped
    by currency, never added across currencies."""
    s, now, today = request.staff, timezone.now(), timezone.localdate()
    out = OverviewOut()
    if s.has(Perm.INBOX):
        rows = Request.objects.filter(status=RequestStatus.NEW).values("kind").annotate(n=Count("id"))
        out.inbox_new = {r["kind"]: r["n"] for r in rows}
    if s.has(Perm.CONSULTATIONS):
        c = Consultation.objects.aggregate(
            requested=Count("id", filter=Q(status=Consultation.Status.REQUESTED)),
            week=Count("id", filter=Q(status=Consultation.Status.SCHEDULED, scheduled_for__gte=today,
                                      scheduled_for__lt=today + timedelta(days=7))))
        out.consultations_requested, out.consultations_this_week = c["requested"], c["week"]
    if s.has(Perm.MEMBERSHIPS):
        out.access_requests_pending = AccessRequest.objects.filter(
            status=AccessRequest.Status.PENDING, person__in=s.people(Perm.MEMBERSHIPS)).count()
    if s.has(Perm.PEOPLE_VIEW):
        out.people = s.people(Perm.PEOPLE_VIEW).count()
    if s.has(Perm.PAYMENTS):
        rows = (Transaction.objects.filter(status=Transaction.Status.SUCCEEDED, verified_at__gte=now - timedelta(days=30))
                .values("currency").annotate(amount=Sum("amount_minor"), n=Count("id")).order_by("currency"))
        out.received_30_days = [Money(currency=r["currency"], amount_minor=r["amount"], count=r["n"]) for r in rows]
    if s.has(Perm.EVENTS):
        out.upcoming_events = Event.objects.filter(starts_at__gte=now, status="PUBLISHED").count()
    if s.has(Perm.CONTENT):
        out.drafts = ContentItem.objects.filter(status="DRAFT").count()
    return out
