"""The media team's private board and its teaching topic import."""

import pytest

from apps.content.models import TeachingTopic
from apps.media.models import ProductionVideo
from apps.media.teaching import import_topics
from apps.staff.models import AuditLog

from .test_staff import JSON, URL, h, staff  # noqa: F401

pytestmark = pytest.mark.django_db
VIDEOS = f"{URL}/production-videos"
OPTIONS = f"{URL}/video-options"


def test_topic_import_is_repeatable():
    topic = TeachingTopic.objects.create(topic="Awareness", language="tw", description="Questions")
    TeachingTopic.objects.create(topic="Presence", status="PUBLISHED")
    TeachingTopic.objects.create(topic="Old", status="ARCHIVED")
    import_topics()
    card = ProductionVideo.objects.get(pk=topic.pk)
    assert (card.stage, card.languages, card.notes, card.check_stage) == ("PLANNED", ["Twi"], "Questions", True)
    card.stage = "SHOT"
    card.save()
    import_topics()
    assert ProductionVideo.objects.count() == 3
    assert ProductionVideo.objects.get(pk=topic.pk).stage == "SHOT"
    assert ProductionVideo.objects.get(title="Presence").stage == "PUBLISHED"
    assert ProductionVideo.objects.get(title="Old").archived


def test_video_handoff(client, staff):
    media = staff("MEDIA_OPERATIONS", name="Editor")
    admin = staff("ADMIN", name="Reviewer")
    title = {"title": "Awareness"}
    first = client.post(VIDEOS, title, **JSON, **h(media)).json()
    second = client.post(VIDEOS, title, **JSON, **h(media)).json()
    assert first["id"] != second["id"]
    assert first["languages"] == [] and first["stage"] == "PLANNED"
    url = f"{VIDEOS}/{first['id']}"
    data = dict(title, stage="EDITING", updated_at=first["updated_at"], editor_id=str(media["account"].pk),
                languages=["Twi", "English"], video_type="Q&A")
    editing = client.put(url, data, **JSON, **h(media)).json()
    assert editing["editor_name"] == "Editor"
    assert client.put(url, data, **JSON, **h(admin)).status_code == 409
    data.update(stage="READY", updated_at=editing["updated_at"])
    ready = client.put(url, data, **JSON, **h(admin)).json()
    assert ready["reviewed_by"] == "Reviewer" and ready["reviewed_at"]
    data.update(stage="PUBLISHED", updated_at=ready["updated_at"], published_url="https://example.org/video")
    assert client.put(url, data, **JSON, **h(media)).status_code == 200
    cards = client.get(VIDEOS, **h(media)).json()["videos"]
    assert [card["stage"] for card in cards] == ["PUBLISHED", "PLANNED"]
    assert cards[0]["reviewed_by"] == "Reviewer"
    assert AuditLog.objects.filter(target_id=first["id"]).count() == 4


def test_permissions_and_options(client, staff):
    secretary = staff("SECRETARY")
    media = staff("MEDIA_OPERATIONS")
    assert client.get(VIDEOS, **h(secretary)).status_code == 403
    assert client.post(VIDEOS, {"title": "Test"}, **JSON, **h(secretary)).status_code == 403
    option = {"kind": "LANGUAGE", "name": "Ga"}
    assert client.post(OPTIONS, option, **JSON, **h(secretary)).status_code == 403
    assert client.post(OPTIONS, option, **JSON, **h(media)).status_code == 200
    option["name"] = " ga "
    assert client.post(OPTIONS, option, **JSON, **h(media)).json()["name"] == "Ga"
    assert client.get(VIDEOS, **h(media)).json()["languages"].count("Ga") == 1
    assert client.post(VIDEOS, {"title": " ", "stage": "SHOT"}, **JSON, **h(media)).status_code == 422
    assert client.post(VIDEOS, {"title": "Test", "cut_url": "ftp://example.org/file"}, **JSON, **h(media)).status_code == 422
    assert client.post(VIDEOS, {"title": "Test", "editor_id": str(secretary["account"].pk)},
                       **JSON, **h(media)).status_code == 422
    card = client.post(VIDEOS, {"title": "Test", "stage": "SHOT"}, **JSON, **h(media)).json()
    assert client.put(f"{VIDEOS}/{card['id']}", {"title": "Test", "updated_at": card["updated_at"]},
                      **JSON, **h(secretary)).status_code == 403
