"""
Shared by every /v1/staff endpoint: who may call it, paging, and turning
model validation errors into 422 responses.

Every staff endpoint needs a valid access token from an account with at least
one role assignment (401 without a token, 403 without a role), then the
permission the endpoint names (403 without it).
"""

from typing import Generic, TypeVar

from ninja import Field, Schema
from ninja.errors import HttpError

from apps.staff.permissions import Perm, StaffAccess

from ..security import BearerAuth

T = TypeVar("T")


class StaffAuth(BearerAuth):
    """A valid access token from an account with a staff role."""

    def __call__(self, request):
        result = super().__call__(request)
        if not result:
            return None
        access = StaffAccess.for_account(request.user)
        if not access.is_staff:
            raise HttpError(403, "This is for staff only.")
        request.staff = access
        return result


staff_auth = StaffAuth()


def require(request, *perms: Perm) -> StaffAccess:
    """Continue if the caller holds any of `perms`; otherwise 403."""
    access: StaffAccess = request.staff
    if not any(access.has(p) for p in perms):
        raise HttpError(403, "Your role does not allow this.")
    return access


class PageIn(Schema):
    page: int = Field(1, ge=1)
    size: int = Field(50, ge=1, le=200)


class PageOut(Schema, Generic[T]):
    items: list[T]
    total: int
    page: int
    size: int


def paginate(qs, page: PageIn, convert=lambda x: x) -> dict:
    start = (page.page - 1) * page.size
    return {
        "items": [convert(x) for x in qs[start:start + page.size]],
        "total": qs.count(),
        "page": page.page,
        "size": page.size,
    }
