"""
The Foundation office (design section 5.7): what staff keep about the people
they look after, and what reaches them from the public.

- `inquiry` and `person_file`: private notes and documents on a person.
- `consultation`: a consultation with Dr. Baffour Jan, from the public
  booking form (REQUESTED) or booked by staff (SCHEDULED), to DONE or CANCELLED.
- `request`: the website inbox for people who are not signed in (contact
  messages, volunteer applications, centre and Foundation sign-ups).
- `subscription`: newsletter and lead lists.
- `volunteer_opportunity`, `digital_resource`: lists staff keep up to date.
"""

from django.db import models
from django.db.models import Q

from apps.community.models import Centre
from apps.core.models import Model, one_of
from apps.identity.models import Account
from apps.people.models import Person


class Inquiry(Model):
    """What someone came to the office about, and the guidance given. Staff only."""

    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="inquiries")
    subject = models.TextField(blank=True)
    remark = models.TextField(blank=True)
    guidance = models.TextField(blank=True)
    recorded_by = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    legacy_id = models.CharField(max_length=64, null=True, blank=True, unique=True)

    class Meta:
        db_table = "inquiry"
        ordering = ["-created_at"]


class PersonFile(Model):
    """A document kept on a person, in private storage (never a public URL:
    staff open it through a link signed for a few minutes)."""

    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="files")
    storage_key = models.CharField(max_length=500, unique=True)
    filename = models.CharField(max_length=255)
    content_type = models.CharField(max_length=100, blank=True)
    size_bytes = models.PositiveBigIntegerField(null=True, blank=True)
    uploaded_by = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    legacy_id = models.CharField(max_length=64, null=True, blank=True, unique=True)

    class Meta:
        db_table = "person_file"
        ordering = ["-created_at"]


class ConsultationStatus(models.TextChoices):
    REQUESTED = "REQUESTED", "Asked for, not yet booked"
    SCHEDULED = "SCHEDULED", "Booked"
    DONE = "DONE", "Done"
    CANCELLED = "CANCELLED", "Closed without a consultation"


class ConsultationMode(models.TextChoices):
    ONSITE = "ONSITE", "In person"
    REMOTE = "REMOTE", "By phone or video"


class HeardFrom(models.TextChoices):
    FRIEND = "FRIEND", "A friend or family member"
    YOUTUBE = "YOUTUBE", "YouTube"
    FACEBOOK = "FACEBOOK", "Facebook"
    TIKTOK = "TIKTOK", "TikTok"
    INSTAGRAM = "INSTAGRAM", "Instagram"
    RADIO_TV = "RADIO_TV", "Radio or TV"
    WEBSITE = "WEBSITE", "The Foundation website"
    CENTRE = "CENTRE", "A JCF centre or event"
    OTHER = "OTHER", "Somewhere else"


class Consultation(Model):
    Status = ConsultationStatus
    Mode = ConsultationMode

    person = models.ForeignKey(Person, on_delete=models.PROTECT, related_name="consultations")
    status = models.CharField(max_length=10, choices=Status.choices)
    mode = models.CharField(max_length=6, choices=Mode.choices, blank=True, help_text="How it is booked.")
    scheduled_for = models.DateField(null=True, blank=True)
    # From the booking form: what the person asked for and told us. Kept here as
    # given; an existing person's record is never changed by the public form.
    preferred_mode = models.CharField(max_length=6, choices=Mode.choices, blank=True)
    heard_from = models.CharField(max_length=10, choices=HeardFrom.choices, blank=True)
    heard_detail = models.CharField(max_length=255, blank=True)
    note = models.TextField(blank=True, help_text="What the person wrote.")
    submitted = models.JSONField(default=dict, blank=True, help_text="The booking form's answers, as sent.")
    created_person = models.BooleanField(default=False, help_text="The booking form added this person.")
    requested_at = models.DateTimeField(null=True, blank=True)
    sms_sent_at = models.DateTimeField(null=True, blank=True, help_text="When the date was last texted.")
    handled_by = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    done_at = models.DateTimeField(null=True, blank=True)
    staff_note = models.TextField(blank=True)
    legacy_id = models.CharField(max_length=64, null=True, blank=True, unique=True)

    class Meta:
        db_table = "consultation"
        ordering = ["-created_at"]
        constraints = [
            one_of("status", ConsultationStatus, table="consultation"),
            one_of("mode", ConsultationMode, table="consultation", blank=True),
            one_of("preferred_mode", ConsultationMode, table="consultation", blank=True),
            one_of("heard_from", HeardFrom, table="consultation", blank=True),
            models.CheckConstraint(
                condition=~Q(status__in=["SCHEDULED", "DONE"]) | Q(scheduled_for__isnull=False, mode__in=["ONSITE", "REMOTE"]),
                name="consultation_booked_has_date_and_mode"),
        ]
        indexes = [
            models.Index(fields=["status", "scheduled_for"], name="consultation_by_status"),
            models.Index(fields=["person", "-created_at"], name="consultation_by_person"),
        ]


