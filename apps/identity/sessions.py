"""Signing an account out everywhere.

Each sign-in is a session (allauth's usersessions keeps a row per session);
refresh tokens live in it, and with HEADLESS_JWT_STATEFUL_VALIDATION_ENABLED
every access token is checked against it. Ending the sessions therefore stops
both kinds of token at once.
"""

from allauth.usersessions.models import UserSession

from .models import Account


def end_all_sessions(account: Account, *, keep: str | None = None) -> int:
    """End every session of `account`, except the one with session key
    `keep` (the caller's own, when they changed something themselves)."""
    qs = UserSession.objects.filter(user=account)
    if keep:
        qs = qs.exclude(session_key=keep)
    sessions = list(qs)
    for session in sessions:
        session.end()
    return len(sessions)


def current_session_key(request) -> str | None:
    """The session behind the caller's access token, or None."""
    from allauth.core.internal.httpkit import get_authorization_credential
    from allauth.headless.tokens.strategies.jwt import internal

    token = get_authorization_credential(request, "Bearer")
    payload = internal.decode_token(token, "access") if token else None
    sid = payload.get("sid") if payload else None
    return internal.session_key_from_sid(sid) if sid else None
