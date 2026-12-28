"""
The practice library and practice tracking. The API and the staff portal both
go through these functions.

Who may open a practice:

- PUBLIC: everyone, guests included (a free practice).
- SIGNED_IN: anyone signed in.
- PROGRAM_MEMBERS: a current member of `program`, at `min_level` or above
  when one is set (memberships.services decides).

Every published practice is listed; one the viewer may not open is marked
`locked` and never carries its audio. `playable_media` is the only function
that hands out a practice's playable id or file.

Tracking: a day counts as practised when it has any log (a guided session,
a timer sitting or a hand log). Every number the app shows (today, the week,
the calendar, the streak, statistics, history) is worked out here so all
screens agree. Days are calendar days in the server's time zone
(settings.TIME_ZONE).
"""

import calendar
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone

from apps.identity.models import Account
from apps.memberships.models import Program

from .models import (
    Course,
    LessonPractice,
    Practice,
    PracticeAudience,
    PracticeLog,
    PracticePreference,
    PublishStatus,
)
from .services import Viewer

PUBLISHED = PublishStatus.PUBLISHED
STREAK_MILESTONES = (7, 21, 40, 108)
MAX_LOG_MINUTES = 600
LENGTHS = {"short": (0, 10), "medium": (11, 20), "long": (21, None)}
HISTORY_PAGE_SIZE = 30
TOP_PRACTICES = 5
# Time of day by the session's start hour: (name, from, to); night wraps midnight.
TIME_OF_DAY = (
    ("early_morning", 4, 7),
    ("morning", 7, 12),
    ("afternoon", 12, 17),
    ("evening", 17, 21),
    ("night", 21, 28),
)


class PracticeLocked(Exception):
    """The viewer may see the practice exists but not open it."""


class LogRefused(Exception):
    """The log cannot be saved as sent; the message says why."""


# --- Access ---------------------------------------------------------------------------


def practice_locked(viewer: Viewer, practice: Practice) -> bool:
    if practice.audience == PracticeAudience.PUBLIC:
        return False
    if practice.audience == PracticeAudience.SIGNED_IN:
        return not viewer.is_signed_in
    return not viewer.can_access(practice.program.code, practice.min_level or None)


def playable_media(viewer: Viewer, practice: Practice):
    """The practice's audio (or video) with its playable id. Raises
    PracticeLocked instead of returning anything the viewer may not play."""
    if practice_locked(viewer, practice):
        raise PracticeLocked(practice.pk)
    return practice.media_asset


# --- The library ---------------------------------------------------------------------


def published_practices() -> QuerySet[Practice]:
    return (
        Practice.objects.filter(status=PUBLISHED)
        .select_related("program", "media_asset", "cover")
        .order_by("position", "title")
    )


def library(*, category: str | None = None, length: str | None = None) -> QuerySet[Practice]:
    """Published practices, optionally of one category (MEDITATION, BREATH,
    BODY, SLEEP) and length (short: up to 10 minutes, medium: 11–20, long:
    over 20). Unknown values filter nothing."""
    qs = published_practices()
    if category and category.upper() in Practice.Category.values:
        qs = qs.filter(category=category.upper())
    if length in LENGTHS:
        low, high = LENGTHS[length]
        qs = qs.filter(minutes__gte=low)
        if high is not None:
            qs = qs.filter(minutes__lte=high)
    return qs


def journey_courses() -> QuerySet[Course]:
    """The Inner Space journey: its published main courses in order. Each
    course is one level of the journey (apps/learning/journey.py)."""
    from .services import published_courses

    return published_courses().filter(program__code=Program.INNER_SPACE, type=Course.Type.MAIN)


@dataclass(frozen=True)
class PracticeLevel:
    number: int
    title: str
    course_slug: str
    course_id: object


def practice_levels(practices: Iterable[Practice] | None = None) -> dict:
    """The journey level each practice is taught in (its first journey course
    with a published lesson linking it), by practice id."""
    courses = list(journey_courses())
    numbers = {c.id: (n, c) for n, c in enumerate(courses, 1)}
    links = LessonPractice.objects.filter(lesson__status=PUBLISHED, lesson__course__in=courses)
    if practices is not None:
        links = links.filter(practice__in=list(practices))
    out: dict = {}
    for practice_id, course_id in links.values_list("practice_id", "lesson__course_id"):
        number, course = numbers[course_id]
        if practice_id not in out or number < out[practice_id].number:
            out[practice_id] = PracticeLevel(number, course.title, course.slug, course.id)
    return out


def todays_practice(viewer: Viewer, practices: list[Practice], today: date) -> Practice | None:
    """One practice the viewer can begin, changing each day."""
    open_ones = [p for p in practices if not practice_locked(viewer, p)]
    return open_ones[today.toordinal() % len(open_ones)] if open_ones else None


