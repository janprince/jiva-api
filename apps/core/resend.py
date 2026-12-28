"""Sending email through Resend's HTTP API: Django's EMAIL_BACKEND in production.

Railway blocks SMTP below its Pro plan, and Resend signs our emails for our own
domain. The one network call is kept in `request`, so tests can replace it and
none ever reaches Resend.
"""

import base64
import json
import logging
import urllib.error
import urllib.request

from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend

log = logging.getLogger(__name__)

URL = "https://api.resend.com/emails"


class ResendError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def request(body: dict, *, api_key: str, timeout: float) -> dict:
    """POST one email to Resend and return its JSON answer ({"id": …})."""
    req = urllib.request.Request(URL, data=json.dumps(body).encode(), method="POST", headers={
        "Authorization": f"Bearer {api_key}", "Content-Type": "application/json", "Accept": "application/json",
        "User-Agent": "jiva-api/1.0"})  # Resend refuses requests that do not name their sender
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosec: fixed https URL
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            answer = json.loads(exc.read() or b"{}")
        except ValueError:
            answer = {}
        detail = answer.get("message") if isinstance(answer, dict) else None
        raise ResendError(f"Resend answered {exc.code}: {detail or 'no reason given'}", exc.code) from exc
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise ResendError(f"Could not reach Resend: {exc}") from exc


def payload(message) -> dict:
    """A Django EmailMessage as Resend's JSON."""
    body = {"from": message.from_email or settings.DEFAULT_FROM_EMAIL, "to": list(message.to),
            "subject": str(message.subject)}
    body["html" if message.content_subtype == "html" else "text"] = message.body
    for alternative in getattr(message, "alternatives", None) or []:
        content, mimetype = alternative
        if mimetype == "text/html":
            body["html"] = content
    for field in ("cc", "bcc", "reply_to"):
        if value := list(getattr(message, field) or []):
            body[field] = value
    files = []
    for attachment in message.attachments or []:
        if not isinstance(attachment, tuple):
            raise ResendError("Only (filename, content, mimetype) attachments are supported.")
        filename, content, _mimetype = attachment
        content = content.encode() if isinstance(content, str) else content
        files.append({"filename": filename, "content": base64.b64encode(content).decode()})
    if files:
        body["attachments"] = files
    if message.extra_headers:
        body["headers"] = {k: str(v) for k, v in message.extra_headers.items()}
    return body


class ResendBackend(BaseEmailBackend):
    def send_messages(self, email_messages) -> int:
        sent = 0
        for message in email_messages or []:
            if not message.recipients():
                continue
            try:
                if not settings.RESEND_API_KEY:
                    raise ResendError("RESEND_API_KEY is not set.")
                request(payload(message), api_key=settings.RESEND_API_KEY, timeout=settings.EMAIL_TIMEOUT)
            except ResendError:
                if not self.fail_silently:
                    raise
                log.exception("An email could not be sent")
            else:
                sent += 1
        return sent
