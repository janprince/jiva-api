"""
Sending pushes to phones. Everything goes through `send`, which hands the
tokens to the backend named in settings.PUSH_BACKEND:

- `LogPushBackend` (the default): logs how many phones a push was for and
  sends nothing. Used until a Firebase (FCM) service account is set up.
- `LocmemPushBackend`: keeps what was sent in `outbox`, for tests.

A real FCM backend is a class with the same `send_many` method; nothing else
changes when it arrives. Pushing is best effort: the inbox entry is the record.
"""

import logging
from dataclasses import dataclass, field

from django.conf import settings
from django.utils.module_loading import import_string

logger = logging.getLogger(__name__)


@dataclass
class Push:
    tokens: list[str]
    title: str
    body: str
    data: dict = field(default_factory=dict)


class LogPushBackend:
    def send_many(self, push: Push) -> int:
        logger.info("Push not configured; skipped a push for %d device(s).", len(push.tokens))
        return 0


class LocmemPushBackend:
    outbox: list[Push] = []

    def send_many(self, push: Push) -> int:
        self.outbox.append(push)
        return len(push.tokens)


def backend():
    return import_string(getattr(settings, "PUSH_BACKEND", "apps.engagement.push.LogPushBackend"))()


def send(tokens, title: str, body: str, data: dict | None = None) -> int:
    """Push to these tokens. FCM data values are strings. Answers how many
    phones it went to (0 when pushing is not set up)."""
    tokens = [t for t in dict.fromkeys(tokens) if t]
    if not tokens:
        return 0
    payload = {key: str(value) for key, value in (data or {}).items()}
    try:
        return backend().send_many(Push(tokens=tokens, title=title, body=body, data=payload))
    except Exception:  # best effort: the inbox entry stays
        logger.exception("A push failed.")
        return 0
