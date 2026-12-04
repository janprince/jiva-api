"""End to end, the way the mobile app does it: sign up with a phone number
(international form, as allauth requires at sign-up and login),
confirm the SMS code, get tokens, then call /v1/me."""

import re

import pytest

from apps.identity.models import Account
from apps.people.models import ContactPoint

pytestmark = pytest.mark.django_db
AUTH = "/_allauth/app/v1/auth"


def sign_up(client, sms_outbox, phone="+233244123456", **extra):
    r = client.post(f"{AUTH}/signup", {"phone": phone, "password": "a-long-passphrase", **extra}, content_type="application/json")
    assert r.status_code == 401, r.content  # 401 = signed up, a step (phone code) is still pending
    session_token = r.json()["meta"]["session_token"]
    assert [f["id"] for f in r.json()["data"]["flows"] if f.get("is_pending")] == ["verify_phone"]

    code = re.search(r"\b(\d{6})\b", sms_outbox[-1][1]).group(1)
    r = client.post(f"{AUTH}/phone/verify", {"code": code}, content_type="application/json", HTTP_X_SESSION_TOKEN=session_token)
    assert r.status_code == 200, r.content
    return r.json()["meta"]["access_token"]


def test_sign_up_creates_a_person_and_a_verified_sign_in_phone(client, sms_outbox):
    sign_up(client, sms_outbox, given_name="Ama", family_name="Mensah")
    account = Account.objects.get()
    assert account.person.name == "Ama Mensah"
    point = account.person.contact_points.get()
    assert (point.kind, point.value, point.can_sign_in, point.is_verified) == (ContactPoint.Kind.PHONE, "+233244123456", True, True)
    assert sms_outbox[0][0] == "+233244123456"


def test_me_requires_a_token(client):
    assert client.get("/v1/me").status_code == 401


def test_me_and_joining_the_foundation(client, sms_outbox):
    token = sign_up(client, sms_outbox, given_name="Ama")
    headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"}

    me = client.get("/v1/me", **headers).json()
    assert me["person"]["name"] == "Ama"
    assert me["memberships"] == [] and me["roles"] == []
    assert me["contact_points"][0]["value"] == "+233244123456"

    joined = client.post("/v1/me/memberships/foundation", **headers).json()
    assert joined["program"] == "FOUNDATION" and joined["is_current"] is True

    me = client.get("/v1/me", **headers).json()
    assert [m["program"] for m in me["memberships"]] == ["FOUNDATION"]


def test_email_given_at_sign_up_is_mirrored_to_contact_points(client, sms_outbox):
    sign_up(client, sms_outbox, phone="+233201234567", email="Kofi@Example.com")
    values = set(Account.objects.get().person.contact_points.values_list("kind", "value", "can_sign_in"))
    assert values == {("PHONE", "+233201234567", True), ("EMAIL", "kofi@example.com", True)}


def test_health(client):
    assert client.get("/v1/health").json() == {"status": "ok"}
