"""Music & chants and playlists as the app uses them. A locked track or
teaching never carries its audio; someone's own playlist is theirs alone."""

import pytest

from apps.content.models import Channel, ContentMedia
from apps.content.tests.factories import Visibility, make_item
from apps.identity.models import Account
from apps.media.models import MediaAsset
from apps.memberships import services as memberships
from apps.memberships.models import Membership, Program
from apps.music.models import Playlist, PlaylistItem, Track

from .test_signup_and_me import sign_up

pytestmark = pytest.mark.django_db
URL = "/v1/music"
JSON = {"content_type": "application/json"}


def audio(key, *, private=False, seconds=180, size=3_000_000):
    return MediaAsset.objects.create(kind="AUDIO", provider="R2", storage_key=key, duration_sec=seconds,
                                     size_bytes=size, is_private=private)


def make_track(slug, *, kind="CHANT", visibility=Visibility.PUBLIC, status="PUBLISHED", position=0, **fields):
    program = Program.objects.get(code=Program.INNER_SPACE) if visibility == Visibility.PROGRAM_MEMBERS else None
    return Track.objects.create(
        slug=slug, title=slug.replace("-", " ").title(), kind=kind, credit="JCF Choir",
        audio=audio(f"music/{slug}.mp3", private=visibility != Visibility.PUBLIC), words=f"Words of {slug}",
        visibility=visibility, visibility_program=program, status=status, position=position, **fields,
    )


@pytest.fixture
def auth(client, sms_outbox):
    return {"HTTP_AUTHORIZATION": f"Bearer {sign_up(client, sms_outbox)}"}


@pytest.fixture
def member(client, sms_outbox):
    token = sign_up(client, sms_outbox, email="kofi@example.com", given_name="Kofi")
    account = Account.objects.get(person__contact_points__value="kofi@example.com")
    memberships.grant(account.person, Program.INNER_SPACE, source=Membership.Source.OFFICE)
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


@pytest.fixture
def tracks():
    return {
        "om": make_track("om-chant", position=1),
        "peace": make_track("peace-song", kind="SONG", position=2),
        "inner": make_track("inner-chant", visibility=Visibility.PROGRAM_MEMBERS, position=3),
        "draft": make_track("draft-chant", status="DRAFT"),
    }


def test_guests_list_tracks_and_locked_ones_carry_no_audio(client, tracks):
    r = client.get(f"{URL}/tracks", {"kind": "CHANT"})
    rows = {t["slug"]: t for t in r.json()}
    assert list(rows) == ["om-chant", "inner-chant"]
    assert rows["om-chant"]["audio_url"] == "https://images.example.org/music/om-chant.mp3"
    assert rows["om-chant"]["size_bytes"] == 3_000_000 and rows["om-chant"]["duration_sec"] == 180
    assert rows["inner-chant"]["locked"] is True and rows["inner-chant"]["audio_url"] is None
    assert "inner-chant.mp3" not in r.content.decode()
    assert [t["slug"] for t in client.get(f"{URL}/tracks", {"q": "words of peace"}).json()] == ["peace-song"]
    assert client.get(f"{URL}/tracks", {"kind": "NOISE"}).status_code == 422


def test_members_play_members_tracks(client, member, tracks):
    row = client.get(f"{URL}/tracks/{tracks['inner'].id}", **member).json()
    assert row["locked"] is False and "music/inner-chant.mp3" in row["audio_url"]
    assert row["words"] == "Words of inner-chant" and row["share_url"].endswith("/music/inner-chant")
    assert client.get(f"{URL}/tracks/{tracks['draft'].id}").status_code == 404


