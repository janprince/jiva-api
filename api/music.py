"""
/v1/music: Music & chants and playlists.

Anyone may browse; signing in adds saved state, "Recently played" and one's
own playlists (private to the account). A track or teaching the viewer may
not open is listed `locked`, without its audio.
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from django.conf import settings
from django.shortcuts import get_object_or_404
from ninja import Field, Query, Router, Schema, Status
from ninja.errors import HttpError

from apps.content import services as content
from apps.content.models import ContentItem
from apps.media.files import file_url
from apps.memberships.services import Viewer
from apps.music import services
from apps.music.models import Playlist, Track
from apps.music.services import PlaylistRefused, TrackLocked

from .security import bearer_auth, optional_bearer_auth, signed_in_account

router = Router(tags=["music"], auth=optional_bearer_auth)

LOCKED_MESSAGE = "Sign in or join the program to play this."
NOT_FOUND = "Not found"


def _viewer(request) -> Viewer:
    return Viewer.of(signed_in_account(request))


def _image(asset) -> str | None:
    return (file_url(asset) or asset.thumbnail or None) if asset else None


# --- Schemas ---------------------------------------------------------------------


class TrackOut(Schema):
    id: UUID
    slug: str
    title: str
    kind: str = Field(description="CHANT, SONG, INSTRUMENTAL or SLEEP.")
    credit: str
    duration_sec: int | None
    size_bytes: int | None
    cover_image: str | None
    audio_url: str | None = Field(description="Plays the track; null when locked. A members-only file's link stops "
                                              "working after an hour: fetch again.")
    language: str
    locked: bool
    saved: bool


class TrackDetailOut(TrackOut):
    words: str
    meaning: str
    share_url: str


class KindCountOut(Schema):
    value: str
    count: int


class TeachingEntryOut(Schema):
    """A teaching in a playlist: its card, and its audio when it is an
    audio teaching the viewer may open."""

    id: UUID
    channel: str
    slug: str
    title: str
    summary: str
    thumbnail: str | None
    media_kind: str | None
    duration_sec: int | None
    locked: bool
    audio_url: str | None


class MusicEntryOut(Schema):
    id: UUID = Field(description="The entry's own id, for removing and reordering.")
    kind: str = Field(description="TRACK or TEACHING.")
    position: int
    track: TrackOut | None
    teaching: TeachingEntryOut | None


class PlaylistOut(Schema):
    id: UUID
    slug: str
    title: str
    description: str
    cover_image: str | None = Field(description="Its own cover, else its first entry's.")
    is_curated: bool
    is_mine: bool
    is_featured: bool
    saved: bool
    item_count: int
    track_count: int
    teaching_count: int
    chant_count: int
    total_duration_sec: int
    total_size_bytes: int | None = Field(description="Null when no entry has a known size.")
    size_complete: bool
    updated_at: datetime


class PlaylistDetailOut(PlaylistOut):
    items: list[MusicEntryOut]


class PlaylistAddOut(PlaylistDetailOut):
    added: bool = Field(description="False when it was already there.")


class MusicHomeOut(Schema):
    featured: PlaylistOut | None = Field(description="The playlist of the week.")
    kinds: list[KindCountOut]
    recent: list[TrackOut] = Field(description="Recently played; empty for guests.")


class PlaylistIn(Schema):
    title: str = Field(..., min_length=1, max_length=120)
    description: str = Field("", max_length=2000)


class PlaylistPatch(Schema):
    title: str | None = Field(None, min_length=1, max_length=120)
    description: str | None = Field(None, max_length=2000)


class MusicEntryIn(Schema):
    kind: Literal["TRACK", "TEACHING"]
    id: UUID = Field(description="The track's or teaching's id.")


class OrderIn(Schema):
    item_ids: list[UUID] = Field(description="Every entry's id, once, in the new order.")


class PlayedOut(Schema):
    track_id: UUID
    play_count: int


# --- Builders ----------------------------------------------------------------------


def _track(viewer: Viewer, t: Track, saved: set, **extra) -> dict:
    locked = services.track_locked(viewer, t)
    return dict(
        id=t.id, slug=t.slug, title=t.title, kind=t.kind, credit=t.credit, duration_sec=t.audio.duration_sec,
        size_bytes=t.audio.size_bytes, cover_image=_image(t.cover),
        audio_url=None if locked else services.track_audio(viewer, t),
        language=t.language, locked=locked, saved=t.id in saved, **extra,
    )


def _teaching(viewer: Viewer, item: ContentItem) -> TeachingEntryOut:
    primary = content.primary_media(item)
    locked = content.item_locked(viewer, item)
    audio = None
    if not locked and primary is not None and primary.kind == "AUDIO":
        audio = file_url(content.primary_media(content.open_item(viewer, item)))
    return TeachingEntryOut(
        id=item.id, channel=item.channel.code, slug=item.slug, title=item.title, summary=item.summary,
        thumbnail=(primary.thumbnail if primary and primary.thumbnail else None) or (
            item.cover.thumbnail if item.cover and item.cover.thumbnail else None),
        media_kind=primary.kind if primary else None, duration_sec=primary.duration_sec if primary else None,
        locked=locked, audio_url=audio,
    )


def _playlist(viewer: Viewer, p: Playlist, *, saved: set, saved_tracks: set | None = None, items: bool = False,
              **extra) -> dict:
    entries = services.entries(p)
    duration = size = 0
    size_complete = True
    tracks = teachings = chants = 0
    cover = None
    for e in entries:
        if e.track_id:
            tracks += 1
            chants += e.track.kind == Track.Kind.CHANT
            duration += e.track.audio.duration_sec or 0
            if e.track.audio.size_bytes:
                size += e.track.audio.size_bytes
            else:
                size_complete = False
            cover = cover or _image(e.track.cover)
        else:
            teachings += 1
            primary = content.primary_media(e.content_item)
            duration += (primary.duration_sec or 0) if primary else 0
            size_complete = False
            cover = cover or (primary.thumbnail if primary and primary.thumbnail else None)
    out = dict(
        id=p.id, slug=p.slug, title=p.title, description=p.description, cover_image=_image(p.cover) or cover,
        is_curated=p.is_curated, is_mine=viewer.account is not None and p.owner_id == viewer.account.id,
        is_featured=p.is_featured, saved=p.id in saved, item_count=len(entries), track_count=tracks,
        teaching_count=teachings, chant_count=chants, total_duration_sec=duration, total_size_bytes=size or None,
        size_complete=size_complete, updated_at=p.updated_at, **extra,
    )
    if items:
        saved_tracks = saved_tracks if saved_tracks is not None else services.saved_track_ids(
            viewer, [e.track for e in entries if e.track_id])
        out["items"] = [
            MusicEntryOut(id=e.id, position=e.position, kind="TRACK", teaching=None,
                     track=TrackOut(**_track(viewer, e.track, saved_tracks)))
            if e.track_id else
            MusicEntryOut(id=e.id, position=e.position, kind="TEACHING", track=None,
                     teaching=_teaching(viewer, e.content_item))
            for e in entries
        ]
    return out


def _detail(viewer: Viewer, p: Playlist, **extra) -> dict:
    return _playlist(viewer, p, saved=services.saved_playlist_ids(viewer, [p]), items=True, **extra)


def _share_url(t: Track) -> str:
    return f"{settings.MUSIC_URL.rstrip('/')}/{t.slug}"


def _live_track(track_id: UUID) -> Track:
    return get_object_or_404(services.live_tracks(), id=track_id)


def _own(request, playlist_id: UUID) -> tuple[Viewer, Playlist]:
    viewer = _viewer(request)
    playlist = services.own_playlist(viewer, playlist_id)
    if playlist is None:
        raise HttpError(404, NOT_FOUND)
    return viewer, playlist


def _reload(viewer: Viewer, playlist: Playlist) -> Playlist:
    return services.own_playlist(viewer, playlist.id)


# --- Tracks ------------------------------------------------------------------------


@router.get("/home", response=MusicHomeOut, summary="The top of Music & chants")
def music_home(request):
    viewer = _viewer(request)
    featured = services.featured_playlist()
    counts = services.kind_counts()
    recent = services.recently_played(viewer)
    saved = services.saved_track_ids(viewer, recent)
    return MusicHomeOut(
        featured=PlaylistOut(**_playlist(viewer, featured, saved=services.saved_playlist_ids(viewer, [featured])))
        if featured else None,
        kinds=[KindCountOut(value=k, count=counts.get(k, 0)) for k in Track.Kind.values],
        recent=[TrackOut(**_track(viewer, t, saved)) for t in recent],
    )


@router.get("/tracks", response=list[TrackOut], summary="Tracks, by kind or words")
def list_tracks(request, kind: Literal["CHANT", "SONG", "INSTRUMENTAL", "SLEEP"] | None = None,
                q: str | None = Query(None, max_length=100, description="Words in the title, credit or lyrics")):
    viewer = _viewer(request)
    rows = list(services.tracks(kind=kind, query=q)[:200])
    saved = services.saved_track_ids(viewer, rows)
    return [_track(viewer, t, saved) for t in rows]


@router.get("/tracks/{track_id}", response=TrackDetailOut, summary="A track, with its words and meaning")
def get_track(request, track_id: UUID):
    viewer = _viewer(request)
    track = _live_track(track_id)
    return _track(viewer, track, services.saved_track_ids(viewer, [track]), words=track.words,
                  meaning=track.meaning, share_url=_share_url(track))


@router.post("/tracks/{track_id}/played", response=PlayedOut, auth=bearer_auth, summary="Played (Recently played)")
def track_played(request, track_id: UUID):
    viewer = _viewer(request)
    track = _live_track(track_id)
    try:
        services.track_audio(viewer, track)
    except TrackLocked:
        raise HttpError(403, LOCKED_MESSAGE) from None
    play = services.mark_played(viewer, track)
    return PlayedOut(track_id=track.id, play_count=play.play_count)


@router.put("/tracks/{track_id}/saved", response={204: None}, auth=bearer_auth, summary="Save a track")
def save_track(request, track_id: UUID):
    services.set_track_saved(_viewer(request), _live_track(track_id), True)
    return Status(204, None)


@router.delete("/tracks/{track_id}/saved", response={204: None}, auth=bearer_auth, summary="Unsave a track")
def unsave_track(request, track_id: UUID):
    services.set_track_saved(_viewer(request), _live_track(track_id), False)
    return Status(204, None)


# --- Playlists ---------------------------------------------------------------------


@router.get("/playlists", response=list[PlaylistOut], summary="JCF's playlists")
def curated(request):
    """The playlist of the week first. One with nothing in it is left out."""
    viewer = _viewer(request)
    rows = list(services.curated_playlists())
    saved = services.saved_playlist_ids(viewer, rows)
    out = [_playlist(viewer, p, saved=saved) for p in rows]
    return [p for p in out if p["item_count"]]


@router.get("/playlists/mine", response=list[PlaylistOut], auth=bearer_auth, summary="My playlists")
def mine(request):
    viewer = _viewer(request)
    return [_playlist(viewer, p, saved=set()) for p in services.my_playlists(viewer)]


@router.post("/playlists/mine", response={201: PlaylistDetailOut}, auth=bearer_auth, summary="Make a playlist")
def create_playlist(request, body: PlaylistIn):
    viewer = _viewer(request)
    playlist = services.create_playlist(viewer, body.title, body.description)
    return Status(201, _detail(viewer, _reload(viewer, playlist)))


@router.get("/playlists/{uuid:playlist_id}", response=PlaylistDetailOut, summary="A playlist and its entries")
def get_playlist(request, playlist_id: UUID):
    """A JCF playlist, or your own; someone else's answers 404."""
    viewer = _viewer(request)
    playlist = services.openable_playlist(viewer, playlist_id)
    if playlist is None:
        raise HttpError(404, NOT_FOUND)
    return _detail(viewer, playlist)


