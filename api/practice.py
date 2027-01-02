"""
The practice library, practice tracking and the Inner Space journey.

Anyone may browse the library and open free practices; a practice the viewer
may not open is listed as locked and never carries its audio. Tracking (logs,
today, calendar, streak, statistics, history, the weekly goal) and the
journey are the signed-in person's own. The rules are in
apps/learning/practice.py and apps/learning/journey.py.
"""

from datetime import date, datetime
from uuid import UUID

from django.shortcuts import get_object_or_404
from ninja import Field, Query, Router, Schema, Status
from ninja.errors import HttpError

from apps.learning import journey as journeys
from apps.learning import practice as practices
from apps.learning.models import Practice, PracticeLog
from apps.learning.practice import LogRefused, PracticeLocked
from apps.learning.services import Viewer
from apps.media.files import file_url
from apps.memberships.models import Membership, Program

from .learning import LessonRowOut, _lesson_row
from .security import bearer_auth, optional_bearer_auth, signed_in_account

router = Router(tags=["practice"], auth=optional_bearer_auth)
journey_router = Router(tags=["journey"], auth=bearer_auth)


def _viewer(request) -> Viewer:
    return Viewer.of(signed_in_account(request))


LOCKED_MESSAGE = "This practice is for members who have reached it."


# --- Schemas -------------------------------------------------------------------------


class PracticeStepOut(Schema):
    title: str
    detail: str = ""
    start_seconds: int | None = None


class PracticeLevelOut(Schema):
    number: int
    title: str
    course: str = Field(description="The journey course (level) it is taught in.")
    level_id: UUID


class PracticeMediaOut(Schema):
    kind: str
    provider: str
    provider_id: str
    url: str | None = Field(description="A link to play a file in our storage; None for YouTube and Vimeo.")
    duration_sec: int | None


class PracticePracticeOut(Schema):
    """A practice. A locked one has no `audio_url` and no `media`."""

    id: UUID
    slug: str
    title: str
    summary: str
    instructions: str
    category: str = Field(description="MEDITATION, BREATH, BODY or SLEEP")
    minutes: int
    length: str = Field(description="short (up to 10 minutes), medium (11–20) or long (over 20)")
    audience: str = Field(description="PUBLIC, SIGNED_IN or PROGRAM_MEMBERS")
    program: str | None
    min_level: str | None
    is_free: bool
    image: str | None
    guide: str
    languages: list[str]
    steps: list[PracticeStepOut]
    level: PracticeLevelOut | None
    locked: bool
    audio_url: str | None = Field(description="The guided audio file to play; None when locked or not a file.")
    media: PracticeMediaOut | None


class PracticeDayOut(Schema):
    date: date
    minutes: int
    count: int
    done: bool


class PracticeSummaryOut(Schema):
    streak_days: int
    week: list[PracticeDayOut]
    week_total: int
    week_days_done: int
    weekly_goal: int
    goal_percent: int
    done_today: bool
    todays_practice: PracticePracticeOut | None
    practices: list[PracticePracticeOut]


class LogOut(Schema):
    id: UUID
    kind: str = Field(description="GUIDED, TIMER or LOGGED")
    practice_id: UUID | None
    practice_title: str
    practice_category: str
    date: date
    started_at: datetime | None
    created_at: datetime
    minutes: int
    mood: str
    note: str = Field(description="Private to the person: never shown to anyone else.")


class LogIn(Schema):
    kind: str = Field("LOGGED", description="GUIDED, TIMER or LOGGED (any case)")
    practice_id: UUID | None = None
    minutes: int | None = Field(None, ge=1, le=practices.MAX_LOG_MINUTES)
    started_at: datetime | None = None
    mood: str = Field("", description="RESTLESS, TIRED, STEADY, CALM or CLEAR (any case), or empty")
    note: str = Field("", max_length=1000)


class LogCreatedOut(Schema):
    id: UUID
    streak_days: int
    log: LogOut


class LogPatch(Schema):
    mood: str | None = None
    note: str | None = Field(None, max_length=1000)


class TodayOut(Schema):
    date: date
    minutes: int
    sessions: list[LogOut]
    streak_days: int
    week: list[PracticeDayOut]
    week_days_done: int
    week_minutes: int
    weekly_goal: int
    goal_met: bool
    goal_percent: int


class CalendarDayOut(Schema):
    date: date
    minutes: int
    count: int


class CalendarOut(Schema):
    month: str
    days: list[CalendarDayOut]
    days_practised: int
    total_minutes: int
    sessions: int


