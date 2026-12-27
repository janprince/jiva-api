"""The Foundation's centres, for the websites and the app. Anyone may read
them; signing in adds whether it is the person's own centre, whether they
follow it, and the centre's group chat links."""

import math
from datetime import datetime, time, timedelta
from decimal import Decimal
from uuid import UUID

from django.db.models import Count, Prefetch, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Field, Query, Router, Schema

from apps.community.models import Centre, CentreAffiliation, CentreFollow, ServiceTime
from apps.content import services as content

from .security import bearer_auth, optional_bearer_auth, signed_in_account

router = Router(tags=["centres"], auth=optional_bearer_auth)


class LeaderOut(Schema):
    name: str
    title: str
    image: str | None


class ServiceTimeOut(Schema):
    title: str
    weekday: int = Field(description="1 Monday … 7 Sunday.")
    time: str = Field(description="HH:MM, the centre's local time.")
    duration_minutes: int
    next_starts_at: datetime = Field(description="This sitting's start while it is on, else the next one.")


class CentreOut(Schema):
    id: UUID
    slug: str
    name: str
    city: str
    address: str
    country: str
    description: str
    image: str | None
    leader: LeaderOut | None
    member_count: int
    contact_email: str
    contact_phone: str
    latitude: Decimal | None
    longitude: Decimal | None
    distance_km: float | None = Field(description="From `lat`/`lng` when given; null otherwise or without a map pin.")
    service_times: list[ServiceTimeOut] = Field(description="Regular weekly sittings, by weekday and time.")
    upcoming_events_count: int
    has_group_links: bool = Field(description="The centre has WhatsApp or Telegram groups.")
    whatsapp_link: str | None = Field(description="Signed-in people only.")
    telegram_link: str | None = Field(description="Signed-in people only.")
    is_my_centre: bool = Field(description="The person's primary centre. False for guests.")
    is_following: bool = Field(description="False for guests.")


class FollowOut(Schema):
    is_following: bool


def _image(asset) -> str | None:
    return (asset.thumbnail or None) if asset else None


def _distance_km(c: Centre, lat: float | None, lng: float | None) -> float | None:
    """Great-circle distance, to one decimal."""
    if lat is None or lng is None or c.latitude is None or c.longitude is None:
        return None
    p1, p2 = math.radians(lat), math.radians(float(c.latitude))
    dp, dl = p2 - p1, math.radians(float(c.longitude) - lng)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(6371 * 2 * math.asin(math.sqrt(a)), 1)


def next_start(weekday: int, at: time, now: datetime, minutes: int = 0) -> datetime:
    """When this weekly sitting next starts; while one is on (it started
    less than `minutes` ago), that one's start."""
    today = now.date()
    for ahead in range(8):
        day = today + timedelta(days=ahead)
        if day.isoweekday() != weekday:
            continue
        start = datetime.combine(day, at, tzinfo=now.tzinfo)
        if start + timedelta(minutes=minutes) > now:
            return start
    return datetime.combine(today + timedelta(days=7), at, tzinfo=now.tzinfo)


def _times(c: Centre, now: datetime) -> list[ServiceTimeOut]:
    return [ServiceTimeOut(title=s.title, weekday=s.weekday, time=s.starts_at.strftime("%H:%M"),
                           duration_minutes=s.duration_minutes, next_starts_at=next_start(s.weekday, s.starts_at, now, s.duration_minutes))
            for s in c.active_times]


def _mine(request) -> tuple[set, set]:
    """The person's primary centre and the centres they follow, as ids."""
    account = signed_in_account(request)
    if account is None:
        return set(), set()
    person = account.person
    primary = set(CentreAffiliation.objects.filter(person=person, is_primary=True, left_at__isnull=True)
                  .values_list("centre_id", flat=True))
    follows = set(CentreFollow.objects.filter(person=person).values_list("centre_id", flat=True))
    return primary, follows


