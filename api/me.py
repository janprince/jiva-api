"""The signed-in person: who they are, how to reach them, what they belong to."""

from datetime import datetime
from uuid import UUID

from django.utils import timezone
from ninja import Field, Router, Schema, Status

from apps.memberships import services as memberships
from apps.memberships.models import Membership

router = Router(tags=["me"])


class ContactPointOut(Schema):
    kind: str
    value: str
    is_primary: bool
    is_verified: bool
    can_sign_in: bool


class MembershipOut(Schema):
    program: str
    status: str
    level: str | None
    started_at: datetime
    expires_at: datetime | None
    is_current: bool


class PersonOut(Schema):
    id: UUID
    name: str
    given_name: str
    family_name: str
    country: str


class MeOut(Schema):
    account_id: UUID
    has_password: bool
    must_change_password: bool
    onboarded: bool = Field(..., description="Whether they finished the welcome tour (POST /v1/me/onboarding).")
    person: PersonOut
    contact_points: list[ContactPointOut]
    memberships: list[MembershipOut]
    roles: list[str]


def _membership_out(m: Membership) -> MembershipOut:
    return MembershipOut(
        program=m.program.code,
        status=m.status,
        level=m.level or None,
        started_at=m.started_at,
        expires_at=m.expires_at,
        is_current=m.is_current(),
    )


@router.get("", response=MeOut, summary="The signed-in person")
def me(request):
    account = request.user
    person = account.person
    return MeOut(
        account_id=account.id,
        has_password=account.has_usable_password(),
        must_change_password=account.must_change_password,
        onboarded=account.onboarded_at is not None,
        person=PersonOut(
            id=person.id, name=person.name, given_name=person.given_name,
            family_name=person.family_name, country=person.country,
        ),
        contact_points=[
            ContactPointOut(
                kind=p.kind, value=p.value, is_primary=p.is_primary,
                is_verified=p.is_verified, can_sign_in=p.can_sign_in,
            )
            for p in person.contact_points.order_by("kind", "-is_primary", "created_at")
        ],
        memberships=[_membership_out(m) for m in person.memberships.select_related("program").order_by("program__code")],
        roles=sorted({a.role.code for a in account.role_assignments.select_related("role")}),
    )


@router.post("/onboarding", response={204: None}, summary="Mark the welcome tour finished")
def finish_onboarding(request):
    type(request.user).objects.filter(pk=request.user.pk, onboarded_at__isnull=True).update(onboarded_at=timezone.now())
    return Status(204, None)


@router.post("/memberships/foundation", response=MembershipOut, summary="Join the foundation")
def join_foundation(request):
    """Foundation membership needs no approval. Calling this again while a
    member changes nothing."""
    return _membership_out(memberships.join_foundation(request.user.person, actor=request.user))