class MilestoneOut(Schema):
    days: int
    reached: bool
    reached_on: date | None
    to_go: int


class StreakOut(Schema):
    current: int
    longest: int
    total_days: int
    done_today: bool
    last_practised: date | None
    milestones: list[MilestoneOut]


class TopOut(Schema):
    practice_id: UUID | None
    title: str
    kind: str
    count: int
    minutes: int


class BarOut(Schema):
    start: date
    end: date
    minutes: int
    sessions: int


class StatsOut(Schema):
    range: str
    start: date
    end: date
    total_minutes: int
    sessions: int
    days: int
    average_minutes: int
    most_practised: list[TopOut]
    time_of_day: dict[str, int] = Field(description="early_morning, morning, afternoon, evening, night")
    peak_time_of_day: str | None
    series: list[BarOut]


class MonthTotalsOut(Schema):
    days: int
    minutes: int
    sessions: int


class PracticeHistoryOut(Schema):
    results: list[LogOut]
    page: int
    has_next: bool
    months: dict[str, MonthTotalsOut] = Field(description="By YYYY-MM, for the months on this page.")


class PracticePreferencesOut(Schema):
    weekly_goal: int


class PracticePreferencesIn(Schema):
    weekly_goal: int = Field(..., ge=1, le=7)


# --- Helpers ---------------------------------------------------------------------------


def _length(minutes: int) -> str:
    return "short" if minutes <= 10 else "medium" if minutes <= 20 else "long"


def _image(asset) -> str | None:
    if asset is None:
        return None
    return asset.thumbnail or file_url(asset) or None


def practice_out(viewer: Viewer, practice: Practice, levels: dict) -> PracticePracticeOut:
    """A practice as the app shows it. Its audio only when the viewer may
    play it (practices.playable_media)."""
    try:
        asset = practices.playable_media(viewer, practice)
        locked = False
    except PracticeLocked:
        asset, locked = None, True
    level = levels.get(practice.id)
    return PracticePracticeOut(
        id=practice.id, slug=practice.slug, title=practice.title, summary=practice.summary,
        instructions=practice.instructions, category=practice.category, minutes=practice.minutes,
        length=_length(practice.minutes), audience=practice.audience,
        program=practice.program.code if practice.program_id else None, min_level=practice.min_level or None,
        is_free=practice.audience == Practice.Audience.PUBLIC, image=_image(practice.cover), guide=practice.guide,
        languages=list(practice.languages or []), steps=list(practice.steps or []),
        level=PracticeLevelOut(number=level.number, title=level.title, course=level.course_slug,
                               level_id=level.course_id) if level else None,
        locked=locked,
        audio_url=file_url(asset) if asset is not None else None,
        media=PracticeMediaOut(kind=asset.kind, provider=asset.provider, provider_id=asset.provider_id,
                               url=file_url(asset), duration_sec=asset.duration_sec) if asset is not None else None,
    )


def log_out(log: PracticeLog) -> LogOut:
    return LogOut(
        id=log.id, kind=log.kind, practice_id=log.practice_id,
        practice_title=log.practice.title if log.practice else "",
        practice_category=log.practice.category if log.practice else "",
        date=log.date, started_at=log.started_at, created_at=log.created_at, minutes=log.minutes,
        mood=log.mood, note=log.note,
    )


def _choice(value: str, choices, field: str) -> str:
    value = (value or "").strip().upper()
    if value and value not in choices.values:
        raise HttpError(422, f"Unknown {field}: use {', '.join(choices.values)}.")
    return value


def _my_log(request, log_id: UUID) -> PracticeLog:
    """Only the person's own logs; anyone else's reads as not found."""
    return get_object_or_404(PracticeLog.objects.select_related("practice"), id=log_id,
                             account=signed_in_account(request))


# --- The library -----------------------------------------------------------------------


@router.get("/practices", response=list[PracticePracticeOut], summary="The practice library")
def list_practices(request, category: str | None = None, length: str | None = None):
    """Every published practice; `category` (MEDITATION, BREATH, BODY,
    SLEEP) and `length` (short, medium, long) narrow it."""
    viewer = _viewer(request)
    rows = list(practices.library(category=category, length=length))
    levels = practices.practice_levels(rows)
    return [practice_out(viewer, p, levels) for p in rows]


