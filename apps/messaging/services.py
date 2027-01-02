"""
Bulk SMS rules. The staff API creates broadcasts; `sender`
(or `manage.py sms_worker`, by hand) sends them through `send_broadcast`.

Sending never texts a number twice by accident:
- rows are claimed only from PENDING (locked, skip_locked, committed before
  Arkesel is called), so two workers never share a row;
- when Arkesel answers "no" (bad key, no credit), nothing was sent: the batch
  goes back to PENDING and the broadcast stops as FAILED until staff retry;
- when Arkesel cannot be heard from (timeout), the batch may have gone out:
  it is marked FAILED and resent only if staff retry;
- rows left SENDING by a crash are swept to FAILED the same way.
"""

import logging
from dataclasses import dataclass, field
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count
from django.utils import timezone

from apps.identity.models import Account
from apps.people.models import ContactPoint
from apps.people.normalize import normalize_phone

from . import sms
from .models import BroadcastStatus, RecipientStatus, SmsBroadcast, SmsRecipient

log = logging.getLogger(__name__)

MAX_SEGMENTS = 6
MAX_RECIPIENTS = 20_000
STUCK_AFTER = timedelta(minutes=10)
MAY_HAVE_GONE = "Interrupted while with Arkesel; it may have been delivered."


class BroadcastRefused(Exception):
    pass


@dataclass
class Audience:
    """Who a message would go to, by phone number."""

    numbers: dict[str, object] = field(default_factory=dict)  # E.164 -> person id or None
    no_phone: int = 0
    invalid: int = 0
    duplicate: int = 0

    @property
    def outside_ghana(self) -> int:
        return sum(1 for n in self.numbers if not sms.is_ghana(n))

    def add(self, number: str, person_id=None) -> None:
        if number in self.numbers:
            self.duplicate += 1
        else:
            self.numbers[number] = person_id


def build_audience(people=None, numbers: list[str] = ()) -> Audience:
    """Each person's best phone (primary, then verified, then oldest), then
    pasted numbers; each number once."""
    audience = Audience()
    if people is not None:
        ids = list(people.values_list("id", flat=True).distinct())
        best: dict = {}
        points = (ContactPoint.objects.filter(person_id__in=ids, kind=ContactPoint.Kind.PHONE)
                  .order_by("person_id", "-is_primary", "verified_at", "created_at")
                  .values_list("person_id", "value", "is_primary", "verified_at"))
        for person_id, value, *_ in points:
            best.setdefault(person_id, value)
        audience.no_phone = len(ids) - len(best)
        for person_id, value in best.items():
            audience.add(value, person_id)
    for raw in numbers:
        try:
            audience.add(normalize_phone(str(raw)))
        except ValidationError:
            audience.invalid += 1
    return audience


def check_message(message: str) -> tuple[str, int]:
    message = message.strip()
    if not message:
        raise BroadcastRefused("Write a message.")
    encoding, segments = sms.segments(message)
    if segments > MAX_SEGMENTS:
        raise BroadcastRefused(f"This message needs {segments} SMS parts; keep it to {MAX_SEGMENTS}.")
    return encoding, segments


@transaction.atomic
def create_broadcast(*, message: str, audience: Audience, audience_spec: dict, created_by: Account,
                     client_token: str) -> tuple[SmsBroadcast, bool]:
    """(broadcast, created). The same client_token from the same person gives
    back the first broadcast instead of sending again."""
    existing = SmsBroadcast.objects.filter(created_by=created_by, client_token=client_token).first()
    if existing:
        return existing, False
    encoding, segments = check_message(message)
    if not audience.numbers:
        raise BroadcastRefused("Nobody to send to: no one chosen has a phone number.")
    if len(audience.numbers) > MAX_RECIPIENTS:
        raise BroadcastRefused(f"At most {MAX_RECIPIENTS:,} numbers per message.")
    broadcast = SmsBroadcast.objects.create(
        message=message.strip(), sender_id=settings.ARKESEL_SENDER_ID, audience=audience_spec, encoding=encoding,
        segments=segments, created_by=created_by, client_token=client_token, skipped_no_phone=audience.no_phone,
        skipped_invalid=audience.invalid, skipped_duplicate=audience.duplicate,
    )
    SmsRecipient.objects.bulk_create(
        [SmsRecipient(broadcast=broadcast, person_id=person_id, phone=number,
                      status=RecipientStatus.PENDING if sms.is_ghana(number) else RecipientStatus.SKIPPED,
                      error="" if sms.is_ghana(number) else "Arkesel delivers only to Ghana numbers.")
         for number, person_id in audience.numbers.items()],
        batch_size=1000,
    )
    return broadcast, True


def counts(broadcast: SmsBroadcast) -> dict[str, int]:
    rows = broadcast.recipients.values("status").annotate(n=Count("id"))
    found = {r["status"]: r["n"] for r in rows}
    return {s.value: found.get(s.value, 0) for s in RecipientStatus}


# --- Sending ------------------------------------------------------------------------------


def _claim(broadcast_id, batch: int) -> list[SmsRecipient]:
    with transaction.atomic():
        rows = list(SmsRecipient.objects.select_for_update(skip_locked=True)
                    .filter(broadcast_id=broadcast_id, status=RecipientStatus.PENDING).order_by("id")[:batch])
        now = timezone.now()
        for r in rows:
            r.status, r.claimed_at, r.attempts = RecipientStatus.SENDING, now, r.attempts + 1
        SmsRecipient.objects.bulk_update(rows, ["status", "claimed_at", "attempts"])
        return rows


