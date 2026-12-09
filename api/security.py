"""
How the API knows who is calling: the access token allauth issues at sign-in,
sent as `Authorization: Bearer <token>`.

allauth's Ninja class describes itself in OpenAPI as a bare `apiKey` with no
header name, which client generators cannot use, so these subclasses describe
it as HTTP Bearer (JWT). Checking the token is still allauth's.
"""

from allauth.headless.contrib.ninja.security import JWTTokenAuth

from apps.identity.models import Account


class BearerAuth(JWTTokenAuth):
    """A valid access token is required, from an account that is switched on."""

    openapi_type = "http"
    openapi_scheme = "bearer"
    openapi_bearerFormat = "JWT"

    def __call__(self, request):
        result = super().__call__(request)
        if result and request.user.is_authenticated and not request.user.is_active:
            return None
        return result


class OptionalBearerAuth(BearerAuth):
    """A valid access token signs the viewer in; no token browses as a guest.
    An invalid or expired token is still refused (401), so apps know to refresh."""

    allow_anonymous_users = True


bearer_auth = BearerAuth()
optional_bearer_auth = OptionalBearerAuth()


def signed_in_account(request) -> Account | None:
    """The caller's account, or None for a guest (after either auth above)."""
    user = request.user
    return user if user.is_authenticated else None
