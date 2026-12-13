import pytest

from apps.learning.tests.factories import make_course, make_lesson
from apps.media import metadata
from apps.staff.models import AuditLog

from .test_staff import JSON, URL, h, staff  # noqa: F401 (fixture)

pytestmark = pytest.mark.django_db


def test_video_lookup_uses_only_supported_provider_ids(client, staff, monkeypatch):
    calls = []

    def fake(url):
        calls.append(url)
        return {"title": "Demo title", "duration": 123, "thumbnail_url": "https://example.test/preview.jpg"}

    monkeypatch.setattr(metadata, "request_json", fake)
    editor = h(staff("MEDIA_OPERATIONS"))
    endpoint = f"{URL}/video-metadata"
    good = {"provider": "VIMEO", "provider_id": "123456789"}
    assert client.post(endpoint, good, **JSON, **h(staff("SECRETARY"))).status_code == 403
    assert client.post(endpoint, {**good, "provider_id": "https://example.test/123"}, **JSON, **editor).status_code == 422
    assert not calls
    answer = client.post(endpoint, good, **JSON, **editor)
    assert answer.status_code == 200 and answer.json()["duration_sec"] == 123
    assert calls[0].startswith("https://vimeo.com/api/oembed.json?")


def test_fill_missing_runtimes_updates_and_audits_once(client, staff, monkeypatch):
    course = make_course("course-runtimes")
    media = make_lesson(course, 1).media.get().media_asset
    media.duration_sec = None
    media.save(update_fields=["duration_sec"])
    monkeypatch.setattr(metadata, "lookup", lambda *_: {"duration_sec": 65})
    editor = h(staff("MEDIA_OPERATIONS"))
    endpoint = f"{URL}/courses/{course.id}/video-durations"
    assert client.post(endpoint, {}, **JSON, **editor).json() == {"updated": 1, "unavailable": 0, "next_after": None}
    assert client.post(endpoint, {}, **JSON, **editor).json()["updated"] == 0
    media.refresh_from_db()
    assert media.duration_sec == 65
    log = AuditLog.objects.get(action="media_asset.fill_duration", target_id=media.id)
    assert log.before["duration_sec"] is None and log.after["duration_sec"] == 65
