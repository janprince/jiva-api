"""drbaffourjan.com's forms and settings: lead letters, contact email,
onboarding, staff image uploads."""

from urllib.parse import parse_qs, urlsplit

import pytest
from django.core.cache import cache

from apps.office import inbox
from apps.office.models import Request, Subscription

from .test_signup_and_me import sign_up
from .test_staff import URL, h, staff  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db
JSON = {"content_type": "application/json"}


@pytest.fixture(autouse=True)
def _fresh_limits():
    cache.clear()


def test_a_first_lead_sign_up_gets_the_first_letter_once(client, mailoutbox, django_capture_on_commit_callbacks,
                                                         settings):
    settings.UNSUBSCRIBE_URL = "https://drbaffourjan.com/unsubscribe?token="
    body = {"email": "Seeker@Example.com", "list": "INNER_SPACE_LEADS", "source": "exit-intent"}
    with django_capture_on_commit_callbacks(execute=True):
        assert client.post("/v1/subscriptions", body, **JSON).json()["subscribed"] is True
    (letter,) = mailoutbox
    assert letter.to == ["seeker@example.com"] and letter.subject == "A first letter on the path inward"
    sub = Subscription.objects.get()
    assert inbox.unsubscribe_link(sub) in letter.body and letter.extra_headers["List-Unsubscribe"]
    assert sub.sequence_step == 1 and sub.source == "exit-intent"

    with django_capture_on_commit_callbacks(execute=True):
        client.post("/v1/subscriptions", body, **JSON)  # again: same answer, no second letter
    assert len(mailoutbox) == 1


def test_foundation_news_sends_no_letter(client, mailoutbox, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        client.post("/v1/subscriptions", {"email": "reader@example.com"}, **JSON)
    assert mailoutbox == []


def test_a_message_is_emailed_to_that_sites_team(client, mailoutbox, django_capture_on_commit_callbacks, settings):
    settings.INBOX_NOTIFY = {"FOUNDATION": "", "DR_JAN": "office@drjan.example"}
    body = {"name": "Ama", "email": "ama@example.com", "message": "I would like to visit.", "site": "DR_JAN"}
    with django_capture_on_commit_callbacks(execute=True):
        assert client.post("/v1/messages", body, **JSON).status_code == 201
    (note,) = mailoutbox
    assert note.to == ["office@drjan.example"] and note.reply_to == ["ama@example.com"]
    assert "drbaffourjan.com" in note.body and "I would like to visit." in note.body
    assert Request.objects.get().details["site"] == "DR_JAN"
    with django_capture_on_commit_callbacks(execute=True):
        client.post("/v1/messages", {**body, "site": "FOUNDATION"}, **JSON)
    assert len(mailoutbox) == 1  # nobody set up for the foundation site
    assert client.post("/v1/messages", {**body, "message": "Hi"}, **JSON).status_code == 422


def test_staff_can_filter_messages_by_site(client, staff):
    Request.objects.create(kind="CONTACT", name="A", email="a@example.com", details={"site": "DR_JAN"})
    Request.objects.create(kind="CONTACT", name="B", email="b@example.com", details={"site": "FOUNDATION"})
    r = client.get(f"{URL}/inbox?site=DR_JAN", **h(staff("SECRETARY"))).json()
    assert [i["name"] for i in r["items"]] == ["A"]


def test_onboarding_is_remembered(client):
    auth = {"HTTP_AUTHORIZATION": f"Bearer {sign_up(client, email='new@example.com', given_name='Yaa')}"}
    assert client.get("/v1/me", **auth).json()["onboarded"] is False
    assert client.post("/v1/me/onboarding", **auth).status_code == 204
    assert client.get("/v1/me", **auth).json()["onboarded"] is True


def test_staff_upload_images_to_the_public_bucket(client, staff):
    media = staff("MEDIA_OPERATIONS")
    body = {"folder": "courses", "filename": "Cover.JPG", "content_type": "image/jpeg", "size_bytes": 200_000}
    r = client.post(f"{URL}/uploads", body, **JSON, **h(media))
    assert r.status_code == 200, r.content
    up = r.json()
    assert up["key"].startswith("courses/") and up["url"] == f"https://images.example.org/{up['key']}"
    put = urlsplit(up["upload_url"])
    assert put.path == f"/jiva-images/{up['key']}" and parse_qs(put.query)["X-Amz-Expires"] == ["900"]
    assert client.post(f"{URL}/uploads", {**body, "content_type": "image/gif"}, **JSON, **h(media)).status_code == 422
    assert client.post(f"{URL}/uploads", body, **JSON, **h(staff("SECRETARY"))).status_code == 403


def test_staff_upload_audio_and_video(client, staff):
    media = h(staff("MEDIA_OPERATIONS"))
    audio = {"folder": "inspirations", "filename": "Reading.mp3", "content_type": "audio/mpeg", "size_bytes": 8_000_000}
    up = client.post(f"{URL}/uploads", audio, **JSON, **media).json()
    assert up["kind"] == "AUDIO" and up["key"].startswith("inspirations/") and up["key"].endswith(".mp3")
    assert up["url"] == f"https://images.example.org/{up['key']}" and up["expires_in"] == 3600
    assert urlsplit(up["upload_url"]).path == f"/jiva-images/{up['key']}"

    # Members-only: the private bucket, and no public address.
    video = {"folder": "lessons", "filename": "Lesson 1.mov", "content_type": "video/quicktime",
             "size_bytes": 2 * 1024**3, "private": True}
    up = client.post(f"{URL}/uploads", video, **JSON, **media).json()
    assert (up["kind"], up["url"]) == ("VIDEO", "")
    assert urlsplit(up["upload_url"]).path == f"/jiva-private/{up['key']}"

    # Images stay public even when asked otherwise; sizes are per kind.
    image = {"folder": "content", "filename": "a.png", "content_type": "image/png", "size_bytes": 1000, "private": True}
    assert client.post(f"{URL}/uploads", image, **JSON, **media).json()["url"]
    too_big = {**audio, "size_bytes": 600 * 1024**2}
    r = client.post(f"{URL}/uploads", too_big, **JSON, **media)
    assert r.status_code == 422 and "500 MB" in r.content.decode()
    assert client.post(f"{URL}/uploads", {**image, "size_bytes": 11 * 1024**2}, **JSON, **media).status_code == 422
    assert client.post(f"{URL}/uploads", {**audio, "content_type": "audio/flac"}, **JSON, **media).status_code == 422