# --- Streaks ---------------------------------------------------------------------------


def current_streak(days: set[date], today: date) -> int:
    """Consecutive practice days ending today, or yesterday while today is
    still open. A missed day starts again from 0."""
    cursor = today if today in days else today - timedelta(days=1)
    streak = 0
    while cursor in days:
        streak += 1
        cursor -= timedelta(days=1)
    return streak


def runs(days: Iterable[date]) -> list[tuple[date, date]]:
    """Each run of consecutive days as (first, last), oldest first."""
    out: list[tuple[date, date]] = []
    for day in sorted(set(days)):
        if out and day - out[-1][1] == timedelta(days=1):
            out[-1] = (out[-1][0], day)
        else:
            out.append((day, day))
    return out


def longest_streak(days: Iterable[date]) -> int:
    return max(((last - first).days + 1 for first, last in runs(days)), default=0)


def milestones(days: Iterable[date]) -> list[dict]:
    """Each milestone with the first day a streak reached it. A milestone
    once reached stays reached when a later streak breaks."""
    reached: dict[int, date] = {}
    for first, last in runs(days):
        length = (last - first).days + 1
        for mark in STREAK_MILESTONES:
            if mark <= length:
                on = first + timedelta(days=mark - 1)
                if mark not in reached or on < reached[mark]:
                    reached[mark] = on
    return [{"days": m, "reached": m in reached, "reached_on": reached.get(m)} for m in STREAK_MILESTONES]


# --- Tracking --------------------------------------------------------------------------


def today() -> date:
    return timezone.localdate()


def logs(account: Account) -> QuerySet[PracticeLog]:
    return PracticeLog.objects.filter(account=account).select_related("practice")


def practice_days(account: Account) -> set[date]:
    return set(PracticeLog.objects.filter(account=account).values_list("date", flat=True).distinct())


def weekly_goal(account: Account) -> int:
    pref = PracticePreference.objects.filter(account=account).first()
    return pref.weekly_goal if pref else PracticePreference.DEFAULT_WEEKLY_GOAL


@transaction.atomic
def set_weekly_goal(account: Account, days: int) -> int:
    pref, _ = PracticePreference.objects.select_for_update().get_or_create(account=account)
    pref.weekly_goal = days
    pref.full_clean()
    pref.save()
    return pref.weekly_goal


def log_time(log: PracticeLog) -> datetime:
    """When the session happened: its start, else when it was logged."""
    return timezone.localtime(log.started_at or log.created_at)


def week_strip(account: Account, day: date) -> list[dict]:
    """The week of `day`, Monday first, with minutes and sessions per day."""
    monday = day - timedelta(days=day.weekday())
    totals: dict[date, list[int]] = {}
    for d, minutes in PracticeLog.objects.filter(
        account=account, date__gte=monday, date__lte=monday + timedelta(days=6)
    ).values_list("date", "minutes"):
        row = totals.setdefault(d, [0, 0])
        row[0] += minutes
        row[1] += 1
    out = []
    for i in range(7):
        d = monday + timedelta(days=i)
        minutes, count = totals.get(d, (0, 0))
        out.append({"date": d, "minutes": minutes, "count": count, "done": count > 0})
    return out


def goal_percent(days_done: int, goal: int) -> int:
    return round(min(days_done, goal) * 100 / goal)


def month_bounds(first: date) -> tuple[date, date]:
    return first, first.replace(day=calendar.monthrange(first.year, first.month)[1])


def calendar_month(account: Account, first: date) -> list[dict]:
    """Minutes and sessions for each practised day of a month."""
    start, end = month_bounds(first)
    by_day: dict[date, dict] = {}
    for d, minutes in PracticeLog.objects.filter(account=account, date__gte=start, date__lte=end).values_list(
        "date", "minutes"
    ):
        row = by_day.setdefault(d, {"date": d, "minutes": 0, "count": 0})
        row["minutes"] += minutes
        row["count"] += 1
    return [by_day[d] for d in sorted(by_day)]


def period(name: str, day: date) -> tuple[date, date]:
    """The first and last day of this week, month or year."""
    if name == "week":
        start = day - timedelta(days=day.weekday())
        return start, start + timedelta(days=6)
    if name == "month":
        return month_bounds(day.replace(day=1))
    return date(day.year, 1, 1), date(day.year, 12, 31)


def _time_of_day(hour: int) -> str:
    for name, start, end in TIME_OF_DAY:
        if start <= hour < end or start <= hour + 24 < end:
            return name
    return "night"


