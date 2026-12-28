"""A person's practice activity, for staff following a student (Perm.MEMBERSHIPS,
like their course progress). Totals only: what they practised and when, never
their moods or private notes."""

from datetime import date
from uuid import UUID

from django.db.models import Count, Sum
from django.shortcuts import get_object_or_404
from ninja import Router, Schema

from apps.learning import practice as practices
from apps.learning.models import PracticeLog
from apps.staff.permissions import Perm

from .base import require

router = Router(tags=["staff: people"])


class PracticeRowOut(Schema):
    practice_id: UUID | None
    title: str
    kind: str
    sessions: int
    minutes: int


class PracticeActivityOut(Schema):
    total_days: int
    total_minutes: int
    sessions: int
    current_streak: int
    longest_streak: int
    last_practised: date | None
    weekly_goal: int
    this_week_days: int
    practices: list[PracticeRowOut]


@router.get("/people/{person_id}/practice", response=PracticeActivityOut, summary="Their practice activity")
def person_practice(request, person_id: UUID):
    require(request, Perm.MEMBERSHIPS)
    person = get_object_or_404(request.staff.people(Perm.MEMBERSHIPS).select_related("account"), id=person_id)
    account = getattr(person, "account", None)
    logs = PracticeLog.objects.filter(account=account) if account else PracticeLog.objects.none()
    days = set(logs.values_list("date", flat=True).distinct())
    today = practices.today()
    totals = logs.aggregate(minutes=Sum("minutes"), sessions=Count("id"))
    rows = (logs.values("practice_id", "practice__title", "kind").annotate(sessions=Count("id"), minutes=Sum("minutes"))
            .order_by("-sessions", "-minutes"))
    return PracticeActivityOut(
        total_days=len(days), total_minutes=totals["minutes"] or 0, sessions=totals["sessions"],
        current_streak=practices.current_streak(days, today), longest_streak=practices.longest_streak(days),
        last_practised=max(days) if days else None,
        weekly_goal=practices.weekly_goal(account) if account else 5,
        this_week_days=sum(1 for d in practices.week_strip(account, today) if d["done"]) if account else 0,
        practices=[PracticeRowOut(practice_id=r["practice_id"], title=r["practice__title"] or "", kind=r["kind"],
                                  sessions=r["sessions"], minutes=r["minutes"]) for r in rows[:20]],
    )