@router.get("/practices/{slug}", response=PracticePracticeOut, summary="One practice")
def get_practice(request, slug: str):
    """`locked` (and no audio) when the viewer may not open it."""
    viewer = _viewer(request)
    practice = get_object_or_404(practices.published_practices(), slug=slug)
    return practice_out(viewer, practice, practices.practice_levels([practice]))


# --- Tracking --------------------------------------------------------------------------


@router.get("/summary", response=PracticeSummaryOut, auth=bearer_auth, summary="Practice home")
def summary(request):
    """The streak, this week against the weekly goal, today's practice and
    the library."""
    viewer = _viewer(request)
    account, day = viewer.account, practices.today()
    rows = list(practices.published_practices())
    levels = practices.practice_levels(rows)
    week = practices.week_strip(account, day)
    done = sum(1 for d in week if d["done"])
    goal = practices.weekly_goal(account)
    todays = practices.todays_practice(viewer, rows, day)
    return PracticeSummaryOut(
        streak_days=practices.current_streak(practices.practice_days(account), day),
        week=week, week_total=sum(d["count"] for d in week), week_days_done=done, weekly_goal=goal,
        goal_percent=practices.goal_percent(done, goal), done_today=week[day.weekday()]["done"],
        todays_practice=practice_out(viewer, todays, levels) if todays else None,
        practices=[practice_out(viewer, p, levels) for p in rows],
    )


@router.post("/logs", response={201: LogCreatedOut}, auth=bearer_auth, summary="Log a session")
def add_log(request, body: LogIn):
    """A guided session needs its practice; a timer sitting or a hand log may
    have none. Without `minutes`, the practice's length is used. 403 for a
    practice the person may not open."""
    viewer = _viewer(request)
    practice = None
    if body.practice_id:
        practice = get_object_or_404(practices.published_practices(), id=body.practice_id)
    try:
        log = practices.add_log(
            viewer, kind=_choice(body.kind, PracticeLog.Kind, "kind") or PracticeLog.Kind.LOGGED,
            practice=practice, minutes=body.minutes, started_at=body.started_at,
            mood=_choice(body.mood, PracticeLog.Mood, "mood"), note=body.note,
        )
    except PracticeLocked:
        raise HttpError(403, LOCKED_MESSAGE) from None
    except LogRefused as e:
        raise HttpError(422, str(e)) from None
    streak = practices.current_streak(practices.practice_days(viewer.account), practices.today())
    return Status(201, LogCreatedOut(id=log.id, streak_days=streak, log=log_out(log)))


@router.patch("/logs/{log_id}", response=LogOut, auth=bearer_auth, summary="Add a mood or note to a session")
def update_log(request, log_id: UUID, body: LogPatch):
    """Only the fields sent change; an empty value clears it."""
    log = _my_log(request, log_id)
    changes = body.model_dump(exclude_unset=True)
    if "mood" in changes:
        changes["mood"] = _choice(changes["mood"] or "", PracticeLog.Mood, "mood")
    return log_out(practices.update_log(log, changes))


@router.delete("/logs/{log_id}", response={204: None}, auth=bearer_auth, summary="Delete a session")
def delete_log(request, log_id: UUID):
    _my_log(request, log_id).delete()
    return Status(204, None)


@router.get("/today", response=TodayOut, auth=bearer_auth, summary="Today's practice")
def today(request):
    account, day = signed_in_account(request), practices.today()
    sessions = sorted(practices.logs(account).filter(date=day), key=practices.log_time)
    week = practices.week_strip(account, day)
    done = sum(1 for d in week if d["done"])
    goal = practices.weekly_goal(account)
    return TodayOut(
        date=day, minutes=sum(s.minutes for s in sessions), sessions=[log_out(s) for s in sessions],
        streak_days=practices.current_streak(practices.practice_days(account), day), week=week,
        week_days_done=done, week_minutes=sum(d["minutes"] for d in week), weekly_goal=goal,
        goal_met=done >= goal, goal_percent=practices.goal_percent(done, goal),
    )


@router.get("/calendar", response=CalendarOut, auth=bearer_auth, summary="A month of practice")
def month(request, month: str | None = Query(None, description="YYYY-MM; this month when left out")):
    day = practices.today()
    try:
        first = date(*map(int, month.split("-")), 1) if month else day.replace(day=1)
    except (TypeError, ValueError):
        raise HttpError(422, "Use YYYY-MM for the month.") from None
    days = practices.calendar_month(signed_in_account(request), first)
    return CalendarOut(month=first.strftime("%Y-%m"), days=days, days_practised=len(days),
                       total_minutes=sum(d["minutes"] for d in days), sessions=sum(d["count"] for d in days))


