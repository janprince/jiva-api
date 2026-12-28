"""
Learning (Inner Space): courses, their lessons, the practices taught in them,
and each student's progress.

Lessons belong directly to a course, ordered by `position`; there are no
modules (design doc, section 5.5). Who may watch what is decided only in
apps/learning/services.py.
"""

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q

from apps.core.models import Model, PublishStatus, one_of
from apps.identity.models import Account
from apps.media.models import MediaAsset
from apps.memberships.models import Level, Program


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


class PracticeCategory(models.TextChoices):
    MEDITATION = "MEDITATION", "Meditation"
    BREATH = "BREATH", "Breath"
    BODY = "BODY", "Body"
    SLEEP = "SLEEP", "Sleep"


class PracticeAudience(models.TextChoices):
    PUBLIC = "PUBLIC", "Everyone (a free practice)"
    SIGNED_IN = "SIGNED_IN", "Anyone signed in"
    PROGRAM_MEMBERS = "PROGRAM_MEMBERS", "Current members of a program"


def validate_steps(value) -> None:
    """"How it unfolds": a list of {"title", "detail"?, "start_seconds"?}.
    `start_seconds` is where the step begins in the guided audio; when given,
    each step starts after the one before."""
    if not isinstance(value, list):
        raise ValidationError("Steps must be a list.")
    last = -1
    for n, step in enumerate(value, 1):
        if not isinstance(step, dict):
            raise ValidationError(f"Step {n} must be an object.")
        extra = set(step) - {"title", "detail", "start_seconds"}
        if extra:
            raise ValidationError(f"Step {n} has unknown keys: {', '.join(sorted(extra))}.")
        if not isinstance(step.get("title"), str) or not step["title"].strip():
            raise ValidationError(f"Step {n} needs a title.")
        if not isinstance(step.get("detail", ""), str):
            raise ValidationError(f"Step {n}: the detail must be text.")
        start = step.get("start_seconds")
        if start is not None:
            if not isinstance(start, int) or isinstance(start, bool) or start < 0:
                raise ValidationError(f"Step {n}: the start must be whole seconds, 0 or more.")
            if start <= last:
                raise ValidationError(f"Step {n} must start after step {n - 1}.")
            last = start


def validate_languages(value) -> None:
    if not isinstance(value, list) or not all(isinstance(c, str) and 2 <= len(c) <= 10 for c in value):
        raise ValidationError('Languages are a list of ISO 639-1 codes, e.g. ["en", "tw"].')


class Practice(Model):
    """A guided practice in the library. Who may open it is `audience`
    (with `program` and `min_level` for members of a program); a practice the
    viewer may not open is listed as locked and never carries its audio
    (apps/learning/practice.py)."""

    Status = PublishStatus
    Category = PracticeCategory
    Audience = PracticeAudience

    slug = models.SlugField(max_length=120, unique=True)
    title = models.CharField(max_length=200)
    summary = models.TextField(blank=True)
    instructions = models.TextField(blank=True, help_text="Markdown. Needed before publishing.")
    media_asset = models.ForeignKey(MediaAsset, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                                    help_text="The guided audio (or video).")
    cover = models.ForeignKey(MediaAsset, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                              help_text="Artwork for the practice cards (an image; square works best).")
    category = models.CharField(max_length=10, choices=Category.choices, default=Category.MEDITATION)
    minutes = models.PositiveSmallIntegerField(default=10, validators=[MinValueValidator(1), MaxValueValidator(600)])
    guide = models.CharField(max_length=120, blank=True, help_text='Who guides it, e.g. "Dr. Baffour Jan".')
    languages = models.JSONField(default=list, blank=True, validators=[validate_languages],
                                 help_text='The languages of the guidance, e.g. ["en", "tw"].')
    steps = models.JSONField(default=list, blank=True, validators=[validate_steps],
                             help_text='"How it unfolds": [{"title", "detail", "start_seconds"}].')
    audience = models.CharField(max_length=15, choices=Audience.choices, default=Audience.SIGNED_IN)
    program = models.ForeignKey(Program, on_delete=models.PROTECT, null=True, blank=True, related_name="+",
                                help_text="For members of a program only.")
    min_level = models.CharField(max_length=12, choices=Level.choices, blank=True,
                                 help_text="Members of the program at this level or above; empty: any level.")
    position = models.PositiveIntegerField(default=1000)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    legacy_id = models.CharField(max_length=100, unique=True, null=True, blank=True)

    class Meta:
        db_table = "practice"
        ordering = ["position", "title"]
        constraints = [
            one_of("status", PublishStatus, table="practice"),
            one_of("category", PracticeCategory, table="practice"),
            one_of("audience", PracticeAudience, table="practice"),
            one_of("min_level", Level, table="practice", blank=True),
            models.CheckConstraint(
                condition=Q(audience=PracticeAudience.PROGRAM_MEMBERS, program__isnull=False)
                | (~Q(audience=PracticeAudience.PROGRAM_MEMBERS) & Q(program__isnull=True, min_level="")),
                name="practice_program_only_for_members",
            ),
        ]

    def __str__(self) -> str:
        return self.title

    def clean(self):
        super().clean()
        if self.audience == PracticeAudience.PROGRAM_MEMBERS and self.program_id is None:
            raise ValidationError({"program": "Choose the program whose members may open it."})
        if self.audience != PracticeAudience.PROGRAM_MEMBERS and (self.program_id or self.min_level):
            raise ValidationError({"audience": "A program or level is only for a members' practice."})
        if self.min_level and self.program_id and not self.program.has_levels:
            raise ValidationError({"min_level": f"{self.program} has no levels."})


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


