"""The content API as apps and websites use it."""

import pytest

from apps.content.models import Campaign, Channel, SiteBlock
from apps.content.tests.factories import Visibility, make_event, make_item, video_id
from apps.identity.models import Account
from apps.memberships import services as memberships
from apps.memberships.models import Membership, Program

from .test_signup_and_me import sign_up

pytestmark = pytest.mark.django_db
URL = "/v1/content"


@pytest.fixture
def auth(client, sms_outbox):
    return {"HTTP_AUTHORIZATION": f"Bearer {sign_up(client, sms_outbox)}"}


@pytest.fixture
def items():
    return {
        "public": make_item("public-talk", tags=["breath"]),
        "members": make_item("inner-study", channel=Channel.INNER_SPACE, visibility=Visibility.PROGRAM_MEMBERS),
        "signed_in": make_item("for-the-signed-in", visibility=Visibility.SIGNED_IN, minutes_ago=90),
    }


def by_slug(cards):
    return {c["slug"]: c for c in cards}


# --- Guests ----------------------------------------------------------------------


def test_channels_are_seeded(client):
    assert [c["code"] for c in client.get(f"{URL}/channels").json()] == ["MASTER", "FOUNDATION", "INNER_SPACE"]


def test_guest_feed_lists_locked_items_without_their_contents(client, items):
    r = client.get(f"{URL}/items")
    cards = by_slug(r.json()["items"])
    assert {slug: c["locked"] for slug, c in cards.items()} == {
        "public-talk": False, "inner-study": True, "for-the-signed-in": True,
    }
    assert cards["inner-study"]["thumbnail"] and cards["inner-study"]["duration_sec"] == 900
    text = r.content.decode()
    assert "yt-" not in text and "The full text" not in text  # feeds never carry bodies or video ids


def test_guests_open_public_items_only(client, items):
    public = client.get(f"{URL}/channels/MASTER/items/public-talk").json()
    assert public["body"] == "The full text of public-talk."
    assert [m["provider_id"] for m in public["media"]] == [video_id("public-talk")]
    assert public["tags"] == ["breath"]

    for path in ("INNER_SPACE/items/inner-study", "MASTER/items/for-the-signed-in"):
        r = client.get(f"{URL}/channels/{path}")
        assert r.status_code == 403 and "yt-" not in r.content.decode()
    assert client.get(f"{URL}/channels/MASTER/items/missing").status_code == 404


def test_feed_paging_and_filters(client):
    for n in range(5):
        make_item(f"t{n}", minutes_ago=n + 1, video=False)
    page = client.get(f"{URL}/items", {"limit": 2}).json()
    assert [c["slug"] for c in page["items"]] == ["t0", "t1"]
    page = client.get(f"{URL}/items", {"limit": 2, "cursor": page["next_cursor"]}).json()
    assert [c["slug"] for c in page["items"]] == ["t2", "t3"]
    page = client.get(f"{URL}/items", {"limit": 2, "cursor": page["next_cursor"]}).json()
    assert [c["slug"] for c in page["items"]] == ["t4"] and page["next_cursor"] is None

    assert client.get(f"{URL}/items", {"cursor": "forged"}).status_code == 400
    assert client.get(f"{URL}/items", {"limit": 500}).status_code == 422
    assert client.get(f"{URL}/items", {"channel": "FOUNDATION"}).json()["items"] == []


def test_feed_queries_do_not_grow_with_items(client, auth, django_assert_max_num_queries):
    for n in range(30):
        make_item(f"t{n}", tags=["a", "b"])
    with django_assert_max_num_queries(12):
        assert len(client.get(f"{URL}/items", {"limit": 30}, **auth).json()["items"]) == 30


# --- Signed in ----------------------------------------------------------------------


