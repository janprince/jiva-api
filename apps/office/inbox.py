"""
The website inbox: forms from people who are not signed in, and what staff
do with them.

Accepting a centre or Foundation sign-up makes the sender a person (the one
already on file when the email signs in to an account, or the name and phone
match, or the email belongs to one person with no account; otherwise a new
person) with an active Foundation membership, and for a centre, a place in
that centre. The centre's welcome goes by SMS to Ghana numbers, by email to
anyone else.
"""

import logging

from django.conf import settings
from django.core import signing
from django.db import transaction
from django.utils import timezone

from apps.community.models import CentreAffiliation
from apps.core import mail
from apps.identity import accounts
from apps.identity.models import Account
from apps.memberships import services as memberships
from apps.memberships.models import MembershipSource
from apps.messaging import sms
from apps.people.models import ContactPoint, Person

from .consultations import main_phone
from .models import Request, RequestKind, RequestStatus, Subscription, SubscriptionList

log = logging.getLogger(__name__)


class InboxRefused(Exception):
    pass


# --- Who a form is from ----------------------------------------------------------------


def _by_name_and_phone(name: str, phone: str) -> Person | None:
    if not phone:
        return None
    candidates = Person.objects.filter(contact_points__kind=ContactPoint.Kind.PHONE,
                                       contact_points__value=phone).distinct().order_by("created_at")
    return next((p for p in candidates if p.name.lower() == name.lower()), None)


def person_for(req: Request) -> Person:
    """The person a form's sender is, found or made (see the module notes)."""
    if req.person_id:
        return req.person
    person = None
    if req.email:
        account = accounts.account_for_email(req.email)
        person = account.person if account else None
    person = person or _by_name_and_phone(req.name, req.phone)
    person = person or (accounts.claimable_person(req.email) if req.email else None)
    if person is None:
        first, _, rest = req.name.partition(" ")
        person = Person.objects.create(display_name=req.name[:255], given_name=first[:150], family_name=rest[:150])
    kinds = set(person.contact_points.values_list("kind", flat=True))
    if req.phone and ContactPoint.Kind.PHONE not in kinds:
        ContactPoint.objects.create(person=person, kind=ContactPoint.Kind.PHONE, value=req.phone, is_primary=True)
    if req.email and ContactPoint.Kind.EMAIL not in kinds:
        ContactPoint.objects.create(person=person, kind=ContactPoint.Kind.EMAIL, value=req.email, is_primary=True)
    return person


# --- Staff actions ---------------------------------------------------------------------


def _locked(req: Request) -> Request:
    return Request.objects.select_for_update(of=("self",)).select_related("centre", "person").get(pk=req.pk)


def _close(req: Request, status: str, staff: Account) -> None:
    req.status, req.handled_by, req.handled_at = status, staff, timezone.now()
    req.save()


@transaction.atomic
def mark_reviewed(req: Request, *, staff: Account) -> Request:
    req = _locked(req)
    if req.status == RequestStatus.NEW:
        _close(req, RequestStatus.REVIEWED, staff)
    return req


@transaction.atomic
def decline(req: Request, *, staff: Account, note: str = "") -> Request:
    req = _locked(req)
    if req.kind == RequestKind.CONTACT:
        raise InboxRefused("A message is read, not declined.")
    if req.status in (RequestStatus.ACCEPTED, RequestStatus.DECLINED):
        raise InboxRefused("This has already been decided.")
    if note.strip():
        req.details = {**req.details, "staff_note": note.strip()}
    _close(req, RequestStatus.DECLINED, staff)
    return req


@transaction.atomic
def accept(req: Request, *, staff: Account) -> tuple[Request, str]:
    """Accept a volunteer, centre or Foundation sign-up. Returns (request, a
    note for staff about the welcome message)."""
    req = _locked(req)
    if req.kind == RequestKind.CONTACT:
        raise InboxRefused("A message is read, not accepted.")
    if req.status in (RequestStatus.ACCEPTED, RequestStatus.DECLINED):
        raise InboxRefused("This has already been decided.")
    note = ""
    if req.kind in (RequestKind.JOIN_CENTRE, RequestKind.JOIN_FOUNDATION):
        person = person_for(req)
        req.person = person
        memberships.join_foundation(person, actor=staff, source=MembershipSource.OFFICE)
        if req.kind == RequestKind.JOIN_CENTRE:
            _place_in_centre(person, req.centre)
            note = "welcome"  # sent after commit
    _close(req, RequestStatus.ACCEPTED, staff)
    if note:
        person, centre, name, email = req.person, req.centre, req.name, req.email
        transaction.on_commit(lambda: welcome_to_centre(person, centre, name, email))
        note = _welcome_route(req.person, req.email)
    return req, note


