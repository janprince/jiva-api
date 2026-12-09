"""Signing in with Google by ID token (apps and websites). Google's token check
is replaced, so no test reaches Google."""

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from allauth.socialaccount.providers.google import views as google_views
from django.contrib.auth.hashers import make_password
from django.core import mail

from apps.identity.models import Account
from apps.people.models import ContactPoint, Person

pytestmark = pytest.mark.django_db
URL = "/_allauth/app/v1/auth/provider/token"
WEB = "web-client.apps.googleusercontent.com"
JSON = {"content_type": "application/json"}


@pytest.fixture(autouse=True)
def google(settings, monkeypatch):
    settings.SOCIALACCOUNT_PROVIDERS = {"google": {"SCOPE": ["openid", "email", "profile"],
                                                   "APPS": [{"client_id": WEB, "secret": "s"}]}}
    claims = {}

    def verify(app, credential, verify_signature=True):
        if credential != "good-token" or app.client_id != WEB:
            raise google_views.OAuth2Error("bad token")
        return dict(claims)

    monkeypatch.setattr(google_views, "_verify_and_decode", verify)
    claims.update(sub="google-123", email="ama@example.com", email_verified=True,
                  given_name="Ama", family_name="Mensah")
    return claims


def sign_in(client, token="good-token", client_id=WEB):
    return client.post(URL, {"provider": "google", "process": "login",
                             "token": {"client_id": client_id, "id_token": token}}, **JSON)


def test_a_new_google_user_gets_a_person_and_a_verified_email(client, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        r = sign_in(client)
    assert r.status_code == 200, r.content
    assert r.json()["meta"]["access_token"]
    account = Account.objects.get()
    assert account.person.name == "Ama Mensah" and not account.has_usable_password()
    point = ContactPoint.objects.get(person=account.person)
    assert (point.kind, point.value, point.can_sign_in, point.is_verified) == ("EMAIL", "ama@example.com", True, True)
    assert SocialAccount.objects.get().uid == "google-123"
    assert [m.subject for m in mail.outbox] == ["Welcome, Ama"]

    # Next time, the same Google account signs in to the same person.
    assert sign_in(client).status_code == 200
    assert Account.objects.count() == 1


def test_google_links_to_an_account_with_that_verified_email(client):
    person = Person.objects.create(given_name="Ama")
    account = Account.objects.create(person=person, password=make_password("old-password"))
    EmailAddress.objects.create(user=account, email="ama@example.com", verified=True, primary=True)

    assert sign_in(client).status_code == 200
    assert SocialAccount.objects.get().user == account
    account.refresh_from_db()
    assert account.check_password("old-password")  # verified email: nothing to fear
    person.refresh_from_db()
    assert person.family_name == "Mensah"  # filled in, never overwritten


def test_an_unverified_email_loses_its_password_when_google_proves_it(client):
    """Someone may have signed up with another person's email; the owner's
    Google sign-in locks that someone out."""
    account = Account.objects.create(person=Person.objects.create(given_name="Ama"),
                                     password=make_password("attacker-knows-this"))
    EmailAddress.objects.create(user=account, email="ama@example.com", verified=False, primary=True)

    assert sign_in(client).status_code == 200
    account.refresh_from_db()
    assert not account.has_usable_password()
    assert EmailAddress.objects.get(user=account).verified


def test_an_imported_person_without_an_account_is_reused(client):
    person = Person.objects.create(display_name="Ama M.", legacy_id="jcf:1")
    ContactPoint.objects.create(person=person, kind="EMAIL", value="ama@example.com")
    assert sign_in(client).status_code == 200
    assert Account.objects.get().person == person and Person.objects.count() == 1


def test_bad_tokens_and_unknown_clients_are_refused(client):
    assert sign_in(client, token="forged").status_code == 400
    assert sign_in(client, client_id="someone-elses-client").status_code == 400
    assert not Account.objects.exists()
