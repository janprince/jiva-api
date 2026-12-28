"""
The membership card (the app's card screen, D-82, D-83).

- A member (a current Foundation membership) or student (a current Inner
  Space one) gets a membership number, JCF-M-00001, once; it never changes.
- The card's QR holds a signed code over the person's `card_key`: no name,
  phone or email. Anyone can check it (`verify`); "get a new code" gives a
  new key, so the old code stops working at once.
"""

import secrets

from django.core import signing
from django.db import transaction

from .models import Person, next_number

PREFIX = "JCF-M-"
SALT = "jiva.card"
COUNTER = "membership_number"


def _new_key() -> str:
    return secrets.token_urlsafe(18)


def eligible(person: Person) -> bool:
    from apps.memberships import services as memberships
    from apps.memberships.models import Program

    return any(memberships.current_membership(person, code) for code in (Program.FOUNDATION, Program.INNER_SPACE))


@transaction.atomic
def ensure_card(person: Person) -> Person:
    """Give a number (to someone eligible) and a key, once each."""
    if person.membership_number and person.card_key:
        return person
    locked = Person.objects.select_for_update().get(pk=person.pk)
    fields = []
    if not locked.card_key:
        locked.card_key = _new_key()
        fields.append("card_key")
    if not locked.membership_number and eligible(locked):
        locked.membership_number = f"{PREFIX}{next_number(COUNTER):05d}"
        fields.append("membership_number")
    if fields:
        locked.save(update_fields=[*fields, "updated_at"])
    return locked


@transaction.atomic
def new_code(person: Person) -> Person:
    """The old QR code stops working at once."""
    locked = Person.objects.select_for_update().get(pk=person.pk)
    locked.card_key = _new_key()
    locked.save(update_fields=["card_key", "updated_at"])
    return locked


def code(person: Person) -> str:
    return signing.dumps({"k": person.card_key}, salt=SALT)


def verify(raw: str) -> tuple[Person | None, str]:
    """(person, "valid"), or (None, "invalid") for a code we never signed,
    or (None, "replaced") for one whose card has a newer code."""
    try:
        data = signing.loads(raw or "", salt=SALT)
    except signing.BadSignature:
        return None, "invalid"
    key = data.get("k") if isinstance(data, dict) else None
    person = Person.objects.filter(card_key=key).first() if key else None
    if person is None:
        return None, "replaced"
    return person, "valid"


def student_summary(person: Person) -> dict | None:
    """The Inner Space level and how far through its lessons they are."""
    from apps.learning.models import Course, Lesson, LessonProgress
    from apps.memberships import services as memberships
    from apps.memberships.models import Level, Program

    membership = memberships.current_membership(person, Program.INNER_SPACE)
    if membership is None:
        return None
    level = membership.level or ""
    lessons = Lesson.objects.filter(status=Lesson.Status.PUBLISHED, course__status=Course.Status.PUBLISHED,
                                    course__program__code=Program.INNER_SPACE, course__min_level=level)
    account = getattr(person, "account", None)
    done = (LessonProgress.objects.filter(account=account, lesson__in=lessons, completed_at__isnull=False).count()
            if account else 0)
    return {
        "level_number": Level.rank(level) or None if level else None,
        "level_title": Level(level).label if level in Level.values else "",
        "lessons_done": done,
        "lessons_total": lessons.count(),
    }
