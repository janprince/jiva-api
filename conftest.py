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


pytest_plugins = ["apps.messaging.tests.fakes"]


@pytest.fixture
def sms_outbox():
    from apps.messaging.sms import LocmemSMSBackend

    return LocmemSMSBackend.outbox
