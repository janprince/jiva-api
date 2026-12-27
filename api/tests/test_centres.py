"""Centres as the app and websites read them: weekly sittings, distance,
the reader's own centre, following, and group links for signed-in people."""

from datetime import datetime, time, timezone

import pytest

from api.centres import next_start
from apps.community.models import Centre, CentreAffiliation, ServiceTime
from apps.content.tests.factories import make_event
from apps.identity.models import Account

from .test_signup_and_me import sign_up

pytestmark = pytest.mark.django_db


@pytest.fixture
def auth(client, sms_outbox):
    return {"HTTP_AUTHORIZATION": f"Bearer {sign_up(client, sms_outbox)}"}


def _centre(slug, name, lat=None, lng=None, **fields):
    return Centre.objects.create(slug=slug, name=name, city=name, latitude=lat, longitude=lng, **fields)


def test_weekly_sittings_say_when_they_next_start(client):
    accra = _centre("accra", "Accra")
    ServiceTime.objects.create(centre=accra, title="Sunday meditation", weekday=7, starts_at=time(8, 0))
    ServiceTime.objects.create(centre=accra, title="Paused", weekday=3, starts_at=time(18, 0), is_active=False)
    (c,) = client.get("/v1/centres").json()
    (sitting,) = c["service_times"]
    assert (sitting["title"], sitting["weekday"], sitting["time"], sitting["duration_minutes"]) == (
        "Sunday meditation", 7, "08:00", 60)
    assert datetime.fromisoformat(sitting["next_starts_at"]).isoweekday() == 7


def test_next_start_is_today_until_it_has_begun():
    sunday_7am = datetime(2027, 1, 3, 7, 0, tzinfo=timezone.utc)  # a Sunday
    assert next_start(7, time(8, 0), sunday_7am) == datetime(2027, 1, 3, 8, 0, tzinfo=timezone.utc)
    sunday_9am = sunday_7am.replace(hour=9)
    assert next_start(7, time(8, 0), sunday_9am) == datetime(2027, 1, 10, 8, 0, tzinfo=timezone.utc)
    assert next_start(1, time(8, 0), sunday_9am) == datetime(2027, 1, 4, 8, 0, tzinfo=timezone.utc)
    # An hour-long sitting that began at 8:30 is still on at 9:00.
    assert next_start(7, time(8, 30), sunday_9am, 60) == datetime(2027, 1, 3, 8, 30, tzinfo=timezone.utc)


def test_nearest_first_when_the_reader_shares_where_they_are(client):
    _centre("kumasi", "Kumasi", lat=6.6885, lng=-1.6244)
    _centre("accra", "Accra", lat=5.6037, lng=-0.1870)
    _centre("online", "Online")  # no map pin: last
    near_accra = {"lat": 5.6, "lng": -0.2}
    rows = client.get("/v1/centres", near_accra).json()
    assert [r["slug"] for r in rows] == ["accra", "kumasi", "online"]
    assert rows[0]["distance_km"] < 5 and 190 < rows[1]["distance_km"] < 220
    assert rows[2]["distance_km"] is None
    assert [r["slug"] for r in client.get("/v1/centres").json()] == ["accra", "kumasi", "online"]  # by name


def test_upcoming_events_are_counted(client):
    accra = _centre("accra", "Accra")
    make_event("retreat", centre=accra)
    make_event("last-year", centre=accra, days=-300)
    assert client.get("/v1/centres/accra").json()["upcoming_events_count"] == 1


def test_signed_in_people_see_their_centre_group_links_and_can_follow(client, auth):
    accra = _centre("accra", "Accra", whatsapp_link="https://chat.whatsapp.com/accra")
    kumasi = _centre("kumasi", "Kumasi")
    person = Account.objects.get().person
    CentreAffiliation.objects.create(person=person, centre=accra, is_primary=True)

    mine = client.get("/v1/centres/accra", **auth).json()
    assert (mine["is_my_centre"], mine["whatsapp_link"]) == (True, "https://chat.whatsapp.com/accra")
    assert client.get("/v1/centres/accra").json()["is_my_centre"] is False  # a guest

    assert client.put(f"/v1/centres/{kumasi.id}/follow", **auth).json() == {"is_following": True}
    assert client.put("/v1/centres/kumasi/follow", **auth).json() == {"is_following": True}  # twice is fine
    assert client.get("/v1/centres/kumasi", **auth).json()["is_following"] is True
    assert client.delete("/v1/centres/kumasi/follow", **auth).json() == {"is_following": False}
    assert client.get(f"/v1/centres/{kumasi.id}", **auth).json()["is_following"] is False
    assert client.put("/v1/centres/kumasi/follow").status_code == 401
