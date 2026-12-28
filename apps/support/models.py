"""
Help and data rights for the app (its Settings, Help and Privacy screens):

- `support_settings`: one row with how to reach the office and the links the
  About screen shows; staff edit it.
- `faq_entry`: the help centre's questions, per language; staff edit them.
- `problem_report`: "Report a problem", guests included; a staff inbox.
- `privacy_request`: "Download my data" and "Delete my account"; the person
  can cancel a deletion during its grace period, the office does the rest.
- `legal_document`: the Terms of Use and Privacy Policy, per language and
  version; staff publish them.
"""

from datetime import time, timedelta

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q

from apps.core.models import Model, PublishStatus, one_of

REQUEST_DAYS = 30  # the office answers a data request within this
DELETION_GRACE_DAYS = 7  # the person may cancel a deletion until then; the office waits for it


class SupportSettings(Model):
    """How to reach the office and what About shows. A blank channel is
    hidden in the app."""

    whatsapp = models.CharField(max_length=20, blank=True, help_text="International form, e.g. +233201234567.")
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=20, blank=True, help_text="e.g. +233302123456")
    office_days = models.CharField(max_length=20, default="1,2,3,4,5",
                                   help_text="ISO weekday numbers (1 = Monday), e.g. 1,2,3,4,5.")
    office_opens = models.TimeField(default=time(9, 0))
    office_closes = models.TimeField(default=time(17, 0))
    website = models.URLField(blank=True)
    story_url = models.URLField(blank=True, help_text='The "Our story" page.')
    social = models.JSONField(default=list, blank=True, help_text='A list of {"name": "...", "url": "..."}.')

    class Meta:
        db_table = "support_settings"

    @classmethod
    def load(cls) -> "SupportSettings":
        row = cls.objects.order_by("created_at").first()
        return row or cls.objects.create()

    def clean(self):
        if self.office_closes <= self.office_opens:
            raise ValidationError({"office_closes": "Closing comes after opening."})
        if not isinstance(self.social, list) or any(
                not isinstance(i, dict) or not i.get("name") or not i.get("url") for i in self.social):
            raise ValidationError({"social": 'Give a list of {"name": "...", "url": "..."}.'})

    def weekdays(self) -> list[int]:
        return sorted({int(p) for p in self.office_days.split(",") if p.strip().isdigit() and 1 <= int(p) <= 7})


class FaqCategory(models.TextChoices):
    ACCOUNT = "ACCOUNT", "Account & sign-in"
    PAYMENTS = "PAYMENTS", "Payments & giving"
    PRACTICE = "PRACTICE", "Practice"
    LEARNING = "LEARNING", "Learning"
    PROGRAMMES = "PROGRAMMES", "Programmes"
    APP = "APP", "Using the app"


class FaqEntry(Model):
    """A question and its answer in one language (plain text). The app
    falls back to English when a language has none published."""

    Category = FaqCategory
    Status = PublishStatus

    category = models.CharField(max_length=12, choices=Category.choices)
    question = models.CharField(max_length=300)
    answer = models.TextField()
    language = models.CharField(max_length=10, default="en", help_text="ISO 639-1 code, e.g. en, fr.")
    position = models.PositiveIntegerField(default=1000)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    helpful_yes = models.PositiveIntegerField(default=0)
    helpful_no = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "faq_entry"
        constraints = [one_of("category", FaqCategory, table="faq_entry"),
                       one_of("status", PublishStatus, table="faq_entry")]
        indexes = [models.Index(fields=["language", "status"], name="faq_entry_shown")]

    def __str__(self) -> str:
        return self.question


class ProblemCategory(models.TextChoices):
    BROKEN = "BROKEN", "Something is broken"
    PAYMENT = "PAYMENT", "Payment problem"
    CONTENT = "CONTENT", "Content problem"
    OTHER = "OTHER", "Something else"


class ProblemStatus(models.TextChoices):
    OPEN = "OPEN", "Open"
    IN_PROGRESS = "IN_PROGRESS", "In progress"
    RESOLVED = "RESOLVED", "Resolved"
    CLOSED = "CLOSED", "Closed"


