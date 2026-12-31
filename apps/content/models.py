"""
Content: the three sections of the app (the master's teachings, foundation
updates, Inner Space studies), plus events, campaigns and small website blocks.

- A channel is a row (MASTER, FOUNDATION, INNER_SPACE), like programs.
- Every article, teaching video, update, announcement, quote and interview is a
  `content_item`. Its videos and files are `media_asset` rows via `content_media`.
- "Scheduled" is a published item whose `published_at` is still in the future.
- Who may open an item is decided only in apps/content/services.py.
"""

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils.text import slugify

from apps.community.models import Centre
from apps.core.models import Model, PublishStatus, one_of
from apps.identity.models import Account
from apps.learning.models import Lesson
from apps.media.models import MediaAsset
from apps.memberships.models import Program
from apps.people.models import Person


class Channel(Model):
    MASTER = "MASTER"
    FOUNDATION = "FOUNDATION"
    INNER_SPACE = "INNER_SPACE"

    code = models.CharField(max_length=40, unique=True)
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    position = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "channel"
        ordering = ["position"]

    def __str__(self) -> str:
        return self.name


class ContentItemType(models.TextChoices):
    TEACHING = "TEACHING", "Teaching"
    ARTICLE = "ARTICLE", "Article"
    UPDATE = "UPDATE", "Update"
    ANNOUNCEMENT = "ANNOUNCEMENT", "Announcement"
    QUOTE = "QUOTE", "Quote"
    INTERVIEW = "INTERVIEW", "Interview"


class Visibility(models.TextChoices):
    PUBLIC = "PUBLIC", "Everyone"
    SIGNED_IN = "SIGNED_IN", "Anyone signed in"
    PROGRAM_MEMBERS = "PROGRAM_MEMBERS", "Current members of a program"


class ContentItem(Model):
    Type = ContentItemType
    Status = PublishStatus
    Visibility = Visibility

    channel = models.ForeignKey(Channel, on_delete=models.PROTECT, related_name="items")
    type = models.CharField(max_length=15, choices=Type.choices)
    slug = models.SlugField(max_length=200)
    title = models.CharField(max_length=255)
    summary = models.TextField(blank=True, help_text="One or two lines for cards and lists.")
    body = models.TextField(blank=True, help_text="Markdown.")
    cover = models.ForeignKey(MediaAsset, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    language = models.CharField(max_length=10, default="en")
    link_url = models.URLField(blank=True, help_text="Announcements: where the button goes.")
    link_label = models.CharField(max_length=60, blank=True)
    author = models.ForeignKey(Person, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    published_at = models.DateTimeField(null=True, blank=True, help_text="A future time schedules it.")
    ends_at = models.DateTimeField(null=True, blank=True, help_text="Announcements: taken down after this.")
    visibility = models.CharField(max_length=15, choices=Visibility.choices, default=Visibility.PUBLIC)
    visibility_program = models.ForeignKey(Program, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    legacy_id = models.CharField(max_length=100, unique=True, null=True, blank=True)

    class Meta:
        db_table = "content_item"
        constraints = [
            one_of("type", ContentItemType, table="content_item"),
            one_of("status", PublishStatus, table="content_item"),
            one_of("visibility", Visibility, table="content_item"),
            models.UniqueConstraint(fields=["channel", "slug"], name="content_item_slug_once_per_channel"),
            models.CheckConstraint(
                condition=~Q(status=PublishStatus.PUBLISHED) | Q(published_at__isnull=False),
                name="content_item_published_has_time",
            ),
            models.CheckConstraint(
                condition=Q(visibility=Visibility.PROGRAM_MEMBERS, visibility_program__isnull=False)
                | (~Q(visibility=Visibility.PROGRAM_MEMBERS) & Q(visibility_program__isnull=True)),
                name="content_item_program_only_for_members",
            ),
        ]
        indexes = [
            models.Index(fields=["channel", "status", "-published_at"], name="content_item_feed"),
            models.Index(fields=["type", "status", "-published_at"], name="content_item_by_type"),
        ]

    def __str__(self) -> str:
        return self.title


class ContentMediaRole(models.TextChoices):
    PRIMARY = "PRIMARY", "Main video or audio"
    TRANSLATION = "TRANSLATION", "Another language"
    ATTACHMENT = "ATTACHMENT", "Attachment"


class ContentMedia(Model):
    Role = ContentMediaRole

    content_item = models.ForeignKey(ContentItem, on_delete=models.CASCADE, related_name="media")
    media_asset = models.ForeignKey(MediaAsset, on_delete=models.PROTECT, related_name="+")
    role = models.CharField(max_length=12, choices=Role.choices, default=Role.PRIMARY)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "content_media"
        ordering = ["position"]
        constraints = [
            one_of("role", ContentMediaRole, table="content_media"),
            models.UniqueConstraint(fields=["content_item", "media_asset"], name="content_media_once"),
            models.UniqueConstraint(fields=["content_item"], condition=Q(role="PRIMARY"),
                                    name="content_media_one_primary"),
        ]


class Tag(Model):
    """Topics shared across channels (today's blog categories and tags)."""

    slug = models.SlugField(max_length=100, unique=True)
    name = models.CharField(max_length=100)

    class Meta:
        db_table = "tag"
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class ContentTag(Model):
    content_item = models.ForeignKey(ContentItem, on_delete=models.CASCADE, related_name="content_tags")
    tag = models.ForeignKey(Tag, on_delete=models.CASCADE, related_name="content_tags")

    class Meta:
        db_table = "content_tag"
        constraints = [models.UniqueConstraint(fields=["content_item", "tag"], name="content_tag_once")]


# --- Per-account engagement ------------------------------------------------------


class SavedItem(Model):
    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="saved_items")
    content_item = models.ForeignKey(ContentItem, on_delete=models.CASCADE, related_name="+")

    class Meta:
        db_table = "saved_item"
        constraints = [models.UniqueConstraint(fields=["account", "content_item"], name="saved_item_once")]
        indexes = [models.Index(fields=["account", "-created_at"], name="saved_item_recent")]


class ContentProgress(Model):
    """"Continue watching" for teachings and other videos."""

    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="content_progress")
    content_item = models.ForeignKey(ContentItem, on_delete=models.CASCADE, related_name="+")
    position_sec = models.PositiveIntegerField(default=0)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "content_progress"
        constraints = [models.UniqueConstraint(fields=["account", "content_item"], name="content_progress_once")]
        indexes = [models.Index(fields=["account", "-updated_at"], name="content_progress_recent")]


class Dismissal(Model):
    """An announcement someone closed; it is not shown to them again."""

    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="dismissals")
    content_item = models.ForeignKey(ContentItem, on_delete=models.CASCADE, related_name="+")

    class Meta:
        db_table = "dismissal"
        constraints = [models.UniqueConstraint(fields=["account", "content_item"], name="dismissal_once")]


