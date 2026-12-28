"""
Engagement: what the app tells people and what they keep.

- Announcements are content items of type ANNOUNCEMENT (apps/content): their
  title, text, cover, audience (visibility and program) and publishing times
  live there. `announcement_setting` adds what only the app's announcements
  have: a centre that narrows the audience, a pin, and when it was sent out.
  `announcement_read` clears someone's unread dot.
- `notification` is one entry in a person's inbox. Its `data` follows the
  contract in apps/engagement/notify.py (a type, the ids it needs, a route).
- `notification_preference` says what someone wants pushed; the inbox keeps
  everything whatever it says.
- `push_device` is one install's push token. Sending goes through
  apps/engagement/push.py, whose backend tests replace.
- `bookmark` is a saved event, course or practice (content items and
  inspirations have their own saved tables in apps/content).
- `event_reminder` asks for a push shortly before an event starts.
"""

from django.db import models
from django.db.models import Q

from apps.community.models import Centre
from apps.content.models import ContentItem, Event
from apps.core.models import Model, one_of
from apps.identity.models import Account
from apps.learning.models import Course, Practice


class AnnouncementSetting(Model):
    """The app's extras for one announcement (a content item of type
    ANNOUNCEMENT)."""

    content_item = models.OneToOneField(ContentItem, on_delete=models.CASCADE, related_name="announcement_setting")
    centre = models.ForeignKey(Centre, on_delete=models.CASCADE, null=True, blank=True, related_name="+",
                               help_text="Only people of this centre see it. Empty: everyone in its audience.")
    pinned = models.BooleanField(default=False, help_text="Shown first, under Pinned.")
    pinned_until = models.DateTimeField(null=True, blank=True,
                                        help_text="The pin drops off after this. Empty: pinned until unpinned.")
    sent_at = models.DateTimeField(null=True, blank=True, help_text="When it was sent to phones and inboxes.")

    class Meta:
        db_table = "announcement_setting"

    def clean(self):
        from django.core.exceptions import ValidationError

        if self.content_item_id and ContentItem.objects.filter(pk=self.content_item_id).exclude(
                type=ContentItem.Type.ANNOUNCEMENT).exists():
            raise ValidationError({"content_item": "Choose an announcement."})
        if self.pinned_until and not self.pinned:
            self.pinned_until = None


class AnnouncementRead(Model):
    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="+")
    content_item = models.ForeignKey(ContentItem, on_delete=models.CASCADE, related_name="+")

    class Meta:
        db_table = "announcement_read"
        constraints = [models.UniqueConstraint(fields=["account", "content_item"], name="announcement_read_once")]


class Notification(Model):
    """One entry in someone's inbox."""

    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="notifications")
    title = models.CharField(max_length=255)
    body = models.TextField(blank=True)
    data = models.JSONField(default=dict, blank=True, help_text="Type, ids and route (apps/engagement/notify.py).")
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "notification"
        indexes = [
            models.Index(fields=["account", "-created_at"], name="notification_inbox"),
            models.Index(fields=["account", "read_at"], name="notification_unread"),
        ]


class NotificationPreference(Model):
    """What someone wants pushed (topics), how else to reach them, and quiet
    hours in the phone's time zone. Made with the defaults on first read."""

    account = models.OneToOneField(Account, on_delete=models.CASCADE, related_name="notification_preference")
    announcements = models.BooleanField(default=True)
    replies = models.BooleanField(default=True)
    reminders = models.BooleanField(default=True)
    daily_inspiration = models.BooleanField(default=False)
    giving = models.BooleanField(default=False)
    sms_bookings = models.BooleanField(default=True, help_text="Also send booking changes by SMS.")
    email = models.BooleanField(default=False, help_text="Also send by email.")
    quiet_hours_enabled = models.BooleanField(default=True)
    quiet_start = models.TimeField(default="22:00")
    quiet_end = models.TimeField(default="06:00")

    TOPICS = ("announcements", "replies", "reminders", "daily_inspiration", "giving")

    class Meta:
        db_table = "notification_preference"

    def allows(self, topic: str) -> bool:
        return bool(getattr(self, topic)) if topic in self.TOPICS else True


class Platform(models.TextChoices):
    IOS = "IOS", "iOS"
    ANDROID = "ANDROID", "Android"


class PushDevice(Model):
    """A phone's push token. `registration_key` is the app's own random handle
    for one install: a new token from the same install replaces the old one,
    and it is the only way to switch a registration off (tokens never travel
    in a URL)."""

    Platform = Platform

    account = models.ForeignKey(Account, on_delete=models.CASCADE, null=True, blank=True, related_name="push_devices",
                                help_text="Empty for a guest's phone.")
    token = models.CharField(max_length=512, unique=True)
    platform = models.CharField(max_length=10, choices=Platform.choices)
    registration_key = models.CharField(max_length=64, blank=True, db_index=True)
    locale = models.CharField(max_length=16, blank=True)
    timezone = models.CharField(max_length=64, blank=True)
    app_version = models.CharField(max_length=32, blank=True)
    permission_status = models.CharField(max_length=32, blank=True, help_text="What the phone last said.")
    is_active = models.BooleanField(default=True)
    last_seen_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "push_device"
        constraints = [one_of("platform", Platform, table="push_device")]
        indexes = [models.Index(fields=["account", "is_active"], name="push_device_by_account")]


class BookmarkKind(models.TextChoices):
    EVENT = "EVENT", "Event"
    COURSE = "COURSE", "Course"
    PRACTICE = "PRACTICE", "Practice"


class Bookmark(Model):
    """A saved event, course or practice: exactly the column its kind names."""

    Kind = BookmarkKind

    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="bookmarks")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    event = models.ForeignKey(Event, on_delete=models.CASCADE, null=True, blank=True, related_name="+")
    course = models.ForeignKey(Course, on_delete=models.CASCADE, null=True, blank=True, related_name="+")
    practice = models.ForeignKey(Practice, on_delete=models.CASCADE, null=True, blank=True, related_name="+")

    class Meta:
        db_table = "bookmark"
        constraints = [
            one_of("kind", BookmarkKind, table="bookmark"),
            models.CheckConstraint(
                condition=(Q(kind="EVENT", event__isnull=False, course__isnull=True, practice__isnull=True)
                           | Q(kind="COURSE", event__isnull=True, course__isnull=False, practice__isnull=True)
                           | Q(kind="PRACTICE", event__isnull=True, course__isnull=True, practice__isnull=False)),
                name="bookmark_one_target",
            ),
            models.UniqueConstraint(fields=["account", "event"], name="bookmark_event_once"),
            models.UniqueConstraint(fields=["account", "course"], name="bookmark_course_once"),
            models.UniqueConstraint(fields=["account", "practice"], name="bookmark_practice_once"),
        ]
        indexes = [models.Index(fields=["account", "-created_at"], name="bookmark_recent")]


class EventReminder(Model):
    """Remind me: a push shortly before the event starts. `sent_at` is set
    once it went, so it is never sent twice."""

    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="event_reminders")
    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="+")
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "event_reminder"
        constraints = [models.UniqueConstraint(fields=["account", "event"], name="event_reminder_once")]
        indexes = [models.Index(fields=["sent_at"], name="event_reminder_unsent")]


class SearchQuery(Model):
    """A search someone ran, for Popular searches. Only the words, lower-cased;
    never who ran it."""

    term = models.CharField(max_length=120)

    class Meta:
        db_table = "search_query"
        indexes = [models.Index(fields=["-created_at", "term"], name="search_query_recent")]
