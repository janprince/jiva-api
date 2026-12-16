"""
JIVA API, version 1. Every client (mobile app, both websites, staff portal)
uses it. Sign-in itself is handled by allauth at /_allauth/; mobile apps send
the access token it returns as `Authorization: Bearer <token>`.
"""

from django.core.exceptions import ValidationError
from ninja import NinjaAPI

from .auth import router as auth_router
from .centres import router as centres_router
from .content import campaigns_router, events_router, inspirations_router
from .forms import router as forms_router
from .content import router as content_router
from .learning import router as learning_router
from .me import router as me_router
from .payments import router as payments_router
from .security import bearer_auth
from .staff import router as staff_router
from .staff.base import PasswordChangeRequired

api = NinjaAPI(
    title="JIVA API",
    version="1",
    description="One API for the JIVA mobile app, drbaffourjan.com, jancosmicfoundation.org and the staff portal.",
    urls_namespace="v1",
)


@api.get("/health", auth=None, tags=["system"])
def health(request):
    return {"status": "ok"}


api.add_router("/auth", auth_router)
api.add_router("/me", me_router, auth=bearer_auth)
api.add_router("/learning", learning_router)
api.add_router("/content", content_router)
api.add_router("/events", events_router)
api.add_router("/campaigns", campaigns_router)
api.add_router("/inspirations", inspirations_router)
api.add_router("/centres", centres_router)
api.add_router("/payments", payments_router)
api.add_router("/staff", staff_router)
api.add_router("", forms_router)


@api.exception_handler(ValidationError)
def validation_error(request, exc: ValidationError):
    """Model validation (choices, unique slugs, database rules, phone numbers)
    as 422, with the field at fault where there is one."""
    if hasattr(exc, "error_dict"):
        detail = [{"field": f, "message": m} for f, msgs in exc.message_dict.items() for m in msgs]
    else:
        detail = [{"field": None, "message": m} for m in exc.messages]
    return api.create_response(request, {"detail": detail}, status=422)


@api.exception_handler(PasswordChangeRequired)
def password_change_required(request, exc):
    return api.create_response(
        request, {"detail": "Choose your own password first.", "code": "password_change_required"}, status=403)
