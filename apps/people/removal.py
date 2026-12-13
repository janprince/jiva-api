"""
Deleting someone from People: only for a record added by mistake.

Their own contact details, care record, inquiries, centres and Foundation
membership go with them, and website forms or newsletter sign-ups they sent
stay without a link. Anything else that points at them (a sign-in account, a
payment, a consultation, their place on the service team, a file…) blocks it,
including any table added later, so history is never lost by accident.
"""

from django.db import transaction

from .models import Person

# Tables whose rows go with the person, or stay without them (SET_NULL).
GOES_WITH_THEM = {"contact_point", "care_record", "centre_affiliation", "inquiry"}
STAYS_UNLINKED = {"request", "subscription", "sms_recipient"}
WORDS = {
    "account": "a sign-in account",
    "order": "payments",
    "consultation": "consultations",
    "membership": "an Inner Space membership",
    "access_request": "level-up requests",
    "person_file": "files",
    "service_member": "a place on the service team",
    "representative": "a role as representative",
    "event_rsvp": "answers to events",
    "content_item": "writings in their name",
}


class RemovalRefused(Exception):
    pass


def blockers(person: Person) -> list[str]:
    """What the person has that must not disappear with them, in words."""
    found = []
    for rel in Person._meta.get_fields(include_hidden=True):
        if not (rel.auto_created and not rel.concrete and (rel.one_to_many or rel.one_to_one)):
            continue
        table = rel.related_model._meta.db_table
        if table in GOES_WITH_THEM or table in STAYS_UNLINKED:
            continue
        rows = rel.related_model._base_manager.filter(**{rel.field.name: person.pk})
        if table == "membership":
            rows = rows.exclude(program__code="FOUNDATION")
        if rows.exists():
            found.append(WORDS.get(table, table.replace("_", " ")))
    return sorted(found)


def in_words(items: list[str]) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}"


@transaction.atomic
def remove(person: Person) -> None:
    person = Person.objects.select_for_update().get(pk=person.pk)
    found = blockers(person)
    if found:
        raise RemovalRefused(f"{person.name or 'This person'} can’t be deleted: they have {in_words(found)}. "
                             "Only a record added by mistake can be deleted.")
    person.delete()
