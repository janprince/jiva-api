"""Carry teaching topics into the tracker, including legacy imports after migration."""

from django.db import transaction

TYPES = ("Teaching", "Interview", "Q&A", "Event coverage", "Announcement")
LANGUAGES = {"en": "English", "tw": "Twi", "gaa": "Ga", "ee": "Ewe", "fr": "French"}
FORMATS = {"LECTURE": "Teaching", "INTERVIEW": "Interview", "PROMOTIONAL": "Announcement",
           "LIVE": "Live", "DOCUMENTARY": "Documentary"}


@transaction.atomic
def copy_topics(topics, videos, options):
    """A second pass must leave assignments and stage changes intact."""
    for kind, names in (("TYPE", TYPES), ("LANGUAGE", ("English", "Twi"))):
        for name in names:
            options.get_or_create(kind=kind, name__iexact=name, defaults={"name": name})

    for topic in topics.iterator():
        language = LANGUAGES.get(topic.language.lower(), topic.language.strip())
        video_type = FORMATS.get(topic.format, "Teaching")
        for kind, name in (("TYPE", video_type), ("LANGUAGE", language)):
            if name:
                option, _ = options.get_or_create(kind=kind, name__iexact=name, defaults={"name": name})
                if kind == "LANGUAGE":
                    language = option.name
                else:
                    video_type = option.name
        videos.get_or_create(source_topic_id=topic.pk, defaults={
            "id": topic.pk,
            "title": topic.topic,
            "video_type": video_type,
            "languages": [language] if language else [],
            "notes": topic.description,
            "stage": "PUBLISHED" if topic.status == "PUBLISHED" else "PLANNED",
            "check_stage": topic.status == "PENDING",
            "archived": topic.status == "ARCHIVED",
        })


def import_topics():
    from apps.content.models import TeachingTopic
    from apps.media.models import ProductionVideo, VideoOption

    copy_topics(TeachingTopic.objects.filter(production_video__isnull=True),
                ProductionVideo.objects, VideoOption.objects)
