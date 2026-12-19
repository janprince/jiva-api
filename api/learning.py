"""
Inner Space courses and lessons.

Anyone may browse published course outlines and watch free preview lessons;
signing in (and a current membership) unlocks the rest. Locked lessons are
listed without their playable ids (see apps/learning/services.py).
"""

from datetime import datetime
from uuid import UUID

from django.shortcuts import get_object_or_404
from ninja import Field, Router, Schema, Status
from ninja.errors import HttpError

from apps.learning import services
from apps.learning.models import Course, Lesson
from apps.learning.services import LessonLocked, Viewer
from apps.media.files import file_url
from apps.memberships import access_requests
from apps.memberships.access_requests import AccessRequestRefused
from apps.memberships.models import AccessRequest, Program

from .security import bearer_auth, optional_bearer_auth, signed_in_account

router = Router(tags=["learning"], auth=optional_bearer_auth)


def _viewer(request) -> Viewer:
    return Viewer.of(signed_in_account(request))


# --- Schemas -------------------------------------------------------------------


class CourseOut(Schema):
    id: UUID
    slug: str
    title: str
    subtitle: str
    description: str
    type: str
    program: str
    min_level: str | None
    is_sequential: bool
    cover_image: str | None
    lesson_count: int
    completed_count: int
    locked: bool


class LessonRowOut(Schema):
    """A lesson in a course outline. Never carries a playable id."""

    id: UUID
    slug: str
    title: str
    summary: str
    position: int
    is_preview: bool
    locked: bool
    thumbnail: str | None
    duration_sec: int | None
    kind: str | None = Field(description="VIDEO or AUDIO; None for a lesson with no media (read only).")
    position_sec: int
    completed: bool


class CourseDetailOut(CourseOut):
    lessons: list[LessonRowOut]


class PlayableOut(Schema):
    language: str
    kind: str
    provider: str
    provider_id: str
    url: str | None = Field(description="A link to play a file kept in our storage (R2); None for YouTube and Vimeo.")
    duration_sec: int | None
    thumbnail: str | None


class PracticeOut(Schema):
    slug: str
    title: str
    summary: str
    instructions: str
    starts_at_sec: int | None
    media: PlayableOut | None


class ProgressOut(Schema):
    lesson_id: UUID
    position_sec: int
    completed_at: datetime | None


class CourseRefOut(Schema):
    slug: str
    title: str


class LessonDetailOut(Schema):
    id: UUID
    slug: str
    title: str
    summary: str
    notes: str
    is_preview: bool
    course: CourseRefOut
    media: list[PlayableOut]
    practices: list[PracticeOut]
    progress: ProgressOut | None
    previous_lesson: str | None = Field(description="Slug of the lesson before this one in the course's order.")
    next_lesson: str | None = Field(description="Slug of the lesson after this one in the course's order.")


class ProgressIn(Schema):
    position_sec: int = Field(ge=0)
    completed: bool = False


class ContinueOut(Schema):
    course: CourseRefOut
    lesson: LessonRowOut


# --- Helpers -------------------------------------------------------------------


def _course_out(course: Course, *, locked: bool, completed: int, **extra) -> dict:
    return dict(
        id=course.id, slug=course.slug, title=course.title, subtitle=course.subtitle,
        description=course.description, type=course.type, program=course.program.code,
        min_level=course.min_level or None, is_sequential=course.is_sequential,
        cover_image=(course.cover.thumbnail or None) if course.cover else None,
        lesson_count=course.lesson_count, completed_count=completed, locked=locked, **extra,
    )


def _lesson_row(lesson: Lesson, *, locked: bool, progress) -> LessonRowOut:
    cover = services.cover_media(lesson)
    return LessonRowOut(
        id=lesson.id, slug=lesson.slug, title=lesson.title, summary=lesson.summary,
        position=lesson.position, is_preview=lesson.is_preview, locked=locked,
        thumbnail=(cover.thumbnail or None) if cover else None,
        duration_sec=cover.duration_sec if cover else None,
        kind=cover.kind if cover else None,
        position_sec=progress.position_sec if progress else 0,
        completed=bool(progress and progress.completed_at),
    )


def _playable(language: str, asset) -> PlayableOut:
    return PlayableOut(
        language=language, kind=asset.kind, provider=asset.provider, provider_id=asset.provider_id,
        url=file_url(asset), duration_sec=asset.duration_sec, thumbnail=asset.thumbnail or None,
    )


def _published_course(slug: str) -> Course:
    return get_object_or_404(services.published_courses(), slug=slug)


# --- Endpoints -----------------------------------------------------------------


@router.get("/courses", response=list[CourseOut], summary="Published courses")
def list_courses(request):
    viewer = _viewer(request)
    courses = list(services.published_courses())
    completed = services.completed_counts(viewer, courses)
    return [
        _course_out(c, locked=viewer.course_locked(c), completed=completed.get(c.id, 0))
        for c in courses
    ]


@router.get("/courses/{slug}", response=CourseDetailOut, summary="A course and its lessons")
def get_course(request, slug: str):
    viewer = _viewer(request)
    course = _published_course(slug)
    locked = viewer.course_locked(course)
    lessons = list(services.lessons_in_order(course))
    progress = services.progress_by_lesson(viewer, lessons)
    rows = [
        _lesson_row(lesson, locked=viewer.lesson_locked(lesson, course_locked=locked), progress=progress.get(lesson.id))
        for lesson in lessons
    ]
    completed = sum(1 for r in rows if r.completed)
    return _course_out(course, locked=locked, completed=completed, lessons=rows)