def test_signing_in_opens_signed_in_items_and_membership_opens_members_items(client, auth, items):
    assert client.get(f"{URL}/channels/MASTER/items/for-the-signed-in", **auth).status_code == 200
    assert client.get(f"{URL}/channels/INNER_SPACE/items/inner-study", **auth).status_code == 403
    memberships.grant(Account.objects.get().person, Program.INNER_SPACE, source=Membership.Source.OFFICE)
    assert client.get(f"{URL}/channels/INNER_SPACE/items/inner-study", **auth).status_code == 200


def test_save_progress_and_continue(client, auth, items):
    talk = items["public"]
    assert client.put(f"{URL}/items/{talk.id}/saved", **auth).status_code == 204
    assert [c["slug"] for c in client.get(f"{URL}/me/saved", **auth).json()] == ["public-talk"]
    assert by_slug(client.get(f"{URL}/items", **auth).json()["items"])["public-talk"]["saved"] is True

    r = client.put(f"{URL}/items/{talk.id}/progress", {"position_sec": 300}, content_type="application/json", **auth)
    assert r.json()["position_sec"] == 300
    cont = client.get(f"{URL}/me/continue", **auth).json()
    assert [(c["slug"], c["position_sec"]) for c in cont] == [("public-talk", 300)]

    members = items["members"]
    r = client.put(f"{URL}/items/{members.id}/progress", {"position_sec": 1}, content_type="application/json", **auth)
    assert r.status_code == 403

    assert client.delete(f"{URL}/items/{talk.id}/saved", **auth).status_code == 204
    assert client.get(f"{URL}/me/saved", **auth).json() == []


def test_personal_endpoints_need_a_token(client, items):
    talk = items["public"]
    assert client.put(f"{URL}/items/{talk.id}/saved").status_code == 401
    assert client.get(f"{URL}/me/saved").status_code == 401


def test_dismissing_announcements(client, auth):
    note = make_item("retreat-dates", type="ANNOUNCEMENT", channel=Channel.FOUNDATION, video=False,
                     link_url="https://example.org/retreat", link_label="Details")
    listed = client.get(f"{URL}/announcements", **auth).json()
    assert [(a["slug"], a["link_label"]) for a in listed] == [("retreat-dates", "Details")]
    assert client.post(f"{URL}/announcements/{note.id}/dismiss", **auth).status_code == 204
    assert client.get(f"{URL}/announcements", **auth).json() == []
    assert len(client.get(f"{URL}/announcements").json()) == 1  # guests cannot dismiss


# --- Events, campaigns, site blocks --------------------------------------------------------


def test_events_and_rsvp(client, sms_outbox, auth):
    make_event("retreat", capacity=1, location="Accra")
    make_event("last-year", days=-300)
    assert [e["slug"] for e in client.get("/v1/events").json()] == ["retreat"]
    assert [e["slug"] for e in client.get("/v1/events", {"when": "past"}).json()] == ["last-year"]

    r = client.put("/v1/events/retreat/rsvp", {"status": "GOING"}, content_type="application/json", **auth)
    assert r.json() == {"status": "GOING", "going_count": 1}
    event = client.get("/v1/events/retreat", **auth).json()
    assert (event["my_rsvp"], event["spots_left"], event["going_count"]) == ("GOING", 0, 1)

    other = {"HTTP_AUTHORIZATION": f"Bearer {sign_up(client, sms_outbox, email='kofi@example.com')}"}
    full = client.put("/v1/events/retreat/rsvp", {"status": "GOING"}, content_type="application/json", **other)
    assert full.status_code == 409
    assert client.put("/v1/events/retreat/rsvp", {"status": "MAYBE"}, content_type="application/json", **other).status_code == 422


