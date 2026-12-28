"""
Editing Music & chants (tracks, JCF's playlists and their entries),
wallpapers and the media kit, with the same endpoints as the rest of
publishing (`editable`). People's own playlists are never listed or changed
here: they are private to them.

Files are uploaded first (POST /v1/staff/uploads, folders `music`,
`wallpapers`, `media-kit`) and recorded as media; their ids go here.
"""

from django.core.exceptions import ValidationError

from apps.content.models import MediaKitAsset, Wallpaper
from apps.media.models import MediaAsset
from apps.music.models import Playlist, PlaylistItem, Track
from apps.staff.permissions import Perm

from .publishing import editable

CONTENT = (Perm.CONTENT,)


def _kind(asset_id, kinds: tuple[str, ...], field: str, what: str) -> None:
    if asset_id and not MediaAsset.objects.filter(id=asset_id, kind__in=kinds).exists():
        raise ValidationError({field: f"Choose {what}."})


def _check_track(track: Track) -> None:
    _kind(track.audio_id, ("AUDIO",), "audio", "an audio file")
    _kind(track.cover_id, ("IMAGE",), "cover", "an image")


def _check_playlist(playlist: Playlist) -> None:
    playlist.owner = None  # staff edit JCF's playlists only
    _kind(playlist.cover_id, ("IMAGE",), "cover", "an image")
    if playlist.is_featured and Playlist.objects.filter(is_featured=True).exclude(pk=playlist.pk).exists():
        raise ValidationError({"is_featured": "Another playlist is the playlist of the week: take it off that one first."})


def _check_entry(entry: PlaylistItem) -> None:
    if entry.playlist_id and Playlist.objects.filter(id=entry.playlist_id, owner__isnull=False).exists():
        raise ValidationError({"playlist": "Choose one of JCF's playlists."})


def _check_wallpaper(w: Wallpaper) -> None:
    for field in ("image_phone", "image_tablet", "image_desktop"):
        _kind(getattr(w, f"{field}_id"), ("IMAGE",), field, "an image")


def _check_media_kit(a: MediaKitAsset) -> None:
    _kind(a.thumbnail_id, ("IMAGE",), "thumbnail", "an image")


editable("/tracks", Track, perms=CONTENT, filters={"status": "status", "kind": "kind"},
         search=("title", "credit", "slug"), ordering=("position", "-created_at"), prepare=_check_track)
editable("/playlists", Playlist, perms=CONTENT, filters={"status": "status"}, search=("title", "slug"),
         ordering=("-is_featured", "position", "-created_at"), prepare=_check_playlist,
         where={"owner__isnull": True})
editable("/playlist-items", PlaylistItem, perms=CONTENT, filters={"playlist_id": "playlist_id"},
         ordering=("playlist_id", "position", "created_at"), prepare=_check_entry, drafts_only_delete=False,
         where={"playlist__owner__isnull": True})
editable("/wallpapers", Wallpaper, perms=CONTENT, filters={"status": "status", "category": "category"},
         search=("title",), ordering=("position", "-created_at"), prepare=_check_wallpaper)
editable("/media-kit", MediaKitAsset, perms=CONTENT, filters={"status": "status", "kind": "kind"},
         search=("title", "description"), ordering=("position", "-created_at"), prepare=_check_media_kit)