class ProblemReport(Model):
    """"Report a problem". Guests may report, so the person is optional.
    Device details are kept only when the sender chose to include them; the
    screenshot is a key in private storage."""

    Category = ProblemCategory
    Status = ProblemStatus

    person = models.ForeignKey("people.Person", on_delete=models.SET_NULL, null=True, blank=True,
                               related_name="problem_reports")
    reference = models.CharField(max_length=20, unique=True, help_text="JCF-PR-000001")
    category = models.CharField(max_length=10, choices=Category.choices)
    details = models.TextField(max_length=1000)
    app_version = models.CharField(max_length=64, blank=True)
    platform = models.CharField(max_length=64, blank=True)
    os_version = models.CharField(max_length=64, blank=True)
    device_model = models.CharField(max_length=120, blank=True)
    locale = models.CharField(max_length=64, blank=True)
    screen = models.CharField(max_length=120, blank=True)
    screenshot = models.CharField(max_length=500, blank=True, help_text="Storage key in the private bucket.")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.OPEN)
    reply = models.TextField(blank=True, help_text="The office's answer; the sender sees it.")
    replied_by = models.ForeignKey("identity.Account", on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name="+")
    replied_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "problem_report"
        constraints = [one_of("category", ProblemCategory, table="problem_report"),
                       one_of("status", ProblemStatus, table="problem_report")]
        indexes = [models.Index(fields=["status", "created_at"], name="problem_report_queue")]


class PrivacyKind(models.TextChoices):
    EXPORT = "EXPORT", "Download my data"
    DELETION = "DELETION", "Delete my account"


class PrivacyStatus(models.TextChoices):
    PENDING = "PENDING", "Waiting"
    IN_PROGRESS = "IN_PROGRESS", "In progress"
    COMPLETED = "COMPLETED", "Completed"
    DECLINED = "DECLINED", "Declined"
    CANCELLED = "CANCELLED", "Cancelled"


OPEN_PRIVACY = (PrivacyStatus.PENDING, PrivacyStatus.IN_PROGRESS)


class PrivacyRequest(Model):
    """A data-rights request (apps/support/privacy.py). One open request of
    each kind per person."""

    Kind = PrivacyKind
    Status = PrivacyStatus

    person = models.ForeignKey("people.Person", on_delete=models.CASCADE, related_name="privacy_requests")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    reason = models.CharField(max_length=500, blank=True, help_text="Why they are leaving, if they said.")
    staff_note = models.TextField(blank=True, help_text="Why it was declined (they see it), or what was done.")
    handled_by = models.ForeignKey("identity.Account", on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name="+")
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "privacy_request"
        constraints = [
            one_of("kind", PrivacyKind, table="privacy_request"),
            one_of("status", PrivacyStatus, table="privacy_request"),
            models.UniqueConstraint(fields=["person", "kind"], condition=Q(status__in=OPEN_PRIVACY),
                                    name="privacy_request_one_open"),
        ]
        indexes = [models.Index(fields=["status", "created_at"], name="privacy_request_queue")]

    @property
    def due_by(self):
        return self.created_at + timedelta(days=REQUEST_DAYS)

    @property
    def grace_ends_at(self):
        """Until then a deletion can be cancelled and the office does not start it."""
        return self.created_at + timedelta(days=DELETION_GRACE_DAYS) if self.kind == PrivacyKind.DELETION else None

    @property
    def is_open(self) -> bool:
        return self.status in OPEN_PRIVACY


class LegalKind(models.TextChoices):
    TERMS = "TERMS", "Terms of Use"
    PRIVACY = "PRIVACY", "Privacy Policy"


class LegalDocument(Model):
    """The words people agree to. The app shows the newest published version
    in force in their language, else in English; never anything made up."""

    Kind = LegalKind
    Status = PublishStatus

    kind = models.CharField(max_length=10, choices=Kind.choices)
    language = models.CharField(max_length=10, default="en", help_text="ISO 639-1 code, e.g. en, fr.")
    version = models.CharField(max_length=20, help_text="e.g. 2026-12 or 1.2")
    title = models.CharField(max_length=200)
    body = models.TextField(help_text="Markdown.")
    effective_from = models.DateTimeField(help_text="When it comes into force.")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)

    class Meta:
        db_table = "legal_document"
        constraints = [
            one_of("kind", LegalKind, table="legal_document"),
            one_of("status", PublishStatus, table="legal_document"),
            models.UniqueConstraint(fields=["kind", "language", "version"], name="legal_document_version_once"),
        ]
