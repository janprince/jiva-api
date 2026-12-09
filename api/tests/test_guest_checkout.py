"""Buying Inner Space without an account, as drbaffourjan.com does: pay first,
the account is made on payment, the paying browser is signed in, and a
one-time sign-in link is emailed."""

import re
from datetime import timedelta

import pytest
from allauth.account.models import EmailAddress
from django.core import mail
from django.utils import timezone

from apps.identity.models import Account, SignInLink
from apps.identity.sessions import end_all_sessions
from apps.memberships.models import Membership
from apps.payments.models import Order
from apps.payments.tests.fakes import paystack  # noqa: F401  (fixture)
from apps.people.models import ContactPoint, Person

from .test_payments import URL, checkout
from .test_signup_and_me import sign_up

pytestmark = pytest.mark.django_db
JSON = {"content_type": "application/json"}
BUYER = {"email": "Yaw@Example.com", "given_name": "Yaw", "family_name": "Boateng", "phone": "0244123456"}


def buy(client, buyer=BUYER):
    r = checkout(client, {"purpose": "MEMBERSHIP", "program": "INNER_SPACE", "buyer": buyer})
    assert r.status_code == 201, r.content
    return r.json()


def pay(client, paystack, body, capture):
    order = Order.objects.get(reference=body["reference"])
    with capture(execute=True):
        assert paystack.webhook(client, paystack.paid(order)).status_code == 200
    return order


def verify(client, reference, key=None):
    data = {"checkout_key": key} if key is not None else {}
    return client.post(f"{URL}/orders/{reference}/verify", data, **JSON).json()


def link_token():
    (email,) = [m for m in mail.outbox if m.subject.startswith("Welcome to")]
    return re.search(r"token=(\S+)", email.body).group(1)


def bearer(token):
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def test_a_new_buyer_is_signed_in_once_and_emailed_a_link(client, paystack, django_capture_on_commit_callbacks):
    body = buy(client)
    assert body["checkout_key"] and body["amount_minor"] == 300_000
    assert not Account.objects.exists()  # nothing is made before the money is in
    pay(client, paystack, body, django_capture_on_commit_callbacks)

    account = Account.objects.get()
    assert account.person.name == "Yaw Boateng" and not account.has_usable_password()
    assert Membership.objects.get(person=account.person).status == "ACTIVE"
    assert ContactPoint.objects.filter(person=account.person, kind="PHONE", value="+233244123456").exists()
    assert not EmailAddress.objects.get(user=account).verified  # paying does not prove the email
    assert len(mail.outbox) == 1 and mail.outbox[0].to == ["yaw@example.com"]
    assert "Inner Space" in mail.outbox[0].subject and "Hello Yaw," in mail.outbox[0].body

    tokens = verify(client, body["reference"], body["checkout_key"])["sign_in"]
    assert client.get("/v1/me", **bearer(tokens["access_token"])).json()["account_id"] == str(account.id)
    assert verify(client, body["reference"], body["checkout_key"])["sign_in"] is None  # once only
    assert len(mail.outbox) == 1  # verify after the webhook sends nothing more

    # The emailed link signs in once and proves the email.
    token = link_token()
    r = client.post("/v1/auth/sign-in-link", {"token": token}, **JSON)
    assert r.status_code == 200 and r.json()["refresh_token"]
    assert EmailAddress.objects.get(user=account).verified
    assert client.post("/v1/auth/sign-in-link", {"token": token}, **JSON).status_code == 410

    # Sessions made here are ended by "sign out everywhere" like any other.
    assert end_all_sessions(account) == 2
    assert client.get("/v1/me", **bearer(tokens["access_token"])).status_code == 401


def test_the_return_trip_alone_confirms_and_signs_in(client, paystack, django_capture_on_commit_callbacks):
    body = buy(client)
    paystack.paid(Order.objects.get(reference=body["reference"]))
    with django_capture_on_commit_callbacks(execute=True):
        answer = verify(client, body["reference"], body["checkout_key"])
    assert answer["status"] == "PAID" and answer["sign_in"]["access_token"]
    assert len(mail.outbox) == 1


def test_an_email_with_an_account_gets_only_the_link(client, paystack, django_capture_on_commit_callbacks):
    sign_up(client, email="yaw@example.com", given_name="Yaw")
    mail.outbox.clear()
    body = buy(client)
    pay(client, paystack, body, django_capture_on_commit_callbacks)

    account = Account.objects.get()
    assert Order.objects.get().person == account.person and Person.objects.count() == 1
    assert Membership.objects.get(person=account.person).status == "ACTIVE"
    # The browser that paid is not signed in to someone's existing account.
    assert verify(client, body["reference"], body["checkout_key"])["sign_in"] is None
    assert client.post("/v1/auth/sign-in-link", {"token": link_token()}, **JSON).status_code == 200


def test_an_imported_person_is_claimed_but_not_signed_in_by_the_browser(
        client, paystack, django_capture_on_commit_callbacks):
    person = Person.objects.create(display_name="Yaw B.", legacy_id="jcf:7")
    ContactPoint.objects.create(person=person, kind="EMAIL", value="yaw@example.com")
    body = buy(client)
    pay(client, paystack, body, django_capture_on_commit_callbacks)
    assert Account.objects.get().person == person
    assert verify(client, body["reference"], body["checkout_key"])["sign_in"] is None


def test_wrong_keys_and_unpaid_orders_sign_nobody_in(client, paystack, django_capture_on_commit_callbacks):
    body = buy(client)
    assert verify(client, body["reference"], body["checkout_key"])["sign_in"] is None  # not paid yet
    pay(client, paystack, body, django_capture_on_commit_callbacks)
    assert verify(client, body["reference"], "not-the-key")["sign_in"] is None
    assert verify(client, body["reference"], body["checkout_key"])["sign_in"]  # the real key still works


def test_links_expire_and_die_with_the_account(client, paystack, django_capture_on_commit_callbacks):
    pay(client, paystack, buy(client), django_capture_on_commit_callbacks)
    token = link_token()
    SignInLink.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    assert client.post("/v1/auth/sign-in-link", {"token": token}, **JSON).status_code == 410
    SignInLink.objects.update(expires_at=timezone.now() + timedelta(minutes=5))
    Account.objects.update(is_active=False)
    assert client.post("/v1/auth/sign-in-link", {"token": token}, **JSON).status_code == 410
    assert client.post("/v1/auth/sign-in-link", {"token": "made-up"}, **JSON).status_code == 410


def test_guests_must_say_who_they_are(client, paystack):
    assert checkout(client, {"purpose": "MEMBERSHIP", "program": "INNER_SPACE"}).status_code == 422
    for bad in ({**BUYER, "email": "not-an-email"}, {**BUYER, "given_name": " "}):
        r = checkout(client, {"purpose": "MEMBERSHIP", "program": "INNER_SPACE", "buyer": bad})
        assert r.status_code == 422
    assert not Order.objects.exists()


def test_a_lifetime_member_is_told_to_sign_in(client, paystack, django_capture_on_commit_callbacks):
    pay(client, paystack, buy(client), django_capture_on_commit_callbacks)
    r = checkout(client, {"purpose": "MEMBERSHIP", "program": "INNER_SPACE", "buyer": BUYER})
    assert r.status_code == 422 and "Sign in" in r.json()["detail"]


def test_gifts_never_carry_a_checkout_key(client, paystack):
    r = checkout(client, {"purpose": "DONATION", "amount_minor": 5_000, "buyer": BUYER})
    assert r.json()["checkout_key"] is None and not Order.objects.get().checkout_key_hash