# --- Events ----------------------------------------------------------------------


class EventStatus(models.TextChoices):
    DRAFT = "DRAFT", "Draft"
    PUBLISHED = "PUBLISHED", "Published"
    CANCELLED = "CANCELLED", "Cancelled"


class EventFormat(models.TextChoices):
    IN_PERSON = "IN_PERSON", "In person"
    ONLINE = "ONLINE", "Online"
    HYBRID = "HYBRID", "In person and online"


class Event(Model):
    Status = EventStatus
    Format = EventFormat

    slug = models.SlugField(max_length=200, unique=True)
    title = models.CharField(max_length=255)
    summary = models.TextField(blank=True)
    body = models.TextField(blank=True, help_text="Markdown.")
    cover = models.ForeignKey(MediaAsset, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField(null=True, blank=True)
    centre = models.ForeignKey(Centre, on_delete=models.SET_NULL, null=True, blank=True, related_name="events")
    location = models.CharField(max_length=255, blank=True, help_text="Venue or city.")
    address = models.CharField(max_length=500, blank=True)
    capacity = models.PositiveIntegerField(null=True, blank=True, help_text="Empty: no limit.")
    registration_url = models.URLField(blank=True, help_text="An outside sign-up page, if any.")
    format = models.CharField(max_length=10, choices=Format.choices, default=Format.IN_PERSON)
    online_url = models.URLField(blank=True, help_text="Where to join online. Only signed-in people are given it; "
                                 "when places are limited, only those going.")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    legacy_id = models.CharField(max_length=100, unique=True, null=True, blank=True)

    class Meta:
        db_table = "event"
        constraints = [
            one_of("status", EventStatus, table="event"),
            one_of("format", EventFormat, table="event"),
            models.CheckConstraint(condition=Q(ends_at__isnull=True) | Q(ends_at__gte=models.F("starts_at")),
                                   name="event_ends_after_start"),
        ]
        indexes = [models.Index(fields=["status", "starts_at"], name="event_by_status_start")]

    def __str__(self) -> str:
        return self.title


class RsvpStatus(models.TextChoices):
    GOING = "GOING", "Going"
    INTERESTED = "INTERESTED", "Interested"
    NOT_GOING = "NOT_GOING", "Not going"


class EventRsvp(Model):
    Status = RsvpStatus

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="rsvps")
    person = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="event_rsvps")
    status = models.CharField(max_length=10, choices=Status.choices)

    class Meta:
        db_table = "event_rsvp"
        constraints = [
            one_of("status", RsvpStatus, table="event_rsvp"),
            models.UniqueConstraint(fields=["event", "person"], name="event_rsvp_once"),
        ]