@router.patch("/playlists/{uuid:playlist_id}", response=PlaylistDetailOut, auth=bearer_auth,
              summary="Rename my playlist")
def edit_playlist(request, playlist_id: UUID, body: PlaylistPatch):
    viewer, playlist = _own(request, playlist_id)
    data = body.model_dump(exclude_unset=True)
    for field in ("title", "description"):
        if data.get(field) is not None:
            setattr(playlist, field, data[field].strip())
    playlist.full_clean()
    playlist.save()
    return _detail(viewer, _reload(viewer, playlist))


@router.delete("/playlists/{uuid:playlist_id}", response={204: None}, auth=bearer_auth,
               summary="Delete my playlist")
def delete_playlist(request, playlist_id: UUID):
    _, playlist = _own(request, playlist_id)
    playlist.delete()
    return Status(204, None)


@router.put("/playlists/{uuid:playlist_id}/saved", response={204: None}, auth=bearer_auth,
            summary="Save a playlist")
def save_playlist(request, playlist_id: UUID):
    viewer = _viewer(request)
    playlist = services.openable_playlist(viewer, playlist_id)
    if playlist is None:
        raise HttpError(404, NOT_FOUND)
    services.set_playlist_saved(viewer, playlist, True)
    return Status(204, None)


@router.delete("/playlists/{uuid:playlist_id}/saved", response={204: None}, auth=bearer_auth,
               summary="Unsave a playlist")
