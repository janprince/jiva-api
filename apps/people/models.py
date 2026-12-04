"""
People: one `person` row per human, whatever their relationship to the
foundation (casual app user, member, student, donor, staff, contact who never
signs in). Everything else about someone points back to their person row.
"""

from django.db import models
from django.db.models import Q

from apps.core.models import Model, one_of

from .normalize import normalize_email, normalize_phone


class Gender(models.TextChoices):
    FEMALE = "FEMALE", "Female"
    MALE = "MALE", "Male"


class Weekday(models.TextChoices):
    """The day of the week someone was born, kept when the date is unknown."""

    MONDAY = "MONDAY", "Monday"
    TUESDAY = "TUESDAY", "Tuesday"
    WEDNESDAY = "WEDNESDAY", "Wednesday"
    THURSDAY = "THURSDAY", "Thursday"
    FRIDAY = "FRIDAY", "Friday"
    SATURDAY = "SATURDAY", "Saturday"
    SUNDAY = "SUNDAY", "Sunday"


class Person(Model):
    given_name = models.CharField(max_length=150, blank=True)
    family_name = models.CharField(max_length=150, blank=True)
    display_name = models.CharField(max_length=255, blank=True, help_text="How the person is shown; defaults to the full name.")
    gender = models.CharField(max_length=10, choices=Gender.choices, blank=True)
    date_of_birth = models.DateField(null=True, blank=True)
    day_of_birth = models.CharField(max_length=10, choices=Weekday.choices, blank=True)
    country = models.CharField(max_length=2, blank=True, help_text="ISO 3166-1 alpha-2 code, e.g. GH.")
    residence = models.CharField(max_length=255, blank=True)
    hometown = models.CharField(max_length=255, blank=True)
    profession = models.CharField(max_length=255, blank=True)
    photo = models.CharField(max_length=500, blank=True, help_text="Storage key of the profile photo.")
    legacy_id = models.CharField(
        max_length=64, null=True, blank=True, unique=True,
        help_text="ID in the system this person was imported from, prefixed: 'jcf:123' or 'dbj:ckxyz…'.",
    )

    class Meta:
        db_table = "person"
        constraints = [
            one_of("gender", Gender, table="person", blank=True),
            one_of("day_of_birth", Weekday, table="person", blank=True),
        ]

    def __str__(self) -> str:
        return self.name or str(self.id)

    @property
    def name(self) -> str:
        return self.display_name or " ".join(p for p in (self.given_name, self.family_name) if p)


class ContactKind(models.TextChoices):
    EMAIL = "EMAIL", "Email"
    PHONE = "PHONE", "Phone"


class ContactPoint(Model):
    """An email address or phone number of a person. A person can have several.

    `can_sign_in` marks the ones used to sign in; those are unique across
    everyone. Other contact details (a shared family phone, say) need not be.
    """

    Kind = ContactKind

    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="contact_points")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    value = models.CharField(max_length=254, help_text="Lower-case email, or phone in E.164 form.")
    label = models.CharField(max_length=50, blank=True, help_text="e.g. home, work.")
    verified_at = models.DateTimeField(null=True, blank=True)
    is_primary = models.BooleanField(default=False)
    can_sign_in = models.BooleanField(default=False)

    class Meta:
        db_table = "contact_point"
        constraints = [
            one_of("kind", ContactKind, table="contact_point"),
            models.UniqueConstraint(fields=["person", "kind", "value"], name="contact_point_once_per_person"),
            models.UniqueConstraint(
                fields=["kind", "value"], condition=Q(can_sign_in=True), name="contact_point_sign_in_unique"
            ),
            models.UniqueConstraint(
                fields=["person", "kind"], condition=Q(is_primary=True), name="contact_point_one_primary"
            ),
        ]
        indexes = [models.Index(fields=["kind", "value"], name="contact_point_lookup")]

    def __str__(self) -> str:
        return self.value

    @property
    def is_verified(self) -> bool:
        return self.verified_at is not None

    def save(self, *args, **kwargs):
        self.value = normalize_email(self.value) if self.kind == self.Kind.EMAIL else normalize_phone(self.value)
        super().save(*args, **kwargs)


class CareRecord(Model):
    """Pastoral details the office keeps about a person. Staff only: never
    exposed to the person through the app."""

    person = models.OneToOneField(Person, on_delete=models.CASCADE, related_name="care_record")
    father_name = models.CharField(max_length=255, blank=True)
    mother_name = models.CharField(max_length=255, blank=True)
    religion = models.CharField(max_length=255, blank=True)
    referral = models.CharField(max_length=255, blank=True)
    staff_notes = models.TextField(blank=True)

    class Meta:
        db_table = "care_record"
