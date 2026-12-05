from datetime import timedelta

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.content import services
from apps.content.models import Channel, ContentItem, ContentProgress, Event, EventRsvp, SavedItem
from apps.content.services import ItemLocked, RsvpRefused
from apps.identity.models import Account
from apps.memberships import services as memberships
from apps.memberships.models import Membership, Program
from apps.memberships.services import Viewer
from apps.people.models import Person

from .factories import Visibility, make_event, make_item

pytestmark = pytest.mark.django_db
GUEST = Viewer.of(None)


def new_account(name="Kwame"):
    return Account.objects.create_account(Person.objects.create(given_name=name))


@pytest.fixture
def account():
    return new_account()


def slugs(items):
    return [i.slug for i in items]


# --- What is live ------------------------------------------------------------------


def test_only_published_items_whose_time_has_come_are_live():
    make_item("live")
    make_item("draft", status="DRAFT")
    make_item("scheduled", published_at=timezone.now() + timedelta(days=1))
    make_item("archived", status="ARCHIVED", published_at=timezone.now())
    make_item("ended", type="ANNOUNCEMENT", ends_at=timezone.now() - timedelta(minutes=1))
    assert slugs(services.live_items()) == ["live"]


def test_items_in_a_switched_off_channel_are_hidden():
    make_item("hidden", channel=Channel.FOUNDATION)
    Channel.objects.filter(code=Channel.FOUNDATION).update(is_active=False)
    assert not services.live_items().exists()


def test_the_database_refuses_inconsistent_items():
    master = Channel.objects.get(code=Channel.MASTER)
    bad = [
        dict(status="PUBLISHED", published_at=None),  # published needs a time
        dict(visibility=Visibility.PROGRAM_MEMBERS),  # members-only needs a program
        dict(visibility_program=Program.objects.get(code=Program.INNER_SPACE)),  # a program only for members-only
    ]
    for n, fields in enumerate(bad):
        with pytest.raises(IntegrityError), transaction.atomic():
            ContentItem.objects.create(channel=master, type="ARTICLE", slug=f"bad-{n}", title="Bad", **fields)


# --- Who may open what --------------------------------------------------------------


def test_visibility_rules(account):
    public = make_item("public")
    signed_in = make_item("signed-in", visibility=Visibility.SIGNED_IN)
    members = make_item("members", visibility=Visibility.PROGRAM_MEMBERS)

    assert [services.item_locked(GUEST, i) for i in (public, signed_in, members)] == [False, True, True]
    assert [services.item_locked(Viewer.of(account), i) for i in (public, signed_in, members)] == [False, False, True]

    memberships.join_foundation(account.person)
    assert services.item_locked(Viewer.of(account), members)  # foundation is not Inner Space

    memberships.grant(account.person, Program.INNER_SPACE, source=Membership.Source.OFFICE)
    assert not services.item_locked(Viewer.of(account), members)
    with pytest.raises(ItemLocked):
        services.open_item(GUEST, members)


# --- Feeds ---------------------------------------------------------------------------


def test_feed_pages_newest_first_without_gaps_or_repeats():
    same_time = timezone.now() - timedelta(hours=1)
    for n in range(7):
        make_item(f"t{n}", published_at=same_time if n < 4 else same_time + timedelta(minutes=n), video=False)
    seen, cursor = [], None
    while True:
        page, cursor = services.feed(cursor=cursor, limit=3)
        seen += slugs(page)
        if cursor is None:
            break
    assert sorted(seen) == [f"t{n}" for n in range(7)] and len(seen) == 7
    assert seen[:3] == ["t6", "t5", "t4"]


def test_feed_filters():
    make_item("talk", tags=["breath"])
    make_item("news", channel=Channel.FOUNDATION, type="UPDATE", tags=["centres"])
    make_item("quote", type="QUOTE", video=False)
    assert slugs(services.feed(channel=Channel.FOUNDATION)[0]) == ["news"]
    assert slugs(services.feed(type="QUOTE")[0]) == ["quote"]
    assert slugs(services.feed(tag="breath")[0]) == ["talk"]
    assert slugs(services.feed(query="NEWS")[0]) == ["news"]


