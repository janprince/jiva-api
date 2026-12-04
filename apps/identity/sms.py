"""Sending text messages (sign-in and verification codes).

The backend is chosen by settings.SMS_BACKEND. Production needs a real provider
behind the same `send(to, body)` method.
"""

import logging

from django.conf import settings
from django.utils.module_loading import import_string

log = logging.getLogger(__name__)


class ConsoleSMSBackend:
    """Development: writes the message to the log instead of sending it."""

    def send(self, to: str, body: str) -> None:
        log.info("SMS to %s: %s", to, body)


class LocmemSMSBackend:
    """Tests: keeps sent messages in `outbox`."""

    outbox: list[tuple[str, str]] = []

    def send(self, to: str, body: str) -> None:
        self.outbox.append((to, body))


def send_sms(to: str, body: str) -> None:
    import_string(settings.SMS_BACKEND)().send(to, body)