class RequestKind(models.TextChoices):
    CONTACT = "CONTACT", "Contact message"
    VOLUNTEER = "VOLUNTEER", "Volunteer application"
    JOIN_CENTRE = "JOIN_CENTRE", "Asks to join a centre"
    JOIN_FOUNDATION = "JOIN_FOUNDATION", "Asks to join the Foundation"


class RequestStatus(models.TextChoices):
    NEW = "NEW", "New"
    REVIEWED = "REVIEWED", "Read or looked at"
    ACCEPTED = "ACCEPTED", "Accepted"
    DECLINED = "DECLINED", "Declined"


class Request(Model):
    """One form sent from a website. `details` holds the fields only some
    kinds have (subject, skills, availability, country, region…)."""

    Kind = RequestKind
    Status = RequestStatus

    kind = models.CharField(max_length=15, choices=Kind.choices)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.NEW)
    name = models.CharField(max_length=255)
    email = models.CharField(max_length=254, blank=True)
    phone = models.CharField(max_length=20, blank=True, help_text="E.164.")
    centre = models.ForeignKey(Centre, on_delete=models.PROTECT, null=True, blank=True, related_name="requests")
    message = models.TextField(blank=True)
    details = models.JSONField(default=dict, blank=True)
    person = models.ForeignKey(Person, on_delete=models.SET_NULL, null=True, blank=True, related_name="requests",
                               help_text="Who it turned out to be: the sender if signed in, or set on acceptance.")
    handled_by = models.ForeignKey(Account, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    handled_at = models.DateTimeField(null=True, blank=True)
    legacy_id = models.CharField(max_length=64, null=True, blank=True, unique=True)

    class Meta:
        db_table = "request"
        ordering = ["-created_at"]
        constraints = [
            one_of("kind", RequestKind, table="request"),
            one_of("status", RequestStatus, table="request"),
            models.CheckConstraint(condition=~Q(kind="JOIN_CENTRE") | Q(centre__isnull=False),
                                   name="request_join_centre_has_centre"),
        ]
        indexes = [models.Index(fields=["kind", "status", "-created_at"], name="request_by_kind")]


class SubscriptionList(models.TextChoices):
    FOUNDATION_NEWS = "FOUNDATION_NEWS", "Foundation newsletter"
    INNER_SPACE_LEADS = "INNER_SPACE_LEADS", "Inner Space letters"


class Subscription(Model):
    List = SubscriptionList

    list = models.CharField(max_length=20, choices=List.choices)
    email = models.CharField(max_length=254)
    person = models.ForeignKey(Person, on_delete=models.SET_NULL, null=True, blank=True, related_name="subscriptions")
    source = models.CharField(max_length=50, blank=True, help_text="Where they signed up, e.g. jancosmicfoundation.org.")
    consented_at = models.DateTimeField()
    unsubscribed_at = models.DateTimeField(null=True, blank=True)
    sequence_step = models.PositiveSmallIntegerField(default=0, help_text="For letter sequences: the last one sent.")
    legacy_id = models.CharField(max_length=64, null=True, blank=True, unique=True)

    class Meta:
        db_table = "subscription"
        ordering = ["-consented_at"]
        constraints = [
            one_of("list", SubscriptionList, table="subscription"),
            models.UniqueConstraint(fields=["list", "email"], name="subscription_once_per_list"),
        ]


class VolunteerCategory(models.TextChoices):
    RETREAT = "RETREAT", "Retreat"
    FARM = "FARM", "Farm"
    CENTRE = "CENTRE", "Centre"
    ONLINE = "ONLINE", "Online"


class VolunteerOpportunity(Model):
    """A way to serve, on the website and (with dated shifts, see
    apps/service) in the app."""

    Category = VolunteerCategory

    title = models.CharField(max_length=255)
    description = models.TextField()
    location = models.CharField(max_length=255, blank=True)
    commitment = models.CharField(max_length=255, blank=True, help_text="e.g. 2 hours a week.")
    skills = models.JSONField(default=list, blank=True)
    is_active = models.BooleanField(default=True)
    # The app (shifts, sign-ups and hours live in apps/service).
    category = models.CharField(max_length=10, choices=Category.choices, default=Category.CENTRE)
    centre = models.ForeignKey(Centre, on_delete=models.SET_NULL, null=True, blank=True,
                               related_name="volunteer_opportunities",
                               help_text="Its centre's leaders manage its shifts and sign-ups.")
    image = models.ForeignKey("media.MediaAsset", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    show_in_app = models.BooleanField(default=True, help_text="List it in the app (people sign up for shifts).")
    needs_approval = models.BooleanField(default=False, help_text="A coordinator confirms each sign-up.")
    min_age = models.PositiveSmallIntegerField(null=True, blank=True)
    bring = models.JSONField(default=list, blank=True, help_text='What to bring, e.g. ["Hat", "Water bottle"].')
    coordinator_name = models.CharField(max_length=120, blank=True)
    coordinator_role = models.CharField(max_length=120, blank=True)
    coordinator_phone = models.CharField(max_length=40, blank=True, help_text="Shown to confirmed volunteers only.")
    legacy_id = models.CharField(max_length=64, null=True, blank=True, unique=True)

    class Meta:
        db_table = "volunteer_opportunity"
        ordering = ["-created_at"]
        constraints = [one_of("category", VolunteerCategory, table="volunteer_opportunity")]


class ResourceCategory(models.TextChoices):
    PLATFORM = "PLATFORM", "Platforms and websites"
    LESSONS = "LESSONS", "Lessons and courses"
    MEDIA = "MEDIA", "Social media and channels"
    FORMS = "FORMS", "Forms and tools"
    OTHER = "OTHER", "Other"


class ResourceAudience(models.TextChoices):
    EVERYONE = "EVERYONE", "Everyone"
    STUDENTS = "STUDENTS", "Students"
    MEMBERS = "MEMBERS", "Members"
    STAFF = "STAFF", "Service team"


class DigitalResource(Model):
    """A link the office shares often (a platform, playlist or form)."""

    title = models.CharField(max_length=120)
    url = models.URLField(max_length=500)
    category = models.CharField(max_length=10, choices=ResourceCategory.choices, default=ResourceCategory.PLATFORM)
    audience = models.CharField(max_length=10, choices=ResourceAudience.choices, default=ResourceAudience.EVERYONE)
    language = models.CharField(max_length=40, blank=True)
    description = models.CharField(max_length=255, blank=True)
    share_privately = models.BooleanField(default=False, help_text="Unlisted: share only with its audience.")
    position = models.PositiveSmallIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    legacy_id = models.CharField(max_length=64, null=True, blank=True, unique=True)

    class Meta:
        db_table = "digital_resource"
        ordering = ["category", "position", "title"]
        constraints = [
            one_of("category", ResourceCategory, table="digital_resource"),
            one_of("audience", ResourceAudience, table="digital_resource"),
        ]