def _finish_if_done(broadcast_id) -> None:
    with transaction.atomic():
        b = SmsBroadcast.objects.select_for_update().get(pk=broadcast_id)
        if b.status != BroadcastStatus.SENDING:
            return
        busy = b.recipients.filter(status__in=[RecipientStatus.PENDING, RecipientStatus.SENDING]).exists()
        if not busy:
            b.status, b.finished_at = BroadcastStatus.DONE, timezone.now()
            b.save(update_fields=["status", "finished_at", "updated_at"])


def send_broadcast(broadcast_id, *, batch: int = 100) -> int:
    """Send what is waiting, batch by batch, until done, cancelled or refused.
    Returns how many were sent in this call."""
    with transaction.atomic():
        b = SmsBroadcast.objects.select_for_update().get(pk=broadcast_id)
        if b.status not in (BroadcastStatus.QUEUED, BroadcastStatus.SENDING):
            return 0
        if b.status == BroadcastStatus.QUEUED:
            b.status, b.started_at = BroadcastStatus.SENDING, b.started_at or timezone.now()
            b.save(update_fields=["status", "started_at", "updated_at"])
    backend = sms.backend()
    sent = 0
    while True:
        status = SmsBroadcast.objects.filter(pk=broadcast_id).values_list("status", flat=True).first()
        if status != BroadcastStatus.SENDING:
            break  # cancelled meanwhile
        rows = _claim(broadcast_id, batch)
        if not rows:
            break
        try:
            refs = backend.send_many([r.phone for r in rows], b.message)
        except sms.SMSNotSent as exc:
            if _not_sent(b, rows, exc):
                continue  # this batch is marked failed; the next may go through
            return sent
        now = timezone.now()
        for r in rows:
            r.status, r.sent_at, r.provider_ref, r.error = RecipientStatus.SENT, now, refs.get(r.phone, "")[:100], ""
        SmsRecipient.objects.bulk_update(rows, ["status", "sent_at", "provider_ref", "error", "updated_at"])
        sent += len(rows)
    _finish_if_done(broadcast_id)
    return sent


def _not_sent(b: SmsBroadcast, rows: list[SmsRecipient], exc: "sms.SMSNotSent") -> bool:
    """Record a batch Arkesel did not take. True to carry on with the next
    batch (no answer heard), False when the broadcast is stopped (refused)."""
    with transaction.atomic():
        ids = [r.pk for r in rows]
        if exc.uncertain:
            SmsRecipient.objects.filter(pk__in=ids).update(status=RecipientStatus.FAILED, error=MAY_HAVE_GONE,
                                                           updated_at=timezone.now())
            log.warning("SMS broadcast %s: a batch of %d may not have been sent: %s", b.pk, len(rows), exc)
            return True
        SmsRecipient.objects.filter(pk__in=ids).update(status=RecipientStatus.PENDING, claimed_at=None,
                                                       updated_at=timezone.now())
        SmsBroadcast.objects.filter(pk=b.pk, status=BroadcastStatus.SENDING).update(
            status=BroadcastStatus.FAILED, error=str(exc)[:1000], finished_at=timezone.now(), updated_at=timezone.now())
        log.error("SMS broadcast %s stopped: Arkesel refused: %s", b.pk, exc)
        return False


def sweep_stuck(now=None) -> int:
    """Rows left SENDING by a crash: FAILED, never resent on their own."""
    now = now or timezone.now()
    return SmsRecipient.objects.filter(status=RecipientStatus.SENDING, claimed_at__lt=now - STUCK_AFTER).update(
        status=RecipientStatus.FAILED, error=MAY_HAVE_GONE, updated_at=now)


def waiting_broadcasts():
    return SmsBroadcast.objects.filter(status__in=[BroadcastStatus.QUEUED, BroadcastStatus.SENDING]).order_by("created_at")


# --- Staff actions -------------------------------------------------------------------------


@transaction.atomic
def cancel(broadcast: SmsBroadcast) -> SmsBroadcast:
    b = SmsBroadcast.objects.select_for_update().get(pk=broadcast.pk)
    if b.status not in (BroadcastStatus.QUEUED, BroadcastStatus.SENDING, BroadcastStatus.FAILED):
        raise BroadcastRefused("This message has finished; there is nothing to cancel.")
    b.recipients.filter(status=RecipientStatus.PENDING).update(status=RecipientStatus.CANCELLED,
                                                               updated_at=timezone.now())
    b.status, b.finished_at = BroadcastStatus.CANCELLED, timezone.now()
    b.save(update_fields=["status", "finished_at", "updated_at"])
    return b


@transaction.atomic
def retry(broadcast: SmsBroadcast) -> SmsBroadcast:
    """Queue again the numbers that failed (and, after a refusal, those still
    waiting). Numbers already sent are never resent."""
    b = SmsBroadcast.objects.select_for_update().get(pk=broadcast.pk)
    if b.status in (BroadcastStatus.QUEUED, BroadcastStatus.SENDING):
        raise BroadcastRefused("This message is still sending.")
    again = b.recipients.filter(status=RecipientStatus.FAILED).update(
        status=RecipientStatus.PENDING, claimed_at=None, error="", updated_at=timezone.now())
    waiting = b.recipients.filter(status=RecipientStatus.PENDING).count()
    if not waiting:
        raise BroadcastRefused("Nothing failed; there is nothing to retry.")
    b.status, b.error, b.finished_at = BroadcastStatus.QUEUED, "", None
    b.save(update_fields=["status", "error", "finished_at", "updated_at"])
    log.info("SMS broadcast %s: %d failed number(s) queued again", b.pk, again)
    return b
