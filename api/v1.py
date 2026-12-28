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
from .engagement import (
    announcements_router, devices_router, event_extras_router, notifications_router, reminders_router, saved_router,
    search_router,
)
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
api.add_router("/events", event_extras_router)
api.add_router("/campaigns", campaigns_router)
api.add_router("/inspirations", inspirations_router)
api.add_router("/centres", centres_router)
api.add_router("/payments", payments_router)
api.add_router("/announcements", announcements_router)
api.add_router("/notifications", notifications_router)
api.add_router("/devices", devices_router)
api.add_router("/saved", saved_router)
api.add_router("/reminders", reminders_router)
api.add_router("/search", search_router)
api.add_router("/staff", staff_router)
api.add_router("", forms_router)


@api.exception_handler(ValidationError)
def validation_error(request, exc: ValidationError):
    """Model validation (choices, unique slugs, database rules, phone numbers)
    as 422, with the field at fault where there is one, and a `code` where
    the error has one."""
    def entry(field, error):
        item = {"field": field, "message": " ".join(error.messages)}
        if error.code:  # set where clients act on it (e.g. "field_pending")
            item["code"] = error.code
        return item

    if hasattr(exc, "error_dict"):
        detail = [entry(f, e) for f, errors in exc.error_dict.items() for e in errors]
    else:
        detail = [entry(None, e) for e in exc.error_list]
    return api.create_response(request, {"detail": detail}, status=422)


@api.exception_handler(PasswordChangeRequired)
def password_change_required(request, exc):
    return api.create_response(
        request, {"detail": "Choose your own password first.", "code": "password_change_required"}, status=403)
