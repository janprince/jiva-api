"""A small fixed-window limit for public forms, kept in the cache (shared
across processes in production through CACHE_URL), and who is calling."""

import ipaddress
import time

from django.conf import settings
from django.core.cache import cache


def allow(scope: str, ident: str, *, limit: int, period: int) -> bool:
    """Count one attempt; False once `limit` attempts were made in this window."""
    window = int(time.time() // period)
    key = f"rl:{scope}:{ident}:{window}"
    if cache.add(key, 1, timeout=period + 1):
        return True
    try:
        return cache.incr(key) <= limit
    except ValueError:  # expired between add and incr
        cache.add(key, 1, timeout=period + 1)
        return True


def client_ip(request) -> str | None:
    """The caller's address: from the proxy's header named in
    TRUSTED_CLIENT_IP_HEADER, else (or when that is not one address) the
    connection's own."""
    header = settings.TRUSTED_CLIENT_IP_HEADER
    for value in (request.headers.get(header) if header else None, request.META.get("REMOTE_ADDR")):
        try:
            return str(ipaddress.ip_address((value or "").strip()))
        except ValueError:
            continue
    return None
