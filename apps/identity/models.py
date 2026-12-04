"""
`account`: the Django user. It exists only for people who sign up, and holds
sign-in details only; who someone is lives on `person`, and their emails and
phone numbers on `contact_point`.
"""

from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.db import models

from apps.core.models import Model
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

    # Accounts have no username or email column; sign-in identifiers are contact
    # points. Django still needs a unique field here.
    USERNAME_FIELD = "id"
    REQUIRED_FIELDS: list[str] = []

    objects = AccountManager()

    class Meta:
        db_table = "account"

    def __str__(self) -> str:
        return f"Account of {self.person}"
