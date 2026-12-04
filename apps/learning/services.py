"""
Who may watch what, and saving progress. The API and the staff portal both go
through these functions.

The rules (carried over from drbaffourjan, src/data/lessons.ts):

- A course is locked for anyone without a current membership of its program at
  `min_level` or above. Nobody signed in has a membership.
- A lesson is locked when its course is locked, unless it is a free preview.
- A locked lesson still shows its title, summary, thumbnail and duration, but
  never its playable id: a leaked video id is a complete bypass of the lock.
  `playable_media` is the only function that returns playable ids.
- Only published courses and lessons are visible to members; drafts and
  archived ones behave as if they did not exist.
"""

from collections.abc import Callable
from dataclasses import dataclass

from django.db import transaction
from django.db.models import Count, Prefetch, Q, QuerySet
from django.utils import timezone

from apps.identity.models import Account
from apps.memberships.services import access_checker
from apps.people.models import Person

from .models import Course, Lesson, LessonMedia, LessonPractice, LessonProgress, PublishStatus

PUBLISHED = PublishStatus.PUBLISHED


class LessonLocked(Exception):
    """The viewer may see this lesson exists but not watch it."""


@dataclass(frozen=True)
class Viewer:
    """Whoever is asking: an account, or nobody signed in."""

    account: Account | None
    can_access: Callable[[str, str | None], bool]

    @classmethod
    def of(cls, account: Account | None) -> "Viewer":
        person: Person | None = account.person if account is not None else None
        return cls(account=account, can_access=access_checker(person))

    def course_locked(self, course: Course) -> bool:
        return not self.can_access(course.program.code, course.min_level or None)

    def lesson_locked(self, lesson: Lesson, *, course_locked: bool | None = None) -> bool:
        if course_locked is None:
            course_locked = self.course_locked(lesson.course)
        return course_locked and not lesson.is_preview


# --- Reading -----------------------------------------------------------------


def published_courses() -> QuerySet[Course]:
    """Published courses in display order, with their published lesson counts."""
    return (
        Course.objects.filter(status=PUBLISHED)
        .select_related("program", "cover")
        .annotate(lesson_count=Count("lessons", filter=Q(lessons__status=PUBLISHED)))
        .order_by("position", "title")
    )


def lessons_in_order(course: Course) -> QuerySet[Lesson]:
    """A course's published lessons: in order for sequential courses, newest
    first for the others (series, playlists, archives)."""
    order = "position" if course.is_sequential else "-position"
    return (
        course.lessons.filter(status=PUBLISHED)
        .prefetch_related(Prefetch("media", queryset=LessonMedia.objects.select_related("media_asset")))
        .order_by(order)
    )


def published_lesson(course: Course, lesson_slug: str) -> Lesson | None:
    return (
        course.lessons.filter(status=PUBLISHED, slug=lesson_slug)
        .select_related("course__program")
        .prefetch_related(
            Prefetch("media", queryset=LessonMedia.objects.select_related("media_asset").order_by("language")),
            Prefetch(
                "lesson_practices",
                queryset=LessonPractice.objects.filter(practice__status=PUBLISHED).select_related(
                    "practice__media_asset"
                ),
            ),
        )
        .first()
    )


def playable_media(viewer: Viewer, lesson: Lesson) -> list[LessonMedia]:
    """The lesson's videos with their playable ids, one per language. Raises
    LessonLocked instead of returning anything the viewer may not watch."""
    if viewer.lesson_locked(lesson):
        raise LessonLocked(lesson.pk)
    return list(lesson.media.all())


def cover_media(lesson: Lesson):
    """The media row whose thumbnail and duration describe the lesson in lists
    (English if there is one). Safe to show when locked; never send its ids."""
    media = sorted(lesson.media.all(), key=lambda m: (m.language != "en", m.language))
    return media[0].media_asset if media else None


def progress_by_lesson(viewer: Viewer, lessons) -> dict:
    if viewer.account is None:
        return {}
    rows = LessonProgress.objects.filter(account=viewer.account, lesson__in=lessons)
    return {p.lesson_id: p for p in rows}


def completed_counts(viewer: Viewer, courses) -> dict:
    """How many published lessons of each course the viewer has completed."""
    if viewer.account is None:
        return {}
    rows = (
        LessonProgress.objects.filter(
            account=viewer.account, completed_at__isnull=False,
            lesson__status=PUBLISHED, lesson__course__in=courses,
        )
        .values("lesson__course")
        .annotate(n=Count("id"))
    )
    return {r["lesson__course"]: r["n"] for r in rows}


def continue_watching(account: Account, limit: int = 10) -> list[LessonProgress]:
    """Lessons started and not finished, most recent first."""
    return list(
        LessonProgress.objects.filter(
            account=account, completed_at__isnull=True, position_sec__gt=0,
            lesson__status=PUBLISHED, lesson__course__status=PUBLISHED,
        )
        .select_related("lesson__course__program")
        .prefetch_related(Prefetch("lesson__media", queryset=LessonMedia.objects.select_related("media_asset")))
        .order_by("-updated_at")[:limit]
    )


# --- Writing -----------------------------------------------------------------


@transaction.atomic
def save_progress(viewer: Viewer, lesson: Lesson, *, position_sec: int, completed: bool = False) -> LessonProgress:
    """Record how far the viewer has watched. Apps call this when the video is
    paused and every 30–60 seconds while it plays, not on every tick.
    Completion is kept once reached, even if the lesson is watched again."""
    if viewer.account is None:
        raise ValueError("Saving progress needs a signed-in viewer")
    if viewer.lesson_locked(lesson):
        raise LessonLocked(lesson.pk)
    progress, _ = LessonProgress.objects.select_for_update().get_or_create(account=viewer.account, lesson=lesson)
    progress.position_sec = max(0, position_sec)
    if completed and progress.completed_at is None:
        progress.completed_at = timezone.now()
    progress.save()
    return progress
