"""Signing an account out everywhere.

Each sign-in is a session (allauth's usersessions keeps a row per session);
refresh tokens live in it, and with HEADLESS_JWT_STATEFUL_VALIDATION_ENABLED
every access token is checked against it. Ending the sessions therefore stops
both kinds of token at once.
"""

from allauth.usersessions.models import UserSession

from .models import Account


def end_all_sessions(account: Account) -> int:
    sessions = list(UserSession.objects.filter(user=account))
    for session in sessions:
        session.end()
    return len(sessions)
