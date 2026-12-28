"""
Testimonies (app design 17): shared in the app, moderated by the website team.

- The writer chooses how their name appears (SHORT "Ama O.", FULL, or
  ANONYMOUS "A member"); without a choice their `show_name_on_testimonies`
  switch decides (SHORT when on, ANONYMOUS when off). The name shown is fixed
  when it is sent. Sending is consent to publication in the app; the website
  and print need `website_consent` too.
- An editor may suggest a shorter version; it goes live only when the writer
  approves it. "Keep my version" sends it back to the editor.
- The writer may withdraw it at any time, also after publishing.
- Refusals the app acts on are ValidationErrors with a `code` (422).
"""

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.identity.models import Account
from apps.people.models import Person

from .models import CentreAffiliation, Testimony

TITLE_MAX = 120
BODY_MIN, BODY_MAX = 20, 2000
ANONYMOUS_NAME = "A member"

Status = Testimony.Status
Name = Testimony.NameDisplay
CLOSED = (Status.WITHDRAWN, Status.DECLINED)


def refuse(code: str, message: str):
    raise ValidationError(message, code=code)


def short_name(full: str) -> str:
    """"Ama O." from "Ama Owusu"."""
    parts = (full or "").split()
    if not parts:
        return ANONYMOUS_NAME
    return parts[0] if len(parts) == 1 else f"{parts[0]} {parts[-1][0].upper()}."


def shown_name(person: Person, choice: str) -> str:
    if choice == Name.ANONYMOUS:
        return ANONYMOUS_NAME
    return person.name if choice == Name.FULL else short_name(person.name)


@transaction.atomic
def submit(person: Person, *, title: str, body: str, theme: str, name_display: str | None,
           website_consent: bool, consent: bool) -> Testimony:
    if consent is not True:
        refuse("consent_required", "Please agree to publication before sending.")
    title, body = (title or "").strip(), (body or "").strip()
    if not title or len(title) > TITLE_MAX:
        refuse("bad_title", f"Give it a title of up to {TITLE_MAX} characters.")
    if not BODY_MIN <= len(body) <= BODY_MAX:
        refuse("bad_body", f"Write between {BODY_MIN} and {BODY_MAX} characters.")
    theme = (theme or "").upper()
    if theme not in Testimony.Theme.values:
        theme = Testimony.Theme.OTHER
    if name_display is None:
        name_display = Name.SHORT if person.show_name_on_testimonies else Name.ANONYMOUS
    name_display = name_display.upper()
    if name_display not in Name.values:
        refuse("bad_name", "Choose how your name appears.")
    home = (CentreAffiliation.objects.filter(person=person, is_primary=True, left_at__isnull=True)
            .select_related("centre").first())
    return Testimony.objects.create(
        person=person, centre=home.centre if home else None, title=title, body=body, theme=theme,
        name_display=name_display, author_name=shown_name(person, name_display),
        website_consent=bool(website_consent), consented_at=timezone.now(), status=Status.SUBMITTED)


def _locked(t: Testimony) -> Testimony:
    return Testimony.objects.select_for_update().get(pk=t.pk)


@transaction.atomic
def approve_edit(t: Testimony) -> Testimony:
    """The writer accepts the editor's version: it goes live."""
    t = _locked(t)
    if t.status != Status.CHANGES_SUGGESTED or not t.suggested_body:
        refuse("no_suggestion", "There is no suggested change to approve.")
    t.body, t.suggested_body = t.suggested_body, ""
    t.status, t.published_at = Status.PUBLISHED, t.published_at or timezone.now()
    t.save()
    return t


@transaction.atomic
def keep_original(t: Testimony) -> Testimony:
    t = _locked(t)
    if t.status != Status.CHANGES_SUGGESTED:
        refuse("no_suggestion", "There is no suggested change.")
    t.suggested_body, t.writer_kept_original, t.status = "", True, Status.IN_REVIEW
    t.save()
    return t


@transaction.atomic
def withdraw(t: Testimony) -> Testimony:
    t = _locked(t)
    if t.status == Status.DECLINED:
        refuse("closed", "This testimony is closed.")
    if t.status != Status.WITHDRAWN:
        t.status = Status.WITHDRAWN
        t.save()
    return t


# --- Editors (staff, Perm.CONTENT) -----------------------------------------------------------
# D-380: the writer is told of each decision once push exists; until then
# the app shows the status on "My testimonies".


def _open(t: Testimony) -> None:
    if t.status in CLOSED:
        refuse("closed", "This testimony is closed.")


@transaction.atomic
def start_review(t: Testimony, staff: Account) -> Testimony:
    t = _locked(t)
    if t.status == Status.SUBMITTED:
        t.status, t.reviewed_by = Status.IN_REVIEW, staff
        t.save()
    return t


@transaction.atomic
def suggest_edit(t: Testimony, staff: Account, suggested: str, note: str = "") -> Testimony:
    t = _locked(t)
    _open(t)
    suggested = (suggested or "").strip()
    if not suggested or suggested == t.body:
        refuse("no_change", "Write the shortened version.")
    if len(suggested) > BODY_MAX:
        refuse("bad_body", f"Keep it to {BODY_MAX} characters.")
    t.suggested_body, t.editor_note = suggested, (note or "").strip()[:500]
    # Taken down while the writer decides: an edit is never live unapproved.
    t.status, t.reviewed_by = Status.CHANGES_SUGGESTED, staff
    t.save()
    return t


@transaction.atomic
def publish(t: Testimony, staff: Account, health_note: bool | None = None) -> Testimony:
    """Publishes the writer's own words, never an edit they have not approved."""
    t = _locked(t)
    _open(t)
    if t.status == Status.CHANGES_SUGGESTED:
        refuse("awaiting_writer", "The writer has not answered the suggested change.")
    if health_note is not None:
        t.health_note = health_note
    t.status, t.published_at, t.reviewed_by = Status.PUBLISHED, t.published_at or timezone.now(), staff
    t.save()
    return t


@transaction.atomic
def decline(t: Testimony, staff: Account, reason: str = "") -> Testimony:
    t = _locked(t)
    _open(t)
    t.status, t.decline_reason, t.reviewed_by = Status.DECLINED, (reason or "").strip()[:500], staff
    t.suggested_body = ""
    t.save()
    return t
