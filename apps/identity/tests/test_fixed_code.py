"""Staging can use one fixed code instead of sending code emails (AUTH_FIXED_CODE)."""

import os
import subprocess
import sys

import pytest
from django.conf import settings as django_settings
from django.core import mail

from apps.identity.models import Account
from apps.messaging.sms import LocmemSMSBackend

pytestmark = pytest.mark.django_db
AUTH = "/_allauth/app/v1/auth"
JSON = {"content_type": "application/json"}


@pytest.fixture
def fixed_code(settings):
    settings.AUTH_FIXED_CODE = "123456"
    return "123456"


def test_sign_up_and_sign_in_use_the_fixed_code_and_send_nothing(client, fixed_code, django_capture_on_commit_callbacks):
    body = {"email": "ama@example.com", "given_name": "Ama", "family_name": "Mensah"}
    r = client.post(f"{AUTH}/signup", body, **JSON)
    assert r.status_code == 401, r.content
    session = r.json()["meta"]["session_token"]
    r = client.post(f"{AUTH}/email/verify", {"key": fixed_code}, **JSON, HTTP_X_SESSION_TOKEN=session)
    assert r.status_code == 200, r.content

    r = client.post(f"{AUTH}/code/request", {"email": "ama@example.com"}, **JSON)
    assert r.status_code == 401
    session = r.json()["meta"]["session_token"]
    r = client.post(f"{AUTH}/code/confirm", {"code": fixed_code}, **JSON, HTTP_X_SESSION_TOKEN=session)
    assert r.status_code == 200 and r.json()["meta"]["access_token"]

    assert Account.objects.count() == 1
    assert [m.subject for m in mail.outbox if "code" in m.subject.lower()] == []


def test_a_wrong_code_is_still_refused(client, fixed_code):
    body = {"email": "ama@example.com", "given_name": "Ama", "family_name": "Mensah"}
    session = client.post(f"{AUTH}/signup", body, **JSON).json()["meta"]["session_token"]
    r = client.post(f"{AUTH}/email/verify", {"key": "654321"}, **JSON, HTTP_X_SESSION_TOKEN=session)
    assert r.status_code == 400


def test_no_verification_text_is_sent(fixed_code):
    from allauth.account.adapter import get_adapter

    get_adapter().send_verification_code_sms(user=None, phone="+233200000000", code=fixed_code)
    assert LocmemSMSBackend.outbox == []


def test_without_the_setting_codes_are_random_and_emailed(client):
    assert django_settings.AUTH_FIXED_CODE == ""
    body = {"email": "ama@example.com", "given_name": "Ama", "family_name": "Mensah"}
    assert client.post(f"{AUTH}/signup", body, **JSON).status_code == 401
    assert mail.outbox and mail.outbox[-1].subject.startswith("Your verification code: ")


def _load_settings(**extra) -> subprocess.CompletedProcess:
    env = {**os.environ, "DJANGO_SETTINGS_MODULE": "config.settings", **extra}
    return subprocess.run(
        [sys.executable, "-c", "import django; django.setup(); print('ok')"],
        env=env, capture_output=True, text=True, timeout=60,
    )


def test_a_fixed_code_is_refused_outside_railway_staging():
    # Production runs on another server, which never sets RAILWAY_ENVIRONMENT_NAME.
    for name in ("", "production"):
        result = _load_settings(AUTH_FIXED_CODE="123456", RAILWAY_ENVIRONMENT_NAME=name, DJANGO_DEBUG="false")
        assert result.returncode != 0 and "only allowed on Railway staging" in result.stderr


def test_a_fixed_code_is_allowed_on_railway_staging_and_in_development():
    assert _load_settings(AUTH_FIXED_CODE="123456", RAILWAY_ENVIRONMENT_NAME="staging", DJANGO_DEBUG="false").returncode == 0
    assert _load_settings(AUTH_FIXED_CODE="123456", RAILWAY_ENVIRONMENT_NAME="", DJANGO_DEBUG="true").returncode == 0


def test_a_fixed_code_must_be_six_digits():
    result = _load_settings(AUTH_FIXED_CODE="1234", RAILWAY_ENVIRONMENT_NAME="staging")
    assert result.returncode != 0 and "must be 6 digits" in result.stderr
