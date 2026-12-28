"""Help for the app (contacts, FAQ, problem reports), its start-up check
and legal documents, and the office's side of each."""

from datetime import time, timedelta

import pytest
from django.core import mail
from django.utils import timezone

from apps.community.models import Centre
from apps.identity.models import Account
from apps.memberships import services as memberships
from apps.staff.models import AuditLog
from apps.support.models import FaqEntry, LegalDocument, ProblemReport

from .test_signup_and_me import sign_up
from .test_staff import URL as STAFF, h, in_centre, staff  # noqa: F401  (fixtures)

pytestmark = pytest.mark.django_db
JSON = {"content_type": "application/json"}


@pytest.fixture
def ama(client, sms_outbox):
    token = sign_up(client, sms_outbox, email="ama@example.com", given_name="Ama", family_name="Mensah")
    return Account.objects.get(person__contact_points__value="ama@example.com"), {
        "HTTP_AUTHORIZATION": f"Bearer {token}"}


def test_support_shows_what_the_office_set_and_my_centre(client, ama, staff):
    account, auth = ama
    editor = h(staff("MEDIA_OPERATIONS"))
    r = client.patch(f"{STAFF}/support-settings", {"whatsapp": "+233201234567", "office_days": "1,2,3",
                                                   "social": [{"name": "YouTube", "url": "https://yt.example"}]},
                     **JSON, **editor)
    assert r.status_code == 200, r.content
    bad = client.patch(f"{STAFF}/support-settings", {"office_closes": "08:00"}, **JSON, **editor)
    assert bad.status_code == 422
    assert AuditLog.objects.filter(action="support_settings.update").count() == 1

    guest = client.get("/v1/support").json()
    assert guest["channels"] == {"whatsapp": "+233201234567", "email": "", "phone": ""}
    assert (guest["office_days"], guest["office_opens"], guest["centre"]) == ([1, 2, 3], "09:00", None)
    assert guest["about"]["social"] == [{"name": "YouTube", "url": "https://yt.example"}]
    centre = Centre.objects.create(name="Accra", slug="accra", contact_phone="+233302000000")
    in_centre(account.person, centre)
    assert client.get("/v1/support", **auth).json()["centre"]["name"] == "Accra"
    # A stale token still reads it, as a guest.
    assert client.get("/v1/support", HTTP_AUTHORIZATION="Bearer nonsense").json()["centre"] is None


def test_the_faq_is_in_my_language_else_english_and_counts_helpful(client, staff):
    editor = h(staff("MEDIA_OPERATIONS"))
    r = client.post(f"{STAFF}/faq-entries", {"category": "ACCOUNT", "question": "How do I sign in?",
                                              "answer": "With a code.", "status": "PUBLISHED"}, **JSON, **editor)
    assert r.status_code == 201, r.content
    FaqEntry.objects.create(category="APP", question="Draft?", answer="-", status="DRAFT")
    FaqEntry.objects.create(category="APP", question="Offline?", answer="Download.", status="PUBLISHED")
    body = client.get("/v1/support/faq", HTTP_ACCEPT_LANGUAGE="fr-FR").json()
    assert (body["language"], body["fallback"]) == ("en", True)
    assert [e["question"] for e in body["results"]] == ["How do I sign in?", "Offline?"]
    assert [e["question"] for e in client.get("/v1/support/faq", {"q": "offline"}).json()["results"]] == ["Offline?"]
    assert [e["category"] for e in client.get("/v1/support/faq", {"category": "account"}).json()["results"]] == [
        "ACCOUNT"]
    entry = r.json()["id"]
    assert client.post(f"/v1/support/faq/{entry}/helpful", {"helpful": True}, **JSON).status_code == 204
    assert FaqEntry.objects.get(id=entry).helpful_yes == 1


