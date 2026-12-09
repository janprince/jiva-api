"""End to end, the way the apps and websites do it: sign up with an email and
names, confirm the emailed 6-digit code, get tokens, then call /v1/me. A phone
is optional and added afterwards."""

import re

import pytest
from django.core import mail
from django.core.cache import cache

from apps.identity.models import Account
from apps.people.models import ContactPoint

pytestmark = pytest.mark.django_db
AUTH = "/_allauth/app/v1/auth"
JSON = {"content_type": "application/json"}


def last_code(outbox=None) -> str:
    """The 6-digit code in the latest email (or text, when given an SMS outbox)."""
    if outbox is not None:
        return re.search(r"\b(\d{6})\b", outbox[-1][1]).group(1)
    return re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)


def sign_up(client, _outbox=None, email="ama@example.com", given_name="Ama", family_name="Mensah", **extra):
    """Sign up by email code; returns the access token."""
    body = {"email": email, "given_name": given_name, "family_name": family_name, **extra}
    r = client.post(f"{AUTH}/signup", body, **JSON)
    assert r.status_code == 401, r.content  # 401 = signed up, a step (the email code) is still pending
    assert [f["id"] for f in r.json()["data"]["flows"] if f.get("is_pending")] == ["verify_email"]
    session = r.json()["meta"]["session_token"]
    r = client.post(f"{AUTH}/email/verify", {"key": last_code()}, **JSON, HTTP_X_SESSION_TOKEN=session)
    assert r.status_code == 200, r.content
    return r.json()["meta"]["access_token"]


def bearer(token):
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def test_sign_up_by_email_code_creates_a_person_with_a_verified_sign_in_email(client):
    sign_up(client, email="Ama@Example.com")
    account = Account.objects.get()
    assert account.person.name == "Ama Mensah"
    assert not account.has_usable_password()  # a password is optional
    point = account.person.contact_points.get()
    assert (point.kind, point.value, point.can_sign_in, point.is_verified) == (ContactPoint.Kind.EMAIL, "ama@example.com", True, True)


def test_the_welcome_email_goes_out_once_and_codes_greet_by_name(client, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        sign_up(client)
    code_email, welcome = mail.outbox
    assert code_email.subject.startswith("Your verification code: ") and code_email.body.startswith("Hello Ama,")
    assert welcome.subject == "Welcome, Ama" and welcome.to == ["ama@example.com"]
    assert "Jan Cosmic Foundation" in welcome.body
    account = Account.objects.get()
    assert account.welcomed_at is not None

    # Confirming another email later sends no second welcome.
    from apps.identity.signals import welcome as send_welcome
    with django_capture_on_commit_callbacks(execute=True):
        send_welcome(account, "ama@example.com")
    assert len(mail.outbox) == 2


def test_names_are_required(client):
    r = client.post(f"{AUTH}/signup", {"email": "ama@example.com", "given_name": "A"}, **JSON)
    assert r.status_code == 400
    assert {e["param"] for e in r.json()["errors"]} >= {"given_name", "family_name"}


def test_sign_in_by_email_code(client):
    sign_up(client)
    r = client.post(f"{AUTH}/code/request", {"email": "ama@example.com"}, **JSON)
    assert r.status_code == 401
    session = r.json()["meta"]["session_token"]
    r = client.post(f"{AUTH}/code/confirm", {"code": last_code()}, **JSON, HTTP_X_SESSION_TOKEN=session)
    assert r.status_code == 200 and r.json()["meta"]["access_token"]


def test_an_unknown_email_gets_an_explanation_not_a_code(client):
    r = client.post(f"{AUTH}/code/request", {"email": "nobody@example.com"}, **JSON)
    assert r.status_code == 401  # same answer as for a known email
    assert mail.outbox[-1].to == ["nobody@example.com"]
    assert not re.search(r"\b\d{6}\b", mail.outbox[-1].body)


def test_sign_up_with_a_password_then_sign_in_with_it(client):
    sign_up(client, password="a-long-passphrase")
    r = client.post(f"{AUTH}/login", {"email": "ama@example.com", "password": "a-long-passphrase"}, **JSON)
    assert r.status_code == 200 and r.json()["meta"]["access_token"]


def test_a_phone_is_added_later_and_then_signs_in(client, sms_outbox):
    headers = bearer(sign_up(client))
    r = client.post("/_allauth/app/v1/account/phone", {"phone": "+233244123456"}, **JSON, **headers)
    assert r.status_code in (200, 202), r.content
    # Nothing is stored until the code is confirmed, so it cannot sign in yet.
    assert not ContactPoint.objects.filter(kind="PHONE").exists()
    code = last_code(sms_outbox)
    client.post(f"{AUTH}/code/request", {"phone": "+233244123456"}, **JSON)
    assert len(sms_outbox) == 1  # only the verification code was texted

    r = client.post(f"{AUTH}/phone/verify", {"code": code}, **JSON, **headers)
    assert r.status_code == 200, r.content
    point = ContactPoint.objects.get(kind="PHONE")
    assert (point.value, point.is_verified, point.can_sign_in) == ("+233244123456", True, True)

    cache.clear()  # one code request per minute per number
    r = client.post(f"{AUTH}/code/request", {"phone": "+233244123456"}, **JSON)
    session = r.json()["meta"]["session_token"]
    r = client.post(f"{AUTH}/code/confirm", {"code": last_code(sms_outbox)}, **JSON, HTTP_X_SESSION_TOKEN=session)
    assert r.status_code == 200, r.content


def test_only_ghana_phones_can_be_added(client):
    headers = bearer(sign_up(client))
    r = client.post("/_allauth/app/v1/account/phone", {"phone": "+447400123456"}, **JSON, **headers)
    assert r.status_code == 400
    assert not ContactPoint.objects.filter(kind="PHONE").exists()


def test_me_requires_a_token(client):
    assert client.get("/v1/me").status_code == 401


def test_me_and_joining_the_foundation(client):
    headers = bearer(sign_up(client, given_name="Ama"))

    me = client.get("/v1/me", **headers).json()
    assert me["person"]["name"] == "Ama Mensah"
    assert me["memberships"] == [] and me["roles"] == []
    assert me["contact_points"][0]["value"] == "ama@example.com"

    joined = client.post("/v1/me/memberships/foundation", **headers).json()
    assert joined["program"] == "FOUNDATION" and joined["is_current"] is True

    me = client.get("/v1/me", **headers).json()
    assert [m["program"] for m in me["memberships"]] == ["FOUNDATION"]


def test_health(client):
    assert client.get("/v1/health").json() == {"status": "ok"}
