from django.urls import include, path

from api.v1 import api as api_v1

urlpatterns = [
    # Sign-up, sign-in, codes, tokens and sessions (django-allauth headless).
    path("_allauth/", include("allauth.headless.urls")),
    # Only the providers' callback URLs (headless-only mode), e.g. Google's
    # redirect URI https://<api>/accounts/google/login/callback/.
    path("accounts/", include("allauth.urls")),
    # Our API. OpenAPI spec at /v1/openapi.json, docs at /v1/docs.
    path("v1/", api_v1.urls),
]
