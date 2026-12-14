"""
What the editors need besides the plain records: how each course stands, its
lessons in order, who writes for the websites, how many answered an event and
what a campaign has raised.
"""

from collections import defaultdict
from datetime import datetime
from uuid import UUID

from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from ninja import Field, Router, Schema, Status
from ninja.errors import HttpError

from apps.content.models import Campaign, ContentItem, Event, EventRsvp
from apps.learning.models import Course, Lesson, LessonMedia
from apps.payments import services as payments
from apps.people.models import Person
from apps.staff import audit
from apps.staff.permissions import Perm

from .base import require

router = Router(tags=["staff: publishing"])


# --- Courses ------------------------------------------------------------------------------


class CourseSummary(Schema):
    id: UUID
    title: str
    program: str
    type: str
    min_level: str
    status: str
    cover: str | None
    lessons: int
    duration_sec: int
    learners: int = Field(..., description="Students who started at least one lesson.")
    no_video: int
    no_duration: int = Field(..., description="Lessons whose main video has no length yet.")


def _main_videos(lessons: Q) -> dict:
    """Each lesson's main video: English, or else the first language."""
    rows = LessonMedia.objects.filter(lessons).select_related("media_asset")
    found = {}
    for row in sorted(rows, key=lambda m: (m.language != "en", m.language)):
        found.setdefault(row.lesson_id, row.media_asset)
    return found


@router.get("/course-summaries", response=list[CourseSummary], summary="Every course and how it stands")
def course_summaries(request):
    require(request, Perm.LEARNING)
    videos = _main_videos(Q())
    lessons = defaultdict(list)
    for lesson_id, course_id in Lesson.objects.exclude(status=Lesson.Status.ARCHIVED).values_list("id", "course_id"):
        lessons[course_id].append(videos.get(lesson_id))
    courses = (Course.objects.select_related("program", "cover").order_by("position", "title")
               .annotate(learners=Count("lessons__progress__account", distinct=True)))
    return [
        CourseSummary(
            id=c.id, title=c.title, program=c.program.name, type=c.type, min_level=c.min_level, status=c.status,
            cover=c.cover.thumbnail or None if c.cover else None, lessons=len(lessons[c.id]),
            duration_sec=sum(v.duration_sec or 0 for v in lessons[c.id] if v), learners=c.learners,
            no_video=sum(v is None for v in lessons[c.id]),
            no_duration=sum(v is not None and not v.duration_sec for v in lessons[c.id]),
        )
        for c in courses
    ]


class OutlineLesson(Schema):
    id: UUID
    title: str
    status: str
    is_preview: bool
    has_video: bool
    duration_sec: int | None
    thumbnail: str | None
    languages: list[str]
    practices: int
    learners: int


@router.get("/courses/{course_id}/outline", response=list[OutlineLesson], summary="A course's lessons, first to last")
def course_outline(request, course_id: UUID):
    require(request, Perm.LEARNING)
    get_object_or_404(Course, id=course_id)
    videos = _main_videos(Q(lesson__course_id=course_id))
    lessons = (Lesson.objects.filter(course_id=course_id).order_by("position", "id").prefetch_related("media")
               .annotate(n_practices=Count("lesson_practices", distinct=True), n_learners=Count("progress", distinct=True)))
    return [
        OutlineLesson(
            id=x.id, title=x.title, status=x.status, is_preview=x.is_preview, has_video=x.id in videos,
            duration_sec=videos[x.id].duration_sec if x.id in videos else None,
            thumbnail=videos[x.id].thumbnail or None if x.id in videos else None,
            languages=sorted(m.language for m in x.media.all()), practices=x.n_practices, learners=x.n_learners,
        )
        for x in lessons
    ]


class LessonOrderIn(Schema):
    lesson_ids: list[UUID] = Field(..., description="Every lesson of the course, first to last.")


@router.put("/courses/{course_id}/lesson-order", response={204: None}, summary="Put a course's lessons in order")
@transaction.atomic
def order_lessons(request, course_id: UUID, body: LessonOrderIn):
    require(request, Perm.LEARNING)
    course = get_object_or_404(Course.objects.select_for_update(), id=course_id)
    lessons = {x.id: x for x in course.lessons.select_for_update().order_by("position", "id")}
    if len(body.lesson_ids) != len(lessons) or set(body.lesson_ids) != lessons.keys():
        raise HttpError(409, "The lessons changed while you were sorting. Here they are as they stand now; try again.")
    before = [str(i) for i in lessons]
    after = [str(i) for i in body.lesson_ids]
    for position, lesson_id in enumerate(body.lesson_ids, start=1):
        lesson = lessons[lesson_id]
        if lesson.position != position:
            lesson.position = position
            lesson.save(update_fields=["position", "updated_at"])
    if before != after:
        audit.record(request, "course.order_lessons", course, before={"lessons": before}, after={"lessons": after})
    return Status(204, None)


