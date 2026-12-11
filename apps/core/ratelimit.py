"""A small fixed-window limit for public forms, kept in the cache (shared
across processes in production through CACHE_URL)."""

import time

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


def client_ip(request) -> str:
    return request.META.get("REMOTE_ADDR") or "unknown"
