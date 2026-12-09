"""Writing to `audit_log`. Every staff write through the API calls `record`."""

import json

from django.core.serializers.json import DjangoJSONEncoder
from django.db import models

from .models import AuditLog

# Never copied into the audit log: timestamps (noise) and secrets.
SKIP = {"created_at", "updated_at", "password"}


def snapshot(obj: models.Model | None) -> dict | None:
    """The row's values as JSON (foreign keys as ids), for before/after."""
    if obj is None or obj.pk is None:
        return None
    values = {f.attname: f.value_from_object(obj) for f in obj._meta.concrete_fields if f.name not in SKIP}
    return json.loads(json.dumps(values, cls=DjangoJSONEncoder))


def client_ip(request) -> str | None:
    # REMOTE_ADDR is the load balancer's address in production; read the
    # forwarded address only from a proxy we trust once the host is chosen.
    return request.META.get("REMOTE_ADDR") or None


def record(request, action: str, target: models.Model, *, before: dict | None = None,
           after: dict | None = None) -> AuditLog:
    return AuditLog.objects.create(
        actor=request.user if request.user.is_authenticated else None,
        action=action,
        target_type=target._meta.db_table,
        target_id=target.pk,
        before=before,
        after=after,
        ip=client_ip(request),
    )
