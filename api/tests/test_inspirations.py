"""Daily inspiration: one quote a day for the app's home and its own page."""

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.content.models import Inspiration
from apps.content.tests.factories import make_item
from apps.media.models import MediaAsset
from apps.staff.models import AuditLog

from .test_content import auth  # noqa: F401 (fixture)
from .test_staff import JSON, URL, h, staff  # noqa: F401 (fixture)

pytestmark = pytest.mark.django_db
PUBLISHED, DRAFT = Inspiration.Status.PUBLISHED, Inspiration.Status.DRAFT


def make(days_from_today=0, status=PUBLISHED, **fields) -> Inspiration:
    day = timezone.localdate() + timedelta(days=days_from_today)
    fields.setdefault("quote", f"Quote for {day}")
    return Inspiration.objects.create(date=day, status=status, **fields)


def test_today_shows_todays_inspiration_to_guests(client):
    make(-1)
    today = make(0, title="Stillness", reflection="Sit for a minute.")
    make(1)  # tomorrow is written but not shown yet
    r = client.get("/v1/inspirations/today")
    assert r.status_code == 200
    body = r.json()
    assert body["id"] == str(today.id) and body["date"] == str(today.date)
    assert (body["title"], body["quote"], body["author"], body["reflection"]) == (
        "Stillness", today.quote, "Dr. Baffour Jan", "Sit for a minute.")
    assert "body" not in body  # the page's text comes with the detail only


def test_today_falls_back_to_the_latest_earlier_day(client):
    make(-5)
    latest = make(-2)
    make(0, status=DRAFT)
    assert client.get("/v1/inspirations/today").json()["id"] == str(latest.id)


def test_today_is_empty_without_any(client):
    make(3)  # only a future one
    assert client.get("/v1/inspirations/today").status_code == 204


def test_the_title_falls_back_to_the_quote(client):
    make(0)
    body = client.get("/v1/inspirations/today").json()
    assert body["title"] == body["quote"]


def test_recent_is_newest_first_without_drafts_or_days_ahead(client):
    days = [make(-n) for n in range(4)]
    make(-4, status=DRAFT)
    make(2)
    r = client.get("/v1/inspirations?limit=3")
    assert [i["id"] for i in r.json()] == [str(i.id) for i in days[:3]]


def test_the_detail_has_the_page_text_audio_and_related_teaching(client):
    teaching = make_item("on-stillness")
    audio = MediaAsset.objects.create(kind=MediaAsset.Kind.AUDIO, provider=MediaAsset.Provider.R2,
                                      storage_key="readings/still.mp3", duration_sec=120)
    i = make(0, title="Be Still", category="Awareness", body="Longer text.", prompt_question="What is still in you?",
             prompt_guidance="Take a breath first.", cover_alt_text="A lake at dawn", audio=audio,
             related_item=teaching)
    body = client.get(f"/v1/inspirations/{i.id}").json()
    assert (body["slug"], body["category"], body["body"]) == ("be-still", "Awareness", "Longer text.")
    assert (body["prompt_question"], body["prompt_guidance"]) == ("What is still in you?", "Take a breath first.")
    assert (body["cover_alt_text"], body["reading_time_minutes"]) == ("A lake at dawn", 1)
    assert body["audio"] == {"url": "https://images.example.org/readings/still.mp3", "title": "Be Still",
                             "duration_sec": 120}
    assert body["related_item"] == {"channel": "MASTER", "slug": "on-stillness", "title": "On Stillness"}
    assert body["canonical_url"] == "https://www.jancosmicfoundation.org/inspirations/be-still"
    assert (body["saved"], body["reflected"], body["sharing_allowed"]) == (False, False, True)


def test_a_video_is_not_offered_as_the_reading(client):
    video = MediaAsset.objects.create(kind=MediaAsset.Kind.AUDIO, provider=MediaAsset.Provider.YOUTUBE,
                                      provider_id="yt-reading")
    assert client.get(f"/v1/inspirations/{make(0, audio=video).id}").json()["audio"] is None


def test_it_opens_by_slug_and_slugs_come_from_the_quote(client):
    i = make(0, quote="Silence is the first language of the soul, and more besides.")
    assert i.slug == "silence-is-the-first-language-of-the-soul"
    assert make(-1, quote=i.quote).slug == "silence-is-the-first-language-of-the-soul-2"
    assert client.get(f"/v1/inspirations/{i.slug}").json()["id"] == str(i.id)
    assert client.get("/v1/inspirations/no-such-day").status_code == 404