# --- Practice tracking ------------------------------------------------------------


class PracticeLogKind(models.TextChoices):
    GUIDED = "GUIDED", "Guided session"
    TIMER = "TIMER", "Timer"
    LOGGED = "LOGGED", "Logged by hand"


class PracticeMood(models.TextChoices):
    RESTLESS = "RESTLESS", "Restless"
    TIRED = "TIRED", "Tired"
    STEADY = "STEADY", "Steady"
    CALM = "CALM", "Calm"
    CLEAR = "CLEAR", "Clear"


class PracticeLog(Model):
    """One practice session on a day. A guided session has its practice; a
    timer sitting or a hand log may have none. The mood and note are the
    person's own: never shown to anyone else, staff included."""

    Kind = PracticeLogKind
    Mood = PracticeMood

    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="practice_logs")
    practice = models.ForeignKey(Practice, on_delete=models.SET_NULL, null=True, blank=True, related_name="logs")
    kind = models.CharField(max_length=6, choices=Kind.choices)
    date = models.DateField(help_text="The day it counts for.")
    started_at = models.DateTimeField(null=True, blank=True)
    minutes = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(600)])
    mood = models.CharField(max_length=8, choices=Mood.choices, blank=True)
    note = models.TextField(blank=True, max_length=1000)

    class Meta:
        db_table = "practice_log"
        ordering = ["-date", "-created_at"]
        constraints = [
            one_of("kind", PracticeLogKind, table="practice_log"),
            one_of("mood", PracticeMood, table="practice_log", blank=True),
            models.CheckConstraint(condition=Q(minutes__gte=1), name="practice_log_has_minutes"),
        ]
        indexes = [models.Index(fields=["account", "date"], name="practice_log_by_day")]


class PracticePreference(Model):
    """Practice settings kept on the server so they follow the person to a
    new phone. Reminders stay on the device."""

    DEFAULT_WEEKLY_GOAL = 5

    account = models.OneToOneField(Account, on_delete=models.CASCADE, related_name="practice_preference")
    weekly_goal = models.PositiveSmallIntegerField(default=DEFAULT_WEEKLY_GOAL,
                                                   validators=[MinValueValidator(1), MaxValueValidator(7)],
                                                   help_text="Days a week they aim to practise (1–7).")

    class Meta:
        db_table = "practice_preference"
        constraints = [
            models.CheckConstraint(condition=Q(weekly_goal__gte=1, weekly_goal__lte=7),
                                   name="practice_preference_goal_in_range"),
        ]
