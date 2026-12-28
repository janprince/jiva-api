"""
Music rules. The API and the staff portal both go through these functions.

- A track is live when PUBLISHED. Who may play it follows the content rules
  (`visibility`); a locked track is listed without its audio, and only
  `track_audio` hands the audio out, after checking.
- JCF playlists show when published; someone's own playlist is theirs alone
  (another account gets 404, never 403, so nothing says it exists).
- A playlist's entries skip what is gone (an unpublished track or teaching);
  a teaching or track the viewer may not open stays listed, marked locked.
"""

from django.db import transaction
from django.db.models import Count, Max, Prefetch, Q, QuerySet
from django.utils import timezone
from django.utils.text import slugify

from apps.content import services as content
from apps.content.models import ContentItem, ContentMedia
from apps.content.models import Visibility
from apps.media.files import file_url
from apps.memberships.services import Viewer

from .models import Playlist, PlaylistItem, PlaylistSave, Track, TrackPlay, TrackSave

PUBLISHED = Track.Status.PUBLISHED
MAX_PLAYLIST_ITEMS = 500
RECENT_LIMIT = 6


class TrackLocked(Exception):
    """The viewer may see the track exists but not play it."""


class PlaylistRefused(Exception):
    """The playlist is full, or the order sent does not match it."""


# --- Tracks --------------------------------------------------------------------------


def track_locked(viewer: Viewer, track: Track) -> bool:
    if track.visibility == Visibility.PUBLIC:
        return False
    if track.visibility == Visibility.SIGNED_IN:
        return not viewer.is_signed_in
    return not viewer.can_access(track.visibility_program.code)


def live_tracks() -> QuerySet[Track]:
    return Track.objects.filter(status=PUBLISHED).select_related("audio", "cover", "visibility_program")


def track_audio(viewer: Viewer, track: Track) -> str | None:
    """The link that plays the track; raises TrackLocked first."""
    if track_locked(viewer, track):
        raise TrackLocked(track.pk)
    return file_url(track.audio)


def tracks(*, kind: str | None = None, query: str | None = None) -> QuerySet[Track]:
    qs = live_tracks()
    if kind:
        qs = qs.filter(kind=kind)
    if query:
        qs = qs.filter(Q(title__icontains=query) | Q(credit__icontains=query) | Q(words__icontains=query))
    return qs.order_by("position", "-created_at")


def kind_counts() -> dict[str, int]:
    rows = Track.objects.filter(status=PUBLISHED).order_by().values("kind").annotate(n=Count("id"))
    return {r["kind"]: r["n"] for r in rows}


def saved_track_ids(viewer: Viewer, tracks) -> set:
    if viewer.account is None or not tracks:
        return set()
    return set(TrackSave.objects.filter(account=viewer.account, track__in=tracks).values_list("track_id", flat=True))


def set_track_saved(viewer: Viewer, track: Track, saved: bool) -> None:
    if saved:
        TrackSave.objects.get_or_create(account=viewer.account, track=track)
    else:
        TrackSave.objects.filter(account=viewer.account, track=track).delete()


@transaction.atomic
def mark_played(viewer: Viewer, track: Track) -> TrackPlay:
    now = timezone.now()
    play, created = TrackPlay.objects.select_for_update().get_or_create(
        account=viewer.account, track=track, defaults={"last_played_at": now})
    if not created:
        play.play_count += 1
        play.last_played_at = now
        play.save()
    return play


def recently_played(viewer: Viewer, limit: int = RECENT_LIMIT) -> list[Track]:
    if viewer.account is None:
        return []
    ids = list(TrackPlay.objects.filter(account=viewer.account, track__status=PUBLISHED)
               .order_by("-last_played_at").values_list("track_id", flat=True)[:limit])
    by_id = {t.id: t for t in live_tracks().filter(id__in=ids)}
    return [by_id[i] for i in ids if i in by_id]


# --- Playlists -----------------------------------------------------------------------


def _with_items(qs: QuerySet[Playlist]) -> QuerySet[Playlist]:
    items = PlaylistItem.objects.select_related(
        "track__audio", "track__cover", "track__visibility_program",
        "content_item__channel", "content_item__cover", "content_item__visibility_program",
    ).prefetch_related(
        Prefetch("content_item__media", queryset=ContentMedia.objects.select_related("media_asset")),
    ).order_by("position", "created_at")
    return qs.select_related("cover").prefetch_related(Prefetch("items", queryset=items))