def test_the_detail_links_the_days_around_it_and_others(client):
    days = {n: make(-n) for n in range(6)}
    make(1)  # tomorrow never shows, not even as "next"
    body = client.get(f"/v1/inspirations/{days[2].id}").json()
    assert body["previous"]["id"] == str(days[3].id) and body["next"]["id"] == str(days[1].id)
    assert [c["id"] for c in body["more"]] == [str(days[n].id) for n in (0, 1, 3, 4)]
    today = client.get(f"/v1/inspirations/{days[0].id}").json()
    assert today["next"] is None and today["previous"]["id"] == str(days[1].id)


def test_save_and_reflect_need_sign_in(client):
    i = make(0)
    for path in ("saved", "reflection"):
        assert client.put(f"/v1/inspirations/{i.id}/{path}").status_code == 401


def test_saving_and_reflecting_show_on_the_page(client, auth):  # noqa: F811
    i, other = make(0), make(-1)
    assert client.put(f"/v1/inspirations/{i.slug}/saved", **auth).status_code == 204
    assert client.put(f"/v1/inspirations/{i.id}/saved", **auth).status_code == 204  # twice is fine
    assert client.put(f"/v1/inspirations/{other.id}/saved", **auth).status_code == 204
    assert client.put(f"/v1/inspirations/{i.id}/reflection", **auth).status_code == 204
    body = client.get(f"/v1/inspirations/{i.id}", **auth).json()
    assert (body["saved"], body["reflected"], body["previous"]["saved"]) == (True, True, True)
    assert client.get(f"/v1/inspirations/{i.id}").json()["saved"] is False  # guests see nothing of it
    assert client.delete(f"/v1/inspirations/{i.id}/saved", **auth).status_code == 204
    assert client.delete(f"/v1/inspirations/{i.id}/reflection", **auth).status_code == 204
    body = client.get(f"/v1/inspirations/{i.id}", **auth).json()
    assert (body["saved"], body["reflected"]) == (False, False)


def test_a_day_ahead_cannot_be_saved(client, auth):  # noqa: F811
    assert client.put(f"/v1/inspirations/{make(1).id}/saved", **auth).status_code == 404


def test_share_data_has_a_short_excerpt_the_link_and_the_designs(client):
    long_quote = "word " * 80
    i = make(0, title="Long", quote=long_quote, category="Awareness")
    body = client.get(f"/v1/inspirations/{i.id}/share-data").json()
    assert len(body["share_excerpt"]) <= 221 and body["share_excerpt"].endswith("\u2026")
    assert " wor\u2026" not in body["share_excerpt"]  # cut between words
    assert body["canonical_url"] == "https://www.jancosmicfoundation.org/inspirations/long"
    assert body["website_label"] == "jancosmicfoundation.org"
    assert body["default_template_id"] == "cosmic"
    assert [(t["id"], t["recommended_text_color"], t["formats"]) for t in body["templates"]] == [
        ("cosmic", "light", ["square", "story"]), ("dawn", "light", ["square"]),
        ("stillness", "light", ["square"]), ("light", "dark", ["square"]),
    ]  # no photo: no photo design
    assert body["photo_url"] is None
    written = make(-1, share_excerpt="Be here.", sharing_allowed=False)
    body = client.get(f"/v1/inspirations/{written.slug}/share-data").json()
    assert (body["share_excerpt"], body["sharing_allowed"]) == ("Be here.", False)


def test_with_a_photo_the_photo_design_comes_first_and_is_chosen(client, settings):
    settings.R2_PUBLIC_URL = "https://media.example.org"
    photo = MediaAsset.objects.create(kind="IMAGE", provider="R2", storage_key="inspirations/teacher.jpg",
                                      thumbnail="https://media.example.org/inspirations/teacher-small.jpg")
    i = make(0, cover=photo)
    body = client.get(f"/v1/inspirations/{i.id}/share-data").json()
    assert body["photo_url"] == "https://media.example.org/inspirations/teacher.jpg"  # full size, not the thumbnail
    assert body["default_template_id"] == "photo"
    assert [(t["id"], t["recommended_text_color"], t["formats"]) for t in body["templates"]][0] == (
        "photo", "dark", ["square", "story"])
    assert [t["id"] for t in body["templates"]][1:] == ["cosmic", "dawn", "stillness", "light"]

    # A linked image (no file of ours) still works; switched off, it is not offered.
    linked = MediaAsset.objects.create(kind="IMAGE", provider="YOUTUBE", provider_id="x",
                                       thumbnail="https://img.example.org/p.jpg")
    other = make(-1, cover=linked)
    assert client.get(f"/v1/inspirations/{other.id}/share-data").json()["photo_url"] == "https://img.example.org/p.jpg"
    from apps.content.models import ShareTemplate
    ShareTemplate.objects.filter(code="photo").update(enabled=False)
    body = client.get(f"/v1/inspirations/{i.id}/share-data").json()
    assert (body["default_template_id"], "photo" in [t["id"] for t in body["templates"]]) == ("cosmic", False)


