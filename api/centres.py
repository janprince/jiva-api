"""The Foundation's centres, for the websites and the app (public)."""

from decimal import Decimal

from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from ninja import Router, Schema

from apps.community.models import Centre

router = Router(tags=["centres"], auth=None)


class LeaderOut(Schema):
    name: str
    title: str
    image: str | None


class CentreOut(Schema):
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


def _image(asset) -> str | None:
    return (asset.thumbnail or None) if asset else None


def _out(c: Centre) -> CentreOut:
    leader = LeaderOut(name=c.leader_name, title=c.leader_title, image=_image(c.leader_image)) if c.leader_name else None
    return CentreOut(slug=c.slug, name=c.name, city=c.city, address=c.address, country=c.country,
                     description=c.description, image=_image(c.image), leader=leader, member_count=c.members,
                     contact_email=c.contact_email, contact_phone=c.contact_phone, latitude=c.latitude,
                     longitude=c.longitude)


def _centres():
    return (Centre.objects.filter(is_active=True).select_related("image", "leader_image")
            .annotate(members=Count("affiliations", filter=Q(affiliations__left_at__isnull=True))))


@router.get("", response=list[CentreOut], summary="Centres")
def list_centres(request):
    return [_out(c) for c in _centres().order_by("name")]


@router.get("/{slug}", response=CentreOut, summary="A centre")
def get_centre(request, slug: str):
    return _out(get_object_or_404(_centres(), slug=slug))
