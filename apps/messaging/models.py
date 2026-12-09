"""
Bulk SMS (design section 5.7): one `sms_broadcast` per message staff send,
and one `sms_recipient` per phone number it goes to.

Recipients are claimed for sending only from PENDING, so a number is never
texted twice by accident: a crash while a batch is with Arkesel leaves rows
SENDING, which are later marked FAILED ("may have been delivered") and only
resent if staff choose to retry.
"""

from django.db import models
from django.db.models import Q

from apps.core.models import Model, one_of
from apps.identity.models import Account
from apps.people.models import Person


class Encoding(models.TextChoices):
    GSM7 = "GSM-7", "Plain text (160 characters a part)"
    UCS2 = "UCS-2", "Unicode (70 characters a part)"


class BroadcastStatus(models.TextChoices):
    QUEUED = "QUEUED", "Waiting to send"
    SENDING = "SENDING", "Sending"
    DONE = "DONE", "Done"
    CANCELLED = "CANCELLED", "Cancelled"
    FAILED = "FAILED", "Stopped: Arkesel refused"


class SmsBroadcast(Model):
    Status = BroadcastStatus

    message = models.TextField()
    sender_id = models.CharField(max_length=11)
    audience = models.JSONField(default=dict, help_text="How the recipients were chosen, as staff asked.")
    encoding = models.CharField(max_length=5, choices=Encoding.choices)
    segments = models.PositiveSmallIntegerField(help_text="SMS parts per recipient.")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.QUEUED)
    created_by = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="sms_broadcasts")
    client_token = models.CharField(max_length=64, help_text="The portal's id for this send, so a retried "
                                                             "request does not send twice.")
    # Left out when the recipients were chosen.
    skipped_no_phone = models.PositiveIntegerField(default=0)
    skipped_invalid = models.PositiveIntegerField(default=0)
    skipped_duplicate = models.PositiveIntegerField(default=0)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    error = models.TextField(blank=True)

    class Meta:
        db_table = "sms_broadcast"
        ordering = ["-created_at"]
        constraints = [
            one_of("status", BroadcastStatus, table="sms_broadcast"),
            one_of("encoding", Encoding, table="sms_broadcast"),
            models.UniqueConstraint(fields=["created_by", "client_token"], name="sms_broadcast_client_token_once"),
        ]
        indexes = [models.Index(fields=["status", "created_at"], name="sms_broadcast_by_status")]

    def __str__(self) -> str:
        return f"SMS {self.created_at:%Y-%m-%d} · {self.status}"


class RecipientStatus(models.TextChoices):
    PENDING = "PENDING", "Waiting"
    SENDING = "SENDING", "With Arkesel"
    SENT = "SENT", "Sent"
    FAILED = "FAILED", "Failed"
    SKIPPED = "SKIPPED", "Not sent: not a Ghana number"
    CANCELLED = "CANCELLED", "Cancelled"


class SmsRecipient(Model):
    Status = RecipientStatus

    broadcast = models.ForeignKey(SmsBroadcast, on_delete=models.CASCADE, related_name="recipients")
    person = models.ForeignKey(Person, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    phone = models.CharField(max_length=20, help_text="E.164.")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    provider_ref = models.CharField(max_length=100, blank=True)
    error = models.TextField(blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    claimed_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "sms_recipient"
        constraints = [
            one_of("status", RecipientStatus, table="sms_recipient"),
            models.UniqueConstraint(fields=["broadcast", "phone"], name="sms_recipient_once_per_broadcast"),
            models.CheckConstraint(condition=~Q(status="SENT") | Q(sent_at__isnull=False),
                                   name="sms_recipient_sent_has_time"),
        ]
        indexes = [models.Index(fields=["broadcast", "status"], name="sms_recipient_by_status")]
