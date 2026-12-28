from django.db import models
from django.db.models import Q

from apps.core.models import Model, one_of
from apps.identity.models import Account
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


# --- Groups (app design 15) ------------------------------------------------------------------
# Staff create groups; joining is always a request a leader approves, and only
# an APPROVED row is membership.


class GroupKind(models.TextChoices):
    STUDY = "STUDY", "Study"
    SERVICE = "SERVICE", "Service"
    MUSIC = "MUSIC", "Music"
    PRAYER = "PRAYER", "Prayer"
    OTHER = "OTHER", "Other"


class CommunityGroup(Model):
    """A group people ask to join from the app. `centre` is its home centre
    (none for online or Foundation-wide groups); centre leaders manage the
    groups of their centre."""

    Kind = GroupKind
    Weekday = ServiceTime.Weekday

    name = models.CharField(max_length=255, unique=True)
    description = models.TextField(blank=True)
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.OTHER)
    image = models.ForeignKey("media.MediaAsset", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    centre = models.ForeignKey(Centre, on_delete=models.SET_NULL, null=True, blank=True, related_name="groups")
    meeting_weekday = models.PositiveSmallIntegerField(choices=Weekday.choices, null=True, blank=True)
    meeting_start = models.TimeField(null=True, blank=True, help_text="The centre's local time.")
    meeting_end = models.TimeField(null=True, blank=True)
    meeting_note = models.CharField(max_length=120, blank=True,
                                    help_text='Instead of a weekly day, e.g. "First Saturday".')
    location = models.CharField(max_length=200, blank=True, help_text='e.g. "Library room".')
    is_online = models.BooleanField(default=False)
    leader_name = models.CharField(max_length=120, blank=True, help_text='Shown as "Led by".')
    whatsapp_link = models.URLField(max_length=500, blank=True, help_text="Members only.")
    capacity = models.PositiveIntegerField(null=True, blank=True, help_text="Blank for no limit.")
    is_active = models.BooleanField(default=True, help_text="Inactive groups are hidden from the app.")
    legacy_id = models.CharField(max_length=64, null=True, blank=True, unique=True)

    class Meta:
        db_table = "community_group"
        ordering = ["name"]
        constraints = [
            one_of("kind", GroupKind, table="community_group"),
            models.CheckConstraint(condition=Q(meeting_weekday__isnull=True)
                                   | Q(meeting_weekday__gte=1, meeting_weekday__lte=7),
                                   name="community_group_weekday_valid"),
        ]

    def __str__(self) -> str:
        return self.name


class GroupMemberStatus(models.TextChoices):
    PENDING = "PENDING", "Waiting for a leader"
    APPROVED = "APPROVED", "Member"
    DECLINED = "DECLINED", "Declined"


class GroupMember(Model):
    """A person's request to join a group; membership once APPROVED. Leaving
    deletes the row, so they may ask again."""

    Status = GroupMemberStatus

    group = models.ForeignKey(CommunityGroup, on_delete=models.CASCADE, related_name="members")
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="group_memberships")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    message = models.CharField(max_length=255, blank=True, help_text="From the person, to the leader.")
    decision_note = models.CharField(max_length=500, blank=True, help_text="Shown on a declined request.")
    requested_at = models.DateTimeField()
    decided_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    legacy_id = models.CharField(max_length=64, null=True, blank=True, unique=True)

    class Meta:
        db_table = "group_member"
        ordering = ["-requested_at"]
        constraints = [
            one_of("status", GroupMemberStatus, table="group_member"),
            models.UniqueConstraint(fields=["group", "person"], name="group_member_once"),
        ]


class GroupNote(Model):
    """A short note from a group's leader to its members."""

    group = models.ForeignKey(CommunityGroup, on_delete=models.CASCADE, related_name="notes")
    body = models.TextField(max_length=1000)
    author_name = models.CharField(max_length=120, blank=True)
    created_by = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta:
        db_table = "group_note"
        ordering = ["-created_at"]


class GroupWatch(Model):
    """"Tell me when a place opens" on a full group: ends when a place opens
    (they are told) or when they ask to join."""

    group = models.ForeignKey(CommunityGroup, on_delete=models.CASCADE, related_name="watches")
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="group_watches")

    class Meta:
        db_table = "group_watch"
        constraints = [models.UniqueConstraint(fields=["group", "person"], name="group_watch_once")]


# --- Guidance requests (app design 12) --------------------------------------------------------
# A person writes privately to the master for guidance or prayer; the reply
# comes back in the app, signed as the master's. Only the writer and staff
# with Perm.GUIDANCE read a thread. Never log a title or a body.

GUIDANCE_TITLE_MAX = 120
GUIDANCE_BODY_MAX = 3000


class GuidanceCategory(Model):
    name = models.CharField(max_length=80)
    description = models.CharField(max_length=160, blank=True)
    position = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "guidance_category"
        ordering = ["position", "name"]

    def __str__(self) -> str:
        return self.name


class GuidanceKind(models.TextChoices):
    GUIDANCE = "GUIDANCE", "Guidance"
    PRAYER = "PRAYER", "Prayer request"


class GuidanceStatus(models.TextChoices):
    SENT = "SENT", "Sent"
    WITH_MASTER = "WITH_MASTER", "With the master"
    ANSWERED = "ANSWERED", "Answered"
    CLOSED = "CLOSED", "Closed"
    WITHDRAWN = "WITHDRAWN", "Withdrawn"


class ClosedBy(models.TextChoices):
    MEMBER = "MEMBER", "The writer"
    STAFF = "STAFF", "Staff"


