"""
Learning (Inner Space): courses, their lessons, the practices taught in them,
and each student's progress.

Lessons belong directly to a course, ordered by `position`; there are no
modules (design doc, section 5.5). Who may watch what is decided only in
apps/learning/services.py.
"""

from django.db import models

from apps.core.models import Model, one_of
from apps.identity.models import Account
from apps.media.models import MediaAsset
from apps.memberships.models import Level, Program


class PublishStatus(models.TextChoices):
    DRAFT = "DRAFT", "Draft"
    PUBLISHED = "PUBLISHED", "Published"
    ARCHIVED = "ARCHIVED", "Archived"


class CourseType(models.TextChoices):
    MAIN = "MAIN", "Main course"
    MINI = "MINI", "Mini course"
    SERIES = "SERIES", "Series"
    PLAYLIST = "PLAYLIST", "Playlist"
    ARCHIVE = "ARCHIVE", "Archive"


class Course(Model):
    Type = CourseType
    Status = PublishStatus

    program = models.ForeignKey(Program, on_delete=models.PROTECT, related_name="courses",
                                help_text="Watching needs a current membership of this program.")
    slug = models.SlugField(max_length=120, unique=True)
    title = models.CharField(max_length=200)
    subtitle = models.CharField(max_length=200, blank=True)
    description = models.TextField(blank=True)
    cover = models.ForeignKey(MediaAsset, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    type = models.CharField(max_length=10, choices=Type.choices)
    min_level = models.CharField(max_length=12, choices=Level.choices, blank=True,
                                 help_text="Empty: any current member of the program.")
    is_sequential = models.BooleanField(default=False,
                                        help_text="Lessons are watched in order; otherwise the newest is listed first.")
    position = models.PositiveIntegerField(default=1000)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    legacy_id = models.CharField(max_length=100, unique=True, null=True, blank=True)

    class Meta:
        db_table = "course"
        ordering = ["position", "title"]
        constraints = [
            one_of("type", CourseType, table="course"),
            one_of("min_level", Level, table="course", blank=True),
            one_of("status", PublishStatus, table="course"),
        ]
        indexes = [models.Index(fields=["status", "position"], name="course_by_status_position")]

    def __str__(self) -> str:
        return self.title


class Lesson(Model):
    Status = PublishStatus

    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name="lessons")
    slug = models.SlugField(max_length=120)
    title = models.CharField(max_length=200)
    summary = models.TextField(blank=True, help_text="One or two lines for cards and lists.")
    notes = models.TextField(blank=True, help_text="Markdown shown under the video.")
    position = models.PositiveIntegerField()
    is_preview = models.BooleanField(default=False, help_text="A free sample anyone can watch.")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    legacy_id = models.CharField(max_length=100, unique=True, null=True, blank=True)

    class Meta:
        db_table = "lesson"
        ordering = ["course", "position"]
        constraints = [
            one_of("status", PublishStatus, table="lesson"),
            models.UniqueConstraint(fields=["course", "slug"], name="lesson_slug_once_per_course"),
        ]
        indexes = [models.Index(fields=["course", "position"], name="lesson_by_course_position")]

    def __str__(self) -> str:
        return self.title


class LessonMedia(Model):
    """A lesson's video, one row per language."""

    lesson = models.ForeignKey(Lesson, on_delete=models.CASCADE, related_name="media")
    media_asset = models.ForeignKey(MediaAsset, on_delete=models.PROTECT, related_name="+")
    language = models.CharField(max_length=10, default="en", help_text="ISO 639-1 code, e.g. en, tw.")

    class Meta:
        db_table = "lesson_media"
        constraints = [models.UniqueConstraint(fields=["lesson", "language"], name="lesson_media_once_per_language")]


class Practice(Model):
    Status = PublishStatus

    slug = models.SlugField(max_length=120, unique=True)
    title = models.CharField(max_length=200)
    summary = models.TextField(blank=True)
    instructions = models.TextField(blank=True, help_text="Markdown. Needed before publishing.")
    media_asset = models.ForeignKey(MediaAsset, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    legacy_id = models.CharField(max_length=100, unique=True, null=True, blank=True)

    class Meta:
        db_table = "practice"
        constraints = [one_of("status", PublishStatus, table="practice")]

    def __str__(self) -> str:
        return self.title


class LessonPractice(Model):
    """A practice taught in a lesson, and where in the video it starts."""

    lesson = models.ForeignKey(Lesson, on_delete=models.CASCADE, related_name="lesson_practices")
    practice = models.ForeignKey(Practice, on_delete=models.CASCADE, related_name="lesson_practices")
    starts_at_sec = models.PositiveIntegerField(null=True, blank=True)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "lesson_practice"
        ordering = ["position"]
        constraints = [models.UniqueConstraint(fields=["lesson", "practice"], name="lesson_practice_once")]


class LessonProgress(Model):
    """How far someone has watched a lesson. Lessons with progress are archived,
    never deleted, so the lesson is protected."""

    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="lesson_progress")
    lesson = models.ForeignKey(Lesson, on_delete=models.PROTECT, related_name="progress")
    position_sec = models.PositiveIntegerField(default=0)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "lesson_progress"
        constraints = [models.UniqueConstraint(fields=["account", "lesson"], name="lesson_progress_once")]
        indexes = [models.Index(fields=["account", "-updated_at"], name="lesson_progress_recent")]
