import io
import json
import logging
import urllib.error

import pytest
from django.core import mail
from django.core.checks import run_checks
from django.core.mail import EmailMessage, EmailMultiAlternatives

from apps.core import resend

BACKEND = "apps.core.resend.ResendBackend"
REAL_REQUEST = resend.request  # before conftest replaces it


@pytest.fixture
def sent(settings, monkeypatch):
    settings.EMAIL_BACKEND, settings.RESEND_API_KEY = BACKEND, "re_test"
    settings.DEFAULT_FROM_EMAIL = "JCF <noreply@example.org>"
    calls = []
    monkeypatch.setattr(resend, "request", lambda body, **kw: calls.append((body, kw)) or {"id": "1"})
    return calls


def test_sends_every_part_of_a_message(sent):
    n = EmailMessage("Hello", "Body", None, ["a@example.com"], reply_to=["b@example.com"],
                     headers={"List-Unsubscribe": "<https://example.org/u>"}).send()
    assert n == 1
    body, kw = sent[0]
    assert body == {"from": "JCF <noreply@example.org>", "to": ["a@example.com"], "subject": "Hello", "text": "Body",
                    "reply_to": ["b@example.com"], "headers": {"List-Unsubscribe": "<https://example.org/u>"}}
    assert kw["api_key"] == "re_test" and kw["timeout"]


def test_html_version_goes_along(sent):
    m = EmailMultiAlternatives("Hi", "Plain", None, ["a@example.com"])
    m.attach_alternative("<p>Rich</p>", "text/html")
    m.send()
    assert (sent[0][0]["text"], sent[0][0]["html"]) == ("Plain", "<p>Rich</p>")


def test_attachments_are_refused_rather_than_dropped(sent):
    m = EmailMessage("Hi", "Body", None, ["a@example.com"])
    m.attach("a.txt", "x", "text/plain")
    with pytest.raises(resend.ResendError, match="Attachments"):
        m.send()
    assert sent == []


def test_a_missing_key_is_an_error_unless_silent(sent, settings):
    settings.RESEND_API_KEY = ""
    with pytest.raises(resend.ResendError, match="RESEND_API_KEY"):
        mail.send_mail("Hi", "Body", None, ["a@example.com"])
    assert mail.send_mail("Hi", "Body", None, ["a@example.com"], fail_silently=True) == 0
    assert sent == []


class Answer(io.BytesIO):
    pass


def test_request_names_itself_and_carries_the_key(monkeypatch):
    seen = {}

    def urlopen(req, timeout):
        seen.update(req=req, timeout=timeout)
        return Answer(b'{"id": "abc"}')

    monkeypatch.setattr(resend.urllib.request, "urlopen", urlopen)
    assert REAL_REQUEST({"to": ["a@example.com"]}, api_key="re_x", timeout=3) == {"id": "abc"}
    req = seen["req"]
    assert (req.full_url, req.get_method(), seen["timeout"]) == ("https://api.resend.com/emails", "POST", 3)
    assert req.get_header("Authorization") == "Bearer re_x"
    assert req.get_header("User-agent") == "jiva-api/1.0"
    assert json.loads(req.data) == {"to": ["a@example.com"]}


def test_request_reports_why_resend_refused(monkeypatch):
    def urlopen(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {},
                                     io.BytesIO(b'{"message": "The example.org domain is not verified."}'))

    monkeypatch.setattr(resend.urllib.request, "urlopen", urlopen)
    with pytest.raises(resend.ResendError, match="403: The example.org domain is not verified") as e:
        REAL_REQUEST({}, api_key="re_x", timeout=3)
    assert e.value.status == 403


@pytest.mark.parametrize("error", [urllib.error.URLError("down"), TimeoutError("slow")])
def test_request_reports_when_resend_is_unreachable(monkeypatch, error):
    def urlopen(req, timeout):
        raise error

    monkeypatch.setattr(resend.urllib.request, "urlopen", urlopen)
    with pytest.raises(resend.ResendError, match="Could not reach Resend"):
        REAL_REQUEST({}, api_key="re_x", timeout=3)


@pytest.mark.django_db
def test_a_failed_email_does_not_break_asking_for_a_code(client, sent, monkeypatch, caplog):
    def down(*args, **kwargs):
        raise resend.ResendError("Could not reach Resend: down")

    monkeypatch.setattr(resend, "request", down)
    # `apps` loggers do propagate, so caplog sees them.
    with caplog.at_level(logging.ERROR, logger="apps"):
        r = client.post("/_allauth/app/v1/auth/code/request", {"email": "nobody@example.com"},
                        content_type="application/json")
    assert r.status_code == 401  # the usual answer: enter the code
    assert "could not be sent" in caplog.text and "nobody@example.com" not in caplog.text


def test_deploy_check_warns_when_email_would_not_be_sent(settings):
    def ids():
        return {w.id for w in run_checks(include_deployment_checks=True)}

    settings.DEBUG = False
    settings.EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
    assert "core.W001" in ids()
    settings.EMAIL_BACKEND, settings.RESEND_API_KEY = BACKEND, ""
    assert "core.W002" in ids()
    settings.RESEND_API_KEY = "re_x"
    assert not {"core.W001", "core.W002"} & ids()
