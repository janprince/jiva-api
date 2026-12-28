"""
Certificates of completion (the app's 6.19–6.22, D-168–D-170, D-192).

One per person and course when they finish every lesson of a published
course (issued when their certificates are read: `services.sync`), and one
per person and Inner Space level, which staff issue. Never twice for the
same course or level.

The holder's name and the title are kept as they were when issued, so a
later rename does not change a certificate already printed. Staff can
revoke one (and restore it); a revoked certificate stays visible to its
holder, marked revoked, and the public check says so.
"""

from django.db import models
from django.db.models import Q

from apps.core.models import Model, one_of


class CertificateKind(models.TextChoices):
    COURSE = "COURSE", "Course"
    LEVEL = "LEVEL", "Inner Space level"


class Certificate(Model):
    Kind = CertificateKind

    code = models.CharField(max_length=24, unique=True, help_text="JCF-C-YYYY-NNNN")
    year = models.PositiveSmallIntegerField()
    number = models.PositiveIntegerField()
    person = models.ForeignKey("people.Person", on_delete=models.PROTECT, related_name="certificates")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    course = models.ForeignKey("learning.Course", on_delete=models.SET_NULL, null=True, blank=True,
                               related_name="certificates")
    level = models.CharField(max_length=12, blank=True, help_text="BEGINNER, INTERMEDIATE or ADVANCED.")
    title = models.CharField(max_length=255, help_text='As printed: "Level 1 · Beginner" or the course title.')
    context_title = models.CharField(max_length=255, blank=True, help_text='e.g. "Inner Space Programme".')
    holder_name = models.CharField(max_length=255, help_text="Their name when it was issued.")
    issued_at = models.DateTimeField()
    issued_by = models.ForeignKey("identity.Account", on_delete=models.SET_NULL, null=True, blank=True,
                                  related_name="+", help_text="Empty when issued on finishing a course.")
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_reason = models.CharField(max_length=255, blank=True)

    class Meta:
        db_table = "certificate"
        constraints = [
            one_of("kind", CertificateKind, table="certificate"),
            models.UniqueConstraint(fields=["year", "number"], name="certificate_number_once"),
            models.UniqueConstraint(fields=["person", "course"], condition=Q(kind="COURSE"),
                                    name="certificate_once_per_course"),
            models.UniqueConstraint(fields=["person", "level"], condition=Q(kind="LEVEL"),
                                    name="certificate_once_per_level"),
            models.CheckConstraint(condition=~Q(kind="LEVEL") | ~Q(level=""), name="certificate_level_named"),
        ]

    def __str__(self) -> str:
        return f"{self.code} · {self.holder_name} · {self.title}"

    @property
    def is_revoked(self) -> bool:
        return self.revoked_at is not None


class CertificateCounter(Model):
    """The last number used in a year; taken with an UPDATE inside the
    issuing transaction so two never share one."""

    year = models.PositiveSmallIntegerField(unique=True)
    last = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "certificate_counter"