# --- Campaigns (today's causes) ---------------------------------------------------


class CampaignType(models.TextChoices):
    SPECIFIC = "SPECIFIC", "Has a funding goal"
    ONGOING = "ONGOING", "Ongoing, no fixed goal"


class CampaignStatus(models.TextChoices):
    DRAFT = "DRAFT", "Draft"
    ACTIVE = "ACTIVE", "Taking donations"
    CLOSED = "CLOSED", "Closed"


class Campaign(Model):
    """Something people give to. Amounts raised come from payments (orders and
    transactions) once that module is built."""

    Type = CampaignType
    Status = CampaignStatus

    slug = models.SlugField(max_length=200, unique=True)
    title = models.CharField(max_length=255)
    summary = models.TextField(blank=True)
    body = models.TextField(blank=True, help_text="Markdown.")
    cover = models.ForeignKey(MediaAsset, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    type = models.CharField(max_length=10, choices=Type.choices, default=Type.SPECIFIC)
    goal_amount_minor = models.PositiveBigIntegerField(default=0, help_text="In pesewas or cents; 0 for ongoing.")
    currency = models.CharField(max_length=3, default="GHS")
    impact_statement = models.CharField(max_length=255, blank=True)
    position = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    legacy_id = models.CharField(max_length=100, unique=True, null=True, blank=True)

    class Meta:
        db_table = "campaign"
        ordering = ["position", "-created_at"]
        constraints = [
            one_of("type", CampaignType, table="campaign"),
            one_of("status", CampaignStatus, table="campaign"),
        ]

    def __str__(self) -> str:
        return self.title


# --- Website blocks ----------------------------------------------------------------


class Site(models.TextChoices):
    FOUNDATION = "FOUNDATION", "jancosmicfoundation.org"
    DR_JAN = "DR_JAN", "drbaffourjan.com"


class SiteBlockKind(models.TextChoices):
    TESTIMONIAL = "TESTIMONIAL", "Testimonial"
    TEAM_MEMBER = "TEAM_MEMBER", "Team member"
    IMPACT_STAT = "IMPACT_STAT", "Impact figure"
    GALLERY_IMAGE = "GALLERY_IMAGE", "Gallery image"
    GALLERY_VIDEO = "GALLERY_VIDEO", "Gallery video"


class SiteBlock(Model):
    """Small pieces of website-only content that staff edit."""

    Site = Site
    Kind = SiteBlockKind
    Status = PublishStatus

    site = models.CharField(max_length=10, choices=Site.choices)
    kind = models.CharField(max_length=15, choices=Kind.choices)
    title = models.CharField(max_length=255, blank=True, help_text="Name, heading or figure.")
    subtitle = models.CharField(max_length=255, blank=True, help_text="Role, place or label.")
    body = models.TextField(blank=True)
    image = models.ForeignKey(MediaAsset, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    link_url = models.URLField(max_length=500, blank=True, help_text="A gallery video's YouTube or Vimeo address.")
    occurred_on = models.DateField(null=True, blank=True, help_text="When a gallery photo or video was taken.")
    position = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)

    class Meta:
        db_table = "site_block"
        ordering = ["position"]
        constraints = [
            one_of("site", Site, table="site_block"),
            one_of("kind", SiteBlockKind, table="site_block"),
            one_of("status", PublishStatus, table="site_block"),
        ]
        indexes = [models.Index(fields=["site", "kind", "status"], name="site_block_lookup")]


class TeachingFormat(models.TextChoices):
    LECTURE = "LECTURE", "Lecture"
    INTERVIEW = "INTERVIEW", "Interview"
    LIVE = "LIVE", "Live"
    DOCUMENTARY = "DOCUMENTARY", "Documentary"
    PROMOTIONAL = "PROMOTIONAL", "Promotional"


class TeachingTopicStatus(models.TextChoices):
    PENDING = "PENDING", "Planned or in progress"
    PUBLISHED = "PUBLISHED", "Published"
    ARCHIVED = "ARCHIVED", "Archived"


class TeachingTopic(Model):
    """The media team's list of teaching topics and where each stands (the JCF
    portal's Teachings page). The published videos themselves are content items."""

    topic = models.CharField(max_length=255, unique=True)
    format = models.CharField(max_length=12, choices=TeachingFormat.choices, default=TeachingFormat.LECTURE)
    language = models.CharField(max_length=10, default="en", help_text="ISO 639-1 code, e.g. en, tw.")
    status = models.CharField(max_length=10, choices=TeachingTopicStatus.choices, default=TeachingTopicStatus.PENDING)
    description = models.TextField(blank=True)
    legacy_id = models.CharField(max_length=64, null=True, blank=True, unique=True)

    class Meta:
        db_table = "teaching_topic"
        ordering = ["topic"]
        constraints = [
            one_of("format", TeachingFormat, table="teaching_topic"),
            one_of("status", TeachingTopicStatus, table="teaching_topic"),
        ]


class CampaignImage(Model):
    """A campaign's photo gallery, in order."""

    campaign = models.ForeignKey(Campaign, on_delete=models.CASCADE, related_name="images")
    image = models.ForeignKey(MediaAsset, on_delete=models.CASCADE, related_name="+")
    position = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "campaign_image"
        ordering = ["position", "created_at"]
        constraints = [models.UniqueConstraint(fields=["campaign", "image"], name="campaign_image_once")]


class Inspiration(Model):
    """One quote a day for the app's home (and its own page). The app shows
    today's; when today has none, the most recent earlier one. Days ahead can
    be written and published in advance: nobody sees a day before it comes."""

    Status = PublishStatus

    date = models.DateField(unique=True, help_text="The day it is shown (UTC).")
    title = models.CharField(max_length=255, blank=True, help_text="Headline for its page; the quote when blank.")
    slug = models.SlugField(max_length=120, unique=True, blank=True,
                            help_text="Its address in links; made from the title (or quote) when blank.")
    category = models.CharField(max_length=60, blank=True, help_text="A one-word theme, e.g. Awareness.")
    quote = models.TextField()
    author = models.CharField(max_length=255, default="Dr. Baffour Jan")
    reflection = models.TextField(blank=True, help_text="A short reflection shown under the quote.")
    body = models.TextField(blank=True, help_text="Markdown, for its page.")
    prompt_question = models.TextField(blank=True, help_text='The "Pause and reflect" question.')
    prompt_guidance = models.TextField(blank=True, help_text="A line of help under the question.")
    share_excerpt = models.CharField(max_length=300, blank=True,
                                     help_text="What a share card shows; the quote when blank.")
    sharing_allowed = models.BooleanField(default=True)
    cover = models.ForeignKey(MediaAsset, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    cover_alt_text = models.CharField(max_length=255, blank=True, help_text="What the cover shows, for screen readers.")
    audio = models.ForeignKey(MediaAsset, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                              help_text="An optional reading of it.")
    related_item = models.ForeignKey(ContentItem, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                                     help_text="A teaching to go deeper.")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    legacy_id = models.CharField(max_length=100, unique=True, null=True, blank=True)

    class Meta:
        db_table = "inspiration"
        ordering = ["-date"]
        constraints = [one_of("status", PublishStatus, table="inspiration")]

    def __str__(self) -> str:
        return f"{self.date}: {self.title or self.quote[:60]}"

    @property
    def slug_source(self) -> str:
        return self.title or " ".join(self.quote.split()[:8])

    def save(self, *args, **kwargs):
        if not self.slug:  # staff editing fills it first; this covers imports and scripts
            base = slugify(self.slug_source)[:100].strip("-") or "inspiration"
            slug, n = base, 2
            while Inspiration.objects.exclude(pk=self.pk).filter(slug=slug).exists():
                slug, n = f"{base}-{n}", n + 1
            self.slug = slug
        super().save(*args, **kwargs)


class InspirationSave(Model):
    """An inspiration someone kept to read again."""

    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="+")
    inspiration = models.ForeignKey(Inspiration, on_delete=models.CASCADE, related_name="+")

    class Meta:
        db_table = "inspiration_save"
        constraints = [models.UniqueConstraint(fields=["account", "inspiration"], name="inspiration_save_once")]


class InspirationReflection(Model):
    """That someone paused on the day's question. Only the fact: what they
    thought is never sent or kept."""

    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="+")
    inspiration = models.ForeignKey(Inspiration, on_delete=models.CASCADE, related_name="+")

    class Meta:
        db_table = "inspiration_reflection"
        constraints = [
            models.UniqueConstraint(fields=["account", "inspiration"], name="inspiration_reflection_once"),
        ]