def _place_in_centre(person: Person, centre) -> None:
    a = CentreAffiliation.objects.select_for_update().filter(person=person, centre=centre).first()
    has_primary = CentreAffiliation.objects.filter(person=person, is_primary=True, left_at__isnull=True).exists()
    if a is None:
        CentreAffiliation.objects.create(person=person, centre=centre, is_primary=not has_primary,
                                         joined_at=timezone.now())
    elif a.left_at:
        a.left_at, a.joined_at = None, timezone.now()
        a.save(update_fields=["left_at", "joined_at", "updated_at"])


def _welcome_route(person: Person, email: str) -> str:
    phone = main_phone(person)
    if phone and sms.is_ghana(phone):
        return "The welcome is being texted to them."
    if email:
        return "The welcome is being emailed to them."
    return "No welcome sent: no Ghana phone number and no email."


def welcome_to_centre(person: Person, centre, name: str, email: str) -> None:
    """Never raises: a failed welcome is logged, the acceptance stands."""
    first = (person.given_name or name.split(" ")[0]).strip()
    phone = main_phone(person)
    try:
        if phone and sms.is_ghana(phone):
            text = f"Dear {first}, welcome to {centre.name}!"
            if centre.whatsapp_link:
                text += f" Join our WhatsApp group: {centre.whatsapp_link}"
            sms.send_sms(phone, text)
        elif email:
            mail.send_templated("office/email/centre_welcome", email, {
                "name": first, "centre": centre.name, "whatsapp_link": centre.whatsapp_link,
                "telegram_link": centre.telegram_link})
    except Exception:
        log.exception("The centre welcome could not be sent")


def notify_team(req: Request) -> None:
    """Email a contact-form message to the team of the site it came from.
    Best effort: the message is already in the inbox."""
    to = settings.INBOX_NOTIFY.get(req.details.get("site", ""), "")
    if not to:
        return
    try:
        mail.send_templated("office/email/new_message", to, {
            "sender": req.name, "email": req.email, "subject": req.details.get("subject", ""),
            "message": req.message, "site": req.details.get("site", "")}, reply_to=[req.email])
    except Exception:
        log.exception("The message notification could not be sent")


# --- Newsletter ----------------------------------------------------------------------------

_SALT = "subscription.unsubscribe"


def subscribe(email: str, list_: str, *, source: str = "", person: Person | None = None) -> Subscription:
    """Subscribe (or subscribe again). Idempotent. A first sign-up to the Inner
    Space letters gets the first letter; signing up again does not."""
    sub, created = Subscription.objects.get_or_create(
        list=list_, email=email, defaults={"consented_at": timezone.now(), "source": source[:50], "person": person})
    if not created and sub.unsubscribed_at:
        sub.unsubscribed_at, sub.consented_at = None, timezone.now()
        sub.save(update_fields=["unsubscribed_at", "consented_at", "updated_at"])
    if created and list_ == SubscriptionList.INNER_SPACE_LEADS:
        transaction.on_commit(lambda: first_letter(sub))
    return sub


def unsubscribe_link(sub: Subscription) -> str:
    return f"{settings.UNSUBSCRIBE_URL}{unsubscribe_token(sub)}"


def first_letter(sub: Subscription) -> None:
    """Best effort: a letter that fails to send is logged, the sign-up stands."""
    link = unsubscribe_link(sub)
    try:
        mail.send_templated("office/email/first_letter", sub.email, {
            "inner_space_url": f"{settings.DR_JAN_SITE_URL}/inner-space", "unsubscribe_url": link},
            from_email=settings.DR_JAN_FROM_EMAIL or None,
            headers={"List-Unsubscribe": f"<{link}>"})
    except Exception:
        log.exception("The first letter could not be sent")
        return
    Subscription.objects.filter(pk=sub.pk).update(sequence_step=1)


def unsubscribe_token(sub: Subscription) -> str:
    """For the link in every letter: unsubscribes without signing in."""
    return signing.dumps(str(sub.pk), salt=_SALT)


def unsubscribe(token: str) -> Subscription | None:
    try:
        pk = signing.loads(token, salt=_SALT)
    except signing.BadSignature:
        return None
    sub = Subscription.objects.filter(pk=pk).first()
    if sub and not sub.unsubscribed_at:
        sub.unsubscribed_at = timezone.now()
        sub.save(update_fields=["unsubscribed_at", "updated_at"])
    return sub