@router.get("/streak", response=StreakOut, auth=bearer_auth, summary="Streak and milestones")
def streak(request):
    """Milestones (7, 21, 40, 108 days) stay reached when a later streak breaks."""
    days, day = practices.practice_days(signed_in_account(request)), practices.today()
    current = practices.current_streak(days, day)
    return StreakOut(
        current=current, longest=practices.longest_streak(days), total_days=len(days), done_today=day in days,
        last_practised=max(days) if days else None,
        milestones=[{**m, "to_go": 0 if m["reached"] else max(m["days"] - current, 0)}
                    for m in practices.milestones(days)],
    )


@router.get("/stats", response=StatsOut, auth=bearer_auth, summary="Practice statistics")
def stats(request, range: str = "week"):
    """For this `week`, `month` or `year`."""
    if range not in ("week", "month", "year"):
        raise HttpError(422, "Use week, month or year for the range.")
    return practices.stats(signed_in_account(request), range, practices.today())


@router.get("/history", response=PracticeHistoryOut, auth=bearer_auth, summary="Every session, newest first")
def history(request, kind: str | None = None, page: int = Query(1, ge=1),
            date: date | None = Query(None, description="One day only (YYYY-MM-DD)")):
    data = practices.history(signed_in_account(request), kind=_choice(kind or "", PracticeLog.Kind, "kind") or None,
                             day=date, page=page)
    return PracticeHistoryOut(results=[log_out(x) for x in data["results"]], page=data["page"], has_next=data["has_next"],
                      months=data["months"])


@router.get("/preferences", response=PracticePreferencesOut, auth=bearer_auth, summary="My weekly goal")
def get_preferences(request):
    return PracticePreferencesOut(weekly_goal=practices.weekly_goal(signed_in_account(request)))


@router.patch("/preferences", response=PracticePreferencesOut, auth=bearer_auth, summary="Change my weekly goal")
def set_preferences(request, body: PracticePreferencesIn):
    """Days a week, 1–7. Kept on the server so it follows the person to a new phone."""
    return PracticePreferencesOut(weekly_goal=practices.set_weekly_goal(signed_in_account(request), body.weekly_goal))


# --- The journey -----------------------------------------------------------------------


class JourneyLevelOut(Schema):
    id: UUID = Field(description="The level's course id.")
    number: int
    title: str
    summary: str
    icon: str
    state: str = Field(description="done, current, open or locked")
    percent: int
    lessons_done: int
    lessons_total: int
    started_at: datetime | None
    completed_at: datetime | None


class JourneyOut(Schema):
    has_journey: bool
    reason: str = Field(description="no_enrolment or no_curriculum when there is no journey")
    program_title: str
    level_number: int | None
    level_count: int
    current_level_id: UUID | None
    percent: int
    levels: list[JourneyLevelOut]


class RequirementOut(Schema):
    kind: str
    done: int
    required: int
    met: bool


class UnlockOut(Schema):
    after_level: int | None
    after_title: str
    after_level_id: UUID | None
    prerequisite_title: str
    prerequisite_slug: str | None
    lessons_left: int
    practice_days_left: int
    min_level: str | None = Field(description="The membership level that opens it; staff raise levels.")


class LevelDetailOut(JourneyLevelOut):
    description: str
    course: str = Field(description="The level's course slug: its lessons open under it.")
    course_title: str
    level_count: int
    requirements: list[RequirementOut]
    lessons: list[LessonRowOut]
    practices: list[PracticePracticeOut]
    unlock: UnlockOut | None
    next_lesson: LessonRowOut | None
    primary_action: str | None = Field(description="start, continue or review; None when locked")


class CompletedLevelOut(JourneyLevelOut):
    days_taken: int | None
    practice_days: int


class PracticeNextLevelOut(Schema):
    id: UUID
    number: int
    title: str
    percent: int


class CompletedLevelsOut(Schema):
    has_journey: bool
    reason: str
    results: list[CompletedLevelOut]
    next: PracticeNextLevelOut | None


class EnrolmentOut(Schema):
    program_title: str
    status: str = Field(description="active, paused, expired or ended")
    enrolled_at: datetime
    expires_at: datetime | None
    level: str | None


class PracticeProgressOut(Schema):
    enrolment: EnrolmentOut | None
    has_journey: bool
    reason: str
    level_number: int | None
    level_title: str
    level_id: UUID | None
    level_percent: int
    level_count: int
    percent: int
    lessons_done: int
    lessons_total: int
    practice_days: int
    streak_days: int
    completed_levels: list[CompletedLevelOut]


