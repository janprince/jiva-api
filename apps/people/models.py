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
    # The membership card (apps/people/card.py).
    membership_number = models.CharField(max_length=20, unique=True, null=True, blank=True,
                                         help_text="JCF-M-00001, given once to a member or student.")
    card_key = models.CharField(max_length=32, blank=True,
                                help_text="What the card's QR code proves; a new one stops the old code working.")
    # What the person lets others see or do (the app's privacy switches).
    leader_may_contact = models.BooleanField(default=True, help_text="Their centre leader may reach out.")
    show_name_in_groups = models.BooleanField(default=True, help_text="First name shown in group member lists.")
    show_name_on_testimonies = models.BooleanField(
        default=False, help_text="Name on new testimonies; otherwise \"A member\".")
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


class ProfileField(models.TextChoices):
    """What a person may ask to change about themselves. The sign-in email
    changes by a code sent to the new address (apps/identity/email_change.py),
    not here; a photo is uploaded first and sent as its storage key."""

    NAME = "NAME", "Name"
    GENDER = "GENDER", "Gender"
    DATE_OF_BIRTH = "DATE_OF_BIRTH", "Date of birth"
    PROFESSION = "PROFESSION", "Profession"
    RESIDENCE = "RESIDENCE", "Where they live"
    HOMETOWN = "HOMETOWN", "Hometown"
    COUNTRY = "COUNTRY", "Country"
    PHONE = "PHONE", "Phone"
    TELEPHONE = "TELEPHONE", "Second phone"
    CENTRE = "CENTRE", "Centre"
    PHOTO = "PHOTO", "Photo"


class ProfileChangeStatus(models.TextChoices):
    PENDING = "PENDING", "Waiting for the office"
    APPROVED = "APPROVED", "Approved"
    DECLINED = "DECLINED", "Declined"
    WITHDRAWN = "WITHDRAWN", "Withdrawn"


class ProfileRequestStatus(models.TextChoices):
    PENDING = "PENDING", "Waiting for the office"
    APPROVED = "APPROVED", "Approved"
    PARTLY_APPROVED = "PARTLY_APPROVED", "Partly approved"
    DECLINED = "DECLINED", "Declined"
    WITHDRAWN = "WITHDRAWN", "Withdrawn"


class ProfileChangeRequest(Model):
    """A person asks the office to change their own record. The office
    decides each field (apps/people/changes.py)."""

    Status = ProfileRequestStatus

    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="profile_change_requests")
    note = models.TextField(blank=True, help_text="From the person, for the office.")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    reviewed_by = models.ForeignKey("identity.Account", on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name="+")
    reviewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "profile_change_request"
        ordering = ["-created_at"]
        constraints = [one_of("status", ProfileRequestStatus, table="profile_change_request")]
        indexes = [models.Index(fields=["status", "created_at"], name="profile_change_request_queue")]


class ProfileChange(Model):
    """One field of a request: the value then, the value asked for, and the
    office's decision. A field waits in one request at a time."""

    Field = ProfileField
    Status = ProfileChangeStatus

    request = models.ForeignKey(ProfileChangeRequest, on_delete=models.CASCADE, related_name="changes")
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="+")
    field = models.CharField(max_length=16, choices=Field.choices)
    before = models.CharField(max_length=255, blank=True)
    after = models.CharField(max_length=255, blank=True, help_text="Empty clears it (a centre: no centre).")
    before_label = models.CharField(max_length=255, blank=True, help_text="A centre's name.")
    after_label = models.CharField(max_length=255, blank=True, help_text="A centre's name.")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    reason = models.TextField(blank=True, help_text="Why it was declined; the person sees it.")

    class Meta:
        db_table = "profile_change"
        ordering = ["created_at"]
        constraints = [
            one_of("field", ProfileField, table="profile_change"),
            one_of("status", ProfileChangeStatus, table="profile_change"),
            models.UniqueConstraint(fields=["person", "field"], condition=Q(status="PENDING"),
                                    name="profile_change_one_pending"),
        ]


class ActivityHideSource(models.TextChoices):
    LEARNING = "LEARNING", "A finished lesson"
    TEACHING = "TEACHING", "A finished teaching"


class ActivityHide(Model):
    """An entry the person took off "My activity" (apps/people/activity.py).
    The record itself stays; removing this row puts it back."""

    Source = ActivityHideSource

    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="+")
    source = models.CharField(max_length=10, choices=Source.choices)
    object_id = models.UUIDField()

    class Meta:
        db_table = "activity_hide"
        constraints = [
            one_of("source", ActivityHideSource, table="activity_hide"),
            models.UniqueConstraint(fields=["person", "source", "object_id"], name="activity_hide_once"),
        ]


class NumberCounter(Model):
    """The last number given out in a series (membership numbers). Taken
    with an UPDATE inside the caller's transaction, so two at once queue on
    the row and never share a number."""

    name = models.CharField(max_length=40, unique=True)
    last = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "number_counter"


def next_number(name: str) -> int:
    """The next number in `name`'s series. Call inside a transaction."""
    from django.db.models import F

    NumberCounter.objects.get_or_create(name=name)
    NumberCounter.objects.filter(name=name).update(last=F("last") + 1)
    return NumberCounter.objects.get(name=name).last