def test_played_feeds_recently_played_and_counts(client, auth, tracks):
    assert client.post(f"{URL}/tracks/{tracks['om'].id}/played").status_code == 401
    assert client.post(f"{URL}/tracks/{tracks['om'].id}/played", **auth).json()["play_count"] == 1
    assert client.post(f"{URL}/tracks/{tracks['peace'].id}/played", **auth).json()["play_count"] == 1
    assert client.post(f"{URL}/tracks/{tracks['om'].id}/played", **auth).json()["play_count"] == 2
    assert client.post(f"{URL}/tracks/{tracks['inner'].id}/played", **auth).status_code == 403

    home = client.get(f"{URL}/home", **auth).json()
    assert [t["slug"] for t in home["recent"]] == ["om-chant", "peace-song"]
    assert {k["value"]: k["count"] for k in home["kinds"]} == {"CHANT": 2, "SONG": 1, "INSTRUMENTAL": 0, "SLEEP": 0}
    assert client.get(f"{URL}/home").json()["recent"] == []


def test_saving_a_track(client, auth, tracks):
    track = tracks["om"]
    assert client.put(f"{URL}/tracks/{track.id}/saved", **auth).status_code == 204
    assert client.get(f"{URL}/tracks/{track.id}", **auth).json()["saved"] is True
    assert client.delete(f"{URL}/tracks/{track.id}/saved", **auth).status_code == 204
    assert client.get(f"{URL}/tracks/{track.id}", **auth).json()["saved"] is False


# --- Playlists -------------------------------------------------------------------------


@pytest.fixture
def week(tracks):
    playlist = Playlist.objects.create(title="Morning", slug="morning", status="PUBLISHED", is_featured=True)
    teaching = make_item("a-talk", video=False)
    ContentMedia.objects.create(content_item=teaching, media_asset=audio("content/a-talk.mp3", seconds=600))
    members_talk = make_item("members-talk", channel=Channel.INNER_SPACE, visibility=Visibility.PROGRAM_MEMBERS,
                             video=False)
    ContentMedia.objects.create(content_item=members_talk,
                                media_asset=audio("content/members-talk.mp3", private=True, seconds=300))
    for n, entry in enumerate([{"track": tracks["om"]}, {"track": tracks["inner"]}, {"content_item": teaching},
                               {"content_item": members_talk}, {"track": tracks["draft"]}]):
        PlaylistItem.objects.create(playlist=playlist, position=n, **entry)
    Playlist.objects.create(title="Empty", slug="empty", status="PUBLISHED")
    Playlist.objects.create(title="Unready", slug="unready")
    return playlist


def test_curated_playlists_and_their_entries(client, week):
    assert [p["slug"] for p in client.get(f"{URL}/playlists").json()] == ["morning"]
    r = client.get(f"{URL}/playlists/{week.id}")
    body = r.json()
    assert body["is_featured"] and body["is_curated"] and not body["is_mine"]
    assert (body["item_count"], body["track_count"], body["teaching_count"], body["chant_count"]) == (4, 2, 2, 2)
    assert body["total_duration_sec"] == 180 + 180 + 600 + 300 and body["size_complete"] is False
    kinds = [(e["kind"], (e["track"] or e["teaching"])["slug"], (e["track"] or e["teaching"])["locked"])
             for e in body["items"]]
    assert kinds == [("TRACK", "om-chant", False), ("TRACK", "inner-chant", True),
                     ("TEACHING", "a-talk", False), ("TEACHING", "members-talk", True)]
    assert body["items"][2]["teaching"]["audio_url"].endswith("content/a-talk.mp3")
    assert body["items"][3]["teaching"]["audio_url"] is None
    text = r.content.decode()
    assert "members-talk.mp3" not in text and "inner-chant.mp3" not in text and "The full text" not in text
    assert client.get(f"{URL}/home").json()["featured"]["slug"] == "morning"


