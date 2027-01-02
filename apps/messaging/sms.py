"""Sending text messages: sign-in and verification codes, staff texts and bulk
SMS. Every text goes through `send_sms` or a backend's `send_many`; the backend
is chosen by settings.SMS_BACKEND.

Arkesel delivers only to Ghana numbers, so numbers outside +233 are refused
before any call (`SMSNotSent`).
"""

import logging
import math

import phonenumbers
from django.conf import settings
from django.utils.module_loading import import_string

from . import arkesel

log = logging.getLogger(__name__)


class SMSNotSent(Exception):
    """The message was not sent. `uncertain` means Arkesel could not be heard
    from (e.g. a timeout), so it may have been delivered all the same."""

    def __init__(self, message: str, *, uncertain: bool = False):
        super().__init__(message)
        self.uncertain = uncertain


def is_ghana(e164: str) -> bool:
    try:
        number = phonenumbers.parse(e164, None)
    except phonenumbers.NumberParseException:
        return False
    return number.country_code == 233 and phonenumbers.is_valid_number(number)


def masked(e164: str) -> str:
    return e164[:-4].rstrip() + "••••" if len(e164) > 6 else "••••"


# GSM 03.38: the basic set costs one unit per character, the extension set two.
GSM_BASIC = set(
    "@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?"
    "¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà"
)
GSM_EXTENDED = set("^{}\\[~]|€\f")


def segments(text: str) -> tuple[str, int]:
    """How a message is sent: ("GSM-7" or "UCS-2", number of SMS parts)."""
    if all(c in GSM_BASIC or c in GSM_EXTENDED for c in text):
        units = sum(2 if c in GSM_EXTENDED else 1 for c in text)
        return "GSM-7", 1 if units <= 160 else math.ceil(units / 153)
    units = sum(2 if ord(c) > 0xFFFF else 1 for c in text)  # UTF-16 code units
    return "UCS-2", 1 if units <= 70 else math.ceil(units / 67)


class ConsoleSMSBackend:
    """Development: writes the message to the log instead of sending it."""

    def send(self, to: str, body: str) -> None:
        log.info("SMS to %s: %s", to, body)

    def send_many(self, numbers: list[str], body: str) -> dict[str, str]:
        if not settings.DEBUG:  # never tell staff a message was sent when it was only logged
            raise SMSNotSent("Text messages are not set up on this server (SMS_BACKEND).")
        for n in numbers:
            self.send(n, body)
        return {n: "" for n in numbers}


class LocmemSMSBackend:
    """Tests: keeps sent messages in `outbox`."""

    outbox: list[tuple[str, str]] = []

    def send(self, to: str, body: str) -> None:
        self.outbox.append((to, body))

    def send_many(self, numbers: list[str], body: str) -> dict[str, str]:
        for n in numbers:
            self.send(n, body)
        return {n: "" for n in numbers}


class ArkeselBackend:
    """Arkesel's v2 SMS API: POST {sender, message, recipients} with the api-key
    header. Success is HTTP 2xx and `status == "success"`."""

    def _post(self, numbers: list[str], body: str, timeout: float) -> dict:
        if not settings.ARKESEL_API_KEY:
            raise SMSNotSent("Arkesel is not set up (ARKESEL_API_KEY).")
        try:
            answer = arkesel.request(
                f"{settings.ARKESEL_URL.rstrip('/')}/api/v2/sms/send", api_key=settings.ARKESEL_API_KEY,
                body={"sender": settings.ARKESEL_SENDER_ID, "message": body,
                      "recipients": [n.lstrip("+") for n in numbers]},
                timeout=timeout,
            )
        except arkesel.ArkeselError as exc:
            log.warning("Arkesel refused or failed for %d number(s): %s", len(numbers), exc)
            raise SMSNotSent(str(exc), uncertain=exc.status is None) from exc
        if answer.get("status") != "success":
            message = answer.get("message") or "Arkesel did not accept the message"
            log.warning("Arkesel refused %d number(s): %s", len(numbers), message)
            raise SMSNotSent(message)
        return answer

    def send(self, to: str, body: str) -> None:
        if not is_ghana(to):
            raise SMSNotSent(f"{masked(to)} is not a Ghana number; Arkesel delivers only in Ghana.")
        self._post([to], body, timeout=10)

    def send_many(self, numbers: list[str], body: str) -> dict[str, str]:
        """Send one message to many Ghana numbers in one call. Returns each
        number's provider reference ("" when Arkesel gives none)."""
        outside = [n for n in numbers if not is_ghana(n)]
        if outside:
            raise SMSNotSent(f"{len(outside)} number(s) are not Ghana numbers.")
        answer = self._post(numbers, body, timeout=30)
        refs = {}
        for item in answer.get("data") or []:
            if isinstance(item, dict) and item.get("recipient"):
                refs["+" + str(item["recipient"]).lstrip("+")] = str(item.get("id") or "")
        return {n: refs.get(n, "") for n in numbers}


def backend():
    return import_string(settings.SMS_BACKEND)()


def send_sms(to: str, body: str) -> None:
    backend().send(to, body)
