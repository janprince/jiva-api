import os

# Tests run without a .env file (e.g. in CI); these defaults keep settings importable.
os.environ.setdefault("DJANGO_SECRET_KEY", "tests-only-not-secret")
os.environ.setdefault("DATABASE_URL", "postgres://localhost/jiva_api")
os.environ.setdefault("JWT_EPHEMERAL_KEY", "true")

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _test_settings(settings):
    settings.SMS_BACKEND = "apps.messaging.sms.LocmemSMSBackend"
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    from apps.messaging.sms import LocmemSMSBackend

    LocmemSMSBackend.outbox.clear()

    # Rate limits (sign-ups, codes) are counted in the cache; start every test fresh.
    from django.core.cache import cache

    cache.clear()


@pytest.fixture(autouse=True)
def _never_reach_arkesel(monkeypatch):
    """No test may call the real Arkesel; the `arkesel` fixture replaces this."""
    from apps.messaging import arkesel

    def refuse(*args, **kwargs):
        raise AssertionError("A test tried to reach Arkesel; use the `arkesel` fixture.")

    monkeypatch.setattr(arkesel, "request", refuse)


@pytest.fixture(autouse=True)
def _never_reach_resend(monkeypatch):
    """No test may call the real Resend; its own tests replace this."""
    from apps.core import resend

    def refuse(*args, **kwargs):
        raise AssertionError("A test tried to reach Resend.")

    monkeypatch.setattr(resend, "request", refuse)


@pytest.fixture(autouse=True)
def _never_reach_file_storage(monkeypatch, settings):
    """No test may call R2. Links are signed with made-up credentials; tests
    that delete files see `storage_calls`."""
    from apps.core import storage

    settings.R2_ENDPOINT = "https://account.r2.cloudflarestorage.com"
    settings.R2_ACCESS_KEY_ID, settings.R2_SECRET_ACCESS_KEY = "test-key-id", "test-secret"
    settings.R2_PRIVATE_BUCKET = "jiva-private"
    settings.R2_PUBLIC_BUCKET, settings.R2_PUBLIC_URL = "jiva-images", "https://images.example.org"
    calls = []

    def fake(method, url, timeout=10):
        calls.append((method, url))
        return 204

    def refuse(*args, **kwargs):
        raise AssertionError("A test tried to reach file storage.")

    monkeypatch.setattr(storage, "request", fake)
    monkeypatch.setattr(storage, "exchange", refuse)
    return calls


@pytest.fixture
def storage_calls(_never_reach_file_storage):
    return _never_reach_file_storage


pytest_plugins = ["apps.messaging.tests.fakes"]


@pytest.fixture
def sms_outbox():
    from apps.messaging.sms import LocmemSMSBackend

    return LocmemSMSBackend.outbox
