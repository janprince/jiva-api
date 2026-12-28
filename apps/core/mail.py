"""Sending our own emails (welcome, enrolment) from plain-text templates.

allauth's emails (codes) go through its adapter, which adds the same
`site_name` and `name` context (apps/identity/adapter.py), so every email
shares `templates/account/email/base_message.txt`.
"""

from django.conf import settings
from django.core.mail import EmailMessage
from django.template.loader import render_to_string


def context(name: str = "", **extra) -> dict:
    return {"site_name": settings.SITE_NAME, "name": name, **extra}


def send_templated(prefix: str, to: str, ctx: dict, *, from_email: str | None = None,
                   reply_to: list[str] | None = None, headers: dict | None = None,
                   attachments: list[tuple[str, str | bytes, str]] | None = None) -> None:
    """Render `<prefix>_subject.txt` and `<prefix>_message.txt` and send them,
    with `attachments` as (filename, content, mimetype)."""
    ctx = context(**ctx) if "site_name" not in ctx else ctx
    subject = " ".join(render_to_string(f"{prefix}_subject.txt", ctx).split())
    body = render_to_string(f"{prefix}_message.txt", ctx).strip() + "\n"
    EmailMessage(subject, body, from_email or settings.DEFAULT_FROM_EMAIL, [to], reply_to=reply_to,
                 headers=headers, attachments=attachments).send()
