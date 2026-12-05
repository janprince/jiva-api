"""
JIVA API, version 1. Every client (mobile app, both websites, staff portal)
uses it. Sign-in itself is handled by allauth at /_allauth/; mobile apps send
the access token it returns as `Authorization: Bearer <token>`.
"""

from ninja import NinjaAPI

from .content import campaigns_router, events_router
from .content import router as content_router
from .learning import router as learning_router
from .me import router as me_router
from .security import bearer_auth

api = NinjaAPI(
    title="JIVA API",
    version="1",
    description="One API for the JIVA mobile app, drbaffourjan.com, jancosmicfoundation.org and the staff portal.",
    urls_namespace="v1",
)


@api.get("/health", auth=None, tags=["system"])
def health(request):
    return {"status": "ok"}


api.add_router("/me", me_router, auth=bearer_auth)
api.add_router("/learning", learning_router)
api.add_router("/content", content_router)
api.add_router("/events", events_router)
api.add_router("/campaigns", campaigns_router)
