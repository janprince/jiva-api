"""Wallpapers and the media kit as the app uses them, and the staff side of
music, wallpapers and the media kit."""

import pytest

from apps.content.models import MediaKitAsset, Wallpaper
from apps.content.tests.factories import Visibility
from apps.identity.models import Account
from apps.media.models import MediaAsset
from apps.memberships import services as memberships
from apps.memberships.models import Membership, Program
from apps.music.models import Playlist, Track
from apps.staff.models import AuditLog

from .test_music import make_track
from .test_signup_and_me import sign_up
from .test_staff import h, staff  # noqa: F401  (the fixture)

pytestmark = pytest.mark.django_db
JSON = {"content_type": "application/json"}


def image(key, width=1080, height=2340, size=None):
    return MediaAsset.objects.create(kind="IMAGE", provider="R2", storage_key=key, width=width, height=height,
                                     size_bytes=size, thumbnail=f"https://images.example.org/{key}")


@pytest.fixture
def wallpapers():
    def make(title, **fields):
        return Wallpaper.objects.create(title=title, image_phone=image(f"wallpapers/{title}-phone.jpg"),
                                        status="PUBLISHED", **fields)
    return {
        "stars": make("stars", image_desktop=image("wallpapers/stars-desktop.jpg", 3840, 2160)),
        "river": make("river", category="NATURE"),
        "signed": make("signed", visibility=Visibility.SIGNED_IN),
        "inner": make("inner", visibility=Visibility.PROGRAM_MEMBERS,
                      visibility_program=Program.objects.get(code=Program.INNER_SPACE)),
        "draft": Wallpaper.objects.create(title="draft", image_phone=image("wallpapers/draft.jpg")),
    }


@pytest.fixture
def kit():
    return MediaKitAsset.objects.create(title="Logo", kind="LOGO", status="PUBLISHED",
                                        file=image("media-kit/logo.png", 512, 512, size=20_000))


def test_guests_see_public_wallpapers_with_their_sizes(client, wallpapers):
    body = client.get("/v1/wallpapers").json()
    assert [w["title"] for w in body["items"]] == ["river", "stars"]  # newest first
    stars = next(w for w in body["items"] if w["title"] == "stars")
    assert set(stars["sizes"]) == {"PHONE", "DESKTOP"}
    assert stars["sizes"]["DESKTOP"] == {"url": "https://images.example.org/wallpapers/stars-desktop.jpg",
                                         "width": 3840, "height": 2160}
    assert body["categories"] == [{"value": "COSMIC", "label": "Cosmic", "count": 1},
                                  {"value": "NATURE", "label": "Nature", "count": 1}]
    assert body["media_kit_allowed"] is False
    nature = client.get("/v1/wallpapers", {"category": "NATURE"}).json()
    assert [w["title"] for w in nature["items"]] == ["river"] and len(nature["categories"]) == 2


def test_members_see_more_and_open_the_media_kit(client, sms_outbox, wallpapers, kit):
    assert client.get("/v1/media-kit").status_code == 401
    token = sign_up(client, sms_outbox)
    auth = {"HTTP_AUTHORIZATION": f"Bearer {token}"}
    assert sorted(w["title"] for w in client.get("/v1/wallpapers", **auth).json()["items"]) == [
        "river", "signed", "stars"]
    refused = client.get("/v1/media-kit", **auth)
    assert refused.status_code == 403 and refused.json()["code"] == "members_only"

    memberships.grant(Account.objects.get().person, Program.INNER_SPACE, source=Membership.Source.OFFICE)
    body = client.get("/v1/wallpapers", **auth).json()
    assert len(body["items"]) == 4 and body["media_kit_allowed"] is True
    [logo] = client.get("/v1/media-kit", **auth).json()
    assert (logo["title"], logo["kind"], logo["size_bytes"]) == ("Logo", "LOGO", 20_000)
    assert logo["file_url"] == "https://images.example.org/media-kit/logo.png"


# --- Staff --------------------------------------------------------------------------


def test_staff_edit_tracks_and_jcf_playlists_only(client, staff):
    editor = staff("MEDIA_OPERATIONS")
    assert client.get("/v1/staff/tracks", **h(staff("CENTRE_LEADER"))).status_code == 403

    sound = MediaAsset.objects.create(kind="AUDIO", provider="R2", storage_key="music/new.mp3")
    picture = image("music/cover.jpg")
    r = client.post("/v1/staff/tracks", {"title": "New Chant", "audio_id": str(picture.id)}, **JSON, **h(editor))
    assert r.status_code == 422
    r = client.post("/v1/staff/tracks", {"title": "New Chant", "audio_id": str(sound.id),
                                         "cover_id": str(picture.id)}, **JSON, **h(editor))
    assert r.status_code == 201, r.content
    assert r.json()["slug"] == "new-chant" and r.json()["status"] == "DRAFT"
    assert AuditLog.objects.filter(action="track.create").exists()

    someone = Account.objects.exclude(pk=editor["account"].pk).first() or editor["account"]
    private = Playlist.objects.create(title="Mine", slug="mine", owner=someone)
    curated = client.post("/v1/staff/playlists", {"title": "Morning", "is_featured": True, "status": "PUBLISHED",
                                                  "owner_id": str(someone.id)}, **JSON, **h(editor))
    assert curated.status_code == 201 and Playlist.objects.get(slug="morning").owner_id is None
    second = client.post("/v1/staff/playlists", {"title": "Evening", "is_featured": True}, **JSON, **h(editor))
    assert second.status_code == 422
    listed = [p["slug"] for p in client.get("/v1/staff/playlists", **h(editor)).json()["items"]]
    assert listed == ["morning"]
    assert client.get(f"/v1/staff/playlists/{private.id}", **h(editor)).status_code == 404

    track = make_track("om")
    entry = client.post("/v1/staff/playlist-items", {"playlist_id": curated.json()["id"], "track_id": str(track.id)},
                        **JSON, **h(editor))
    assert entry.status_code == 201
    assert client.post("/v1/staff/playlist-items", {"playlist_id": str(private.id), "track_id": str(track.id)},
                       **JSON, **h(editor)).status_code == 422
    assert Track.objects.count() == 2


def test_staff_publish_wallpapers_and_the_media_kit(client, staff):
    editor = staff("MEDIA_OPERATIONS")
    phone = image("wallpapers/a.jpg")
    r = client.post("/v1/staff/wallpapers", {"title": "Dawn", "image_phone_id": str(phone.id), "status": "PUBLISHED"},
                    **JSON, **h(editor))
    assert r.status_code == 201, r.content
    assert [w["title"] for w in client.get("/v1/wallpapers").json()["items"]] == ["Dawn"]
    doc = MediaAsset.objects.create(kind="DOCUMENT", provider="R2", storage_key="media-kit/guide.pdf")
    r = client.post("/v1/staff/media-kit", {"title": "Guide", "kind": "DOCUMENT", "file_id": str(doc.id)},
                    **JSON, **h(editor))
    assert r.status_code == 201, r.content
    up = client.post("/v1/staff/uploads", {"folder": "media-kit", "filename": "guide.pdf",
                                           "content_type": "application/pdf", "size_bytes": 1000}, **JSON, **h(editor))
    assert up.status_code == 200 and up.json()["kind"] == "DOCUMENT"