def curated_playlists() -> QuerySet[Playlist]:
    """JCF's published playlists, the playlist of the week first."""
    return _with_items(Playlist.objects.filter(owner__isnull=True, status=PUBLISHED)
                       .order_by("-is_featured", "position", "-created_at"))


def featured_playlist() -> Playlist | None:
    return curated_playlists().filter(is_featured=True).first()


def my_playlists(viewer: Viewer) -> QuerySet[Playlist]:
    return _with_items(Playlist.objects.filter(owner=viewer.account).order_by("-updated_at"))


def openable_playlist(viewer: Viewer, playlist_id) -> Playlist | None:
    """A JCF playlist, or the viewer's own."""
    mine = Q(owner=viewer.account) if viewer.account is not None else Q(pk__in=[])
    return _with_items(Playlist.objects.filter(Q(owner__isnull=True, status=PUBLISHED) | mine)).filter(
        pk=playlist_id).first()


def own_playlist(viewer: Viewer, playlist_id) -> Playlist | None:
    return _with_items(Playlist.objects.filter(owner=viewer.account)).filter(pk=playlist_id).first()


def entries(playlist: Playlist) -> list[PlaylistItem]:
    """The entries still there: published tracks and live teachings."""
    now = timezone.now()
    out = []
    for item in playlist.items.all():
        if item.track_id:
            if item.track.status == PUBLISHED:
                out.append(item)
            continue
        ci = item.content_item
        if (ci.status == ContentItem.Status.PUBLISHED and ci.published_at and ci.published_at <= now
                and (ci.ends_at is None or ci.ends_at > now) and ci.channel.is_active):
            out.append(item)
    return out


def _unique_slug(title: str) -> str:
    base = slugify(title)[:120].strip("-") or "playlist"
    slug, n = base, 2
    while Playlist.objects.filter(slug=slug).exists():
        slug, n = f"{base}-{n}", n + 1
    return slug


def create_playlist(viewer: Viewer, title: str, description: str = "") -> Playlist:
    playlist = Playlist(owner=viewer.account, title=title.strip(), description=description.strip(),
                        slug=_unique_slug(title), status=PUBLISHED)
    playlist.full_clean()
    playlist.save()
    return playlist


@transaction.atomic
def add_entry(playlist: Playlist, *, track: Track | None = None, item: ContentItem | None = None) -> bool:
    """Adds to the end; False when it was already there."""
    playlist = Playlist.objects.select_for_update().get(pk=playlist.pk)
    lookup = {"track": track} if track is not None else {"content_item": item}
    if playlist.items.filter(**lookup).exists():
        return False
    if playlist.items.count() >= MAX_PLAYLIST_ITEMS:
        raise PlaylistRefused("This playlist is full.")
    last = playlist.items.aggregate(m=Max("position"))["m"]
    PlaylistItem.objects.create(playlist=playlist, position=0 if last is None else last + 1, **lookup)
    playlist.save(update_fields=["updated_at"])
    return True


@transaction.atomic
def remove_entry(playlist: Playlist, item_id) -> bool:
    deleted, _ = PlaylistItem.objects.filter(playlist=playlist, pk=item_id).delete()
    if deleted:
        playlist.save(update_fields=["updated_at"])
    return bool(deleted)


@transaction.atomic
def reorder(playlist: Playlist, item_ids: list) -> None:
    """`item_ids` must name every entry of the playlist once."""
    playlist = Playlist.objects.select_for_update().get(pk=playlist.pk)
    current = set(playlist.items.values_list("id", flat=True))
    if len(item_ids) != len(set(item_ids)) or set(item_ids) != current:
        raise PlaylistRefused("List every item of the playlist once.")
    for position, item_id in enumerate(item_ids):
        PlaylistItem.objects.filter(pk=item_id).update(position=position)
    playlist.save(update_fields=["updated_at"])


def saved_playlist_ids(viewer: Viewer, playlists) -> set:
    if viewer.account is None or not playlists:
        return set()
    return set(PlaylistSave.objects.filter(account=viewer.account, playlist__in=playlists)
               .values_list("playlist_id", flat=True))


def set_playlist_saved(viewer: Viewer, playlist: Playlist, saved: bool) -> None:
    if saved:
        PlaylistSave.objects.get_or_create(account=viewer.account, playlist=playlist)
    else:
        PlaylistSave.objects.filter(account=viewer.account, playlist=playlist).delete()


def item_locked(viewer: Viewer, item: ContentItem) -> bool:
    return content.item_locked(viewer, item)