def _journey(request):
    viewer = _viewer(request)
    journey, reason = journeys.build(viewer)
    return viewer, journey, reason


def _rows(level):
    return {lesson.id: _lesson_row(lesson, locked=level.locked and not lesson.is_preview,
                                   progress=level.progress.get(lesson.id)) for lesson in level.lessons}


@journey_router.get("", response=JourneyOut, summary="My journey")
def journey(request):
    """The Inner Space levels (one per main course) with their states."""
    _, j, reason = _journey(request)
    if j is None:
        return JourneyOut(has_journey=False, reason=reason, program_title="", level_number=None, level_count=0,
                          current_level_id=None, percent=0, levels=[])
    current = j.current
    return JourneyOut(has_journey=True, reason="", program_title=j.program.name,
                      level_number=current.number if current else None, level_count=len(j.levels),
                      current_level_id=current.id if current else None, percent=j.percent,
                      levels=[lv.json() for lv in j.levels])


@journey_router.get("/levels/{level_id}", response=LevelDetailOut, summary="One level")
def level(request, level_id: UUID):
    """Its lessons (locked ones without playable ids), the practices taught
    in it, where to pick up and, when locked, what is left before it."""
    viewer, j, _ = _journey(request)
    lv = j.level(level_id) if j else None
    if lv is None:
        raise HttpError(404, "Level not found.")
    rows = _rows(lv)
    nxt, action = journeys.next_lesson(lv)
    found = journeys.level_practices(lv)
    levels = practices.practice_levels(found)
    return LevelDetailOut(
        **lv.json(), description=lv.course.description, course=lv.course.slug, course_title=lv.course.title,
        level_count=len(j.levels),
        requirements=[RequirementOut(kind="lessons", done=lv.lessons_done, required=lv.lessons_total,
                                     met=lv.complete)],
        lessons=list(rows.values()), practices=[practice_out(viewer, p, levels) for p in found],
        unlock=journeys.unlock(j, lv), next_lesson=rows[nxt.id] if nxt else None, primary_action=action,
    )


@journey_router.get("/completed", response=CompletedLevelsOut, summary="Completed levels")
def completed(request):
    viewer, j, reason = _journey(request)
    if j is None:
        return CompletedLevelsOut(has_journey=False, reason=reason, results=[], next=None)
    current = j.current
    nxt = None
    if current is not None and current.state != journeys.DONE:
        nxt = PracticeNextLevelOut(id=current.id, number=current.number, title=current.course.title, percent=current.percent)
    return CompletedLevelsOut(has_journey=True, reason="",
                              results=[journeys.completed_json(viewer, lv) for lv in j.completed_levels], next=nxt)


ENROLMENT_STATUS = {
    Membership.Status.ACTIVE: "active", Membership.Status.PENDING: "paused", Membership.Status.PAUSED: "paused",
    Membership.Status.EXPIRED: "expired", Membership.Status.CANCELLED: "ended",
}


@journey_router.get("/progress", response=PracticeProgressOut, summary="My progress")
def progress(request):
    """The Inner Space membership, the level reached, lessons, days practised,
    the streak and the completed levels, in one place."""
    viewer, j, reason = _journey(request)
    account = viewer.account
    membership = Membership.objects.select_related("program").filter(
        person=account.person, program__code=Program.INNER_SPACE).first()
    enrolment = None
    if membership is not None:
        status = ENROLMENT_STATUS[membership.status]
        if status == "active" and not membership.is_current():
            status = "expired"
        enrolment = EnrolmentOut(program_title=membership.program.name, status=status,
                                 enrolled_at=membership.started_at, expires_at=membership.expires_at,
                                 level=membership.level or None)
    days = practices.practice_days(account)
    current = j.current if j else None
    return PracticeProgressOut(
        enrolment=enrolment, has_journey=j is not None, reason=reason,
        level_number=current.number if current else None, level_title=current.course.title if current else "",
        level_id=current.id if current else None, level_percent=current.percent if current else 0,
        level_count=len(j.levels) if j else 0, percent=j.percent if j else 0,
        lessons_done=j.lessons_done if j else 0, lessons_total=j.lessons_total if j else 0,
        practice_days=len(days), streak_days=practices.current_streak(days, practices.today()),
        completed_levels=[journeys.completed_json(viewer, lv) for lv in j.completed_levels] if j else [],
    )