def test_a_forged_cursor_is_refused():
    for cursor in ("rubbish", "2026-01-01T00:00:00~not-a-uuid"):
        with pytest.raises(ValueError):
            services.feed(cursor=cursor)


def test_announcements_skip_dismissed_and_locked_ones(account):
    first = make_item("first", type="ANNOUNCEMENT", channel=Channel.FOUNDATION, video=False)
    make_item("second", type="ANNOUNCEMENT", channel=Channel.FOUNDATION, video=False, minutes_ago=30)
    make_item("members-only", type="ANNOUNCEMENT", visibility=Visibility.PROGRAM_MEMBERS, video=False)
    viewer = Viewer.of(account)
    assert slugs(services.announcements(viewer)) == ["second", "first"]
    services.dismiss(viewer, first)
    services.dismiss(viewer, first)
    assert slugs(services.announcements(viewer)) == ["second"]
    assert slugs(services.announcements(GUEST)) == ["second", "first"]


# --- Saved and progress ------------------------------------------------------------


def test_saving_is_idempotent_and_listed_newest_first(account):
    a, b = make_item("a"), make_item("b")
    viewer = Viewer.of(account)
    for item in (a, b, a):
        services.set_saved(viewer, item, True)
    assert SavedItem.objects.count() == 2
    assert slugs(services.saved_items(viewer)) == ["b", "a"]
    services.set_saved(viewer, b, False)
    ContentItem.objects.filter(pk=a.pk).update(status="ARCHIVED")
    assert services.saved_items(viewer) == []


def test_progress_keeps_completion_and_feeds_continue_watching(account):
    viewer = Viewer.of(account)
    watching, finished = make_item("watching"), make_item("finished")
    services.save_progress(viewer, watching, position_sec=60)
    services.save_progress(viewer, watching, position_sec=120)
    done = services.save_progress(viewer, finished, position_sec=900, completed=True).completed_at
    assert services.save_progress(viewer, finished, position_sec=5).completed_at == done
    assert ContentProgress.objects.count() == 2
    assert [(i.slug, p.position_sec) for i, p in services.continue_watching(viewer)] == [("watching", 120)]


def test_progress_is_refused_for_locked_items(account):
    with pytest.raises(ItemLocked):
        services.save_progress(Viewer.of(account), make_item("m", visibility=Visibility.PROGRAM_MEMBERS), position_sec=1)


# --- Events --------------------------------------------------------------------------


def test_upcoming_and_past_events():
    make_event("soon", days=2)
    make_event("later", days=9)
    make_event("over", days=-3)
    make_event("draft", status=Event.Status.DRAFT)
    make_event("running", days=-1, ends_at=timezone.now() + timedelta(days=1))
    assert slugs(services.upcoming_events()) == ["running", "soon", "later"]
    assert slugs(services.past_events()) == ["over"]


def test_rsvp_respects_capacity():
    event = make_event("retreat", capacity=1)
    first, second = Viewer.of(new_account("A")), Viewer.of(new_account("B"))
    services.rsvp(first, event, "GOING")
    services.rsvp(first, event, "GOING")  # answering again is fine
    with pytest.raises(RsvpRefused):
        services.rsvp(second, event, "GOING")
    services.rsvp(second, event, "INTERESTED")
    services.rsvp(first, event, "NOT_GOING")  # frees the seat
    assert services.rsvp(second, event, "GOING").status == "GOING"
    assert EventRsvp.objects.filter(status="GOING").count() == 1


def test_cancelled_events_take_no_answers(account):
    with pytest.raises(RsvpRefused):
        services.rsvp(Viewer.of(account), make_event("off", status=Event.Status.CANCELLED), "GOING")