def _out(c: Centre, *, signed_in: bool, primary: set, follows: set, upcoming: dict,
         lat: float | None = None, lng: float | None = None) -> CentreOut:
    leader = LeaderOut(name=c.leader_name, title=c.leader_title, image=_image(c.leader_image)) if c.leader_name else None
    return CentreOut(
        id=c.id, slug=c.slug, name=c.name, city=c.city, address=c.address, country=c.country,
        description=c.description, image=_image(c.image), leader=leader, member_count=c.members,
        contact_email=c.contact_email, contact_phone=c.contact_phone, latitude=c.latitude, longitude=c.longitude,
        distance_km=_distance_km(c, lat, lng), service_times=_times(c, timezone.now()),
        upcoming_events_count=upcoming.get(c.id, 0),
        has_group_links=bool(c.whatsapp_link or c.telegram_link),
        whatsapp_link=(c.whatsapp_link or None) if signed_in else None,
        telegram_link=(c.telegram_link or None) if signed_in else None,
        is_my_centre=c.id in primary, is_following=c.id in follows,
    )


def _centres():
    return (Centre.objects.filter(is_active=True).select_related("image", "leader_image")
            .prefetch_related(Prefetch("service_times", queryset=ServiceTime.objects.filter(is_active=True),
                                       to_attr="active_times"))
            .annotate(members=Count("affiliations", filter=Q(affiliations__left_at__isnull=True), distinct=True)))


def _upcoming_counts(centre_ids) -> dict:
    rows = (content.upcoming_events().filter(centre_id__in=centre_ids).values("centre_id")
            .annotate(n=Count("id")).values_list("centre_id", "n"))
    return dict(rows)


def _lookup(identifier: str) -> dict:
    """By id or slug: the app keeps ids, links and websites use slugs."""
    try:
        return {"pk": UUID(identifier)}
    except ValueError:
        return {"slug": identifier}


@router.get("", response=list[CentreOut], summary="Centres")
def list_centres(request, lat: float | None = Query(None, ge=-90, le=90), lng: float | None = Query(None, ge=-180, le=180)):
    """By name, or nearest first when `lat` and `lng` are given (centres
    without a map pin come last)."""
    centres = list(_centres().order_by("name"))
    primary, follows = _mine(request)
    upcoming = _upcoming_counts([c.id for c in centres])
    signed_in = signed_in_account(request) is not None
    rows = [_out(c, signed_in=signed_in, primary=primary, follows=follows, upcoming=upcoming, lat=lat, lng=lng)
            for c in centres]
    if lat is not None and lng is not None:
        rows.sort(key=lambda r: (r.distance_km is None, r.distance_km or 0))
    return rows


@router.get("/{identifier}", response=CentreOut, summary="A centre", description="By id or slug.")
def get_centre(request, identifier: str, lat: float | None = Query(None, ge=-90, le=90),
               lng: float | None = Query(None, ge=-180, le=180)):
    centre = get_object_or_404(_centres(), **_lookup(identifier))
    primary, follows = _mine(request)
    return _out(centre, signed_in=signed_in_account(request) is not None, primary=primary, follows=follows,
                upcoming=_upcoming_counts([centre.id]), lat=lat, lng=lng)


@router.put("/{identifier}/follow", response=FollowOut, auth=bearer_auth, summary="Follow a centre")
def follow(request, identifier: str):
    centre = get_object_or_404(Centre.objects.filter(is_active=True), **_lookup(identifier))
    CentreFollow.objects.get_or_create(person=signed_in_account(request).person, centre=centre)
    return FollowOut(is_following=True)


@router.delete("/{identifier}/follow", response=FollowOut, auth=bearer_auth, summary="Stop following a centre")
def unfollow(request, identifier: str):
    centre = get_object_or_404(Centre, **_lookup(identifier))
    CentreFollow.objects.filter(person=signed_in_account(request).person, centre=centre).delete()
    return FollowOut(is_following=False)
