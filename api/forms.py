"""Forms the public sends from the websites and the app: no sign-in needed
(a signed-in caller is used as themselves). Each is limited per address."""

from datetime import date
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction
from ninja import Field, Router, Schema, Status
from ninja.errors import HttpError

from apps.community.models import Centre
from apps.content.models import Site
from apps.core import ratelimit
from apps.memberships import services as memberships
from apps.office import consultations, inbox
from apps.office.models import (
    ConsultationMode, HeardFrom, Request, RequestKind, RequestStatus, SubscriptionList, VolunteerOpportunity,
)
from apps.people.models import Weekday
from apps.people.normalize import normalize_phone

from .security import optional_bearer_auth, signed_in_account

router = Router(tags=["forms"])


def limited(request, scope: str, limit: int = 10, period: int = 3600) -> None:
    if not ratelimit.allow(scope, ratelimit.client_ip(request) or "unknown", limit=limit, period=period):
        raise HttpError(429, "Too many requests from here. Please try again later.")


def phone_or_422(value: str, field: str = "phone", required: bool = True) -> str:
    if not value.strip() and not required:
        return ""
    try:
        return normalize_phone(value)
    except ValidationError:
        raise ValidationError({field: ["Enter a valid phone number, e.g. 024 412 3456 or +44 7400 123456."]}) from None


class ConsultationRequestIn(Schema):
    full_name: str = Field(..., min_length=2, max_length=255)
    phone: str = Field(..., max_length=40)
    email: str = Field("", max_length=254)
    date_of_birth: date | None = None
    day_of_birth: str = Field("", description="A weekday, only when the date of birth is not known.")
    profession: str = Field(..., min_length=1, max_length=255)
    hometown: str = Field(..., min_length=1, max_length=255)
    religion: str = Field(..., min_length=1, max_length=255)
    residence: str = Field(..., min_length=1, max_length=255)
    heard_from: str = Field("", description=", ".join(HeardFrom.values))
    heard_detail: str = Field("", max_length=255)
    preferred_mode: str = Field("", description="ONSITE or REMOTE")
    note: str = Field("", max_length=5000)


class ConsultationRequestOut(Schema):
    id: str
    status: str
    received: bool = Field(..., description="False when an earlier request is still waiting; nothing new was made.")


@router.post("/consultations", response={201: ConsultationRequestOut, 200: ConsultationRequestOut},
             auth=optional_bearer_auth, summary="Ask for a consultation")
def request_consultation(request, body: ConsultationRequestIn):
    """The public booking form. The office books a date and texts it. A
    second request while the first is still waiting changes nothing (200)."""
    limited(request, "consultation")
    errors = {}
    if body.day_of_birth and body.day_of_birth not in Weekday.values:
        errors["day_of_birth"] = ["Choose a weekday."]
    if body.heard_from and body.heard_from not in HeardFrom.values:
        errors["heard_from"] = ["Choose one of the listed answers."]
    if body.preferred_mode and body.preferred_mode not in ConsultationMode.values:
        errors["preferred_mode"] = ["Choose ONSITE or REMOTE."]
    if errors:
        raise ValidationError(errors)
    form = consultations.BookingForm(**{**body.dict(), "phone": phone_or_422(body.phone)})
    consultation, created = consultations.submit_request(form, signed_in_account(request))
    return Status(201 if created else 200,
                  ConsultationRequestOut(id=str(consultation.id), status=consultation.status, received=created))


# --- Website inbox ---------------------------------------------------------------------


class SentOut(Schema):
    id: str
    status: str


def _email_or_422(value: str, field: str = "email", required: bool = True) -> str:
    from django.core.validators import validate_email

    value = (value or "").strip().lower()
    if not value and not required:
        return ""
    try:
        validate_email(value)
    except ValidationError:
        raise ValidationError({field: ["Enter a valid email address."]}) from None
    return value


def _person(request):
    account = signed_in_account(request)
    return account.person if account else None


def _new_request(request, kind: str, **fields) -> Request:
    return Request.objects.create(kind=kind, person=_person(request), **fields)


class MessageIn(Schema):
    name: str = Field(..., min_length=2, max_length=255)
    email: str = Field(..., max_length=254)
    subject: str = Field("", max_length=255)
    message: str = Field(..., min_length=10, max_length=10000)
    site: Site = Field(Site.FOUNDATION, description="Which website's contact form it came from.")


@router.post("/messages", response={201: SentOut}, auth=optional_bearer_auth, summary="Send a message")
def send_message(request, body: MessageIn):
    """Kept in the staff inbox, and emailed to that website's team (with the
    sender as the reply-to address)."""
    limited(request, "message")
    req = _new_request(request, RequestKind.CONTACT, name=" ".join(body.name.split()),
                       email=_email_or_422(body.email), message=body.message.strip(),
                       details={"subject": body.subject.strip(), "site": body.site})
    transaction.on_commit(lambda: inbox.notify_team(req))
    return Status(201, SentOut(id=str(req.id), status=req.status))


class VolunteerIn(Schema):
    name: str = Field(..., min_length=2, max_length=255)
    email: str = Field(..., max_length=254)
    phone: str = Field("", max_length=40)
    availability: str = Field("", max_length=255)
    skills: str = Field("", max_length=2000)
    centre_preference: str = Field("", max_length=255)
    opportunity_id: UUID | None = None
    message: str = Field("", max_length=5000)


