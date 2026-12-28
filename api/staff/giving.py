"""
Giving, for the office: the app's extras on causes (a campaign's category,
featured, amounts and what they do; progress notes), the monthly plans the
app offers, and people's monthly partnerships (look, stop).

Causes themselves are campaigns (/staff/campaigns); gifts and receipts are
orders (/staff/orders, purpose DONATION).
"""

from datetime import date, datetime
from uuid import UUID

from django.db import transaction
from django.shortcuts import get_object_or_404
from ninja import Query, Router, Schema

from apps.giving import services
from apps.giving.models import CauseCategory, CauseDetail, CauseUpdate, GivingPlan, MonthlyGift
from apps.staff import audit
from apps.staff.permissions import Perm

from .base import PageIn, PageOut, paginate, require
from .publishing import editable

router = Router(tags=["staff: giving"])

CAUSES = (Perm.CAMPAIGNS,)
editable("/cause-categories", CauseCategory, perms=CAUSES, search=("name", "slug"), ordering=("position", "name"),
         drafts_only_delete=False)
editable("/cause-details", CauseDetail, perms=CAUSES, filters={"campaign_id": "campaign_id",
                                                               "category_id": "category_id"},
         drafts_only_delete=False)
editable("/cause-updates", CauseUpdate, perms=CAUSES, filters={"campaign_id": "campaign_id"}, search=("body",),
         ordering=("-posted_at",), drafts_only_delete=False)
editable("/giving-plans", GivingPlan, perms=CAUSES, filters={"is_active": "is_active"},
         ordering=("position", "amount_minor"), drafts_only_delete=False)


class MonthlyRowOut(Schema):
    id: UUID
    person_id: UUID
    person_name: str
    status: str
    amount_minor: int
    currency: str
    day_of_month: int
    plan_name: str | None
    campaign_id: UUID | None
    campaign_title: str | None
    first_order_reference: str
    first_order_status: str
    next_charge_date: date | None
    paused_until: date | None
    started_at: datetime | None
    cancelled_at: datetime | None
    cancel_reason: str
    created_at: datetime


class MonthlyFilters(Schema):
    status: str | None = None
    person_id: UUID | None = None
    campaign_id: UUID | None = None


def _row(g: MonthlyGift) -> dict:
    return dict(
        id=g.id, person_id=g.person_id, person_name=g.person.name, status=g.status, amount_minor=g.amount_minor,
        currency=g.currency, day_of_month=g.day_of_month, plan_name=g.plan.name if g.plan_id else None,
        campaign_id=g.campaign_id, campaign_title=g.campaign.title if g.campaign_id else None,
        first_order_reference=g.first_order.reference, first_order_status=g.first_order.status,
        next_charge_date=g.next_charge_date, paused_until=g.paused_until, started_at=g.started_at,
        cancelled_at=g.cancelled_at, cancel_reason=g.cancel_reason, created_at=g.created_at,
    )


def _monthly():
    return MonthlyGift.objects.select_related("person", "plan", "campaign", "first_order")


@router.get("/monthly-gifts", response=PageOut[MonthlyRowOut], summary="Monthly partnerships")
def list_monthly(request, page: Query[PageIn], filters: Query[MonthlyFilters]):
    require(request, Perm.PAYMENTS)
    qs = _monthly().filter(**filters.dict(exclude_none=True)).order_by("-created_at")
    return paginate(qs, page, _row)


@router.get("/monthly-gifts/{monthly_id}", response=MonthlyRowOut, summary="One partnership")
def get_monthly(request, monthly_id: UUID):
    require(request, Perm.PAYMENTS)
    return _row(get_object_or_404(_monthly(), id=monthly_id))


@router.post("/monthly-gifts/{monthly_id}/cancel", response=MonthlyRowOut, summary="Stop a partnership")
def stop_monthly(request, monthly_id: UUID):
    """For when the person asks the office. Gifts already given stay."""
    require(request, Perm.PAYMENTS)
    gift = get_object_or_404(_monthly(), id=monthly_id)
    before = audit.snapshot(gift)
    with transaction.atomic():
        gift = services.cancel_monthly(gift, by_office=True)
        after = audit.snapshot(gift)
        if after != before:
            audit.record(request, "monthly_gift.cancel", gift, before=before, after=after)
    return _row(get_object_or_404(_monthly(), id=monthly_id))