@router.get(
    "/courses/{slug}/lessons/{lesson_slug}",
    response=LessonDetailOut,
    summary="A lesson to watch",
    description="403 when the lesson is locked for the viewer; the course outline still lists it.",
)
def get_lesson(request, slug: str, lesson_slug: str):
    viewer = _viewer(request)
    course = _published_course(slug)
    lesson = services.published_lesson(course, lesson_slug)
    if lesson is None:
        raise HttpError(404, "Not found")
    try:
        media = services.playable_media(viewer, lesson)
    except LessonLocked:
        raise HttpError(403, "This lesson is for Inner Space members at the course's level.") from None

    order = list(services.lessons_in_order(course).values_list("slug", flat=True))
    i = order.index(lesson.slug)
    progress = services.progress_by_lesson(viewer, [lesson]).get(lesson.id)
    return LessonDetailOut(
        id=lesson.id, slug=lesson.slug, title=lesson.title, summary=lesson.summary,
        notes=lesson.notes, is_preview=lesson.is_preview,
        course=CourseRefOut(slug=course.slug, title=course.title),
        media=[_playable(m.language, m.media_asset) for m in media],
        practices=[
            PracticeOut(
                slug=lp.practice.slug, title=lp.practice.title, summary=lp.practice.summary,
                instructions=lp.practice.instructions, starts_at_sec=lp.starts_at_sec,
                media=_playable(lp.practice.media_asset.language, lp.practice.media_asset)
                if lp.practice.media_asset else None,
            )
            for lp in lesson.lesson_practices.all()
        ],
        progress=ProgressOut(lesson_id=lesson.id, position_sec=progress.position_sec,
                             completed_at=progress.completed_at) if progress else None,
        previous_lesson=order[i - 1] if i > 0 else None,
        next_lesson=order[i + 1] if i + 1 < len(order) else None,
    )


@router.put("/lessons/{lesson_id}/progress", response=ProgressOut, auth=bearer_auth, summary="Save watch progress")
def save_progress(request, lesson_id: UUID, body: ProgressIn):
    """Send on pause and every 30–60 seconds while playing, not on every tick.
    `completed: true` marks the lesson finished; that stays set."""
    viewer = _viewer(request)
    lesson = get_object_or_404(
        Lesson.objects.select_related("course__program"),
        id=lesson_id, status=Lesson.Status.PUBLISHED, course__status=Course.Status.PUBLISHED,
    )
    try:
        p = services.save_progress(viewer, lesson, position_sec=body.position_sec, completed=body.completed)
    except LessonLocked:
        raise HttpError(403, "This lesson is for Inner Space members at the course's level.") from None
    return ProgressOut(lesson_id=lesson.id, position_sec=p.position_sec, completed_at=p.completed_at)


@router.get("/me/continue", response=list[ContinueOut], auth=bearer_auth, summary="Continue watching")
def continue_watching(request):
    """Lessons the viewer started and has not finished, most recent first."""
    viewer = _viewer(request)
    out = []
    for p in services.continue_watching(viewer.account):
        lesson = p.lesson
        out.append(ContinueOut(
            course=CourseRefOut(slug=lesson.course.slug, title=lesson.course.title),
            lesson=_lesson_row(lesson, locked=viewer.lesson_locked(lesson), progress=p),
        ))
    return out


# --- Asking for a higher level --------------------------------------------------------


class AccessRequestIn(Schema):
    course: str | None = Field(None, description="The locked course's slug; asks for its level.")
    program: str = Field("INNER_SPACE", description="Used with `level` when no course is given.")
    level: str | None = Field(None, description="BEGINNER, INTERMEDIATE or ADVANCED, when no course is given.")
    message: str = Field("", max_length=2000)


class AccessRequestOut(Schema):
    id: UUID
    program: str
    requested_level: str
    current_level: str
    course: str | None
    status: str
    decision_note: str
    created_at: datetime
    decided_at: datetime | None


def _access_request_out(r) -> AccessRequestOut:
    return AccessRequestOut(id=r.id, program=r.program.code, requested_level=r.requested_level,
                            current_level=r.current_level, course=r.course.slug if r.course else None,
                            status=r.status, decision_note=r.decision_note, created_at=r.created_at,
                            decided_at=r.decided_at)


@router.post("/access-requests", response={201: AccessRequestOut, 200: AccessRequestOut}, auth=bearer_auth,
             summary="Ask for a higher level")
def ask_for_access(request, body: AccessRequestIn):
    """From a locked course (pass its slug). Staff decide; the student gets an
    email either way. A request already waiting is returned (200)."""
    person = signed_in_account(request).person
    if body.course:
        course = _published_course(body.course)
        if not course.min_level:
            raise HttpError(409, "This course opens with membership, not a level.")
        program, level = course.program, course.min_level
    else:
        course, program, level = None, get_object_or_404(Program, code=body.program), body.level or ""
    try:
        req, created = access_requests.ask(person, program=program, level=level, course=course, message=body.message)
    except AccessRequestRefused as e:
        raise HttpError(409, str(e)) from None
    return Status(201 if created else 200, _access_request_out(req))


@router.get("/access-requests", response=list[AccessRequestOut], auth=bearer_auth, summary="My access requests")
def my_access_requests(request):
    return [_access_request_out(r) for r in AccessRequest.objects.filter(person=signed_in_account(request).person)
            .select_related("program", "course")]
