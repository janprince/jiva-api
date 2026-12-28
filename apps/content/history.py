"""
Someone's learning across teachings (content items) and course lessons: what
to continue, their history, and a summary. Built on the two progress tables
(`content_progress`, `lesson_progress`); nothing here grants access.

- History is every teaching and lesson with progress, newest first. Taking
  one out (or clearing all) writes a `history_hide`; progress stays, so
  courses still count it. It comes back once played again (progress newer
  than the hide).
- Continue is history's started, unfinished entries the viewer may still
  open.
- Rows never carry bodies or playable ids: only titles, thumbnails, lengths
  and places.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from django.db import transaction
from django.db.models import Exists, OuterRef, Prefetch, Q, QuerySet
from django.utils import timezone

from apps.learning import services as learning
from apps.learning.models import Course, Lesson, LessonMedia, LessonProgress
from apps.memberships.services import Viewer

from . import services as content
from .models import ContentItem, ContentMedia, ContentProgress, HistoryHide

ITEM, LESSON = "ITEM", "LESSON"
CONTINUE_LIMIT = 50
UP_NEXT_LIMIT = 50
RECOMMENDED_LIMIT = 8


@dataclass
class Entry:
    """One teaching or lesson with the viewer's progress (None: not started)."""

    kind: str
    obj: ContentItem | Lesson
    progress: ContentProgress | LessonProgress | None
    locked: bool

    @property
    def id(self):
        return self.obj.id

    @property
    def last_viewed_at(self) -> datetime | None:
        return self.progress.updated_at if self.progress else None

    @property
    def completed(self) -> bool:
        return bool(self.progress and self.progress.completed_at)

    @property
    def position_sec(self) -> int:
        return self.progress.position_sec if self.progress else 0

    @property
    def media(self):
        """The media whose thumbnail, kind and length describe it in lists."""
        if self.kind == ITEM:
            return content.primary_media(self.obj)
        return learning.cover_media(self.obj)

    @property
    def duration_sec(self) -> int | None:
        media = self.media
        return media.duration_sec if media else None


def _not_hidden(qs: QuerySet, account, field: str) -> QuerySet:
    hidden = HistoryHide.objects.filter(account=account, **{field: OuterRef(field)},
                                        hidden_at__gte=OuterRef("updated_at"))
    return qs.exclude(Exists(hidden))


def _item_progress(account) -> QuerySet[ContentProgress]:
    live = content.live_items().values("id")
    return _not_hidden(ContentProgress.objects.filter(account=account, content_item__in=live), account, "content_item")


def _lesson_progress(account) -> QuerySet[LessonProgress]:
    rows = LessonProgress.objects.filter(account=account, lesson__status=Lesson.Status.PUBLISHED,
                                         lesson__course__status=Course.Status.PUBLISHED)
    return _not_hidden(rows, account, "lesson")


def _lessons(ids) -> dict:
    qs = (Lesson.objects.filter(id__in=ids).select_related("course__program", "course__cover")
          .prefetch_related(Prefetch("media", queryset=LessonMedia.objects.select_related("media_asset"))))
    return {lesson.id: lesson for lesson in qs}


def _entries(viewer: Viewer, item_rows, lesson_rows) -> list[Entry]:
    items = {i.id: i for i in content.live_items().filter(id__in=[r.content_item_id for r in item_rows])}
    lessons = _lessons([r.lesson_id for r in lesson_rows])
    out = [Entry(ITEM, items[r.content_item_id], r, content.item_locked(viewer, items[r.content_item_id]))
           for r in item_rows if r.content_item_id in items]
    lv = learning.Viewer(account=viewer.account, can_access=viewer.can_access)
    out += [Entry(LESSON, lessons[r.lesson_id], r, lv.lesson_locked(lessons[r.lesson_id]))
            for r in lesson_rows if r.lesson_id in lessons]
    out.sort(key=lambda e: (e.last_viewed_at, str(e.id)), reverse=True)
    return out


# --- History -------------------------------------------------------------------------


def history(viewer: Viewer, *, offset: int = 0, limit: int = 30) -> tuple[list[Entry], int | None]:
    """A page, newest first, and the next offset (None at the end)."""
    take = offset + limit + 1
    item_rows = list(_item_progress(viewer.account).order_by("-updated_at", "-id")[:take])
    lesson_rows = list(_lesson_progress(viewer.account).order_by("-updated_at", "-id")[:take])
    rows = _entries(viewer, item_rows, lesson_rows)
    page = rows[offset:offset + limit]
    return page, offset + limit if len(rows) > offset + limit else None


@transaction.atomic
def hide(viewer: Viewer, *, item: ContentItem | None = None, lesson: Lesson | None = None) -> None:
    lookup = {"content_item": item} if item is not None else {"lesson": lesson}
    HistoryHide.objects.update_or_create(account=viewer.account, **lookup, defaults={"hidden_at": timezone.now()})


