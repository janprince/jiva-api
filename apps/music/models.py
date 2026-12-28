"""
Music & chants: tracks (chants, songs, instrumentals, sleep audio) and
playlists.

- A track's audio and cover are `media_asset` rows, like teachings'.
- Who may play a track follows the content rules (`visibility`, see
  apps/content/services.py): a locked track is listed without its audio.
- A playlist without an owner is curated by staff and shown to everyone; one
  with an owner is that account's own and private to it. A playlist holds
  tracks and teachings (content items).
"""

from django.db import models
from django.db.models import Q

from apps.content.models import ContentItem, Visibility
from apps.core.models import Model, PublishStatus, one_of
from apps.identity.models import Account
from apps.media.models import MediaAsset
from apps.memberships.models import Program


class TrackKind(models.TextChoices):
    # The library's chips, in this order.
    CHANT = "CHANT", "Chant"
    SONG = "SONG", "Song"
    INSTRUMENTAL = "INSTRUMENTAL", "Instrumental"
    SLEEP = "SLEEP", "Sleep"


class Track(Model):
    Kind = TrackKind
    Status = PublishStatus
    Visibility = Visibility

    title = models.CharField(max_length=255)
    slug = models.SlugField(max_length=200, unique=True)
    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.CHANT)
    credit = models.CharField(max_length=255, blank=True, help_text='Who sings or plays it, e.g. "JCF Choir · Accra".')
    audio = models.ForeignKey(MediaAsset, on_delete=models.PROTECT, related_name="+",
                              help_text="The audio: a file in our storage (R2).")
    cover = models.ForeignKey(MediaAsset, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                              help_text="Square artwork works best.")
    words = models.TextField(blank=True, help_text="The words, as sung: one line per line, a blank line between verses.")
    meaning = models.TextField(blank=True, help_text="What the words mean, or a translation.")
    language = models.CharField(max_length=10, blank=True, help_text="ISO 639-1 code (en, tw); blank for no words.")
    visibility = models.CharField(max_length=15, choices=Visibility.choices, default=Visibility.PUBLIC)
    visibility_program = models.ForeignKey(Program, on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    position = models.PositiveIntegerField(default=0, help_text="Lower numbers come first.")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    legacy_id = models.CharField(max_length=100, unique=True, null=True, blank=True)

    class Meta:
        db_table = "track"
        ordering = ["position", "-created_at"]
        constraints = [
            one_of("kind", TrackKind, table="track"),
            one_of("status", PublishStatus, table="track"),
            one_of("visibility", Visibility, table="track"),
            models.CheckConstraint(
                condition=Q(visibility=Visibility.PROGRAM_MEMBERS, visibility_program__isnull=False)
                | (~Q(visibility=Visibility.PROGRAM_MEMBERS) & Q(visibility_program__isnull=True)),
                name="track_program_only_for_members",
            ),
        ]
        indexes = [models.Index(fields=["kind", "status"], name="track_by_kind")]

    def __str__(self) -> str:
        return self.title


class Playlist(Model):
    Status = PublishStatus

    title = models.CharField(max_length=120)
    slug = models.SlugField(max_length=140, unique=True)
    description = models.TextField(blank=True)
    cover = models.ForeignKey(MediaAsset, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    owner = models.ForeignKey(Account, on_delete=models.CASCADE, null=True, blank=True, related_name="playlists",
                              help_text="Empty for a JCF playlist; set for someone's own.")
    is_featured = models.BooleanField(default=False, help_text='"Playlist of the week". Only one playlist carries it.')
    position = models.PositiveIntegerField(default=0, help_text="Lower numbers come first.")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT,
                              help_text="JCF playlists show when published; someone's own are always theirs.")
    legacy_id = models.CharField(max_length=100, unique=True, null=True, blank=True)

    class Meta:
        db_table = "playlist"
        ordering = ["position", "-created_at"]
        constraints = [
            one_of("status", PublishStatus, table="playlist"),
            models.CheckConstraint(condition=Q(owner__isnull=True) | Q(is_featured=False),
                                   name="playlist_own_never_featured"),
            models.UniqueConstraint(fields=["is_featured"], condition=Q(is_featured=True),
                                    name="playlist_one_featured"),
        ]
        indexes = [models.Index(fields=["owner", "-updated_at"], name="playlist_by_owner")]

    def __str__(self) -> str:
        return self.title

    @property
    def is_curated(self) -> bool:
        return self.owner_id is None


class PlaylistItem(Model):
    """One entry: a track or a teaching, never both."""

    playlist = models.ForeignKey(Playlist, on_delete=models.CASCADE, related_name="items")
    track = models.ForeignKey(Track, on_delete=models.CASCADE, null=True, blank=True, related_name="+")
    content_item = models.ForeignKey(ContentItem, on_delete=models.CASCADE, null=True, blank=True, related_name="+")
    position = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "playlist_item"
        ordering = ["position", "created_at"]
        constraints = [
            models.CheckConstraint(
                condition=Q(track__isnull=False, content_item__isnull=True)
                | Q(track__isnull=True, content_item__isnull=False),
                name="playlist_item_track_or_item",
            ),
            models.UniqueConstraint(fields=["playlist", "track"], condition=Q(track__isnull=False),
                                    name="playlist_item_track_once"),
            models.UniqueConstraint(fields=["playlist", "content_item"], condition=Q(content_item__isnull=False),
                                    name="playlist_item_item_once"),
        ]


class TrackPlay(Model):
    """"Recently played": one row per account and track."""

    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="+")
    track = models.ForeignKey(Track, on_delete=models.CASCADE, related_name="+")
    play_count = models.PositiveIntegerField(default=1)
    last_played_at = models.DateTimeField()

    class Meta:
        db_table = "track_play"
        constraints = [models.UniqueConstraint(fields=["account", "track"], name="track_play_once")]
        indexes = [models.Index(fields=["account", "-last_played_at"], name="track_play_recent")]


class TrackSave(Model):
    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="+")
    track = models.ForeignKey(Track, on_delete=models.CASCADE, related_name="+")

    class Meta:
        db_table = "track_save"
        constraints = [models.UniqueConstraint(fields=["account", "track"], name="track_save_once")]


class PlaylistSave(Model):
    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="+")
    playlist = models.ForeignKey(Playlist, on_delete=models.CASCADE, related_name="+")

    class Meta:
        db_table = "playlist_save"
        constraints = [models.UniqueConstraint(fields=["account", "playlist"], name="playlist_save_once")]
