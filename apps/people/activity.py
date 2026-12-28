"""
"My activity" (the app's 20.12, D-85, D-323): what a person did, newest
first, gathered from the records each part of the platform keeps.

Each entry has an id `<source>:<uuid>`, a `kind` the app groups by, a title,
when it happened and a `route` in the app. Finished lessons and teachings
can be taken off the list (`hide`); the record itself stays. Other sources
(practice sessions, volunteering hours) join here as they come to JIVA.

Sources today:
- `event`: answers to events (going or interested).
- `order`: paid payments: memberships (kind `registration`), gifts and
  offerings (`giving`) and event tickets (`order`).
- `learning`: finished course lessons; `teaching`: finished teachings.
"""

from datetime import datetime
from uuid import UUID

from .models import ActivityHide, ActivityHideSource, Person

PAGE_SIZE = 40
KINDS = ("registration", "event", "order", "giving", "learning")
HIDEABLE = {"learning": ActivityHideSource.LEARNING, "teaching": ActivityHideSource.TEACHING}


class NotHideable(Exception):
    pass


def _item(source: str, pk, kind: str, when: datetime, title: str, route: str, **extra) -> dict:
    return {"id": f"{source}:{pk}", "source": source, "kind": kind, "occurred_at": when, "title": title or "",
            "route": route, "hideable": source in HIDEABLE, **extra}


def _money(minor: int) -> str:
    return f"{minor / 100:.2f}"


def _events(person: Person, before, limit, only=None) -> list[dict]:
    from apps.content.models import EventRsvp, RsvpStatus

    qs = (EventRsvp.objects.filter(person=person, status__in=[RsvpStatus.GOING, RsvpStatus.INTERESTED])
          .select_related("event"))
    if only:
        qs = qs.filter(id=only)
    if before:
        qs = qs.filter(created_at__lt=before)
    return [_item("event", r.id, "event", r.created_at, r.event.title, f"/activities/{r.event_id}",
                  status=r.status.lower(), starts_at=r.event.starts_at)
            for r in qs.order_by("-created_at")[:limit]]


def _orders(person: Person, before, limit, only=None) -> list[dict]:
    from apps.payments.models import Order, Purpose

    qs = Order.objects.filter(person=person, paid_at__isnull=False).select_related("program", "campaign", "event")
    if only:
        qs = qs.filter(id=only)
    if before:
        qs = qs.filter(paid_at__lt=before)
    rows = []
    for o in qs.order_by("-paid_at")[:limit]:
        if o.purpose == Purpose.MEMBERSHIP:
            kind, title, route = "registration", o.program.name if o.program else "", "/programs"
        elif o.purpose in (Purpose.DONATION, Purpose.OFFERING):
            kind, title, route = "giving", o.campaign.title if o.campaign else o.get_purpose_display(), "/give/mine"
        else:
            kind, title, route = "order", o.event.title if o.event else "", f"/activities/{o.event_id}"
        rows.append(_item("order", o.id, kind, o.paid_at, title, route, reference=o.reference,
                          status=o.status.lower(), amount=_money(o.amount_minor), currency=o.currency))
    return rows


def _learning(person: Person, before, limit, hidden, only=None) -> list[dict]:
    from apps.content.models import ContentProgress
    from apps.learning.models import LessonProgress

    account = getattr(person, "account", None)
    if account is None:
        return []
    rows = []
    if only is None or only[0] == "learning":
        qs = LessonProgress.objects.filter(account=account, completed_at__isnull=False).select_related("lesson__course")
        if only:
            qs = qs.filter(id=only[1])
        if before:
            qs = qs.filter(completed_at__lt=before)
        for p in qs.order_by("-completed_at")[:limit * 2]:
            if ("learning", p.id) in hidden:
                continue
            rows.append(_item("learning", p.id, "learning", p.completed_at, p.lesson.title,
                              f"/lessons/series/{p.lesson.course.slug}", learning_kind="lesson",
                              course_title=p.lesson.course.title))
    if only is None or only[0] == "teaching":
        qs = ContentProgress.objects.filter(account=account, completed_at__isnull=False).select_related("content_item")
        if only:
            qs = qs.filter(id=only[1])
        if before:
            qs = qs.filter(completed_at__lt=before)
        for p in qs.order_by("-completed_at")[:limit * 2]:
            if ("teaching", p.id) in hidden:
                continue
            rows.append(_item("teaching", p.id, "learning", p.completed_at, p.content_item.title,
                              f"/lessons/{p.content_item.slug}", learning_kind="teaching"))
    return rows


def _hidden(person: Person) -> set:
    names = {v: k for k, v in HIDEABLE.items()}
    return {(names[s], o) for s, o in ActivityHide.objects.filter(person=person).values_list("source", "object_id")}


def feed(person: Person, *, kind: str | None = None, before: datetime | None = None,
         limit: int = PAGE_SIZE) -> tuple[list[dict], datetime | None]:
    """Newest first. -> (items, the `before` for the next page or None)."""
    hidden = _hidden(person)
    sources = {
        "event": lambda: _events(person, before, limit),
        "order": lambda: _orders(person, before, limit),
        "learning": lambda: _learning(person, before, limit, hidden),
    }
    items = [i for source in sources.values() for i in source() if not kind or i["kind"] == kind]
    items.sort(key=lambda i: i["occurred_at"], reverse=True)
    page = items[:limit]
    return page, (page[-1]["occurred_at"] if len(items) > limit else None)


def detail(person: Person, source: str, pk: UUID) -> dict | None:
    if source in HIDEABLE:
        if (source, pk) in _hidden(person):
            return None
        found = _learning(person, None, 1, set(), only=(source, pk))
    elif source == "event":
        found = _events(person, None, 1, only=pk)
    elif source == "order":
        found = _orders(person, None, 1, only=pk)
    else:
        return None
    return found[0] if found else None


def hide(person: Person, source: str, pk: UUID) -> bool:
    """False when there is no such entry."""
    if source not in HIDEABLE:
        raise NotHideable
    if ActivityHide.objects.filter(person=person, source=HIDEABLE[source], object_id=pk).exists():
        return True
    if detail(person, source, pk) is None:
        return False
    ActivityHide.objects.get_or_create(person=person, source=HIDEABLE[source], object_id=pk)
    return True


def unhide(person: Person, source: str, pk: UUID) -> None:
    if source not in HIDEABLE:
        raise NotHideable
    ActivityHide.objects.filter(person=person, source=HIDEABLE[source], object_id=pk).delete()
