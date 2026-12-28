"""
`account`: the Django user. It exists only for people who sign up, and holds
sign-in details only; who someone is lives on `person`, and their emails and
phone numbers on `contact_point`.
"""

from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.db import models

from apps.core.models import Model, one_of
from apps.people.models import Person


class AccountManager(BaseUserManager):
    def create_account(self, person: Person, password: str | None = None, **fields) -> "Account":
        account = self.model(person=person, **fields)
        if password:
            account.set_password(password)
        else:
            account.set_unusable_password()
        account.save(using=self._db)
        return account


class Account(Model, AbstractBaseUser):
    person = models.OneToOneField(Person, on_delete=models.PROTECT, related_name="account")
    is_active = models.BooleanField(default=True)
    language = models.CharField(max_length=10, default="en")
    timezone = models.CharField(max_length=64, default="Africa/Accra")
    # Staff accounts created with an initial password must choose their own
    # before anything else (as in the JCF portal).
    must_change_password = models.BooleanField(default=False)
    # When the welcome email went out. Set for imported, staff-made and
    # checkout-made accounts too, so they never get one.
    welcomed_at = models.DateTimeField(null=True, blank=True)
    onboarded_at = models.DateTimeField(null=True, blank=True, help_text="When they finished the website's welcome tour.")

    # Accounts have no username or email column; sign-in identifiers are contact
    # points. Django still needs a unique field here.
    USERNAME_FIELD = "id"
    REQUIRED_FIELDS: list[str] = []

    objects = AccountManager()

    class Meta:
        db_table = "account"

    def __str__(self) -> str:
        return f"Account of {self.person}"


class SignInLinkPurpose(models.TextChoices):
    CHECKOUT = "CHECKOUT", "After paying as a guest"


class SignInLink(Model):
    """A one-time link that signs its holder in (emailed after a guest pays).
    Only the token's SHA-256 is kept. Spent by POST /v1/auth/sign-in-link, once,
    within 30 minutes; using it proves the email it was sent to."""

    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="sign_in_links")
    token_hash = models.CharField(max_length=64, unique=True)
    email = models.CharField(max_length=254)
    purpose = models.CharField(max_length=10, choices=SignInLinkPurpose.choices)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "sign_in_link"
        constraints = [one_of("purpose", SignInLinkPurpose, table="sign_in_link")]


class EmailChangeCode(Model):
    """A code sent to the address someone wants to sign in with instead
    (apps/identity/email_change.py). Only its SHA-256 is kept; it works for
    ten minutes and five tries."""

    account = models.ForeignKey(Account, on_delete=models.CASCADE, related_name="+")
    email = models.CharField(max_length=254)
    code_hash = models.CharField(max_length=64)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "email_change_code"
        indexes = [models.Index(fields=["account", "-created_at"], name="email_change_code_latest")]
