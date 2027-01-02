"""
/v1/me/learning: someone's learning across teachings and course lessons
(continue, courses in progress, what is next, history and a summary). Rows
never carry bodies or playable ids; opening one goes through the item or
lesson endpoints, which check access.
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from django.shortcuts import get_object_or_404
from ninja import Field, Query, Router, Schema, Status

from apps.content import history
from apps.content.history import ITEM, CourseState, Entry
from apps.content.models import ContentItem
from apps.learning.models import Lesson
from apps.learning.services import Viewer

from .security import bearer_auth, signed_in_account

router = Router(tags=["my learning"], auth=bearer_auth)


def _viewer(request) -> Viewer:
    return Viewer.of(signed_in_account(request))


def _image(asset) -> str | None:
    return (asset.thumbnail or None) if asset else None


class ProgressCourseRefOut(Schema):
    slug: str
    title: str


class ProgressEntryOut(Schema):
    """A teaching or course lesson with the viewer's progress. Never carries
    a body or a playable id."""

    kind: str = Field(description="ITEM (a teaching: open /v1/content/channels/{channel}/items/{slug}) or LESSON "
                                  "(open /v1/learning/courses/{course.slug}/lessons/{slug}).")
    id: UUID
    slug: str
    title: str
    summary: str
    channel: str | None = Field(description="Items only.")
    course: ProgressCourseRefOut | None = Field(description="Lessons only.")
    media_kind: str | None = Field(description="VIDEO or AUDIO; null when it is text only.")
    thumbnail: str | None
    duration_sec: int | None
    position_sec: int
    completed: bool
    locked: bool
    last_viewed_at: datetime | None


class ProgressCourseProgressOut(Schema):
    id: UUID
    slug: str
    title: str
    subtitle: str
    cover_image: str | None
    lesson_count: int
    completed_count: int
    status: str = Field(description="NOT_STARTED, IN_PROGRESS or COMPLETED.")
    locked: bool
    current_lesson: ProgressEntryOut | None = Field(description="The first lesson not finished, in the course's order.")
    last_viewed_at: datetime | None


class CourseCardOut(Schema):
    id: UUID
    slug: str
    title: str
    subtitle: str
    cover_image: str | None
    lesson_count: int
    locked: bool


class ProgressSummaryOut(Schema):
    completed_lessons: int
    completed_items: int
    completed_courses: int
    active_courses: int
    streak_days: int = Field(description="Days in a row with learning, up to today (or yesterday).")
    total_seconds: int = Field(description="Time watched or listened, all told.")


class ProgressHubOut(Schema):
    summary: ProgressSummaryOut
    resume: ProgressEntryOut | None = Field(description="The one thing to open now.")
    in_progress: list[ProgressEntryOut] = Field(description="Started and unfinished, newest first; both kinds.")
    courses: list[ProgressCourseProgressOut] = Field(description="Courses with progress, most recent first.")
    up_next: list[ProgressEntryOut] = Field(description="Unfinished lessons of those courses, in order.")
    recommended: list[CourseCardOut] = Field(description="Published courses not started yet.")


class ProgressHistoryOut(Schema):
    items: list[ProgressEntryOut]
    next_offset: int | None


class ClearedOut(Schema):
    hidden: int


def _entry(e: Entry) -> ProgressEntryOut:
    media = e.media
    obj = e.obj
    is_item = e.kind == ITEM
    cover = obj.cover if is_item else None
    return ProgressEntryOut(
        kind=e.kind, id=obj.id, slug=obj.slug, title=obj.title, summary=obj.summary,
        channel=obj.channel.code if is_item else None,
        course=None if is_item else ProgressCourseRefOut(slug=obj.course.slug, title=obj.course.title),
        media_kind=media.kind if media else None,
        thumbnail=_image(media) or _image(cover),
        duration_sec=media.duration_sec if media else None,
        position_sec=e.position_sec, completed=e.completed, locked=e.locked, last_viewed_at=e.last_viewed_at,
    )


def _course(s: CourseState) -> ProgressCourseProgressOut:
    c, current = s.course, s.current
    return ProgressCourseProgressOut(
        id=c.id, slug=c.slug, title=c.title, subtitle=c.subtitle, cover_image=_image(c.cover),
        lesson_count=len(s.lessons), completed_count=s.completed_count, status=s.status, locked=s.locked,
        current_lesson=_entry(current) if current else None, last_viewed_at=s.last_viewed_at,
    )


def _kind_of(e: Entry) -> str:
    media = e.media
    return media.kind if media else "WRITTEN"


class HubFilters(Schema):
    status: Literal["NOT_STARTED", "IN_PROGRESS", "COMPLETED"] | None = Field(
        None, description="Only courses in this state.")
    kind: Literal["VIDEO", "AUDIO", "WRITTEN"] | None = Field(None, description="Only lessons of this kind in up_next.")


@router.get("", response=ProgressHubOut, summary="My learning: continue, courses, what is next, a summary")
def hub(request, filters: Query[HubFilters]):
    viewer = _viewer(request)
    states = history.active_courses(viewer)
    started = history.in_progress(viewer)
    shown = [s for s in states if filters.status is None or s.status == filters.status]
    next_up = history.up_next(states)
    if filters.kind:
        next_up = [e for e in next_up if _kind_of(e) == filters.kind]
    resume = history.resume(states, started)
    recommended = history.recommended_courses(viewer, states)
    return ProgressHubOut(
        summary=ProgressSummaryOut(**history.summary(viewer, states)),
        resume=_entry(resume) if resume else None,
        in_progress=[_entry(e) for e in started],
        courses=[_course(s) for s in shown],
        up_next=[_entry(e) for e in next_up],
        recommended=[
            CourseCardOut(id=c.id, slug=c.slug, title=c.title, subtitle=c.subtitle, cover_image=_image(c.cover),
                          lesson_count=c.lesson_count, locked=viewer.course_locked(c))
            for c in recommended
        ],
    )


@router.get("/history", response=ProgressHistoryOut, summary="Viewing and listening history, newest first")
def my_history(request, offset: int = Query(0, ge=0), limit: int = Query(30, ge=1, le=100)):
    """Teachings and lessons played, newest first. One taken out (or a
    cleared history) stays out until played again; progress is kept."""
    viewer = _viewer(request)
    rows, next_offset = history.history(viewer, offset=offset, limit=limit)
    return ProgressHistoryOut(items=[_entry(e) for e in rows], next_offset=next_offset)


@router.delete("/history/items/{item_id}", response={204: None}, summary="Take a teaching out of history")
def hide_item(request, item_id: UUID):
    history.hide(_viewer(request), item=get_object_or_404(ContentItem, id=item_id))
    return Status(204, None)


@router.delete("/history/lessons/{lesson_id}", response={204: None}, summary="Take a lesson out of history")
def hide_lesson(request, lesson_id: UUID):
    history.hide(_viewer(request), lesson=get_object_or_404(Lesson, id=lesson_id))
    return Status(204, None)


@router.post("/history/clear", response=ClearedOut, summary="Clear history")
def clear_history(request):
    """Hides everything; progress and completion are kept."""
    return ClearedOut(hidden=history.clear(_viewer(request)))