class TextColor(models.TextChoices):
    LIGHT = "LIGHT", "Light text"
    DARK = "DARK", "Dark text"


# Designs whose artwork ships inside the app, by format. Any other design
# needs uploaded artwork for each format it offers.
BUILT_IN_SHARE_ARTWORK = {
    "cosmic": {"square", "story"},
    "dawn": {"square"},
    "stillness": {"square"},
    "light": {"square"},
}
PHOTO_SHARE_DESIGN = "photo"
SHARE_FORMATS = {"square": (1080, 1080, "1080×1080"), "story": (1080, 1920, "1080×1920")}


class ShareTemplate(Model):
    """A share-card design for inspirations: the background the words sit on.
    Staff switch designs on or off, pick the default and the order, and can
    add designs of their own by uploading artwork for each format. cosmic,
    dawn, stillness and light come with the app; uploaded artwork replaces
    theirs. "photo" needs no artwork: it puts the inspiration's own photo above
    the words, is offered only when there is one, and is then chosen first."""

    TextColor = TextColor

    code = models.SlugField(max_length=40, unique=True,
                            help_text="A short id, e.g. harmattan. cosmic, dawn, stillness and light come with the app.")
    name = models.CharField(max_length=60, help_text="Shown under the style in the app for designs you add (the app "
                                                     "names the built-in ones in the reader's language).")
    recommended_text_color = models.CharField(max_length=5, choices=TextColor.choices, default=TextColor.LIGHT,
                                              help_text="Light text on dark artwork, dark text on light artwork.")
    square = models.BooleanField(default=True, help_text="Offer it for posts (square). Needs square artwork.")
    story = models.BooleanField(default=False, help_text="Offer it for stories (tall). Needs story artwork.")
    square_image = models.ForeignKey(MediaAsset, on_delete=models.PROTECT, null=True, blank=True, related_name="+",
                                     help_text="Square artwork, 1080×1080. Leave the middle calm: the words go there.")
    story_image = models.ForeignKey(MediaAsset, on_delete=models.PROTECT, null=True, blank=True, related_name="+",
                                    help_text="Story artwork, 1080×1920. Keep the top and bottom calm too: the apps "
                                              "put their own buttons there.")
    enabled = models.BooleanField(default=True)
    is_default = models.BooleanField(default=False, help_text="Chosen first. Only one design can be the default.")
    position = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "share_template"
        ordering = ["position", "code"]
        constraints = [
            one_of("recommended_text_color", TextColor, table="share_template"),
            models.UniqueConstraint(fields=["is_default"], condition=Q(is_default=True),
                                    name="share_template_one_default"),
        ]

    def artwork(self, fmt: str):
        """The uploaded artwork for a format, or None (built-in or none)."""
        return self.square_image if fmt == "square" else self.story_image

    def clean(self):
        super().clean()
        errors = {}
        if self.code == PHOTO_SHARE_DESIGN:
            if self.square_image_id or self.story_image_id:
                errors["square_image"] = "The photo design uses each inspiration's own photo: upload no artwork."
        else:
            built_in = BUILT_IN_SHARE_ARTWORK.get(self.code, set())
            for fmt, (width, height, label) in SHARE_FORMATS.items():
                image = self.artwork(fmt)
                if image is not None:
                    if image.kind != MediaAsset.Kind.IMAGE:
                        errors[f"{fmt}_image"] = "Choose an image."
                    elif image.width and image.height and abs(image.width / image.height - width / height) > 0.02:
                        errors[f"{fmt}_image"] = (f"This picture is {image.width}×{image.height}; {fmt} artwork "
                                                  f"needs the shape of {label}.")
                if getattr(self, fmt) and image is None and fmt not in built_in:
                    errors[f"{fmt}_image"] = f"Upload {fmt} artwork ({label}), or switch {fmt} off."
        if self.enabled and not (self.square or self.story):
            errors["square"] = "Offer it for posts, stories or both, or switch it off."
        if errors:
            raise ValidationError(errors)

    def __str__(self) -> str:
        return self.name or self.code


