from django.db import models
from django.db.models import Q

from apps.core.models import Model, one_of
from apps.people.models import Person


class Centre(Model):
    name = models.CharField(max_length=255)
    slug = models.SlugField(max_length=255, unique=True)
    country = models.CharField(max_length=2, blank=True, help_text="ISO 3166-1 alpha-2 code.")
    city = models.CharField(max_length=255, blank=True)
    address = models.CharField(max_length=500, blank=True)
    description = models.TextField(blank=True)
    contact_email = models.EmailField(blank=True)
    contact_phone = models.CharField(max_length=20, blank=True)
    # Shown on the website. The leader shown there is presentation only; who
    # leads in the portal is a CENTRE_LEADER role assignment.
    image = models.ForeignKey("media.MediaAsset", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    leader_name = models.CharField(max_length=255, blank=True)
    leader_title = models.CharField(max_length=255, blank=True, help_text="e.g. Centre Director")
    leader_image = models.ForeignKey("media.MediaAsset", on_delete=models.SET_NULL, null=True, blank=True,
                                     related_name="+")
    # Sent to people whose request to join is accepted, never shown publicly.
    whatsapp_link = models.URLField(max_length=500, blank=True)
    telegram_link = models.URLField(max_length=500, blank=True)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    is_active = models.BooleanField(default=True)
    legacy_id = models.CharField(max_length=64, null=True, blank=True, unique=True)

    class Meta:
        db_table = "centre"
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class AffiliationRole(models.TextChoices):
    MEMBER = "MEMBER", "Member"
    LEADER = "LEADER", "Leader"


class CentreAffiliation(Model):
    """A person belongs to a centre. People can belong to several; one is primary."""

    Role = AffiliationRole

    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="centre_affiliations")
    centre = models.ForeignKey(Centre, on_delete=models.PROTECT, related_name="affiliations")
    role = models.CharField(max_length=10, choices=Role.choices, default=Role.MEMBER)
    is_primary = models.BooleanField(default=False)
    joined_at = models.DateTimeField(null=True, blank=True)
    left_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "centre_affiliation"
        constraints = [
            one_of("role", AffiliationRole, table="centre_affiliation"),
            models.UniqueConstraint(fields=["person", "centre"], name="centre_affiliation_once"),
            models.UniqueConstraint(
                fields=["person"], condition=Q(is_primary=True), name="centre_affiliation_one_primary"
            ),
        ]


class ServiceTime(Model):
    """A centre's regular sitting: the same weekday and time every week
    ("Sundays, 8:00, meditation"). Times are the centre's own clock."""

    class Weekday(models.IntegerChoices):
        MONDAY = 1, "Monday"
        TUESDAY = 2, "Tuesday"
        WEDNESDAY = 3, "Wednesday"
        THURSDAY = 4, "Thursday"
        FRIDAY = 5, "Friday"
        SATURDAY = 6, "Saturday"
        SUNDAY = 7, "Sunday"

    centre = models.ForeignKey(Centre, on_delete=models.CASCADE, related_name="service_times")
    title = models.CharField(max_length=200, help_text="e.g. Sunday meditation")
    weekday = models.PositiveSmallIntegerField(choices=Weekday.choices)
    starts_at = models.TimeField(help_text="The centre's local time.")
    duration_minutes = models.PositiveSmallIntegerField(default=60)
    is_active = models.BooleanField(default=True, help_text="Untick to pause it without deleting it.")

    class Meta:
        db_table = "centre_service_time"
        ordering = ["centre", "weekday", "starts_at"]
        constraints = [models.CheckConstraint(condition=Q(weekday__gte=1, weekday__lte=7),
                                              name="centre_service_time_weekday_valid")]

    def __str__(self) -> str:
        return f"{self.centre} · {self.title}"


class CentreFollow(Model):
    """Someone keeping up with a centre that is not (or not only) their own."""

    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="centre_follows")
    centre = models.ForeignKey(Centre, on_delete=models.CASCADE, related_name="follows")

    class Meta:
        db_table = "centre_follow"
        constraints = [models.UniqueConstraint(fields=["person", "centre"], name="centre_follow_once")]