def test_problems_are_reported_by_anyone_and_answered_by_the_office(client, ama, staff,
                                                                    django_capture_on_commit_callbacks):
    account, auth = ama
    guest = client.post("/v1/support/problems", {"category": "BROKEN", "details": "It froze",
                                                 "app_version": "1.0.0"}, **JSON)
    assert guest.status_code == 201 and guest.json()["reference"].startswith("JCF-PR-")
    assert ProblemReport.objects.get(id=guest.json()["id"]).app_version == ""  # not asked to include it
    assert client.post("/v1/support/problems", {"category": "NOPE", "details": ""}, **JSON).json()["detail"] == [
        {"field": "category", "message": "Choose one of the listed options.", "code": "invalid_category"},
        {"field": "details", "message": "Tell us what happened.", "code": "details_required"}]
    # Guests cannot attach a screenshot.
    assert client.post("/v1/support/problems/screenshot", {"content_type": "image/jpeg", "size_bytes": 9},
                       **JSON).status_code == 401
    up = client.post("/v1/support/problems/screenshot", {"content_type": "image/jpeg", "size_bytes": 9}, **JSON,
                     **auth).json()
    mine = client.post("/v1/support/problems", {"category": "payment", "details": "Charged twice",
                                                "include_context": True, "platform": "android",
                                                "screenshot_key": up["key"]}, **JSON, **auth)
    assert mine.status_code == 201, mine.content
    assert [r["reference"] for r in client.get("/v1/support/problems", **auth).json()] == [mine.json()["reference"]]

    assert client.get(f"{STAFF}/problem-reports", **h(staff("MEDIA_OPERATIONS"))).status_code == 403
    secretary = h(staff("SECRETARY"))
    assert client.get(f"{STAFF}/problem-reports", **secretary).json()["total"] == 2
    one = client.get(f"{STAFF}/problem-reports/{mine.json()['id']}", **secretary).json()
    assert one["platform"] == "android" and one["screenshot_url"] and one["person"]["name"] == "Ama Mensah"
    with django_capture_on_commit_callbacks(execute=True):
        r = client.post(f"{STAFF}/problem-reports/{mine.json()['id']}/answer",
                        {"reply": "Refunded.", "status": "RESOLVED"}, **JSON, **secretary)
    assert r.json()["status"] == "RESOLVED" and r.json()["replied_by"]
    assert mail.outbox[-1].to == ["ama@example.com"] and "Refunded." in mail.outbox[-1].body
    assert client.get("/v1/support/problems", **auth).json()[0]["reply"] == "Refunded."
    assert AuditLog.objects.filter(action="problem_report.answer").exists()


def test_bootstrap_reports_version_maintenance_and_session(client, ama, settings):
    account, auth = ama
    settings.APP_MINIMUM_VERSION = "1.2.0"
    body = client.get("/v1/app/bootstrap", HTTP_X_APP_VERSION="1.1.9+40", HTTP_X_PLATFORM="android").json()
    assert body["version"]["update_required"] and body["version"]["store_url"]
    assert body["session"] == {"authenticated": False, "user_type": "guest"}
    assert not client.get("/v1/app/bootstrap", HTTP_X_APP_VERSION="1.2.0").json()["version"]["update_required"]
    assert client.get("/v1/app/bootstrap", **auth).json()["session"] == {"authenticated": True,
                                                                          "user_type": "contact"}
    memberships.join_foundation(account.person)
    assert client.get("/v1/app/bootstrap", **auth).json()["session"]["user_type"] == "member"
    stale = client.get("/v1/app/bootstrap", HTTP_AUTHORIZATION="Bearer stale")
    assert stale.status_code == 200 and stale.json()["session"]["authenticated"] is False
    settings.APP_MAINTENANCE, settings.APP_MAINTENANCE_UNTIL = True, "2027-01-01T14:30:00"
    m = client.get("/v1/app/bootstrap").json()["maintenance"]
    assert m["enabled"] and m["expected_back"].startswith("2027-01-01T14:30:00")


def test_legal_documents_show_the_published_version_in_force(client, staff):
    assert client.get("/v1/app/legal/terms").status_code == 404
    editor = h(staff("MEDIA_OPERATIONS"))
    now = timezone.now()
    r = client.post(f"{STAFF}/legal-documents", {"kind": "TERMS", "version": "2026-12", "title": "Terms of Use",
                                                  "body": "# Terms", "effective_from": (now - timedelta(days=1))
                                                  .isoformat(), "status": "PUBLISHED"}, **JSON, **editor)
    assert r.status_code == 201, r.content
    LegalDocument.objects.create(kind="TERMS", version="2027-01", title="Later", body="-",
                                 effective_from=now + timedelta(days=5), status="PUBLISHED")
    doc = client.get("/v1/app/legal/terms", HTTP_ACCEPT_LANGUAGE="tw").json()
    assert (doc["kind"], doc["version"], doc["language_fallback"], doc["body"]) == ("terms", "2026-12", True,
                                                                                    "# Terms")
    assert client.get("/v1/app/legal/privacy").status_code == 404
    assert client.get("/v1/app/legal/cookies").status_code == 404


def test_support_settings_default_hours():
    from apps.support.models import SupportSettings

    cfg = SupportSettings.load()
    assert (cfg.office_opens, cfg.office_closes, cfg.weekdays()) == (time(9), time(17), [1, 2, 3, 4, 5])