def test_online_events_give_their_link_only_to_those_who_may_join(client, sms_outbox, auth):
    from datetime import timedelta

    from django.utils import timezone

    make_event("talk", format="ONLINE", online_url="https://meet.example/talk")
    make_event("circle", format="HYBRID", online_url="https://meet.example/circle", capacity=10)
    make_event("unlinked", format="ONLINE")
    make_event("in-accra", location="Accra")
    started = make_event("started", format="ONLINE", online_url="https://meet.example/now", days=0)
    started.starts_at = timezone.now() - timedelta(hours=1)
    started.save()

    def joins(**who):
        return {e["slug"]: (e["format"], e["online_join"]) for e in client.get("/v1/events", **who).json()}

    guest = joins()
    assert guest["talk"] == ("ONLINE", {"available": False, "url": None, "reason": "SIGN_IN"})
    assert guest["in-accra"] == ("IN_PERSON", {"available": False, "url": None, "reason": "NOT_ONLINE"})

    member = joins(**auth)
    assert member["talk"][1] == {"available": True, "url": "https://meet.example/talk", "reason": ""}
    assert member["unlinked"][1]["reason"] == "NO_LINK"
    assert member["circle"][1]["reason"] == "RSVP"  # places are limited: answer first
    # No end time: still joinable for a while after it starts (it has left the upcoming list).
    assert client.get("/v1/events/started", **auth).json()["online_join"]["available"] is True

    client.put("/v1/events/circle/rsvp", {"status": "GOING"}, content_type="application/json", **auth)
    assert joins(**auth)["circle"][1]["url"] == "https://meet.example/circle"

    client.put("/v1/events/circle/rsvp", {"status": "NOT_GOING"}, content_type="application/json", **auth)
    assert joins(**auth)["circle"][1]["reason"] == "RSVP"


def test_events_by_days_and_centre(client):
    from apps.community.models import Centre

    accra = Centre.objects.create(name="Accra", slug="accra", city="Accra")
    soon = make_event("soon", days=3, centre=accra)
    make_event("later", days=40)
    day = soon.starts_at.date().isoformat()
    assert [e["slug"] for e in client.get("/v1/events", {"from": day, "to": day}).json()] == ["soon"]
    assert [e["slug"] for e in client.get("/v1/events", {"centre": "accra"}).json()] == ["soon"]
    listed = client.get("/v1/events").json()
    assert listed[0]["id"] == str(soon.id)
    assert client.get(f"/v1/events/{soon.id}").json()["slug"] == "soon"  # by id as well as slug


def test_campaigns(client):
    Campaign.objects.create(slug="water", title="Clean water", status="ACTIVE", goal_amount_minor=500000, body="Wells.")
    Campaign.objects.create(slug="done", title="Finished", status="CLOSED")
    Campaign.objects.create(slug="idea", title="Not yet", status="DRAFT")
    assert [c["slug"] for c in client.get("/v1/campaigns").json()] == ["water"]
    assert client.get("/v1/campaigns/water").json()["body"] == "Wells."
    assert client.get("/v1/campaigns/done").status_code == 200
    assert client.get("/v1/campaigns/idea").status_code == 404


def test_site_blocks(client):
    SiteBlock.objects.create(site="FOUNDATION", kind="TESTIMONIAL", title="Abena", body="Life-changing.", status="PUBLISHED")
    SiteBlock.objects.create(site="FOUNDATION", kind="TEAM_MEMBER", title="Kojo", status="PUBLISHED")
    SiteBlock.objects.create(site="DR_JAN", kind="TESTIMONIAL", title="Yaw", status="PUBLISHED")
    SiteBlock.objects.create(site="FOUNDATION", kind="TESTIMONIAL", title="Draft", status="DRAFT")
    r = client.get(f"{URL}/site-blocks", {"site": "FOUNDATION", "kind": "TESTIMONIAL"})
    assert [b["title"] for b in r.json()] == ["Abena"]
    assert client.get(f"{URL}/site-blocks", {"site": "NOWHERE"}).status_code == 422


