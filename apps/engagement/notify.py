"""
The notification data contract. Every inbox entry and push carries

    {"type": "<one of TYPES>", <the ids that type needs>, "route": "<path>"}

`route` is built here from the ids, never typed at a call site, so server and
app agree on where a tap goes. The app does not trust `route`: it rebuilds the
destination from `type` and the ids against its own list. A type with no
screen (`message`) has no route and opens the inbox's own page.

Each type has a preference topic. Preferences decide whether a push is sent;
the inbox entry is always kept. Types in ALWAYS_SENT ignore preferences
(receipts and changes to bookings).
"""

import logging

from django.db import transaction

from apps.identity.models import Account

from . import push
from .models import Notification, NotificationPreference, PushDevice

logger = logging.getLogger(__name__)

ANNOUNCEMENTS, REPLIES, REMINDERS, INSPIRATION, GIVING = NotificationPreference.TOPICS

# type -> (required id keys, route template or None, topic)
TYPES = {
    "announcement": (("id",), "/announcements/{id}", ANNOUNCEMENTS),
    "event_reminder": (("event_id",), "/activities/{event_id}", REMINDERS),
    "message": ((), None, ANNOUNCEMENTS),
}

ALWAYS_SENT: frozenset[str] = frozenset()


def notification_data(type_: str, **ids) -> dict:
    """The `data` for a notification of `type_`. Raises ValueError for an
    unknown type or a missing id, so a caller that drifts fails in its tests."""
    if type_ not in TYPES:
        raise ValueError(f"Unknown notification type: {type_}")
    required, template, _ = TYPES[type_]
    ids = {key: str(value) for key, value in ids.items()}
    if missing := [key for key in required if not ids.get(key)]:
        raise ValueError(f"{type_} needs {', '.join(missing)}")
    data = {"type": type_, **ids}
    if template is not None:
        data["route"] = template.format(**ids)
    return data


def topic_for(type_: str) -> str:
    entry = TYPES.get(type_)
    return entry[2] if entry else ANNOUNCEMENTS


def wanting_push(account_ids, type_: str) -> list:
    """Of these accounts, those who want a push of this type (no preference
    row means the defaults)."""
    account_ids = list(account_ids)
    if type_ in ALWAYS_SENT:
        return account_ids
    topic = topic_for(type_)
    default = NotificationPreference._meta.get_field(topic).default
    rows = dict(NotificationPreference.objects.filter(account_id__in=account_ids).values_list("account_id", topic))
    return [a for a in account_ids if rows.get(a, default)]


def tokens_for(account_ids) -> list[str]:
    return list(PushDevice.objects.filter(account_id__in=list(account_ids), is_active=True)
                .values_list("token", flat=True))


def deliver(account: Account, title: str, body: str, data: dict) -> Notification:
    """The inbox entry, then a push after commit if they want one."""
    return deliver_many([account.pk], title, body, data)[0]


def deliver_many(account_ids, title: str, body: str, data: dict) -> list[Notification]:
    account_ids = list(dict.fromkeys(account_ids))
    rows = Notification.objects.bulk_create(
        [Notification(account_id=a, title=title, body=body, data=data) for a in account_ids])
    wanting = wanting_push(account_ids, data.get("type", ""))
    transaction.on_commit(lambda: push.send(tokens_for(wanting), title, body, data))
    return rows