@transaction.atomic
def clear(viewer: Viewer) -> int:
    """Hides everything in history at once; returns how many."""
    now, account, n = timezone.now(), viewer.account, 0
    for item_id in ContentProgress.objects.filter(account=account).values_list("content_item_id", flat=True):
        HistoryHide.objects.update_or_create(account=account, content_item_id=item_id, defaults={"hidden_at": now})
        n += 1
    for lesson_id in LessonProgress.objects.filter(account=account).values_list("lesson_id", flat=True):
        HistoryHide.objects.update_or_create(account=account, lesson_id=lesson_id, defaults={"hidden_at": now})
        n += 1
    return n


# --- Continue, courses, summary -------------------------------------------------------------


def in_progress(viewer: Viewer, limit: int = CONTINUE_LIMIT) -> list[Entry]:
    """Started, unfinished and still open to the viewer, newest first."""
    started = Q(completed_at__isnull=True, position_sec__gt=0)
    item_rows = list(_item_progress(viewer.account).filter(started).order_by("-updated_at")[:limit])
    lesson_rows = list(_lesson_progress(viewer.account).filter(started).order_by("-updated_at")[:limit])
    return [e for e in _entries(viewer, item_rows, lesson_rows) if not e.locked][:limit]


@dataclass
class CourseState:
    course: Course
    lessons: list[Entry]
    locked: bool

    @property
    def completed_count(self) -> int:
        return sum(1 for e in self.lessons if e.completed)

    @property
    def current(self) -> Entry | None:
        return next((e for e in self.lessons if not e.completed), None)

    @property
    def last_viewed_at(self) -> datetime | None:
        return max((e.last_viewed_at for e in self.lessons if e.last_viewed_at), default=None)

    @property
    def status(self) -> str:
        if self.lessons and self.completed_count == len(self.lessons):
            return "COMPLETED"
        return "IN_PROGRESS" if self.last_viewed_at else "NOT_STARTED"


def course_states(viewer: Viewer, courses) -> list[CourseState]:
    """Each course with every published lesson, in the course's order, and
    the viewer's progress on each."""
    lv = learning.Viewer(account=viewer.account, can_access=viewer.can_access)
    out = []
    for course in courses:
        lessons = list(learning.lessons_in_order(course).select_related("course__program"))
        progress = learning.progress_by_lesson(lv, lessons)
        locked = lv.course_locked(course)
        out.append(CourseState(course, [
            Entry(LESSON, lesson, progress.get(lesson.id), lv.lesson_locked(lesson, course_locked=locked))
            for lesson in lessons
        ], locked))
    return out


def active_courses(viewer: Viewer) -> list[CourseState]:
    """Published courses the viewer has progress in, most recent first."""
    touched = (LessonProgress.objects.filter(account=viewer.account).values("lesson__course_id"))
    courses = list(learning.published_courses().filter(id__in=touched))
    states = course_states(viewer, courses)
    epoch = timezone.make_aware(datetime(2000, 1, 1))
    return sorted(states, key=lambda s: s.last_viewed_at or epoch, reverse=True)


def recommended_courses(viewer: Viewer, active: list[CourseState], limit: int = RECOMMENDED_LIMIT) -> list[Course]:
    return list(learning.published_courses().exclude(id__in=[s.course.id for s in active])[:limit])


def up_next(states: list[CourseState], limit: int = UP_NEXT_LIMIT) -> list[Entry]:
    """Unfinished lessons of the viewer's courses, in each course's order."""
    return [e for s in states for e in s.lessons if not e.completed][:limit]


def resume(states: list[CourseState], started: list[Entry]) -> Entry | None:
    """The most useful thing to open now: the last started teaching or
    lesson, else the next lesson of the last course."""
    if started:
        return started[0]
    for state in states:
        current = state.current
        if current is not None and not current.locked:
            return current
    return None


def streak(days: set[date], today: date) -> int:
    """Consecutive days ending today (or yesterday when today has nothing
    yet). A lapsed streak is 0."""
    cursor = today if today in days else today - timedelta(days=1)
    n = 0
    while cursor in days:
        n, cursor = n + 1, cursor - timedelta(days=1)
    return n


def summary(viewer: Viewer, states: list[CourseState]) -> dict:
    """Counted over everything, not a page. Hidden history still counts."""
    account = viewer.account
    items = list(ContentProgress.objects.filter(account=account).prefetch_related(
        Prefetch("content_item__media", queryset=ContentMedia.objects.select_related("media_asset"))))
    lessons = list(LessonProgress.objects.filter(account=account).select_related("lesson").prefetch_related(
        Prefetch("lesson__media", queryset=LessonMedia.objects.select_related("media_asset"))))
    seconds = 0
    for row, media in [(r, content.primary_media(r.content_item)) for r in items] + \
                      [(r, learning.cover_media(r.lesson)) for r in lessons]:
        length = media.duration_sec if media and media.duration_sec else None
        if row.completed_at and length:
            seconds += length
        else:
            seconds += min(row.position_sec, length) if length else row.position_sec
    today = timezone.localdate()
    days = {timezone.localdate(r.updated_at) for r in items + lessons}
    return dict(
        completed_lessons=sum(1 for r in lessons if r.completed_at),
        completed_items=sum(1 for r in items if r.completed_at),
        completed_courses=sum(1 for s in states if s.status == "COMPLETED"),
        active_courses=sum(1 for s in states if s.status == "IN_PROGRESS"),
        streak_days=streak(days, today),
        total_seconds=seconds,
    )