class LessonOption(Schema):
    id: UUID
    title: str
    course: str


@router.get("/lesson-options", response=list[LessonOption], summary="Find a lesson by its name or its course's")
def lesson_options(request, q: str = ""):
    require(request, Perm.LEARNING)
    lessons = Lesson.objects.select_related("course").order_by("course__position", "course__title", "position")
    for word in q.split()[:6]:
        lessons = lessons.filter(Q(title__icontains=word) | Q(course__title__icontains=word))
    return [LessonOption(id=x.id, title=x.title, course=x.course.title) for x in lessons[:30]]


# --- Authors ------------------------------------------------------------------------------


class AuthorIn(Schema):
    name: str = Field(..., min_length=2, max_length=255)
    role: str = Field("", max_length=255, description="As shown beside their name, e.g. Founder.")


class AuthorOut(Schema):
    id: UUID
    name: str
    role: str


# Writers are people, but the website team has no access to People: it sees
# only those who write for the websites, and only their names.
AUTHOR = "author:"


def _authors():
    writes = ContentItem.objects.filter(author__isnull=False).values("author_id")
    return Person.objects.filter(Q(id__in=writes) | Q(legacy_id__startswith="jcf:author:") | Q(legacy_id__startswith=AUTHOR))


def _author_out(p: Person) -> AuthorOut:
    return AuthorOut(id=p.id, name=p.name, role=p.profession)


@router.get("/authors", response=list[AuthorOut], summary="Who writes for the websites")
def authors(request):
    require(request, Perm.CONTENT)
    return sorted((_author_out(p) for p in _authors()), key=lambda a: a.name.lower())


@router.post("/authors", response={201: AuthorOut}, summary="Add someone who writes for the websites")
def add_author(request, body: AuthorIn):
    require(request, Perm.CONTENT)
    name = " ".join(body.name.split())
    if len(name) < 2:
        raise HttpError(422, "Enter the author’s name.")
    if any(p.name.lower() == name.lower() for p in _authors()):
        raise HttpError(409, f"{name} is already an author.")
    with transaction.atomic():
        person = Person(display_name=name, profession=body.role.strip())
        person.legacy_id = f"{AUTHOR}{person.id}"
        person.full_clean()
        person.save()
        audit.record(request, "author.create", person, after=audit.snapshot(person))
    return Status(201, _author_out(person))


# --- Events and campaigns -----------------------------------------------------------------


class EventSummary(Schema):
    id: UUID
    title: str
    status: str
    starts_at: datetime
    ends_at: datetime | None
    location: str
    centre: str | None
    cover: str | None
    capacity: int | None
    going: int
    interested: int


@router.get("/event-summaries", response=list[EventSummary], summary="Every event and how many answered, latest first")
def event_summaries(request):
    require(request, Perm.EVENTS)
    answered = lambda status: Count("rsvps", filter=Q(rsvps__status=status))  # noqa: E731
    events = (Event.objects.select_related("centre", "cover").order_by("-starts_at", "title")
              .annotate(going=answered(EventRsvp.Status.GOING), interested=answered(EventRsvp.Status.INTERESTED)))
    return [
        EventSummary(
            id=e.id, title=e.title, status=e.status, starts_at=e.starts_at, ends_at=e.ends_at, location=e.location,
            centre=e.centre.name if e.centre else None, cover=e.cover.thumbnail or None if e.cover else None,
            capacity=e.capacity, going=e.going, interested=e.interested,
        )
        for e in events
    ]


class CampaignSummary(Schema):
    id: UUID
    title: str
    type: str
    status: str
    cover: str | None
    goal_amount_minor: int
    currency: str
    raised_minor: int = Field(..., description="In the campaign's currency, less refunds.")
    gifts: int
    donors: int = Field(..., description="Each counted once.")


@router.get("/campaign-summaries", response=list[CampaignSummary], summary="Every campaign and what it has raised")
def campaign_summaries(request):
    """In the order the website shows them."""
    require(request, Perm.CAMPAIGNS)
    campaigns = list(Campaign.objects.select_related("cover").order_by("position", "-created_at"))
    totals = payments.campaign_totals(campaigns)
    rows = []
    for c in campaigns:
        raised, gifts, donors = totals.get(c.id, (0, 0, 0))
        rows.append(CampaignSummary(
            id=c.id, title=c.title, type=c.type, status=c.status, cover=c.cover.thumbnail or None if c.cover else None,
            goal_amount_minor=c.goal_amount_minor, currency=c.currency, raised_minor=raised, gifts=gifts, donors=donors,
        ))
    return rows