# --- Learning history -------------------------------------------------------------


class HistoryHide(Model):
    """A teaching or course lesson someone took out of their history (and
    Continue). Its progress stays, so courses still count it; it comes back
    when they play it again (its progress is newer than `hidden_at`)."""

    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="+")
    content_item = models.ForeignKey(ContentItem, on_delete=models.CASCADE, null=True, blank=True, related_name="+")
    lesson = models.ForeignKey(Lesson, on_delete=models.CASCADE, null=True, blank=True, related_name="+")
    hidden_at = models.DateTimeField()

    class Meta:
        db_table = "history_hide"
        constraints = [
            models.CheckConstraint(
                condition=Q(content_item__isnull=False, lesson__isnull=True)
                | Q(content_item__isnull=True, lesson__isnull=False),
                name="history_hide_item_or_lesson",
            ),
            models.UniqueConstraint(fields=["account", "content_item"], condition=Q(content_item__isnull=False),
                                    name="history_hide_item_once"),
            models.UniqueConstraint(fields=["account", "lesson"], condition=Q(lesson__isnull=False),
                                    name="history_hide_lesson_once"),
        ]


# --- Wallpapers and the media kit ---------------------------------------------------


class WallpaperCategory(models.TextChoices):
    # The app's chips, in this order.
    COSMIC = "COSMIC", "Cosmic"
    NATURE = "NATURE", "Nature"
    LIGHT = "LIGHT", "Light"
    SYMBOLS = "SYMBOLS", "Symbols"


