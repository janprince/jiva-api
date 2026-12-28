"""The rest of a person's own account: changing the sign-in email by a code,
the photo, a second phone, the membership card, my activity, data requests,
downloads and certificates."""

import re
from datetime import timedelta

import pytest
from allauth.account.models import EmailAddress
from allauth.usersessions.models import UserSession
from django.core import mail
from django.utils import timezone

from apps.certificates.models import Certificate
from apps.content.models import EventRsvp
from apps.identity.models import Account
from apps.learning.models import LessonProgress
from apps.learning.tests.factories import make_course, make_lesson
from apps.memberships import services as memberships
from apps.memberships.models import Level, Membership, Program
from apps.people.models import ActivityHide, ContactPoint, ProfileChange
from apps.staff.models import AuditLog
from apps.support.models import PrivacyRequest

from .test_signup_and_me import AUTH, sign_up
from .test_staff import URL as STAFF, h, staff  # noqa: F401  (fixtures)

pytestmark = pytest.mark.django_db
JSON = {"content_type": "application/json"}
ME = "/v1/me"


@pytest.fixture
def ama(client, sms_outbox):
    token = sign_up(client, sms_outbox, email="ama@example.com", given_name="Ama", family_name="Mensah")
    account = Account.objects.get(person__contact_points__value="ama@example.com")
    return account, {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def _code(message) -> str:
    return re.search(r"\b(\d{6})\b", message.body).group(1)


# --- Sign-in email ---------------------------------------------------------------------------------


def test_the_sign_in_email_changes_by_a_code_to_the_new_address(client, ama, sms_outbox,
                                                                django_capture_on_commit_callbacks):
    account, auth = ama
    # A second device, signed in by email code.
    r = client.post(f"{AUTH}/code/request", {"email": "ama@example.com"}, **JSON)
    other = client.post(f"{AUTH}/code/confirm", {"code": _code(mail.outbox[-1])}, **JSON,
                        HTTP_X_SESSION_TOKEN=r.json()["meta"]["session_token"])
    assert other.status_code == 200, other.content
    assert UserSession.objects.filter(user=account).count() == 2

    assert client.post(f"{ME}/email/code", {"email": "AMA@example.com"}, **JSON, **auth).json()["detail"][0]["code"] \
        == "nothing_changed"
    sign_up(client, sms_outbox, email="kofi@example.com", given_name="Kofi")
    assert client.post(f"{ME}/email/code", {"email": "kofi@example.com"}, **JSON, **auth).json()["detail"][0][
        "code"] == "email_in_use"

    with django_capture_on_commit_callbacks(execute=True):
        r = client.post(f"{ME}/email/code", {"email": "Ama.New@Example.com"}, **JSON, **auth)
    assert r.status_code == 200 and r.json()["masked_destination"].endswith("@example.com")
    sent = mail.outbox[-1]
    assert sent.to == ["ama.new@example.com"]
    wrong = client.post(f"{ME}/email/confirm", {"email": "ama.new@example.com", "code": "000000"}, **JSON, **auth)
    assert wrong.status_code == 422 and wrong.json()["detail"][0]["code"] == "invalid_code"

    with django_capture_on_commit_callbacks(execute=True):
        r = client.post(f"{ME}/email/confirm", {"email": "ama.new@example.com", "code": _code(sent)}, **JSON, **auth)
    assert r.status_code == 200, r.content
    assert r.json()["email"] == "ama.new@example.com"
    assert list(EmailAddress.objects.filter(user=account).values_list("email", flat=True)) == ["ama.new@example.com"]
    points = {p.value: p.can_sign_in for p in account.person.contact_points.filter(kind=ContactPoint.Kind.EMAIL)}
    assert points == {"ama.new@example.com": True, "ama@example.com": False}
    assert mail.outbox[-1].to == ["ama@example.com"]  # the old address is told
    # This device stays signed in; the other is signed out.
    assert client.get(f"{ME}/profile", **auth).status_code == 200
    assert UserSession.objects.filter(user=account).count() == 1
    assert AuditLog.objects.filter(action="account.email_change", target_id=account.id).exists()
    # The code works once.
    again = client.post(f"{ME}/email/confirm", {"email": "ama.new@example.com", "code": _code(sent)}, **JSON, **auth)
    assert again.status_code == 422


def test_five_wrong_codes_stop_the_code(client, ama):
    _, auth = ama
    client.post(f"{ME}/email/code", {"email": "new@example.com"}, **JSON, **auth)
    for _ in range(5):
        assert client.post(f"{ME}/email/confirm", {"email": "new@example.com", "code": "1"}, **JSON,
                           **auth).status_code == 422
    assert client.post(f"{ME}/email/confirm", {"email": "new@example.com", "code": "1"}, **JSON,
                       **auth).status_code == 429


# --- Photo and second phone ------------------------------------------------------------------------


def test_a_photo_is_uploaded_then_approved_and_can_be_removed(client, ama, staff, storage_calls,
                                                               django_capture_on_commit_callbacks):
    account, auth = ama
    assert client.get(f"{ME}/profile", **auth).json()["photos_enabled"] is True
    up = client.post(f"{ME}/photo/upload", {"content_type": "image/jpeg", "size_bytes": 2000}, **JSON, **auth).json()
    assert up["key"].startswith(f"photos/{account.person_id}/") and "X-Amz-Signature" in up["upload_url"]
    # Someone else's key is refused.
    bad = client.post(f"{ME}/changes", {"changes": {"PHOTO": "photos/other/x.jpg"}}, **JSON, **auth)
    assert bad.status_code == 422 and bad.json()["detail"][0]["code"] == "invalid_photo"
    r = client.post(f"{ME}/changes", {"changes": {"PHOTO": up["key"], "TELEPHONE": "0201234567"}}, **JSON, **auth)
    assert r.status_code == 201, r.content
    assert client.get(f"{ME}/profile", **auth).json()["pending_fields"] == ["PHOTO", "TELEPHONE"]

    secretary = h(staff("SECRETARY"))
    queue = client.get(f"{STAFF}/profile-changes", **secretary).json()["items"][0]
    photo = next(c for c in queue["changes"] if c["field"] == "PHOTO")
    assert photo["after_url"] and photo["before_url"] is None
    with django_capture_on_commit_callbacks(execute=True):
        d = client.post(f"{STAFF}/profile-changes/{queue['id']}/decide",
                        {"decisions": [{"field": "PHOTO", "approve": True}, {"field": "TELEPHONE", "approve": True}]},
                        **JSON, **secretary)
    assert d.status_code == 200, d.content
    p = client.get(f"{ME}/profile", **auth).json()
    assert p["photo_url"] and p["telephone"] == "+233201234567" and p["phone"] == ""

    with django_capture_on_commit_callbacks(execute=True):
        r = client.delete(f"{ME}/photo", **auth)
    assert r.json()["photo_url"] is None
    assert storage_calls and storage_calls[-1][0] == "DELETE" and up["key"] in storage_calls[-1][1]

    # Clearing the second phone removes it.
    client.post(f"{ME}/changes", {"changes": {"TELEPHONE": ""}}, **JSON, **auth)
    req = client.get(f"{STAFF}/profile-changes", **secretary).json()["items"][0]
    client.post(f"{STAFF}/profile-changes/{req['id']}/decide",
                {"decisions": [{"field": "TELEPHONE", "approve": True}]}, **JSON, **secretary)
    assert client.get(f"{ME}/profile", **auth).json()["telephone"] == ""


def test_a_withdrawn_photo_is_deleted(client, ama, storage_calls, django_capture_on_commit_callbacks):
    _, auth = ama
    key = client.post(f"{ME}/photo/upload", {"content_type": "image/png", "size_bytes": 10}, **JSON, **auth).json()["key"]
    req = client.post(f"{ME}/changes", {"changes": {"PHOTO": key}}, **JSON, **auth).json()
    with django_capture_on_commit_callbacks(execute=True):
        client.post(f"{ME}/changes/{req['id']}/withdraw", **auth)
    assert any(m == "DELETE" and key in u for m, u in storage_calls)
    assert ProfileChange.objects.get(field="PHOTO").status == "WITHDRAWN"


# --- Card -------------------------------------------------------------------------------------------


def test_the_card_gets_a_number_once_and_its_code_can_be_checked_and_replaced(client, ama, staff):
    account, auth = ama
    c = client.get(f"{ME}/card", **auth).json()
    assert (c["status"], c["membership_number"], c["qr"]) == ("INACTIVE", None, "")
    memberships.join_foundation(account.person)
    c = client.get(f"{ME}/card", **auth).json()
    assert c["status"] == "ACTIVE" and c["membership_number"].startswith("JCF-M-") and c["is_member"]
    assert client.get(f"{ME}/card", **auth).json()["membership_number"] == c["membership_number"]
    check = client.get(f"/v1/cards/{c['qr']}").json()
    assert (check["status"], check["name"], check["membership_number"]) == ("VALID", "Ama Mensah",
                                                                          c["membership_number"])
    assert "email" not in str(check)
    renewed = client.post(f"{ME}/card/new-code", **auth).json()
    assert renewed["qr"] != c["qr"]
    assert client.get(f"/v1/cards/{c['qr']}").json()["status"] == "REPLACED"
    assert client.get("/v1/cards/made-up").status_code == 404
    admin = h(staff("ADMIN"))
    s = client.get(f"{STAFF}/people/{account.person_id}/card", **admin).json()
    assert s["membership_number"] == c["membership_number"] and s["eligible"]
    assert client.post(f"{STAFF}/people/{account.person_id}/card/new-code", **admin).status_code == 200
    assert client.get(f"/v1/cards/{renewed['qr']}").json()["status"] == "REPLACED"


def test_a_student_card_shows_the_level_and_lessons(client, ama):
    account, auth = ama
    memberships.grant(account.person, Program.INNER_SPACE, source=Membership.Source.OFFICE, level=Level.BEGINNER)
    course = make_course("grounding", min_level=Level.BEGINNER)
    first = make_lesson(course, 1)
    make_lesson(course, 2)
    LessonProgress.objects.create(account=account, lesson=first, completed_at=timezone.now())
    c = client.get(f"{ME}/card", **auth).json()
    assert c["is_student"] and c["student"] == {"level_number": 1, "level_title": "Beginner", "lessons_done": 1,
                                                "lessons_total": 2}


# --- Activity ---------------------------------------------------------------------------------------


def test_my_activity_lists_events_and_finished_lessons_and_hides_lessons(client, ama):
    from apps.content.models import Event

    account, auth = ama
    event = Event.objects.create(slug="retreat", title="Retreat", starts_at=timezone.now() + timedelta(days=3),
                                 status="PUBLISHED")
    EventRsvp.objects.create(event=event, person=account.person, status="GOING")
    lesson = make_lesson(make_course("grounding"), 1)
    progress = LessonProgress.objects.create(account=account, lesson=lesson, completed_at=timezone.now())
    body = client.get(f"{ME}/activity", **auth).json()
    assert [(i["source"], i["kind"], i["title"]) for i in body["results"]] == [
        ("learning", "learning", "Lesson 1"), ("event", "event", "Retreat")]
    assert body["next_before"] is None
    assert client.get(f"{ME}/activity", {"kind": "event"}, **auth).json()["results"][0]["route"] == \
        f"/activities/{event.id}"
    one = client.get(f"{ME}/activity/learning/{progress.id}", **auth)
    assert one.status_code == 200 and one.json()["hideable"]
    assert client.post(f"{ME}/activity/event/{body['results'][1]['id'].split(':')[1]}/hide",
                       **auth).status_code == 403
    assert client.post(f"{ME}/activity/learning/{progress.id}/hide", **auth).status_code == 204
    assert ActivityHide.objects.count() == 1
    assert [i["source"] for i in client.get(f"{ME}/activity", **auth).json()["results"]] == ["event"]
    assert client.get(f"{ME}/activity/learning/{progress.id}", **auth).status_code == 404
    assert client.delete(f"{ME}/activity/learning/{progress.id}/hide", **auth).status_code == 204
    assert len(client.get(f"{ME}/activity", **auth).json()["results"]) == 2


# --- Data requests ------------------------------------------------------------------------------------


def test_an_export_is_asked_once_and_emailed_by_the_office(client, ama, staff, django_capture_on_commit_callbacks):
    account, auth = ama
    first = client.post(f"{ME}/privacy/data-export", **auth)
    assert first.status_code == 201 and first.json()["status"] == "PENDING"
    assert client.post(f"{ME}/privacy/data-export", **auth).status_code == 200
    assert client.get(f"{ME}/privacy", **auth).json()["data_export"]["id"] == first.json()["id"]

    assert client.get(f"{STAFF}/privacy-requests", **h(staff("CENTRE_LEADER", centre=None))).status_code == 403
    secretary = h(staff("SECRETARY"))
    queue = client.get(f"{STAFF}/privacy-requests", **secretary).json()
    assert queue["total"] == 1
    with django_capture_on_commit_callbacks(execute=True):
        r = client.post(f"{STAFF}/privacy-requests/{first.json()['id']}/complete", {}, **JSON, **secretary)
    assert r.status_code == 200 and r.json()["status"] == "COMPLETED"
    sent = mail.outbox[-1]
    assert sent.to == ["ama@example.com"]
    name, content, mimetype = sent.attachments[0]
    assert mimetype == "application/json" and '"given_name": "Ama"' in content
    assert AuditLog.objects.filter(action="privacy_request.complete").exists()


def test_a_deletion_can_be_cancelled_in_its_grace_period_then_closes_the_account(
        client, ama, staff, django_capture_on_commit_callbacks):
    account, auth = ama
    assert client.post(f"{ME}/privacy/account-deletion", {"confirm": False}, **JSON, **auth).json()["detail"][0][
        "code"] == "confirm_required"
    r = client.post(f"{ME}/privacy/account-deletion", {"confirm": True, "reason": "Moving on"}, **JSON, **auth)
    assert r.status_code == 201 and r.json()["grace_ends_at"]
    assert client.post(f"{ME}/privacy/account-deletion/cancel", **auth).json()["status"] == "CANCELLED"
    assert client.post(f"{ME}/privacy/account-deletion/cancel", **auth).status_code == 404

    r = client.post(f"{ME}/privacy/account-deletion", {"confirm": True}, **JSON, **auth).json()
    admin = h(staff("ADMIN"))
    early = client.post(f"{STAFF}/privacy-requests/{r['id']}/start", **admin)
    assert early.status_code == 409
    PrivacyRequest.objects.filter(id=r["id"]).update(created_at=timezone.now() - timedelta(days=8))
    assert client.post(f"{STAFF}/privacy-requests/{r['id']}/start", **admin).json()["status"] == "IN_PROGRESS"
    assert client.post(f"{ME}/privacy/account-deletion/cancel", **auth).status_code == 409
    with django_capture_on_commit_callbacks(execute=True):
        done = client.post(f"{STAFF}/privacy-requests/{r['id']}/complete", {}, **JSON, **admin)
    assert done.json()["status"] == "COMPLETED"
    account.refresh_from_db()
    assert not account.is_active and not EmailAddress.objects.filter(user=account).exists()
    assert client.get(f"{ME}/profile", **auth).status_code == 401
    assert mail.outbox[-1].to == ["ama@example.com"]
    assert account.person.contact_points.filter(value="ama@example.com", can_sign_in=False).exists()


# --- Downloads --------------------------------------------------------------------------------------


def test_downloads_check_answers_teachings_it_knows(client, ama):
    from apps.content.models import Visibility
    from apps.content.tests.factories import make_item

    _, auth = ama
    open_item = make_item("breath")
    locked = make_item("deeper", visibility=Visibility.PROGRAM_MEMBERS)
    body = client.post(f"{ME}/downloads/check", {"teachings": [str(open_item.id), str(locked.id), "12", "x"]},
                       **JSON, **auth).json()
    assert body["teachings"] == [str(open_item.id)] and body["checked"] == ["teachings"] and body["expires_in_days"] == 28


# --- Certificates -------------------------------------------------------------------------------------


def test_finishing_a_course_gives_a_certificate_with_a_pdf_and_a_public_check(client, ama, staff):
    account, auth = ama
    course = make_course("grounding")
    lessons = [make_lesson(course, n) for n in (1, 2)]
    LessonProgress.objects.create(account=account, lesson=lessons[0], completed_at=timezone.now())
    assert client.get(f"{ME}/certificates", **auth).json()["results"] == []
    LessonProgress.objects.create(account=account, lesson=lessons[1], completed_at=timezone.now())
    body = client.get(f"{ME}/certificates", **auth).json()
    [cert] = body["results"]
    assert cert["code"] == f"JCF-C-{timezone.now().year}-0001" and cert["kind"] == "COURSE"
    assert (cert["title"], cert["holder_name"], cert["status"]) == ("Grounding", "Ama Mensah", "VALID")
    assert len(client.get(f"{ME}/certificates", **auth).json()["results"]) == 1  # never twice

    pdf = client.get(f"{ME}/certificates/{cert['code'].lower()}/pdf", **auth)
    assert pdf.status_code == 200 and pdf["Content-Type"] == "application/pdf"
    assert pdf.content.startswith(b"%PDF-1.4") and b"Ama Mensah" in pdf.content and pdf.content.endswith(b"%%EOF\n")

    public = client.get(f"/v1/certificates/verify/{cert['code']}").json()
    assert public == {"code": cert["code"], "status": "VALID", "holder_name": "Ama Mensah", "title": "Grounding",
                      "context_title": "", "issued_at": public["issued_at"]}
    assert client.get("/v1/certificates/verify/JCF-C-2020-9999").status_code == 404

    other = sign_up(client, None, email="kofi@example.com", given_name="Kofi")
    assert client.get(f"{ME}/certificates/{cert['code']}", HTTP_AUTHORIZATION=f"Bearer {other}").status_code == 404

    admin = h(staff("ADMIN"))
    cid = Certificate.objects.get().id
    assert client.post(f"{STAFF}/certificates/{cid}/revoke", {"reason": "Issued in error"}, **JSON,
                       **admin).status_code == 200
    assert client.get(f"/v1/certificates/verify/{cert['code']}").json()["status"] == "REVOKED"
    assert client.get(f"{ME}/certificates/{cert['code']}/pdf", **auth).status_code == 410
    assert client.post(f"{STAFF}/certificates/{cid}/restore", **admin).status_code == 200

    level = client.post(f"{STAFF}/certificates", {"person_id": str(account.person_id), "level": "BEGINNER"}, **JSON,
                        **admin)
    assert level.status_code == 201 and level.json()["title"] == "Level 1 · Beginner"
    assert client.post(f"{STAFF}/certificates", {"person_id": str(account.person_id), "level": "BEGINNER"}, **JSON,
                       **admin).status_code == 409
    assert client.get(f"{STAFF}/certificates", **admin).json()["total"] == 2