def test_files_in_our_storage_come_with_a_link(client, auth, items):
    from apps.content.models import ContentMedia
    from apps.media.models import MediaAsset

    def add(item, key, private, role="TRANSLATION", kind="AUDIO"):
        asset = MediaAsset.objects.create(kind=kind, provider="R2", storage_key=key, is_private=private)
        ContentMedia.objects.create(content_item=item, media_asset=asset, role=role, position=1)

    add(items["public"], "audio/talk.mp3", private=False)
    add(items["public"], "docs/sheet.pdf", private=False, role="ATTACHMENT", kind="DOCUMENT")
    media = client.get(f"{URL}/channels/MASTER/items/public-talk").json()["media"]
    assert [m["url"] for m in media] == [
        None,  # YouTube: played by its id
        "https://images.example.org/audio/talk.mp3",
        "https://images.example.org/docs/sheet.pdf",
    ]

    add(items["signed_in"], "audio/members.mp3", private=True)
    assert "audio/members.mp3" not in client.get(f"{URL}/items").content.decode()  # never in feeds
    assert client.get(f"{URL}/channels/MASTER/items/for-the-signed-in").status_code == 403
    media = client.get(f"{URL}/channels/MASTER/items/for-the-signed-in", **auth).json()["media"]
    signed = media[-1]["url"]
    assert signed.startswith("https://account.r2.cloudflarestorage.com/jiva-private/audio/members.mp3?")
    assert "X-Amz-Expires=3600" in signed


def test_a_campaign_shows_its_gallery_and_donors(client):
    from apps.content.models import CampaignImage
    from apps.media.models import MediaAsset

    water = Campaign.objects.create(slug="water", title="Clean water", status="ACTIVE")
    for n in (2, 1):
        asset = MediaAsset.objects.create(kind="IMAGE", provider="R2", storage_key=f"campaigns/{n}.jpg",
                                          thumbnail=f"https://img.example/{n}.jpg")
        CampaignImage.objects.create(campaign=water, image=asset, position=n)
    body = client.get("/v1/campaigns/water").json()
    assert body["gallery"] == ["https://img.example/1.jpg", "https://img.example/2.jpg"]
    assert body["donor_count"] == 0


def test_gallery_videos(client):
    SiteBlock.objects.create(site="FOUNDATION", kind="GALLERY_VIDEO", title="Retreat", status="PUBLISHED",
                             link_url="https://youtu.be/abc", occurred_on="2025-08-01")
    (b,) = client.get(f"{URL}/site-blocks", {"site": "FOUNDATION", "kind": "GALLERY_VIDEO"}).json()
    assert (b["link_url"], b["occurred_on"], b["image"]) == ("https://youtu.be/abc", "2025-08-01", None)


def test_centres_are_public_with_their_leader_and_members(client):
    from apps.community.models import Centre, CentreAffiliation
    from apps.people.models import Person

    accra = Centre.objects.create(name="Accra", slug="accra", city="Accra", leader_name="Kofi", leader_title="Director",
                                  whatsapp_link="https://chat.whatsapp.com/private")
    Centre.objects.create(name="Closed", slug="closed", is_active=False)
    CentreAffiliation.objects.create(person=Person.objects.create(given_name="Ama"), centre=accra, is_primary=True)
    (c,) = client.get("/v1/centres").json()
    assert (c["slug"], c["member_count"], c["leader"]["title"]) == ("accra", 1, "Director")
    assert "chat.whatsapp.com" not in str(c)  # group links are for signed-in people
    assert (c["has_group_links"], c["whatsapp_link"]) == (True, None)
    assert client.get("/v1/centres/closed").status_code == 404


