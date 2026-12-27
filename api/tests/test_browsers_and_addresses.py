"""Calls from our websites' pages (CORS), and whose address a form limit counts."""

import pytest

from apps.staff.models import AuditLog

from .test_staff import URL, h, staff  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db
JSON = {"content_type": "application/json"}
SITE = "https://www.jancosmicfoundation.org"


def preflight(client, path, origin=SITE, headers="content-type"):
    return client.options(path, HTTP_ORIGIN=origin, HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
                          HTTP_ACCESS_CONTROL_REQUEST_HEADERS=headers)


def test_our_websites_may_post_forms_from_the_browser(client, settings):
    settings.CORS_ALLOWED_ORIGINS = [SITE]
    r = preflight(client, "/v1/messages")
    assert r["Access-Control-Allow-Origin"] == SITE
    assert "authorization" not in r["Access-Control-Allow-Headers"]
    assert "Access-Control-Allow-Credentials" not in r
    # A refusal can be read by the page too, so it can say what to correct.
    refused = client.post("/v1/messages", {"name": "A"}, **JSON, HTTP_ORIGIN=SITE)
    assert refused.status_code == 422 and refused["Access-Control-Allow-Origin"] == SITE


def test_other_sites_and_private_endpoints_are_not_opened(client, settings):
    settings.CORS_ALLOWED_ORIGINS = [SITE]
    assert "Access-Control-Allow-Origin" not in preflight(client, "/v1/messages", origin="https://evil.example")
    for path in (f"{URL}/me", "/v1/me", "/v1/me/onboarding", "/v1/auth/sign-in-link", "/_allauth/app/v1/auth/session"):
        assert "Access-Control-Allow-Origin" not in preflight(client, path), path
    settings.CORS_ALLOWED_ORIGINS = []
    assert "Access-Control-Allow-Origin" not in preflight(client, "/v1/messages")


def send(client, n, **headers):
    return client.post("/v1/messages", {"name": "Ama", "email": f"a{n}@example.com", "message": "I would like to visit."},
                       **JSON, **headers).status_code


def test_behind_the_load_balancer_each_visitor_has_their_own_limit(client, settings):
    settings.TRUSTED_CLIENT_IP_HEADER = "X-Real-IP"
    assert [send(client, n, HTTP_X_REAL_IP="203.0.113.7") for n in range(11)] == [201] * 10 + [429]
    assert send(client, 20, HTTP_X_REAL_IP="203.0.113.8") == 201


def test_the_header_is_ignored_until_it_is_trusted(client):
    answers = [send(client, n, HTTP_X_REAL_IP=f"203.0.113.{n}", HTTP_X_FORWARDED_FOR=f"198.51.100.{n}") for n in range(11)]
    assert answers == [201] * 10 + [429]


def test_a_header_that_is_not_one_address_falls_back_to_the_connection(client, settings):
    settings.TRUSTED_CLIENT_IP_HEADER = "X-Real-IP"
    answers = [send(client, n, HTTP_X_REAL_IP=f"203.0.113.{n}, 198.51.100.1") for n in range(11)]
    assert answers == [201] * 10 + [429]


def test_the_audit_log_keeps_the_visitors_address(client, staff, settings):
    settings.TRUSTED_CLIENT_IP_HEADER = "X-Real-IP"
    from apps.office.models import Request

    req = Request.objects.create(kind="CONTACT", name="A", email="a@example.com", details={"site": "FOUNDATION"})
    r = client.post(f"{URL}/inbox/{req.id}/review", HTTP_X_REAL_IP="2001:db8::7", **h(staff("SECRETARY")))
    assert r.status_code == 200
    assert AuditLog.objects.get(action="request.review").ip == "2001:db8::7"
