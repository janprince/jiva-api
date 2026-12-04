from datetime import timedelta

import pytest
from django.utils import timezone

from apps.identity.models import Account
from apps.learning import services
from apps.learning.models import LessonProgress
from apps.learning.services import LessonLocked, Viewer
from apps.memberships import services as memberships
from apps.memberships.models import Level, Membership, Program
from apps.people.models import Person

from .factories import make_course, make_lesson

pytestmark = pytest.mark.django_db
OFFICE = Membership.Source.OFFICE


@pytest.fixture
def account():
    return Account.objects.create_account(Person.objects.create(given_name="Akua"))


def viewer(account):
    return Viewer.of(account)


GUEST = None


# --- Locking -------------------------------------------------------------------


def test_guests_see_locked_courses_but_can_watch_previews():
    course = make_course()
    lesson, preview = make_lesson(course, 1), make_lesson(course, 2, is_preview=True)
    guest = Viewer.of(GUEST)
    assert guest.course_locked(course)
    assert guest.lesson_locked(lesson) and not guest.lesson_locked(preview)
    with pytest.raises(LessonLocked):
        services.playable_media(guest, lesson)
    assert [m.media_asset.provider_id for m in services.playable_media(guest, preview)] == ["vimeo-path-to-truth-2-en"]


def test_foundation_members_without_inner_space_are_locked_out(account):
    memberships.join_foundation(account.person)
    assert viewer(account).course_locked(make_course())


def test_inner_space_members_unlock_courses_at_or_below_their_level(account):
    open_course, advanced = make_course("open"), make_course("advanced", min_level=Level.ADVANCED)
    memberships.grant(account.person, Program.INNER_SPACE, source=OFFICE)  # BEGINNER
    v = viewer(account)
    assert not v.course_locked(open_course)
    assert v.course_locked(advanced)

    memberships.change_level(account.person, Program.INNER_SPACE, Level.ADVANCED)
    assert not viewer(account).course_locked(advanced)


def test_expired_and_revoked_members_are_locked_out(account):
    course = make_course()
    memberships.grant(account.person, Program.INNER_SPACE, source=OFFICE, expires_at=timezone.now() - timedelta(days=1))
    assert viewer(account).course_locked(course)

    memberships.grant(account.person, Program.INNER_SPACE, source=OFFICE)
    assert not viewer(account).course_locked(course)
    memberships.revoke(account.person, Program.INNER_SPACE)
    assert viewer(account).course_locked(course)


def test_access_to_many_courses_costs_one_membership_query(account, django_assert_num_queries):
    for i, level in enumerate(["", Level.BEGINNER, Level.ADVANCED]):
        make_course(f"c{i}", min_level=level, position=i)
    courses = list(services.published_courses())
    memberships.grant(account.person, Program.INNER_SPACE, source=OFFICE)
    fresh = Account.objects.get(pk=account.pk)
    with django_assert_num_queries(2):  # the person, then their memberships
        v = viewer(fresh)
        assert [v.course_locked(c) for c in courses] == [False, False, True]


# --- Reading -------------------------------------------------------------------


def test_sequential_courses_list_in_order_and_others_newest_first():
    seq, series = make_course("seq"), make_course("series", is_sequential=False)
    for n in (2, 1, 3):
        make_lesson(seq, n)
        make_lesson(series, n)
    assert [lesson.position for lesson in services.lessons_in_order(seq)] == [1, 2, 3]
    assert [lesson.position for lesson in services.lessons_in_order(series)] == [3, 2, 1]


def test_drafts_are_hidden():
    course = make_course()
    make_lesson(course, 1)
    make_lesson(course, 2, status="DRAFT")
    make_course("unfinished", status="DRAFT")
    assert [c.slug for c in services.published_courses()] == ["path-to-truth"]
    assert services.published_courses().get().lesson_count == 1
    assert services.published_lesson(course, "path-to-truth-2") is None


def test_cover_media_prefers_english():
    lesson = make_lesson(make_course(), 1, languages=("tw", "en"))
    assert services.cover_media(lesson).language == "en"


# --- Progress ------------------------------------------------------------------


@pytest.fixture
def member(account):
    memberships.grant(account.person, Program.INNER_SPACE, source=OFFICE)
    return account


def test_progress_is_one_row_per_lesson(member):
    lesson = make_lesson(make_course(), 1)
    services.save_progress(viewer(member), lesson, position_sec=30)
    p = services.save_progress(viewer(member), lesson, position_sec=90)
    assert LessonProgress.objects.count() == 1
    assert (p.position_sec, p.completed_at) == (90, None)


def test_completion_is_kept_once_reached(member):
    lesson = make_lesson(make_course(), 1)
    done = services.save_progress(viewer(member), lesson, position_sec=600, completed=True).completed_at
    assert done is not None
    rewatch = services.save_progress(viewer(member), lesson, position_sec=10)
    again = services.save_progress(viewer(member), lesson, position_sec=600, completed=True)
    assert rewatch.completed_at == again.completed_at == done


def test_progress_is_refused_for_locked_lessons(account):
    lesson = make_lesson(make_course(), 1)
    with pytest.raises(LessonLocked):
        services.save_progress(viewer(account), lesson, position_sec=30)
    with pytest.raises(ValueError):
        services.save_progress(Viewer.of(GUEST), make_lesson(lesson.course, 2, is_preview=True), position_sec=30)
    assert not LessonProgress.objects.exists()


def test_continue_watching_lists_unfinished_lessons_newest_first(member):
    course = make_course()
    first, second, finished, unstarted = (make_lesson(course, n) for n in (1, 2, 3, 4))
    v = viewer(member)
    services.save_progress(v, first, position_sec=100)
    services.save_progress(v, second, position_sec=200)
    services.save_progress(v, finished, position_sec=600, completed=True)
    services.save_progress(v, unstarted, position_sec=0)
    assert [p.lesson for p in services.continue_watching(member)] == [second, first]
