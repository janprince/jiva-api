"""Staff sign-in accounts, as the JCF portal runs them: an admin creates the
account with a starting password that must be changed at first sign-in, can
reset it, switch the account off and on, and sign it out everywhere.

Every change is audited and signs the person out everywhere. Nobody does these
things to their own account here, and an account holding the Admin role is
left alone until that role is removed (so the last-admin rule always holds).
"""

from uuid import UUID

from allauth.account.models import EmailAddress
from django.contrib.auth.password_validation import validate_password
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Field, Router, Schema, Status
from ninja.errors import HttpError

from apps.community.models import Centre
from apps.identity import accounts, contacts
from apps.identity.models import Account
from apps.identity.sessions import end_all_sessions
from apps.people.models import ContactPoint, Person
from apps.people.normalize import normalize_email
from apps.service import rules as service_rules
from apps.staff import audit
from apps.staff.models import Role, RoleAssignment
from apps.staff.permissions import CENTRE_ROLES, Perm

from .base import require

router = Router(tags=["staff: accounts"])


class AccountIn(Schema):
    given_name: str = Field(..., min_length=1, max_length=150)
    family_name: str = Field("", max_length=150)
    email: str = Field(..., max_length=254)
    role: str
    centre_id: UUID | None = None
    password: str = Field(..., description="A starting password; they must choose their own at first sign-in.")


class PasswordIn(Schema):
    password: str


class EmailIn(Schema):
    email: str = Field(..., max_length=254)


class AccountOut(Schema):
    account_id: UUID
    person_id: UUID
    name: str
    email: str | None
    is_active: bool
    must_change_password: bool
    roles: list[str]


def _out(account: Account) -> AccountOut:
    address = EmailAddress.objects.filter(user=account).order_by("-primary").first()
    return AccountOut(
        account_id=account.id, person_id=account.person_id, name=account.person.name,
        email=address.email if address else None, is_active=account.is_active,
        must_change_password=account.must_change_password,
        roles=sorted({a.role.code for a in account.role_assignments.select_related("role")}),
    )


def _email_free(email: str, *, but: Account | None = None) -> None:
    taken = EmailAddress.objects.filter(email__iexact=email)
    if but is not None:
        taken = taken.exclude(user=but)
    if taken.exists():
        raise HttpError(409, "An account already signs in with this email. Give that person a role instead.")


def _target(request, account_id: UUID) -> Account:
    """The account to change, locked; never your own, never an Admin."""
    account = get_object_or_404(Account.objects.select_for_update().select_related("person"), id=account_id)
    if account.pk == request.user.pk:
        raise HttpError(409, "You cannot do this to your own account.")
    if account.role_assignments.filter(role__code="ADMIN").exists():
        raise HttpError(409, "This account is an Admin. Remove their Admin role first.")
    return account


@router.post("/accounts", response={201: AccountOut}, summary="Create a staff account")
def create_account(request, body: AccountIn):
    """Makes the person (or uses the one already on file with this email and no
    account), the account with a verified sign-in email, and the role. They sign
    in with the email and the starting password, then must choose their own."""
    require(request, Perm.TEAM)
    email = normalize_email(body.email)
    role = get_object_or_404(Role, code=body.role)
    if (role.code in CENTRE_ROLES) != (body.centre_id is not None):
        raise HttpError(422, "Centre leaders need a centre; other roles cannot have one.")
    centre = get_object_or_404(Centre, id=body.centre_id) if body.centre_id else None
    with transaction.atomic():
        _email_free(email)
        person = accounts.claimable_person(email)
        if person:
            accounts.fill_names(person, body.given_name.strip(), body.family_name.strip())
        else:
            person = Person.objects.create(given_name=body.given_name.strip(), family_name=body.family_name.strip())
        if refusal := service_rules.role_refusal(person, role.code):
            raise HttpError(409, refusal)
        account = Account(person=person, must_change_password=True, welcomed_at=timezone.now())
        validate_password(body.password, account)
        account.set_password(body.password)
        account.save()
        EmailAddress.objects.create(user=account, email=email, verified=True, primary=True)
        contacts.sync_emails(account)
        assignment = RoleAssignment.objects.create(account=account, role=role, centre=centre,
                                                   granted_by=request.user)
        audit.record(request, "account.create", account, after=audit.snapshot(account))
        audit.record(request, "role_assignment.create", assignment, after=audit.snapshot(assignment))
    return Status(201, _out(account))


@router.post("/accounts/{account_id}/password", response=AccountOut, summary="Reset a staff password")
def reset_password(request, account_id: UUID, body: PasswordIn):
    """Sets a new starting password, which they must change at next sign-in,
    and signs them out everywhere."""
    require(request, Perm.TEAM)
    with transaction.atomic():
        account = _target(request, account_id)
        before = audit.snapshot(account)
        validate_password(body.password, account)
        account.set_password(body.password)
        account.must_change_password = True
        account.save(update_fields=["password", "must_change_password", "updated_at"])
        audit.record(request, "account.password_reset", account, before=before, after=audit.snapshot(account))
        end_all_sessions(account)
    return _out(account)


def _set_active(request, account_id: UUID, active: bool) -> AccountOut:
    require(request, Perm.TEAM)
    with transaction.atomic():
        account = _target(request, account_id)
        before = audit.snapshot(account)
        account.is_active = active
        account.save(update_fields=["is_active", "updated_at"])
        audit.record(request, "account.activate" if active else "account.deactivate", account,
                     before=before, after=audit.snapshot(account))
        end_all_sessions(account)
    return _out(account)


@router.post("/accounts/{account_id}/deactivate", response=AccountOut, summary="Switch an account off")
def deactivate(request, account_id: UUID):
    """They can no longer sign in, and are signed out everywhere at once."""
    return _set_active(request, account_id, False)


@router.post("/accounts/{account_id}/activate", response=AccountOut, summary="Switch an account back on")
def activate(request, account_id: UUID):
    return _set_active(request, account_id, True)


@router.post("/accounts/{account_id}/sign-out", response=AccountOut, summary="Sign an account out everywhere")
def sign_out(request, account_id: UUID):
    require(request, Perm.TEAM)
    with transaction.atomic():
        account = _target(request, account_id)
        audit.record(request, "account.sign_out", account, before=audit.snapshot(account))
        end_all_sessions(account)
    return _out(account)


@router.put("/accounts/{account_id}/email", response=AccountOut, summary="Change a staff member's sign-in email")
def change_email(request, account_id: UUID, body: EmailIn):
    """For staff accounts only (people who hold a role). Replaces their sign-in
    email, verified, and signs them out everywhere."""
    require(request, Perm.TEAM)
    email = normalize_email(body.email)
    with transaction.atomic():
        account = _target(request, account_id)
        if not account.role_assignments.exists():
            raise HttpError(409, "Only staff accounts' emails are changed here.")
        _email_free(email, but=account)
        old = list(EmailAddress.objects.filter(user=account).values_list("email", flat=True))
        EmailAddress.objects.filter(user=account).exclude(email__iexact=email).delete()
        EmailAddress.objects.update_or_create(user=account, email=email, defaults={"verified": True, "primary": True})
        contacts.sync_emails(account)
        audit.record(request, "account.email_change", account, before={"emails": old}, after={"emails": [email]})
        end_all_sessions(account)
    return _out(account)
