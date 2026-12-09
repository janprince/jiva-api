"""Bulk SMS from the back office, sent through a stand-in for Arkesel."""

from datetime import timedelta

import pytest
from django.core.management import call_command
from django.utils import timezone

from apps.memberships import services as memberships
from apps.messaging import services
from apps.messaging.models import SmsBroadcast, SmsRecipient
from apps.people.models import ContactPoint, Person
from apps.staff.models import AuditLog

from .test_staff import URL, h, staff  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db
JSON = {"content_type": "application/json"}
_tokens = iter(f"token-{n:04d}" for n in range(10_000))


def person(name, *phones, program=None):
    p = Person.objects.create(given_name=name)
    for i, phone in enumerate(phones):
        ContactPoint.objects.create(person=p, kind="PHONE", value=phone, is_primary=i == 0)
    if program:
        memberships.grant(p, program, source="OFFICE", note="test")
    return p


@pytest.fixture
def people():
    return [
        person("Ama", "+233244000001", "+233244000009", program="FOUNDATION"),
        person("Kofi", "+233244000002", program="FOUNDATION"),
        person("Esi", "+447400123456", program="FOUNDATION"),  # outside Ghana
        person("Yaw", program="FOUNDATION"),  # no phone
        person("Abena", "+233244000005"),  # not a member
    ]


def send(client, headers, message="Service is at 9am on Sunday.", audience=None, token=None):
    body = {"message": message, "audience": audience or {"people": {"program": "FOUNDATION"}},
            "client_token": token or next(_tokens)}
    return client.post(f"{URL}/sms/broadcasts", body, **JSON, **h(headers))


def test_only_admins_and_administrators_send(client, staff, people):
    for role in ("SECRETARY", "MEDIA_OPERATIONS"):
        assert send(client, staff(role)).status_code == 403
    assert send(client, staff("ADMINISTRATOR")).status_code == 201


def test_preview_counts_without_writing(client, staff, people):
    body = {"message": "Hello", "audience": {"people": {"program": "FOUNDATION"},
                                             "numbers": ["0244000002", "not a number", "+233 20 123 4567"]}}
    r = client.post(f"{URL}/sms/preview", body, **JSON, **h(staff("ADMIN")))
    assert r.status_code == 200, r.content
    assert r.json() == {"recipients": 3, "outside_ghana": 1, "skipped_no_phone": 1, "skipped_invalid": 1,
                        "skipped_duplicate": 1, "encoding": "GSM-7", "segments": 1, "characters": 5,
                        "total_parts": 3}
    assert not SmsBroadcast.objects.exists()


def test_a_broadcast_is_sent_by_the_worker(client, staff, people, arkesel):
    admin = staff("ADMIN")
    r = send(client, admin)
    assert r.status_code == 201, r.content
    b = r.json()
    assert b["status"] == "QUEUED" and b["counts"]["PENDING"] == 2 and b["counts"]["SKIPPED"] == 1
    assert b["skipped_no_phone"] == 1

    call_command("sms_worker", batch=1)
    assert sorted(arkesel.sent) == [("+233244000001", "Service is at 9am on Sunday."),
                                    ("+233244000002", "Service is at 9am on Sunday.")]
    assert all(c["body"]["sender"] == "JCF" for c in arkesel.calls)
    done = client.get(f"{URL}/sms/broadcasts/{b['id']}", **h(admin)).json()
    assert done["status"] == "DONE" and done["counts"]["SENT"] == 2 and done["finished_at"]
    rows = client.get(f"{URL}/sms/broadcasts/{b['id']}/recipients?status=SENT", **h(admin)).json()
    assert {r["provider_ref"] for r in rows["items"]} == {"ark-1", "ark-2"}
    assert AuditLog.objects.filter(action="sms_broadcast.create").count() == 1

    call_command("sms_worker")  # nothing left: nothing more is sent
    assert len(arkesel.sent) == 2


