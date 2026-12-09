"""Signing someone in from our own endpoints (a paid guest checkout, a
sign-in link), with the same tokens allauth's app sign-in returns.

This mirrors allauth.headless.internal.authkit.authentication_context: a fresh
session, Django's login, a usersessions row (allauth records one from its
own sign-in signal, which Django's login does not send; without it "sign out
everywhere" would miss these sessions), then the token strategy's payload. It leans on allauth
internals, so allauth is pinned and tests/test_guest_checkout.py covers it.
"""

from allauth.headless import app_settings as headless_settings
from allauth.headless.internal import sessionkit
from allauth.usersessions.models import UserSession
from django.contrib.auth import login

from .models import Account

BACKEND = "allauth.account.auth_backends.AuthenticationBackend"


def issue_tokens(request, account: Account) -> dict:
    """{"access_token", "refresh_token", "expires_in"} for a new session of `account`."""
    old_user, old_session = request.user, request.session
    try:
        request.session = sessionkit.new_session()
        login(request, account, backend=BACKEND)
        UserSession.objects.create_from_request(request)
        payload = headless_settings.TOKEN_STRATEGY.create_access_token_payload(request)
        request.session.save()
        return payload
    finally:
        request.user, request.session = old_user, old_session
        request.META["CSRF_COOKIE_NEEDS_UPDATE"] = False