def unsave_playlist(request, playlist_id: UUID):
    viewer = _viewer(request)
    services.set_playlist_saved(viewer, get_object_or_404(Playlist, id=playlist_id), False)
    return Status(204, None)


@router.post("/playlists/{uuid:playlist_id}/items", response={201: PlaylistAddOut, 200: PlaylistAddOut},
             auth=bearer_auth, summary="Add a track or teaching to my playlist")
def add_entry(request, playlist_id: UUID, body: MusicEntryIn):
    """Adds to the end (201). Already there: the playlist unchanged, `added:
    false` (200). 409 when the playlist is full."""
    viewer, playlist = _own(request, playlist_id)
    try:
        if body.kind == "TRACK":
            added = services.add_entry(playlist, track=_live_track(body.id))
        else:
            added = services.add_entry(playlist, item=get_object_or_404(content.live_items(), id=body.id))
    except PlaylistRefused as e:
        raise HttpError(409, str(e)) from None
    return Status(201 if added else 200, _detail(viewer, _reload(viewer, playlist), added=added))


@router.put("/playlists/{uuid:playlist_id}/items/order", response=PlaylistDetailOut, auth=bearer_auth,
            summary="Reorder my playlist")
def reorder(request, playlist_id: UUID, body: OrderIn):
    viewer, playlist = _own(request, playlist_id)
    try:
        services.reorder(playlist, body.item_ids)
    except PlaylistRefused as e:
        raise HttpError(409, str(e)) from None
    return _detail(viewer, _reload(viewer, playlist))


@router.delete("/playlists/{uuid:playlist_id}/items/{uuid:item_id}", response=PlaylistDetailOut, auth=bearer_auth,
               summary="Take an entry out of my playlist")
def remove_entry(request, playlist_id: UUID, item_id: UUID):
    viewer, playlist = _own(request, playlist_id)
    if not services.remove_entry(playlist, item_id):
        raise HttpError(404, NOT_FOUND)
    return _detail(viewer, _reload(viewer, playlist))



