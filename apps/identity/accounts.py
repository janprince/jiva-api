"""Finding the person behind an email, for sign-ins and payments that arrive
without an account (Google sign-in, guest checkout)."""

from django.core.exceptions import ValidationError
from django.db import transaction

from apps.people.models import ContactPoint, Person
from apps.people.normalize import normalize_email, normalize_phone


def claimable_person(email: str) -> Person | None:
    """The one person who has this email and no account yet (e.g. imported
    from the JCF portal), or None when there is none or more than one."""
    people = list(
        Person.objects.filter(contact_points__kind=ContactPoint.Kind.EMAIL,
                              contact_points__value=normalize_email(email), account__isnull=True)
        .distinct()[:2]
    )
    return people[0] if len(people) == 1 else None


def _only_sign_up_traces(person: Person) -> bool:
    """True when nothing but its account and contact points refers to this
    person: the empty record an email sign-up creates before the code."""
    from .models import Account

    for rel in person._meta.related_objects:
        if rel.related_model in (Account, ContactPoint):
            continue
        if rel.related_model._default_manager.filter(**{rel.field.name: person}).exists():
            return False
    return True


@transaction.atomic
def claim_on_confirmed_email(account, email: str) -> bool:
    """An email sign-up creates a new, empty person before the code is
    confirmed. Once the code proves the email, move the account onto the one
    person already on file with it and no account (e.g. imported from the JCF
    portal), so their memberships, centre and history come with them, and drop
    the empty person. Their names on file win; the sign-up only fills blanks.
    Returns True when the account moved."""
    from . import contacts

    new = account.person
    person = claimable_person(email)
    if person is None or person.pk == new.pk or not _only_sign_up_traces(new):
        return False
    fill_names(person, new.given_name, new.family_name)
    account.person = person
    account.save(update_fields=["person", "updated_at"])
    new.delete()  # its contact points go with it, freeing the sign-in email
    contacts.sync_emails(account)
    return True


def fill_names(person: Person, given: str, family: str) -> None:
    """Fill in names a person does not have yet; never overwrite."""
    changed = []
    if given and not person.given_name:
        person.given_name = given[:150]
        changed.append("given_name")
    if family and not person.family_name:
        person.family_name = family[:150]
        changed.append("family_name")
    if changed:
        person.save(update_fields=[*changed, "updated_at"])


def account_for_email(email: str):
    """The account that signs in with this email, if any."""
    from allauth.account.models import EmailAddress

    address = EmailAddress.objects.filter(email__iexact=normalize_email(email)).select_related("user").first()
    return address.user if address else None


def person_for_buyer(*, email: str, given_name: str, family_name: str = "", phone: str = ""):
    """Who a guest's payment belongs to, as (person, account, created):

    1. the account that signs in with this email;
    2. else the one person on file with this email and no account (given an account);
    3. else a new person and account.

    `created` is True only in case 3: nobody else's records are involved, so the
    browser that paid may be signed in. Otherwise the emailed sign-in link is
    the only way in, which proves the email. A new account's email stays
    unverified until then (paying with an email does not prove it is yours).
    """
    from allauth.account.models import EmailAddress
    from django.utils import timezone

    from . import contacts
    from .models import Account

    email = normalize_email(email)
    account = account_for_email(email)
    if account is not None:
        return account.person, account, False
    person = claimable_person(email)
    created = person is None
    if person is None:
        person = Person.objects.create(given_name=given_name.strip()[:150], family_name=family_name.strip()[:150])
    else:
        fill_names(person, given_name.strip(), family_name.strip())
    account = Account.objects.create_account(person, welcomed_at=timezone.now())
    EmailAddress.objects.create(user=account, email=email, verified=False, primary=True)
    contacts.sync_emails(account)
    if phone and created:
        try:
            number = normalize_phone(phone)
        except ValidationError:
            number = ""  # a phone we cannot read is not worth failing a payment over
        if number:
            ContactPoint.objects.create(person=person, kind=ContactPoint.Kind.PHONE, value=number, is_primary=True)
    return person, account, created