class Wallpaper(Model):
    """An image people save to their phone, tablet or computer. Staff upload
    each size as an image (media); the phone size is required."""

    Category = WallpaperCategory
    Status = PublishStatus
    Visibility = Visibility

    title = models.CharField(max_length=120)
    category = models.CharField(max_length=10, choices=Category.choices, default=Category.COSMIC)
    image_phone = models.ForeignKey(MediaAsset, on_delete=models.PROTECT, related_name="+")
    image_tablet = models.ForeignKey(MediaAsset, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    image_desktop = models.ForeignKey(MediaAsset, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    visibility = models.CharField(max_length=15, choices=Visibility.choices, default=Visibility.PUBLIC)
    visibility_program = models.ForeignKey(Program, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    position = models.PositiveIntegerField(default=0, help_text="Lower numbers come first.")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    legacy_id = models.CharField(max_length=100, unique=True, null=True, blank=True)

    class Meta:
        db_table = "wallpaper"
        ordering = ["position", "-created_at"]
        constraints = [
            one_of("category", WallpaperCategory, table="wallpaper"),
            one_of("status", PublishStatus, table="wallpaper"),
            one_of("visibility", Visibility, table="wallpaper"),
            models.CheckConstraint(
                condition=Q(visibility=Visibility.PROGRAM_MEMBERS, visibility_program__isnull=False)
                | (~Q(visibility=Visibility.PROGRAM_MEMBERS) & Q(visibility_program__isnull=True)),
                name="wallpaper_program_only_for_members",
            ),
        ]

    def __str__(self) -> str:
        return self.title


class MediaKitKind(models.TextChoices):
    LOGO = "LOGO", "Logo"
    PHOTO = "PHOTO", "Photo"
    DOCUMENT = "DOCUMENT", "Document"


class MediaKitAsset(Model):
    """A logo, photo or document members may use. The whole kit is for
    members (anyone with a current membership)."""

    Kind = MediaKitKind
    Status = PublishStatus

    title = models.CharField(max_length=120)
    description = models.TextField(blank=True)
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.LOGO)
    file = models.ForeignKey(MediaAsset, on_delete=models.PROTECT, related_name="+")
    thumbnail = models.ForeignKey(MediaAsset, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                                  help_text="An optional preview, e.g. for a document.")
    position = models.PositiveIntegerField(default=0, help_text="Lower numbers come first.")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    legacy_id = models.CharField(max_length=100, unique=True, null=True, blank=True)

    class Meta:
        db_table = "media_kit_asset"
        ordering = ["position", "-created_at"]
        constraints = [
            one_of("kind", MediaKitKind, table="media_kit_asset"),
            one_of("status", PublishStatus, table="media_kit_asset"),
        ]

    def __str__(self) -> str:
        return self.title