def test_my_playlists_are_mine_alone(client, auth, member, tracks, week):
    assert client.get(f"{URL}/playlists/mine").status_code == 401
    r = client.post(f"{URL}/playlists/mine", {"title": "  Evening  "}, **JSON, **auth)
    assert r.status_code == 201
    mine = r.json()
    assert (mine["title"], mine["is_mine"], mine["is_curated"], mine["items"]) == ("Evening", True, False, [])
    pid = mine["id"]

    add = lambda kind, obj_id: client.post(  # noqa: E731
        f"{URL}/playlists/{pid}/items", {"kind": kind, "id": str(obj_id)}, **JSON, **auth)
    assert add("TRACK", tracks["om"].id).status_code == 201
    again = add("TRACK", tracks["om"].id)
    assert again.status_code == 200 and again.json()["added"] is False
    assert add("TRACK", tracks["draft"].id).status_code == 404
    talk = add("TEACHING", week.items.get(position=2).content_item_id).json()
    assert [e["kind"] for e in talk["items"]] == ["TRACK", "TEACHING"]

    ids = [e["id"] for e in talk["items"]]
    reordered = client.put(f"{URL}/playlists/{pid}/items/order", {"item_ids": ids[::-1]}, **JSON, **auth).json()
    assert [e["kind"] for e in reordered["items"]] == ["TEACHING", "TRACK"]
    assert client.put(f"{URL}/playlists/{pid}/items/order", {"item_ids": ids[:1]}, **JSON, **auth).status_code == 409

    renamed = client.patch(f"{URL}/playlists/{pid}", {"title": "Night"}, **JSON, **auth).json()
    assert renamed["title"] == "Night" and renamed["item_count"] == 2
    left = client.delete(f"{URL}/playlists/{pid}/items/{ids[0]}", **auth).json()
    assert [e["kind"] for e in left["items"]] == ["TEACHING"]

    # Someone else cannot see or change it; it is not among JCF's.
    assert client.get(f"{URL}/playlists/{pid}", **member).status_code == 404
    assert client.patch(f"{URL}/playlists/{pid}", {"title": "Mine"}, **JSON, **member).status_code == 404
    assert client.delete(f"{URL}/playlists/{pid}", **member).status_code == 404
    assert client.get(f"{URL}/playlists/{pid}").status_code == 404
    assert pid not in [p["id"] for p in client.get(f"{URL}/playlists", **auth).json()]
    assert [p["title"] for p in client.get(f"{URL}/playlists/mine", **auth).json()] == ["Night"]
    assert client.get(f"{URL}/playlists/mine", **member).json() == []
    # Nor can anyone edit JCF's.
    assert client.patch(f"{URL}/playlists/{week.id}", {"title": "x"}, **JSON, **auth).status_code == 404

    assert client.delete(f"{URL}/playlists/{pid}", **auth).status_code == 204
    assert client.get(f"{URL}/playlists/mine", **auth).json() == []


def test_a_playlist_needs_a_name_and_saving_one(client, auth, week):
    assert client.post(f"{URL}/playlists/mine", {"title": ""}, **JSON, **auth).status_code == 422
    assert client.put(f"{URL}/playlists/{week.id}/saved", **auth).status_code == 204
    assert client.get(f"{URL}/playlists", **auth).json()[0]["saved"] is True
    assert client.delete(f"{URL}/playlists/{week.id}/saved", **auth).status_code == 204
    assert client.get(f"{URL}/playlists/{week.id}", **auth).json()["saved"] is False


def test_saved_tracks_and_playlists_show_in_my_saved_list(client, auth, tracks, week):
    """The Saved screen lists music too, as cards: a locked track carries no audio."""
    for kind, target in (("track", tracks["inner"].slug), ("track", tracks["om"].id), ("playlist", week.id)):
        assert client.put(f"/v1/saved/{kind}/{target}", **auth).status_code == 200
    assert client.get(f"{URL}/tracks/{tracks['om'].id}", **auth).json()["saved"] is True

    r = client.get("/v1/saved", **auth)
    assert r.json()["counts"]["track"] == 2 and r.json()["counts"]["playlist"] == 1
    assert "music/inner-chant.mp3" not in r.content.decode() and "audio_url" not in r.content.decode()
    cards = {e["id"]: e for e in r.json()["items"]}
    assert cards[str(tracks["inner"].id)]["track"]["locked"] is True
    assert cards[str(week.id)]["playlist"]["title"] == week.title

    client.delete(f"/v1/saved/track/{tracks['om'].id}", **auth)
    assert client.get("/v1/saved", {"kind": "track"}, **auth).json()["counts"]["track"] == 1