@router.post("/volunteer-applications", response={201: SentOut}, auth=optional_bearer_auth,
             summary="Apply to volunteer")
def apply_to_volunteer(request, body: VolunteerIn):
    limited(request, "volunteer")
    details = {"availability": body.availability.strip(), "skills": body.skills.strip(),
               "centre_preference": body.centre_preference.strip()}
    if body.opportunity_id:
        opportunity = VolunteerOpportunity.objects.filter(id=body.opportunity_id, is_active=True).first()
        if opportunity is None:
            raise ValidationError({"opportunity_id": ["This opportunity is not open."]})
        details |= {"opportunity_id": str(opportunity.id), "opportunity": opportunity.title}
    req = _new_request(request, RequestKind.VOLUNTEER, name=" ".join(body.name.split()),
                       email=_email_or_422(body.email), phone=phone_or_422(body.phone, required=False),
                       message=body.message.strip(), details=details)
    return Status(201, SentOut(id=str(req.id), status=req.status))


class JoinCentreIn(Schema):
    centre: str = Field(..., description="The centre's slug.")
    name: str = Field(..., min_length=2, max_length=255)
    email: str = Field(..., max_length=254)
    phone: str = Field("", max_length=40)
    message: str = Field("", max_length=5000)


@router.post("/centre-requests", response={201: SentOut}, auth=optional_bearer_auth, summary="Ask to join a centre")
def ask_to_join_centre(request, body: JoinCentreIn):
    """The centre's team accepts it; the person is then welcomed by SMS (Ghana
    numbers) or, with another number or none, by email with the centre's group links."""
    limited(request, "centre-request")
    centre = Centre.objects.filter(slug=body.centre, is_active=True).first()
    if centre is None:
        raise ValidationError({"centre": ["Choose one of our centres."]})
    req = _new_request(request, RequestKind.JOIN_CENTRE, centre=centre, name=" ".join(body.name.split()),
                       email=_email_or_422(body.email), phone=phone_or_422(body.phone, required=False),
                       message=body.message.strip())
    return Status(201, SentOut(id=str(req.id), status=req.status))


class JoinFoundationIn(Schema):
    name: str = Field(..., min_length=2, max_length=150)
    email: str = Field(..., max_length=254)
    phone: str = Field("", max_length=40)
    country: str = Field(..., min_length=2, max_length=100)
    region: str = Field("", max_length=100)


@router.post("/foundation-registrations", response={201: SentOut, 200: SentOut}, auth=optional_bearer_auth,
             summary="Join the Foundation (website form)")
def register_for_foundation(request, body: JoinFoundationIn):
    """For guests; staff accept it. A signed-in caller joins at once (as
    POST /v1/me/memberships/foundation). The same email again while the first
    waits returns the first (200)."""
    limited(request, "foundation")
    person = _person(request)
    if person is not None:
        memberships.join_foundation(person)
        return Status(200, SentOut(id=str(person.id), status=RequestStatus.ACCEPTED))
    email = _email_or_422(body.email)
    waiting = Request.objects.filter(kind=RequestKind.JOIN_FOUNDATION, email=email,
                                     status__in=[RequestStatus.NEW, RequestStatus.REVIEWED]).first()
    if waiting:
        return Status(200, SentOut(id=str(waiting.id), status=waiting.status))
    req = _new_request(request, RequestKind.JOIN_FOUNDATION, name=" ".join(body.name.split()), email=email,
                       phone=phone_or_422(body.phone, required=False),
                       details={"country": body.country.strip(), "region": body.region.strip()})
    return Status(201, SentOut(id=str(req.id), status=req.status))


# --- Newsletter ------------------------------------------------------------------------


class SubscribeIn(Schema):
    email: str = Field(..., max_length=254)
    list: str = Field(SubscriptionList.FOUNDATION_NEWS, description=", ".join(SubscriptionList.values))
    source: str = Field("", max_length=50, description="Where they signed up, e.g. jancosmicfoundation.org.")


class SubscribedOut(Schema):
    email: str
    list: str
    subscribed: bool


@router.post("/subscriptions", response=SubscribedOut, auth=optional_bearer_auth, summary="Subscribe to a newsletter")
def subscribe(request, body: SubscribeIn):
    limited(request, "subscribe", limit=20)
    if body.list not in SubscriptionList.values:
        raise ValidationError({"list": ["Unknown list."]})
    sub = inbox.subscribe(_email_or_422(body.email), body.list, source=body.source, person=_person(request))
    return SubscribedOut(email=sub.email, list=sub.list, subscribed=sub.unsubscribed_at is None)


class UnsubscribeIn(Schema):
    token: str


@router.post("/subscriptions/unsubscribe", response=SubscribedOut, auth=None, summary="Unsubscribe")
def unsubscribe(request, body: UnsubscribeIn):
    """With the token from the link in a letter; no sign-in."""
    sub = inbox.unsubscribe(body.token)
    if sub is None:
        raise HttpError(404, "This unsubscribe link is not valid.")
    return SubscribedOut(email=sub.email, list=sub.list, subscribed=False)


# --- Volunteer opportunities -------------------------------------------------------------


class OpportunityOut(Schema):
    id: UUID
    title: str
    description: str
    location: str
    commitment: str
    skills: list


@router.get("/volunteer-opportunities", response=list[OpportunityOut], auth=None, summary="Ways to volunteer")
def volunteer_opportunities(request):
    return VolunteerOpportunity.objects.filter(is_active=True)
