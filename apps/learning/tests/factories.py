"""Small builders for courses and lessons, shared by the learning tests."""

from apps.learning.models import Course, Lesson, LessonMedia, PublishStatus
from apps.media.models import MediaAsset
from apps.memberships.models import Program

PUBLISHED = PublishStatus.PUBLISHED


def make_course(slug="path-to-truth", *, min_level="", is_sequential=True, status=PUBLISHED,
                program=Program.INNER_SPACE, position=1) -> Course:
    return Course.objects.create(
        program=Program.objects.get(code=program), slug=slug, title=slug.replace("-", " ").title(),
        type=Course.Type.MAIN, min_level=min_level, is_sequential=is_sequential, status=status, position=position,
    )


def make_lesson(course, position, *, slug=None, is_preview=False, status=PUBLISHED, languages=("en",)) -> Lesson:
    slug = slug or f"{course.slug}-{position}"
    lesson = Lesson.objects.create(
        course=course, slug=slug, title=f"Lesson {position}", position=position,
        is_preview=is_preview, status=status,
    )
    for language in languages:
        asset = MediaAsset.objects.create(
            kind=MediaAsset.Kind.VIDEO, provider=MediaAsset.Provider.VIMEO, provider_id=video_id(slug, language),
            language=language, duration_sec=600, thumbnail=f"https://img.example/{slug}.jpg", is_private=True,
        )
        LessonMedia.objects.create(lesson=lesson, media_asset=asset, language=language)
    return lesson


def video_id(slug, language="en") -> str:
    return f"vimeo-{slug}-{language}"