def test_an_unpublished_related_teaching_is_not_linked(client):
    i = make(0, related_item=make_item("draft-teaching", status="DRAFT"))
    assert client.get(f"/v1/inspirations/{i.id}").json()["related_item"] is None


def test_drafts_and_days_ahead_cannot_be_opened(client):
    assert client.get(f"/v1/inspirations/{make(0, status=DRAFT).id}").status_code == 404
    assert client.get(f"/v1/inspirations/{make(1).id}").status_code == 404


def test_content_staff_write_inspirations_and_it_is_audited(client, staff):  # noqa: F811
    editor = h(staff("MEDIA_OPERATIONS"))
    day = str(timezone.localdate())
    r = client.post(f"{URL}/inspirations", {"date": day, "quote": "Be here.", "status": "PUBLISHED"}, **JSON, **editor)
    assert r.status_code in (200, 201), r.content
    assert client.get("/v1/inspirations/today").json()["quote"] == "Be here."
    assert AuditLog.objects.filter(target_type="inspiration").exists()
    # One per day.
    again = client.post(f"{URL}/inspirations", {"date": day, "quote": "Twice."}, **JSON, **editor)
    assert again.status_code == 422
    assert Inspiration.objects.get().slug == "be-here"


def test_other_staff_cannot_write_inspirations(client, staff):  # noqa: F811
    secretary = h(staff("SECRETARY"))
    r = client.post(f"{URL}/inspirations", {"date": str(timezone.localdate()), "quote": "No."}, **JSON, **secretary)
    assert r.status_code == 403



def test_staff_switch_share_designs_off_and_choose_the_default(client, staff):  # noqa: F811
    from apps.content.models import ShareTemplate

    editor = h(staff("MEDIA_OPERATIONS"))
    i = make(0)
    designs = {t["code"]: t for t in client.get(f"{URL}/share-templates", **editor).json()["items"]}
    assert list(designs) == ["cosmic", "dawn", "stillness", "light", "photo"]

    r = client.patch(f"{URL}/share-templates/{designs['cosmic']['id']}", {"enabled": False, "is_default": False},
                     **JSON, **editor)
    assert r.status_code == 200, r.content
    body = client.get(f"/v1/inspirations/{i.id}/share-data").json()
    assert [t["id"] for t in body["templates"]] == ["dawn", "stillness", "light"]
    assert body["default_template_id"] == "dawn"  # no default left: the first one on

    assert client.patch(f"{URL}/share-templates/{designs['light']['id']}", {"is_default": True},
                        **JSON, **editor).status_code == 200
    assert client.get(f"/v1/inspirations/{i.id}/share-data").json()["default_template_id"] == "light"
    # Only one default.
    r = client.patch(f"{URL}/share-templates/{designs['dawn']['id']}", {"is_default": True}, **JSON, **editor)
    assert r.status_code == 422
    assert AuditLog.objects.filter(target_type="share_template").count() == 2

    ShareTemplate.objects.update(enabled=False)
    body = client.get(f"/v1/inspirations/{i.id}/share-data").json()
    assert (body["templates"], body["default_template_id"]) == ([], None)
    assert client.patch(f"{URL}/share-templates/{designs['dawn']['id']}", {"enabled": True},
                        **JSON, **h(staff("SECRETARY"))).status_code == 403


def test_staff_see_how_inspirations_were_received_without_names(client, staff, auth):  # noqa: F811
    i, other = make(0), make(-1)
    client.put(f"/v1/inspirations/{i.id}/saved", **auth)
    client.put(f"/v1/inspirations/{i.id}/reflection", **auth)
    client.put(f"/v1/inspirations/{other.id}/saved", **auth)
    rows = client.get(f"{URL}/insights/inspirations", **h(staff("MEDIA_OPERATIONS"))).json()
    assert [(r["id"], r["saved"], r["reflected"]) for r in rows] == [(str(i.id), 1, 1), (str(other.id), 1, 0)]
    assert set(rows[0]) == {"id", "date", "title", "status", "saved", "reflected"}  # never who
    assert client.get(f"{URL}/insights/inspirations", **h(staff("SECRETARY"))).status_code == 403


