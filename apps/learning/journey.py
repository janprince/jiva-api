"""
The Inner Space journey, built from what learning already has: each published
MAIN course of the INNER_SPACE program is one level, in course order. Nothing
is stored for the journey itself; it is worked out from the courses, their
lessons, lesson progress and the student's membership level.

A level is:

- DONE when every published lesson in it is completed,
- LOCKED when its course is locked for the viewer (their membership level is
  below the course's `min_level`; staff raise levels),
- CURRENT for the first level that is neither, and OPEN for the ones after it
  that are also open (a course may be open throughout).

Only a current Inner Space member has a journey; anyone else gets a reason
(`no_enrolment`), and a program with no main course gives `no_curriculum`.
"""

from dataclasses import dataclass, field
from datetime import datetime

from django.utils import timezone

from apps.memberships.models import Program

from . import services
from .models import Course, Lesson, LessonPractice, PracticeLog, PublishStatus
from .practice import journey_courses
from .services import Viewer

DONE, CURRENT, OPEN, LOCKED = "done", "current", "open", "locked"


@dataclass
class JourneyLevel:
    course: Course
    number: int
    locked: bool
    lessons: list[Lesson]
    progress: dict
    state: str = LOCKED

    @property
    def id(self):
        return self.course.id

    @property
    def lessons_total(self) -> int:
        return len(self.lessons)

    @property
    def lessons_done(self) -> int:
        return sum(1 for lesson in self.lessons if self._completed(lesson))

    def _completed(self, lesson) -> bool:
        p = self.progress.get(lesson.id)
        return bool(p and p.completed_at)

    @property
    def complete(self) -> bool:
        return self.lessons_total > 0 and self.lessons_done == self.lessons_total

    @property
    def percent(self) -> int:
        if not self.lessons_total:
            return 0
        return 100 if self.complete else min(99, round(self.lessons_done * 100 / self.lessons_total))

    @property
    def started_at(self) -> datetime | None:
        rows = [self.progress[lesson.id].created_at for lesson in self.lessons if lesson.id in self.progress]
        return min(rows) if rows else None

    @property
    def completed_at(self) -> datetime | None:
        if not self.complete:
            return None
        return max(self.progress[lesson.id].completed_at for lesson in self.lessons)

    def json(self) -> dict:
        return {
            "id": self.id, "number": self.number, "title": self.course.title,
            "summary": self.course.subtitle or self.course.description, "icon": "", "state": self.state,
            "percent": self.percent, "lessons_done": self.lessons_done, "lessons_total": self.lessons_total,
            "started_at": self.started_at, "completed_at": self.completed_at,
        }


@dataclass
class Journey:
    viewer: Viewer
    program: Program
    levels: list[JourneyLevel] = field(default_factory=list)

    @property
    def current(self) -> JourneyLevel | None:
        """The level the student is on: the current one, else the first
        locked one after the done ones, else the last (all done)."""
        for state in (CURRENT, LOCKED):
            found = next((lv for lv in self.levels if lv.state == state), None)
            if found:
                return found
        return self.levels[-1] if self.levels else None

    @property
    def lessons_done(self) -> int:
        return sum(lv.lessons_done for lv in self.levels)

    @property
    def lessons_total(self) -> int:
        return sum(lv.lessons_total for lv in self.levels)

    @property
    def percent(self) -> int:
        total = self.lessons_total
        return round(self.lessons_done * 100 / total) if total else 0

    @property
    def completed_levels(self) -> list[JourneyLevel]:
        return [lv for lv in self.levels if lv.state == DONE]

    def level(self, level_id) -> JourneyLevel | None:
        return next((lv for lv in self.levels if str(lv.id) == str(level_id)), None)

    def before(self, level: JourneyLevel) -> JourneyLevel | None:
        return self.levels[level.number - 2] if level.number > 1 else None


def build(viewer: Viewer) -> tuple[Journey | None, str]:
    """The viewer's journey, or None and the reason there is none."""
    if viewer.account is None or not viewer.can_access(Program.INNER_SPACE, None):
        return None, "no_enrolment"
    courses = list(journey_courses())
    if not courses:
        return None, "no_curriculum"
    journey = Journey(viewer=viewer, program=courses[0].program)
    lessons = {
        c.id: list(services.lessons_in_order(c).order_by("position")) for c in courses
    }
    progress = services.progress_by_lesson(viewer, [lesson for rows in lessons.values() for lesson in rows])
    seen_current = False
    for n, course in enumerate(courses, 1):
        level = JourneyLevel(course=course, number=n, locked=viewer.course_locked(course),
                             lessons=lessons[course.id], progress=progress)
        if level.complete:
            level.state = DONE
        elif level.locked:
            level.state = LOCKED
        elif not seen_current:
            level.state, seen_current = CURRENT, True
        else:
            level.state = OPEN
        journey.levels.append(level)
    return journey, ""


def level_practices(level: JourneyLevel):
    """Published practices taught in the level's published lessons, in
    lesson order."""
    rows = (
        LessonPractice.objects.filter(lesson__course=level.course, lesson__status=PublishStatus.PUBLISHED,
                                      practice__status=PublishStatus.PUBLISHED)
        .select_related("practice__program", "practice__media_asset", "practice__cover")
        .order_by("lesson__position", "position")
    )
    out, seen = [], set()
    for link in rows:
        if link.practice_id not in seen:
            seen.add(link.practice_id)
            out.append(link.practice)
    return out


def next_lesson(level: JourneyLevel) -> tuple[Lesson | None, str | None]:
    """Where the level's main button goes, and what it says: start,
    continue or review. Nothing for a locked level."""
    if level.state == LOCKED or not level.lessons:
        return None, None
    if level.complete:
        return level.lessons[0], "review"
    lesson = next(lesson for lesson in level.lessons if not level._completed(lesson))
    started = level.lessons_done or any(lesson.id in level.progress for lesson in level.lessons)
    return lesson, "continue" if started else "start"


def unlock(journey: Journey, level: JourneyLevel) -> dict | None:
    """For a locked level: the level before it and what is left there. The
    level itself opens when staff raise the student's membership level."""
    if level.state != LOCKED:
        return None
    before = journey.before(level)
    return {
        "after_level": before.number if before else None,
        "after_title": before.course.title if before else "",
        "after_level_id": before.id if before else None,
        "prerequisite_title": "",
        "prerequisite_slug": None,
        "lessons_left": (before.lessons_total - before.lessons_done) if before else 0,
        "practice_days_left": 0,
        "reflection": None,
        "min_level": level.course.min_level or None,
    }


def practice_days_between(viewer: Viewer, start: datetime | None, end: datetime | None) -> int:
    if viewer.account is None or start is None or end is None:
        return 0
    return (
        PracticeLog.objects.filter(account=viewer.account, date__gte=timezone.localdate(start),
                                   date__lte=timezone.localdate(end))
        .values("date").distinct().count()
    )


def completed_json(viewer: Viewer, level: JourneyLevel) -> dict:
    started, completed = level.started_at, level.completed_at
    days = (timezone.localdate(completed) - timezone.localdate(started)).days + 1 if started and completed else None
    return {
        **level.json(),
        "completion_id": None,
        "days_taken": days,
        "practice_days": practice_days_between(viewer, started, completed),
        "reflections_done": 0,
        "certificate_code": None,
        "certificate_status": None,
    }
