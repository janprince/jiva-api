"""Bulk SMS sent by the web process itself (apps/messaging/sender.py).

The thread and the database are tested apart: a thread sees only committed
rows, and tests that commit would empty the reused test database."""

import threading

import pytest
from django.utils import timezone

from apps.messaging import sender, services
from apps.messaging.models import SmsBroadcast, SmsRecipient

from .test_sms_broadcasts import people, send  # noqa: F401  (fixture)
from .test_staff import URL, h, staff  # noqa: F401  (fixture)


@pytest.fixture
def started(monkeypatch):
    calls = []
    monkeypatch.setattr(sender, "start", lambda: calls.append(1))
    return calls


@pytest.mark.django_db
def test_send_and_retry_start_sending(client, staff, people, arkesel, started,  # noqa: F811
                                      django_capture_on_commit_callbacks):
    admin = staff("ADMIN")
    with django_capture_on_commit_callbacks(execute=True):
        b = send(client, admin, token="one-press").json()
    assert len(started) == 1
    with django_capture_on_commit_callbacks(execute=True):
        assert send(client, admin, token="one-press").status_code == 200  # a double click
    assert len(started) == 1

    arkesel.mode = "refused"
    assert sender.send_waiting() is False
    assert client.get(f"{URL}/sms/broadcasts/{b['id']}", **h(admin)).json()["status"] == "FAILED"
    arkesel.mode = "ok"
    with django_capture_on_commit_callbacks(execute=True):
        assert client.post(f"{URL}/sms/broadcasts/{b['id']}/retry", **h(admin)).status_code == 200
    assert len(started) == 2
    assert sender.send_waiting() is False
    assert len(arkesel.sent) == 2 and SmsBroadcast.objects.get().status == "DONE"


@pytest.mark.django_db
def test_a_restart_carries_on_and_never_resends(client, staff, people, arkesel):  # noqa: F811
    send(client, staff("ADMIN"))
    # The restart came while one of the two numbers was with Arkesel.
    row = SmsRecipient.objects.filter(status="PENDING").first()
    SmsRecipient.objects.filter(pk=row.pk).update(status="SENDING", claimed_at=timezone.now())
    SmsBroadcast.objects.update(status="SENDING")

    assert sender.send_waiting() is True  # the other one goes out; this one may still be in hand
    assert len(arkesel.sent) == 1 and arkesel.sent[0][0] != row.phone
    SmsRecipient.objects.filter(pk=row.pk).update(claimed_at=timezone.now() - services.STUCK_AFTER * 1.1)
    assert sender.send_waiting() is False
    row.refresh_from_db()
    assert row.status == "FAILED" and len(arkesel.sent) == 1 and SmsBroadcast.objects.get().status == "DONE"


@pytest.mark.django_db
def test_a_server_without_sms_says_so(client, staff, people, settings):  # noqa: F811
    settings.SMS_BACKEND, settings.DEBUG = "apps.messaging.sms.ConsoleSMSBackend", False
    admin = staff("ADMIN")
    b = send(client, admin).json()
    sender.send_waiting()
    after = client.get(f"{URL}/sms/broadcasts/{b['id']}", **h(admin)).json()
    assert after["status"] == "FAILED" and "not set up" in after["error"] and after["counts"]["SENT"] == 0


def test_the_thread_retries_after_trouble_and_picks_up_new_sends(monkeypatch):
    monkeypatch.setattr(sender, "RETRY_SECONDS", 0.01)
    passes, working, carry_on = [], threading.Event(), threading.Event()

    def send_waiting():
        passes.append(threading.current_thread().name)
        if len(passes) == 1:
            raise RuntimeError("the database is away")
        if len(passes) == 2:
            working.set()
            carry_on.wait(5)
        return False

    monkeypatch.setattr(sender, "send_waiting", send_waiting)
    sender.start()
    thread = sender._thread
    assert working.wait(5)
    sender.start()  # pressed while the thread is busy: no second thread, one more pass
    assert sender._thread is thread
    carry_on.set()
    thread.join(5)
    assert passes == ["sms-sender"] * 3 and sender._thread is None


def test_development_does_not_resume_by_itself(settings, started):
    settings.DEBUG = True
    sender.resume()
    assert not started
    settings.DEBUG = False
    sender.resume()
    assert started