def stats(account: Account, name: str, day: date) -> dict:
    """Totals, the most practised, the time-of-day split and a chart series
    (days of the week, weeks of the month from Monday, months of the year)."""
    start, end = period(name, day)
    rows = list(logs(account).filter(date__gte=start, date__lte=end))
    total = sum(log.minutes for log in rows)

    top: dict = {}
    for log in rows:
        key = (log.practice_id, "" if log.practice_id else log.kind)
        row = top.setdefault(key, {"practice_id": log.practice_id, "title": log.practice.title if log.practice else "",
                                   "kind": log.kind, "count": 0, "minutes": 0})
        row["count"] += 1
        row["minutes"] += log.minutes
    most = sorted(top.values(), key=lambda r: (-r["count"], -r["minutes"], r["title"]))

    split = {name_: 0 for name_, _, _ in TIME_OF_DAY}
    for log in rows:
        if log.started_at:
            split[_time_of_day(timezone.localtime(log.started_at).hour)] += 1
    peak = max(split, key=split.get) if any(split.values()) else None

    if name == "week":
        buckets = [(start + timedelta(days=i),) * 2 for i in range(7)]
    elif name == "month":
        buckets, cursor = [], start - timedelta(days=start.weekday())
        while cursor <= end:
            buckets.append((cursor, cursor + timedelta(days=6)))
            cursor += timedelta(days=7)
    else:
        buckets = [month_bounds(date(start.year, m, 1)) for m in range(1, 13)]
    series = []
    for first, last in buckets:
        inside = [log for log in rows if first <= log.date <= last]
        series.append({"start": first, "end": last, "minutes": sum(x.minutes for x in inside),
                       "sessions": len(inside)})

    return {
        "range": name, "start": start, "end": end, "total_minutes": total, "sessions": len(rows),
        "days": len({log.date for log in rows}), "average_minutes": round(total / len(rows)) if rows else 0,
        "most_practised": most[:TOP_PRACTICES], "time_of_day": split, "peak_time_of_day": peak, "series": series,
    }


def history(account: Account, *, kind: str | None = None, day: date | None = None, page: int = 1) -> dict:
    """Every session, newest first, a page at a time, with each month's
    totals for the months on the page."""
    qs = logs(account)
    if kind:
        qs = qs.filter(kind=kind)
    if day:
        qs = qs.filter(date=day)
    qs = qs.order_by("-date", "-started_at", "-created_at", "-id")
    offset = (page - 1) * HISTORY_PAGE_SIZE
    rows = list(qs[offset:offset + HISTORY_PAGE_SIZE + 1])
    has_next = len(rows) > HISTORY_PAGE_SIZE
    rows = rows[:HISTORY_PAGE_SIZE]
    months = {}
    for first in sorted({log.date.replace(day=1) for log in rows}):
        start, end = month_bounds(first)
        inside = list(qs.filter(date__gte=start, date__lte=end).values_list("date", "minutes"))
        months[first.strftime("%Y-%m")] = {"days": len({d for d, _ in inside}),
                                           "minutes": sum(m for _, m in inside), "sessions": len(inside)}
    return {"results": rows, "page": page, "has_next": has_next, "months": months}


# --- Logging ---------------------------------------------------------------------------


def add_log(
    viewer: Viewer,
    *,
    kind: str,
    practice: Practice | None = None,
    minutes: int | None = None,
    started_at: datetime | None = None,
    mood: str = "",
    note: str = "",
) -> PracticeLog:
    """Record a session. A guided session needs its practice; a timer or a
    hand log may have none. Without minutes, a practice's own length is
    used. The day is the start's, else today."""
    if viewer.account is None:
        raise ValueError("Logging needs a signed-in viewer")
    if practice is not None and practice_locked(viewer, practice):
        raise PracticeLocked(practice.pk)
    if kind == PracticeLog.Kind.GUIDED and practice is None:
        raise LogRefused("A guided session needs its practice.")
    if started_at is not None and started_at > timezone.now() + timedelta(minutes=5):
        raise LogRefused("A session cannot start in the future.")
    minutes = minutes or (practice.minutes if practice else 0)
    if minutes <= 0:
        raise LogRefused("How long did you practise?")
    log = PracticeLog(
        account=viewer.account, practice=practice, kind=kind, minutes=min(minutes, MAX_LOG_MINUTES),
        date=timezone.localdate(started_at) if started_at else today(), started_at=started_at,
        mood=mood, note=note.strip(),
    )
    log.full_clean()
    log.save()
    return log


def update_log(log: PracticeLog, changes: dict) -> PracticeLog:
    """Add or change the mood and note after the session; empty clears."""
    for field in ("mood", "note"):
        if field in changes:
            setattr(log, field, (changes[field] or "").strip())
    log.full_clean()
    log.save(update_fields=["mood", "note", "updated_at"])
    return log
