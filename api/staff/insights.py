"""Inner Space at a glance (what drbaffourjan.com's Sanctum showed): students,
money, learning activity and course health. Each part appears only for roles
that may see it; money is grouped by currency."""

from datetime import timedelta

from django.db.models import Count, Exists, IntegerField, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce, TruncWeek
from django.utils import timezone
from ninja import Query, Router, Schema

from apps.content.models import Inspiration, InspirationReflection, InspirationSave
from apps.identity.models import Account
from apps.learning.models import Course, Lesson, LessonMedia, LessonProgress
from apps.memberships.models import AccessRequest, Membership, Program
from apps.payments import services as payments
from apps.payments.models import Order, Purpose
from apps.staff.permissions import Perm

from .base import require

router = Router(tags=["staff: overview"])
WEEKS = 12


class Money(Schema):
    currency: str
    amount_minor: int


class WeekCount(Schema):
    week_start: str
    count: int


class RecentStudent(Schema):
    person_id: str
    name: str
    joined_at: str
    member: bool


class Students(Schema):
    accounts: int
    signups_30_days: int
    signups_previous_30_days: int
    current_members: int
    members_by_level: dict[str, int]
    weekly_signups: list[WeekCount]
    recent: list[RecentStudent]
    access_requests_pending: int


class Revenue(Schema):
    all_time: list[Money]
    last_30_days: list[Money]


class TopCourse(Schema):
    slug: str
    title: str
    learners: int


class Learning(Schema):
    learners_7_days: int
    learners_30_days: int
    completions_30_days: int
    top_courses: list[TopCourse]
    draft_courses: int
    courses_without_cover: int
    courses_without_lessons: int
    lessons_without_video: int
    lessons_without_duration: int


class InsightsOut(Schema):
    students: Students | None = None
    revenue: Revenue | None = None
    learning: Learning | None = None


def _students(staff, now) -> Students:
    d30, d60 = now - timedelta(days=30), now - timedelta(days=60)
    first_week = (now - timedelta(weeks=WEEKS - 1)).date()
    first_week -= timedelta(days=first_week.weekday())
    accounts = Account.objects.filter(is_active=True)
    current = Membership.objects.filter(program__code=Program.INNER_SPACE, status=Membership.Status.ACTIVE) \
        .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
    weekly = {r["week"].date(): r["n"] for r in accounts.filter(person__created_at__date__gte=first_week)
              .annotate(week=TruncWeek("person__created_at")).values("week").annotate(n=Count("id"))}
    members = set(current.values_list("person_id", flat=True))
    recent = accounts.select_related("person").order_by("-person__created_at")[:6]
    return Students(
        accounts=accounts.count(), signups_30_days=accounts.filter(person__created_at__gte=d30).count(),
        signups_previous_30_days=accounts.filter(person__created_at__gte=d60, person__created_at__lt=d30).count(),
        current_members=current.count(),
        members_by_level={r["level"] or "NONE": r["n"] for r in current.values("level").annotate(n=Count("id"))},
        weekly_signups=[WeekCount(week_start=(first_week + timedelta(weeks=i)).isoformat(),
                                  count=weekly.get(first_week + timedelta(weeks=i), 0)) for i in range(WEEKS)],
        recent=[RecentStudent(person_id=str(a.person_id), name=a.person.name, joined_at=a.person.created_at.isoformat(),
                              member=a.person_id in members) for a in recent],
        access_requests_pending=AccessRequest.objects.filter(status=AccessRequest.Status.PENDING).count())


def _money(orders) -> list[Money]:
    return [Money(currency=m["currency"], amount_minor=m["amount_minor"]) for m in payments.received(orders)]


def _revenue(now) -> Revenue:
    paid = Order.objects.filter(purpose=Purpose.MEMBERSHIP, program__code=Program.INNER_SPACE)
    return Revenue(all_time=_money(paid), last_30_days=_money(paid.filter(paid_at__gte=now - timedelta(days=30))))


def _learning(now) -> Learning:
    progress = LessonProgress.objects.all()
    learners = lambda days: progress.filter(updated_at__gte=now - timedelta(days=days)) \
        .values("account_id").distinct().count()  # noqa: E731
    top = (Course.objects.annotate(learners=Count("lessons__progress__account", distinct=True))
           .filter(learners__gt=0).order_by("-learners", "title")[:5])
    has_video = Exists(LessonMedia.objects.filter(lesson=OuterRef("pk")))
    return Learning(
        learners_7_days=learners(7), learners_30_days=learners(30),
        completions_30_days=progress.filter(completed_at__gte=now - timedelta(days=30)).count(),
        top_courses=[TopCourse(slug=c.slug, title=c.title, learners=c.learners) for c in top],
        draft_courses=Course.objects.filter(status="DRAFT").count(),
        courses_without_cover=Course.objects.filter(cover__isnull=True).count(),
        courses_without_lessons=Course.objects.annotate(n=Count("lessons")).filter(n=0).count(),
        lessons_without_video=Lesson.objects.exclude(has_video).count(),
        lessons_without_duration=LessonMedia.objects.filter(Q(media_asset__duration_sec__isnull=True)
                                                            | Q(media_asset__duration_sec=0))
        .values("lesson_id").distinct().count())


@router.get("/insights/inner-space", response=InsightsOut, exclude_none=True, summary="Inner Space at a glance")
def inner_space_insights(request):
    s, now, out = request.staff, timezone.now(), InsightsOut()
    if s.has(Perm.MEMBERSHIPS) and s.centres(Perm.MEMBERSHIPS) is None:
        out.students = _students(s, now)
    if s.has(Perm.PAYMENTS):
        out.revenue = _revenue(now)
    if s.has(Perm.LEARNING):
        out.learning = _learning(now)
    return out


class InspirationReach(Schema):
    id: str
    date: str
    title: str
    status: str
    saved: int
    reflected: int


@router.get("/insights/inspirations", response=list[InspirationReach], summary="How inspirations were received")
def inspiration_insights(request, limit: int = Query(30, ge=1, le=366)):
    """How many people saved each inspiration and how many paused on its
    question, newest day first. Counts only: never who."""
    require(request, Perm.CONTENT)
    saves = InspirationSave.objects.filter(inspiration=OuterRef("pk")).values("inspiration")
    reflections = InspirationReflection.objects.filter(inspiration=OuterRef("pk")).values("inspiration")
    rows = (
        Inspiration.objects.order_by("-date")
        .annotate(saved=_count(saves), reflected=_count(reflections))[:limit]
    )
    return [
        InspirationReach(id=str(i.id), date=str(i.date), title=i.title or i.quote, status=i.status,
                         saved=i.saved, reflected=i.reflected)
        for i in rows
    ]


def _count(rows):
    """A count of `rows` (already filtered to the outer row) as a subquery."""
    return Coalesce(Subquery(rows.annotate(n=Count("pk")).values("n")[:1], output_field=IntegerField()), 0)
