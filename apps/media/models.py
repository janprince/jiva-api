"""
Media: every video, audio file, image and document the platform shows, wherever
it is hosted. Lessons, practices and (later) content items point at these rows
instead of keeping their own video columns, and each language version is its own
row.

The playable id (`provider_id` or `storage_key`) of private media is only given
to someone allowed to watch it; see apps/learning/services.py.
"""

from django.db import models
from django.db.models import Q

from apps.core.models import Model, one_of


class MediaKind(models.TextChoices):
    VIDEO = "VIDEO", "Video"
    AUDIO = "AUDIO", "Audio"
    IMAGE = "IMAGE", "Image"
    DOCUMENT = "DOCUMENT", "Document"


class MediaProvider(models.TextChoices):
    YOUTUBE = "YOUTUBE", "YouTube"
    VIMEO = "VIMEO", "Vimeo"
    R2 = "R2", "Our own storage (Cloudflare R2)"


class MediaStatus(models.TextChoices):
    READY = "READY", "Ready"
    PROCESSING = "PROCESSING", "Processing"
    ARCHIVED = "ARCHIVED", "Archived"


class MediaAsset(Model):
    Kind = MediaKind
    Provider = MediaProvider
    Status = MediaStatus

    kind = models.CharField(max_length=10, choices=Kind.choices)
    provider = models.CharField(max_length=10, choices=Provider.choices)
    provider_id = models.CharField(max_length=200, blank=True, help_text="The video's id at YouTube or Vimeo.")
    storage_key = models.CharField(max_length=500, blank=True, help_text="The file's key in our own storage.")
    title = models.CharField(max_length=200, blank=True)
    language = models.CharField(max_length=10, blank=True, help_text="ISO 639-1 code, e.g. en, tw.")
    duration_sec = models.PositiveIntegerField(null=True, blank=True)
    thumbnail = models.CharField(max_length=500, blank=True, help_text="Image URL or storage key.")
    width = models.PositiveIntegerField(null=True, blank=True, help_text="Images: in pixels.")
    height = models.PositiveIntegerField(null=True, blank=True, help_text="Images: in pixels.")
    size_bytes = models.PositiveBigIntegerField(null=True, blank=True,
                                                help_text="The file's size, for downloads (\"Download all · 41 MB\").")
    is_private = models.BooleanField(default=False, help_text="Members only: never cached or shown publicly.")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.READY)
    legacy_id = models.CharField(max_length=100, unique=True, null=True, blank=True)

    class Meta:
        db_table = "media_asset"
        constraints = [
            one_of("kind", MediaKind, table="media_asset"),
            one_of("provider", MediaProvider, table="media_asset"),
            one_of("status", MediaStatus, table="media_asset"),
            models.CheckConstraint(
                condition=~Q(provider_id="", storage_key=""),
                name="media_asset_has_location",
            ),
        ]
        indexes = [models.Index(fields=["provider", "provider_id"], name="media_asset_by_provider_id")]

    def __str__(self) -> str:
        return self.title or f"{self.kind} {self.provider_id or self.storage_key}"