class GuidanceRequest(Model):
    Kind = GuidanceKind
    Status = GuidanceStatus
    OPEN = (GuidanceStatus.SENT, GuidanceStatus.WITH_MASTER)

    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="guidance_requests")
    reference = models.CharField(max_length=16, unique=True, help_text="e.g. G-2026-0001, for talking about it.")
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.GUIDANCE)
    category = models.ForeignKey(GuidanceCategory, on_delete=models.SET_NULL, null=True, blank=True,
                                 related_name="requests")
    title = models.CharField(max_length=GUIDANCE_TITLE_MAX)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.SENT)
    follow_up_of = models.ForeignKey("self", on_delete=models.SET_NULL, null=True, blank=True,
                                     related_name="follow_ups")
    assigned_to = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    helpful = models.BooleanField(null=True, blank=True, help_text="Was the reply helpful (the writer's answer).")
    with_master_at = models.DateTimeField(null=True, blank=True)
    answered_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    closed_by = models.CharField(max_length=6, choices=ClosedBy.choices, blank=True)
    legacy_id = models.CharField(max_length=64, null=True, blank=True, unique=True)

    class Meta:
        db_table = "guidance_request"
        ordering = ["-updated_at"]
        constraints = [
            one_of("kind", GuidanceKind, table="guidance_request"),
            one_of("status", GuidanceStatus, table="guidance_request"),
            one_of("closed_by", ClosedBy, table="guidance_request", blank=True),
        ]
        indexes = [models.Index(fields=["status", "-updated_at"], name="guidance_request_by_status")]

    def __str__(self) -> str:  # never the title: it is the writer's words
        return self.reference

    @property
    def is_open(self) -> bool:
        return self.status in self.OPEN


class GuidanceAuthor(models.TextChoices):
    MEMBER = "MEMBER", "The writer"
    STAFF = "STAFF", "The guidance team"


class GuidanceMessage(Model):
    """One letter in a thread. Staff replies reach the app as the master's;
    staff names never do."""

    Author = GuidanceAuthor

    request = models.ForeignKey(GuidanceRequest, on_delete=models.CASCADE, related_name="messages")
    author = models.CharField(max_length=6, choices=Author.choices)
    staff = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    body = models.TextField()
    suggested_item = models.ForeignKey("content.ContentItem", on_delete=models.SET_NULL, null=True, blank=True,
                                       related_name="+", help_text="A teaching to listen to.")
    read_at = models.DateTimeField(null=True, blank=True, help_text="When the other side first read it.")

    class Meta:
        db_table = "guidance_message"
        ordering = ["created_at", "id"]
        constraints = [one_of("author", GuidanceAuthor, table="guidance_message")]


# --- Testimonies (app design 17) --------------------------------------------------------------
# Shared in the app, moderated by the website team (Perm.CONTENT). An editor
# may suggest a shorter version; it goes live only when the writer approves
# it. An anonymous testimony never carries the writer's name anywhere public.


class TestimonyStatus(models.TextChoices):
    SUBMITTED = "SUBMITTED", "Waiting for review"
    IN_REVIEW = "IN_REVIEW", "Being reviewed"
    CHANGES_SUGGESTED = "CHANGES_SUGGESTED", "Edit suggested, writer to answer"
    PUBLISHED = "PUBLISHED", "Published"
    DECLINED = "DECLINED", "Declined"
    WITHDRAWN = "WITHDRAWN", "Withdrawn"


class TestimonyTheme(models.TextChoices):
    PEACE = "PEACE", "Peace"
    PRACTICE = "PRACTICE", "Practice"
    FAMILY = "FAMILY", "Family"
    GRATITUDE = "GRATITUDE", "Gratitude"
    OTHER = "OTHER", "Other"


class NameDisplay(models.TextChoices):
    SHORT = "SHORT", "First name, initial and centre"
    FULL = "FULL", "Full name"
    ANONYMOUS = "ANONYMOUS", "No name shown"


class Testimony(Model):
    Status = TestimonyStatus
    Theme = TestimonyTheme
    NameDisplay = NameDisplay

    person = models.ForeignKey(Person, on_delete=models.SET_NULL, null=True, blank=True, related_name="testimonies")
    centre = models.ForeignKey(Centre, on_delete=models.SET_NULL, null=True, blank=True, related_name="testimonies")
    title = models.CharField(max_length=120)
    body = models.TextField()
    theme = models.CharField(max_length=10, choices=Theme.choices, default=Theme.OTHER)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.SUBMITTED)
    name_display = models.CharField(max_length=10, choices=NameDisplay.choices, default=NameDisplay.SHORT)
    author_name = models.CharField(max_length=255, help_text="As shown, fixed when sent (\"A member\" if anonymous).")
    website_consent = models.BooleanField(default=False, help_text="The writer agreed to the website and print.")
    consented_at = models.DateTimeField()
    suggested_body = models.TextField(blank=True, help_text="The editor's version, for the writer to approve.")
    editor_note = models.CharField(max_length=500, blank=True, help_text="Shown to the writer with the suggestion.")
    writer_kept_original = models.BooleanField(default=False)
    decline_reason = models.CharField(max_length=500, blank=True, help_text="Shown to the writer.")
    health_note = models.BooleanField(default=False, help_text='Show "A personal experience, not medical advice".')
    published_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    legacy_id = models.CharField(max_length=64, null=True, blank=True, unique=True)

    class Meta:
        db_table = "testimony"
        ordering = ["-created_at"]
        constraints = [
            one_of("status", TestimonyStatus, table="testimony"),
            one_of("theme", TestimonyTheme, table="testimony"),
            one_of("name_display", NameDisplay, table="testimony"),
            models.CheckConstraint(condition=~Q(status="PUBLISHED") | Q(published_at__isnull=False),
                                   name="testimony_published_has_time"),
        ]
        indexes = [models.Index(fields=["status", "-published_at"], name="testimony_feed")]
