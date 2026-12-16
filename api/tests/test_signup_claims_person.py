"""An email sign-up by someone already on file (e.g. imported from the JCF
portal, no account yet) lands on that person once the code proves the email,
instead of creating a second person."""

import pytest

from api.tests.test_signup_and_me import AUTH, JSON, bearer, last_code, sign_up
from apps.identity.models import Account
from apps.memberships import services
from apps.memberships.models import Membership
from apps.people.models import ContactPoint, Person

pytestmark = pytest.mark.django_db


def on_file(email="ama@example.com", legacy_id="jcf:1", **names):
    person = Person.objects.create(legacy_id=legacy_id, **names)
    ContactPoint.objects.create(person=person, kind="EMAIL", value=email)
    return person


def test_signing_up_with_an_email_on_file_claims_that_person_and_their_membership(client):
    person = on_file()
    services.join_foundation(person)

    token = sign_up(client, email="Ama@Example.com")

    account = Account.objects.get()
    assert account.person == person and Person.objects.count() == 1
    assert account.person.given_name == "Ama" and account.person.family_name == "Mensah"  # blanks filled
    point = person.contact_points.get()
    assert (point.value, point.can_sign_in, point.is_verified) == ("ama@example.com", True, True)
    assert Membership.objects.get().person == person
    r = client.get("/v1/me", **bearer(token))
    assert r.status_code == 200 and [m["program"] for m in r.json()["memberships"]] == ["FOUNDATION"]


def test_names_on_file_win(client):
    person = on_file(given_name="Akosua", family_name="Owusu")
    sign_up(client, given_name="Ama", family_name="Mensah")
    person.refresh_from_db()
    assert (person.given_name, person.family_name) == ("Akosua", "Owusu")


def test_nothing_moves_until_the_code_is_confirmed(client):
    person = on_file()
    body = {"email": "ama@example.com", "given_name": "Ama", "family_name": "Mensah"}
    assert client.post(f"{AUTH}/signup", body, **JSON).status_code == 401
    assert Account.objects.get().person != person
    assert not hasattr(Person.objects.get(pk=person.pk), "account")


def test_a_wrong_code_claims_nobody(client):
    person = on_file()
    body = {"email": "ama@example.com", "given_name": "Ama", "family_name": "Mensah"}
    session = client.post(f"{AUTH}/signup", body, **JSON).json()["meta"]["session_token"]
    wrong = "000000" if last_code() != "000000" else "111111"
    assert client.post(f"{AUTH}/email/verify", {"key": wrong}, **JSON, HTTP_X_SESSION_TOKEN=session).status_code == 400
    assert Account.objects.get().person != person


def test_two_people_with_the_email_are_left_for_staff(client):
    first, second = on_file(), on_file(legacy_id="jcf:2")
    sign_up(client)
    account = Account.objects.get()
    assert account.person not in (first, second) and Person.objects.count() == 3


def test_a_new_email_makes_a_new_person(client):
    on_file(email="someone-else@example.com")
    sign_up(client)
    assert Person.objects.count() == 2


def test_signing_in_later_reaches_the_claimed_person(client):
    person = on_file()
    sign_up(client)
    r = client.post(f"{AUTH}/code/request", {"email": "ama@example.com"}, **JSON)
    session = r.json()["meta"]["session_token"]
    r = client.post(f"{AUTH}/code/confirm", {"code": last_code()}, **JSON, HTTP_X_SESSION_TOKEN=session)
    assert r.status_code == 200
    assert Account.objects.get().person == person
