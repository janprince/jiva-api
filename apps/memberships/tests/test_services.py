from datetime import timedelta

import pytest
from django.utils import timezone

from apps.memberships import services
from apps.memberships.models import Level, Membership, MembershipEvent, Program
from apps.people.models import Person

pytestmark = pytest.mark.django_db
Status, Source, Event = Membership.Status, Membership.Source, MembershipEvent.Type


@pytest.fixture
def person():
    return Person.objects.create(given_name="Esi")


def test_programs_are_seeded():
    assert set(Program.objects.values_list("code", flat=True)) >= {Program.FOUNDATION, Program.INNER_SPACE}


def test_joining_the_foundation_is_active_at_once(person):
    m = services.join_foundation(person)
    assert m.status == Status.ACTIVE and m.is_current() and m.expires_at is None
    assert list(m.events.values_list("type", flat=True)) == [Event.JOINED]


def test_joining_twice_changes_nothing(person):
    first = services.join_foundation(person)
    second = services.join_foundation(person)
    assert first.pk == second.pk
    assert MembershipEvent.objects.filter(membership=first).count() == 1


def test_rejoining_after_cancellation_reactivates_the_same_row(person):
    services.join_foundation(person)
    services.revoke(person, Program.FOUNDATION)
    m = services.join_foundation(person)
    assert m.is_current()
    assert Membership.objects.filter(person=person).count() == 1
    assert list(m.events.values_list("type", flat=True)) == [Event.JOINED, Event.REVOKED, Event.JOINED]


def test_inner_space_grant_starts_at_beginner(person):
    m = services.grant(person, Program.INNER_SPACE, source=Source.OFFICE)
    assert m.level == Level.BEGINNER
    assert services.can_access(person, Program.INNER_SPACE, Level.BEGINNER)
    assert not services.can_access(person, Program.INNER_SPACE, Level.INTERMEDIATE)


def test_renewal_keeps_the_level(person):
    services.grant(person, Program.INNER_SPACE, source=Source.OFFICE, level=Level.ADVANCED)
    services.revoke(person, Program.INNER_SPACE)
    m = services.grant(person, Program.INNER_SPACE, source=Source.PAYSTACK)
    assert m.level == Level.ADVANCED
    assert m.events.last().type == Event.RENEWED


def test_revocation_takes_effect_immediately(person):
    services.grant(person, Program.INNER_SPACE, source=Source.OFFICE)
    services.revoke(person, Program.INNER_SPACE, note="Asked to leave")
    assert not services.can_access(person, Program.INNER_SPACE)


def test_expired_membership_gives_no_access(person):
    services.grant(person, Program.INNER_SPACE, source=Source.OFFICE, expires_at=timezone.now() - timedelta(days=1))
    assert not services.can_access(person, Program.INNER_SPACE)


def test_level_changes_are_recorded_with_before_and_after(person):
    services.grant(person, Program.INNER_SPACE, source=Source.OFFICE)
    services.change_level(person, Program.INNER_SPACE, Level.INTERMEDIATE)
    event = MembershipEvent.objects.filter(type=Event.LEVEL_CHANGED).get()
    assert event.before["level"] == Level.BEGINNER and event.after["level"] == Level.INTERMEDIATE


def test_foundation_has_no_levels(person):
    with pytest.raises(services.MembershipError):
        services.grant(person, Program.FOUNDATION, source=Source.OFFICE, level=Level.ADVANCED)