def test_staff_add_a_design_with_their_own_artwork(client, staff, settings):  # noqa: F811
    settings.R2_PUBLIC_URL = "https://media.example.org"
    editor = h(staff("MEDIA_OPERATIONS"))
    i = make(0)

    def image(key, width, height):
        return str(MediaAsset.objects.create(kind="IMAGE", provider="R2", storage_key=f"share-cards/{key}",
                                             width=width, height=height).id)

    # A new design needs artwork for each format it offers.
    r = client.post(f"{URL}/share-templates", {"code": "harmattan", "name": "Harmattan", "square": True,
                                               "story": True, "position": 5}, **JSON, **editor)
    assert r.status_code == 422
    assert {e["field"] for e in r.json()["detail"]} == {"square_image", "story_image"}

    # The wrong shape is refused, with its size.
    r = client.post(f"{URL}/share-templates", {"code": "harmattan", "name": "Harmattan", "square": True,
                                               "square_image_id": image("wide.jpg", 1200, 800)}, **JSON, **editor)
    assert r.status_code == 422 and "1200×800" in r.json()["detail"][0]["message"]

    r = client.post(f"{URL}/share-templates", {
        "code": "harmattan", "name": "Harmattan", "square": True, "story": True, "recommended_text_color": "DARK",
        "square_image_id": image("h-square.jpg", 1080, 1080), "story_image_id": image("h-story.jpg", 1080, 1920),
        "position": 5}, **JSON, **editor)
    assert r.status_code in (200, 201), r.content
    designs = {t["id"]: t for t in client.get(f"/v1/inspirations/{i.id}/share-data").json()["templates"]}
    assert (designs["harmattan"]["name"], designs["harmattan"]["recommended_text_color"]) == ("Harmattan", "dark")
    assert designs["harmattan"]["square_image_url"] == "https://media.example.org/share-cards/h-square.jpg"
    assert designs["harmattan"]["story_image_url"] == "https://media.example.org/share-cards/h-story.jpg"
    assert designs["cosmic"]["square_image_url"] is None  # the app's own artwork

    # New artwork for a built-in design replaces the app's, for that format only.
    cosmic = client.get(f"{URL}/share-templates", **editor).json()["items"]
    cosmic = next(t for t in cosmic if t["code"] == "cosmic")
    r = client.patch(f"{URL}/share-templates/{cosmic['id']}", {"square_image_id": image("c.jpg", 2160, 2160)},
                     **JSON, **editor)
    assert r.status_code == 200, r.content
    designs = {t["id"]: t for t in client.get(f"/v1/inspirations/{i.id}/share-data").json()["templates"]}
    assert designs["cosmic"]["square_image_url"].endswith("/share-cards/c.jpg")
    assert designs["cosmic"]["story_image_url"] is None

    # A story for a square-only built-in still needs its own artwork.
    dawn = next(t for t in client.get(f"{URL}/share-templates", **editor).json()["items"] if t["code"] == "dawn")
    r = client.patch(f"{URL}/share-templates/{dawn['id']}", {"story": True}, **JSON, **editor)
    assert r.status_code == 422 and r.json()["detail"][0]["field"] == "story_image"

    # The photo design takes no artwork.
    photo = next(t for t in client.get(f"{URL}/share-templates", **editor).json()["items"] if t["code"] == "photo")
    r = client.patch(f"{URL}/share-templates/{photo['id']}", {"square_image_id": image("p.jpg", 1080, 1080)},
                     **JSON, **editor)
    assert r.status_code == 422
    assert AuditLog.objects.filter(target_type="share_template").count() == 2


def test_staff_get_an_upload_link_for_share_artwork(client, staff):  # noqa: F811
    r = client.post(f"{URL}/uploads", {"folder": "share-cards", "filename": "harmattan.jpg",
                                       "content_type": "image/jpeg", "size_bytes": 300_000},
                    **JSON, **h(staff("MEDIA_OPERATIONS")))
    assert r.status_code == 200, r.content
    assert r.json()["key"].startswith("share-cards/") and r.json()["kind"] == "IMAGE"