def _library_items():
    from apps.content.models import ContentMedia
    from apps.media.models import MediaAsset

    def with_media(slug, kind, minutes, **fields):
        item = make_item(slug, video=False, **fields)
        asset = MediaAsset.objects.create(kind=kind, provider="YOUTUBE", provider_id=f"yt-{slug}",
                                          duration_sec=minutes * 60 if minutes is not None else None)
        ContentMedia.objects.create(content_item=item, media_asset=asset)
        return item

    return {
        "short-video": with_media("short-video", "VIDEO", 5, tags=["breath"], minutes_ago=10),
        "long-audio": with_media("long-audio", "AUDIO", 45, tags=["breath", "sleep"], language="fr", minutes_ago=20),
        "medium-video": with_media("medium-video", "VIDEO", 20, visibility=Visibility.SIGNED_IN, minutes_ago=30),
        "written": make_item("written", video=False, minutes_ago=40),
        "update": make_item("an-update", channel=Channel.FOUNDATION, type="UPDATE", minutes_ago=5),
        "members": make_item("inner", channel=Channel.INNER_SPACE, visibility=Visibility.PROGRAM_MEMBERS,
                             minutes_ago=50),
    }


def _slugs(r):
    assert r.status_code == 200, r.content
    return [i["slug"] for i in r.json()["items"]]


def test_the_library_filters_sorts_and_counts(client):
    _library_items()
    lib = f"{URL}/library"
    teachings = {"type": "TEACHING"}
    body = client.get(lib, teachings).json()
    assert body["count"] == 5 and body["next_offset"] is None
    assert [i["slug"] for i in body["items"]] == ["short-video", "long-audio", "medium-video", "written", "inner"]
    assert body["items"][0]["media_kind"] == "VIDEO" and body["items"][3]["media_kind"] is None
    assert body["items"][4]["locked"] is True  # listed, but locked

    assert _slugs(client.get(lib, {**teachings, "kind": "written,audio"})) == ["long-audio", "written"]
    assert _slugs(client.get(lib, {**teachings, "length": "short,long"})) == ["short-video", "long-audio"]
    assert _slugs(client.get(lib, {**teachings, "length": "medium"})) == ["medium-video", "inner"]  # 20 and 15 min
    assert _slugs(client.get(lib, {**teachings, "language": "fr"})) == ["long-audio"]
    assert _slugs(client.get(lib, {**teachings, "tag": "sleep,nothing"})) == ["long-audio"]
    assert _slugs(client.get(lib, {**teachings, "open": "true"})) == ["short-video", "long-audio", "written"]
    assert _slugs(client.get(lib, {**teachings, "q": "audio"})) == ["long-audio"]
    assert _slugs(client.get(lib, {"channel": "MASTER,FOUNDATION", "type": "UPDATE"})) == ["an-update"]
    # Written ones have no length: last either way.
    assert _slugs(client.get(lib, {**teachings, "sort": "SHORTEST"})) == [
        "short-video", "inner", "medium-video", "long-audio", "written"]
    assert _slugs(client.get(lib, {**teachings, "sort": "LONGEST"})) == [
        "long-audio", "medium-video", "inner", "short-video", "written"]
    assert _slugs(client.get(lib, {**teachings, "sort": "OLDEST"}))[0] == "inner"

    page = client.get(lib, {**teachings, "limit": 2}).json()
    assert (len(page["items"]), page["count"], page["next_offset"]) == (2, 5, 2)
    last = client.get(lib, {**teachings, "limit": 2, "offset": 4}).json()
    assert ([i["slug"] for i in last["items"]], last["next_offset"]) == (["inner"], None)
    assert client.get(lib, {**teachings, "limit": 0}).json() == {"count": 5, "items": [], "next_offset": None}
    assert client.get(lib, {"kind": "PODCAST"}).status_code == 422
    assert "yt-" not in client.get(lib, teachings).content.decode()  # never playable ids


def test_library_facets_count_topics_and_languages(client):
    _library_items()
    body = client.get(f"{URL}/library/facets", {"type": "TEACHING"}).json()
    assert body["total"] == 5
    assert body["topics"] == [{"value": "breath", "label": "Breath", "count": 2},
                              {"value": "sleep", "label": "Sleep", "count": 1}]
    assert body["languages"] == [{"value": "en", "label": "en", "count": 4}, {"value": "fr", "label": "fr", "count": 1}]
    assert client.get(f"{URL}/library/facets", {"type": "TEACHING", "open": "true"}).json()["total"] == 3