def test_the_same_client_token_never_sends_twice(client, staff, people):
    admin = staff("ADMIN")
    first = send(client, admin, token="double-click")
    second = send(client, admin, token="double-click")
    assert (first.status_code, second.status_code) == (201, 200)
    assert first.json()["id"] == second.json()["id"] and SmsBroadcast.objects.count() == 1


def test_a_refusal_stops_the_send_and_retry_resumes_it(client, staff, people, arkesel):
    admin = staff("ADMIN")
    b = send(client, admin).json()
    arkesel.mode = "refused"  # e.g. no credit left
    call_command("sms_worker")
    stopped = client.get(f"{URL}/sms/broadcasts/{b['id']}", **h(admin)).json()
    assert stopped["status"] == "FAILED" and "Insufficient balance" in stopped["error"]
    assert stopped["counts"]["PENDING"] == 2 and arkesel.sent == []

    arkesel.mode = "ok"
    assert client.post(f"{URL}/sms/broadcasts/{b['id']}/retry", **h(admin)).json()["status"] == "QUEUED"
    call_command("sms_worker")
    assert len(arkesel.sent) == 2


def test_a_timeout_is_never_resent_without_staff(client, staff, people, arkesel):
    admin = staff("ADMIN")
    b = send(client, admin).json()
    arkesel.mode = "down"
    call_command("sms_worker")
    after = client.get(f"{URL}/sms/broadcasts/{b['id']}", **h(admin)).json()
    assert after["status"] == "DONE" and after["counts"]["FAILED"] == 2
    failed = client.get(f"{URL}/sms/broadcasts/{b['id']}/recipients?status=FAILED", **h(admin)).json()["items"]
    assert all("may have been delivered" in r["error"] for r in failed)
    calls = len(arkesel.calls)
    call_command("sms_worker")
    assert len(arkesel.calls) == calls


def test_a_crash_mid_send_is_swept_to_failed_not_resent(staff, people, arkesel):
    broadcast, _ = services.create_broadcast(
        message="Hi", audience=services.build_audience(Person.objects.all()), audience_spec={},
        created_by=staff("ADMIN")["account"], client_token="crash-test")
    SmsBroadcast.objects.update(status="SENDING")
    SmsRecipient.objects.filter(status="PENDING").update(status="SENDING",
                                                         claimed_at=timezone.now() - timedelta(minutes=11))
    call_command("sms_worker")
    assert arkesel.sent == []
    assert set(broadcast.recipients.exclude(status="SKIPPED").values_list("status", flat=True)) == {"FAILED"}
    assert SmsBroadcast.objects.get().status == "DONE"


def test_cancel_stops_what_is_not_yet_sent(client, staff, people, arkesel):
    admin = staff("ADMIN")
    b = send(client, admin).json()
    r = client.post(f"{URL}/sms/broadcasts/{b['id']}/cancel", **h(admin)).json()
    assert r["status"] == "CANCELLED" and r["counts"]["CANCELLED"] == 2
    call_command("sms_worker")
    assert arkesel.sent == []
    assert client.post(f"{URL}/sms/broadcasts/{b['id']}/cancel", **h(admin)).status_code == 409


def test_messages_are_checked(client, staff, people):
    admin = staff("ADMIN")
    assert send(client, admin, message="   ").status_code == 422
    assert send(client, admin, message="a" * 1000).status_code == 422  # 7 parts
    assert send(client, admin, audience={"person_ids": []}).status_code == 422
    assert send(client, admin, audience={"numbers": ["nonsense"]}).status_code == 422
    assert not SmsBroadcast.objects.exists()


def test_numbers_and_chosen_people(client, staff, people, arkesel):
    admin = staff("ADMIN")
    audience = {"person_ids": [str(people[4].id)], "numbers": ["020 123 4567"]}
    b = send(client, admin, audience=audience).json()
    assert b["counts"]["PENDING"] == 2
    call_command("sms_worker")
    assert sorted(n for n, _ in arkesel.sent) == ["+233201234567", "+233244000005"]
