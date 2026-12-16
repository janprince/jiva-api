"""
The app's three sections (teachings, foundation updates, Inner Space studies),
announcements, events, campaigns and website blocks.

Everything here can be read without signing in; signing in adds saved items,
progress, dismissed announcements, RSVPs, and opens SIGNED_IN and members-only
items. Locked items are listed without their body or playable ids (see
apps/content/services.py).
"""

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from django.shortcuts import get_object_or_404
from ninja import Field, Query, Router, Schema, Status
from ninja.errors import HttpError

from apps.content import services
from apps.content.models import Campaign, Channel, ContentItem, Event, EventRsvp, Inspiration, SiteBlock, Tag
from apps.content.services import ItemLocked, RsvpRefused
from apps.core.models import PublishStatus
from apps.memberships.services import Viewer
from apps.payments import services as payments

from .security import bearer_auth, optional_bearer_auth, signed_in_account

router = Router(tags=["content"], auth=optional_bearer_auth)
events_router = Router(tags=["events"], auth=optional_bearer_auth)
campaigns_router = Router(tags=["campaigns"], auth=optional_bearer_auth)
inspirations_router = Router(tags=["inspirations"], auth=None)

LOCKED_MESSAGE = "Sign in or join the program to open this."


def _viewer(request) -> Viewer:
    return Viewer.of(signed_in_account(request))


def _image(asset) -> str | None:
    return (asset.thumbnail or None) if asset else None


# --- Schemas ---------------------------------------------------------------------


class ChannelOut(Schema):
    code: str
    name: str
    description: str


class TagOut(Schema):
    slug: str
    name: str


class ItemCardOut(Schema):
    """An item in a feed. Never carries the body or playable ids."""

    id: UUID
    channel: str
    type: str
    slug: str
    title: str
    summary: str
    language: str
    cover_image: str | None
    thumbnail: str | None
    duration_sec: int | None
    published_at: datetime
    tags: list[str]
    link_url: str | None
    link_label: str | None
    locked: bool
    saved: bool
    position_sec: int
    completed: bool


class FeedOut(Schema):
    items: list[ItemCardOut]
    next_cursor: str | None = Field(description="Pass as `cursor` for the next page; null at the end.")


class MediaOut(Schema):
    role: str
    kind: str
    language: str
    title: str
    provider: str
    provider_id: str
    duration_sec: int | None
    thumbnail: str | None


class ItemOut(ItemCardOut):
    body: str
    author: str | None
    media: list[MediaOut]


class ProgressIn(Schema):
    position_sec: int = Field(ge=0)
    completed: bool = False


class ProgressOut(Schema):
    content_item_id: UUID
    position_sec: int
    completed_at: datetime | None


class SiteBlockOut(Schema):
    kind: str
    title: str
    subtitle: str
    body: str
    image: str | None
    link_url: str | None = Field(None, description="A gallery video's address.")
    occurred_on: date | None = Field(None, description="When a gallery photo or video was taken.")
    position: int


class CentreRefOut(Schema):
    slug: str
    name: str


class EventOut(Schema):
    slug: str
    title: str
    summary: str
    cover_image: str | None
    starts_at: datetime
    ends_at: datetime | None
    location: str
    address: str
    centre: CentreRefOut | None
    capacity: int | None
    going_count: int
    spots_left: int | None
    registration_url: str | None
    status: str
    my_rsvp: str | None


class EventDetailOut(EventOut):
    body: str


class RsvpIn(Schema):
    status: Literal["GOING", "INTERESTED", "NOT_GOING"]


class RsvpOut(Schema):
    status: str
    going_count: int


class CampaignOut(Schema):
    slug: str
    title: str
    summary: str
    cover_image: str | None
    type: str
    goal_amount_minor: int
    currency: str
    impact_statement: str
    status: str
    raised_minor: int = Field(..., description="Confirmed gifts in the campaign's currency, less refunds.")
    gift_count: int
    donor_count: int = Field(..., description="Each donor once.")


class CampaignDetailOut(CampaignOut):
    body: str
    gallery: list[str] = Field(..., description="Image addresses, in order.")


# --- Builders --------------------------------------------------------------------


def _card(viewer: Viewer, item: ContentItem, *, saved: set, progress: dict, **extra) -> dict:
    primary = services.primary_media(item)
    p = progress.get(item.id)
    return dict(
        id=item.id, channel=item.channel.code, type=item.type, slug=item.slug, title=item.title,
        summary=item.summary, language=item.language, cover_image=_image(item.cover),
        thumbnail=_image(primary) or _image(item.cover), duration_sec=primary.duration_sec if primary else None,
        published_at=item.published_at, tags=[ct.tag.slug for ct in item.content_tags.all()],
        link_url=item.link_url or None, link_label=item.link_label or None,
        locked=services.item_locked(viewer, item), saved=item.id in saved,
        position_sec=p.position_sec if p else 0, completed=bool(p and p.completed_at), **extra,
    )


def _cards(viewer: Viewer, items) -> list[dict]:
    saved, progress = services.state_for(viewer, items)
    return [_card(viewer, i, saved=saved, progress=progress) for i in items]


def _live_item_by_id(item_id: UUID) -> ContentItem:
    return get_object_or_404(services.live_items(), id=item_id)


def _event_out(event: Event, my_rsvp: str | None, **extra) -> dict:
    return dict(
        slug=event.slug, title=event.title, summary=event.summary, cover_image=_image(event.cover),
        starts_at=event.starts_at, ends_at=event.ends_at, location=event.location, address=event.address,
        centre=CentreRefOut(slug=event.centre.slug, name=event.centre.name) if event.centre else None,
        capacity=event.capacity, going_count=event.going_count,
        spots_left=max(0, event.capacity - event.going_count) if event.capacity is not None else None,
        registration_url=event.registration_url or None, status=event.status, my_rsvp=my_rsvp, **extra,
    )


def _campaign_out(c: Campaign, totals: dict, **extra) -> dict:
    raised, gifts, donors = totals.get(c.id, (0, 0, 0))
    return dict(
        raised_minor=raised, gift_count=gifts, donor_count=donors,
        slug=c.slug, title=c.title, summary=c.summary, cover_image=_image(c.cover), type=c.type,
        goal_amount_minor=c.goal_amount_minor, currency=c.currency, impact_statement=c.impact_statement,
        status=c.status, **extra,
    )


# --- Channels, tags, feeds -----------------------------------------------------------


@router.get("/channels", response=list[ChannelOut], summary="The app's sections")
def list_channels(request):
    return Channel.objects.filter(is_active=True)


@router.get("/tags", response=list[TagOut], summary="Topics")
def list_tags(request):
    return Tag.objects.all()


class FeedFilters(Schema):
    channel: str | None = Field(None, description="MASTER, FOUNDATION or INNER_SPACE")
    type: str | None = Field(None, description="TEACHING, ARTICLE, UPDATE, ANNOUNCEMENT, QUOTE or INTERVIEW")
    tag: str | None = Field(None, description="A tag's slug")
    q: str | None = Field(None, max_length=100, description="Words in the title or summary")
    cursor: str | None = None
    limit: int = Field(20, ge=1, le=services.FEED_MAX)


@router.get("/items", response=FeedOut, summary="A feed, newest first")
def list_items(request, filters: Query[FeedFilters]):
    viewer = _viewer(request)
    try:
        items, next_cursor = services.feed(
            channel=filters.channel, type=filters.type, tag=filters.tag, query=filters.q,
            cursor=filters.cursor, limit=filters.limit,
        )
    except ValueError:
        raise HttpError(400, "Invalid cursor") from None
    return FeedOut(items=_cards(viewer, items), next_cursor=next_cursor)


@router.get("/channels/{channel}/items/{slug}", response=ItemOut, summary="An item to read, watch or listen to",
            description="403 when the item is locked for the viewer; feeds still list it.")
def get_item(request, channel: str, slug: str):
    viewer = _viewer(request)
    item = services.live_item(channel, slug)
    if item is None:
        raise HttpError(404, "Not found")
    try:
        item = services.open_item(viewer, item)
    except ItemLocked:
        raise HttpError(403, LOCKED_MESSAGE) from None
    saved, progress = services.state_for(viewer, [item])
    return _card(
        viewer, item, saved=saved, progress=progress, body=item.body,
        author=item.author.name if item.author else None,
        media=[
            MediaOut(role=m.role, kind=m.media_asset.kind, language=m.media_asset.language, title=m.media_asset.title,
                     provider=m.media_asset.provider, provider_id=m.media_asset.provider_id,
                     duration_sec=m.media_asset.duration_sec, thumbnail=_image(m.media_asset))
            for m in item.media.all()
        ],
    )


@router.get("/announcements", response=list[ItemCardOut], summary="Current announcements")
def list_announcements(request):
    """Live announcements the viewer may open and has not dismissed."""
    viewer = _viewer(request)
    return _cards(viewer, services.announcements(viewer))


@router.post("/announcements/{item_id}/dismiss", response={204: None}, auth=bearer_auth,
             summary="Stop showing an announcement")
def dismiss_announcement(request, item_id: UUID):
    item = get_object_or_404(services.live_items(), id=item_id, type=ContentItem.Type.ANNOUNCEMENT)
    services.dismiss(_viewer(request), item)
    return Status(204, None)


# --- Saved and progress ------------------------------------------------------------------


@router.put("/items/{item_id}/saved", response={204: None}, auth=bearer_auth, summary="Save an item")
def save_item(request, item_id: UUID):
    services.set_saved(_viewer(request), _live_item_by_id(item_id), True)
    return Status(204, None)


@router.delete("/items/{item_id}/saved", response={204: None}, auth=bearer_auth, summary="Unsave an item")
def unsave_item(request, item_id: UUID):
    services.set_saved(_viewer(request), _live_item_by_id(item_id), False)
    return Status(204, None)


@router.put("/items/{item_id}/progress", response=ProgressOut, auth=bearer_auth, summary="Save watch progress")
def save_progress(request, item_id: UUID, body: ProgressIn):
    """Send on pause and every 30–60 seconds while playing, not on every tick."""
    try:
        p = services.save_progress(_viewer(request), _live_item_by_id(item_id),
                                   position_sec=body.position_sec, completed=body.completed)
    except ItemLocked:
        raise HttpError(403, LOCKED_MESSAGE) from None
    return ProgressOut(content_item_id=item_id, position_sec=p.position_sec, completed_at=p.completed_at)


@router.get("/me/saved", response=list[ItemCardOut], auth=bearer_auth, summary="Saved items, newest first")
def my_saved(request):
    viewer = _viewer(request)
    return _cards(viewer, services.saved_items(viewer))


@router.get("/me/continue", response=list[ItemCardOut], auth=bearer_auth, summary="Continue watching")
def my_continue(request):
    viewer = _viewer(request)
    return _cards(viewer, [item for item, _ in services.continue_watching(viewer)])


# --- Website blocks -------------------------------------------------------------------------


@router.get("/site-blocks", response=list[SiteBlockOut], auth=None, summary="Website blocks")
def list_site_blocks(request, site: SiteBlock.Site, kind: SiteBlock.Kind | None = None):
    qs = SiteBlock.objects.filter(site=site, status=PublishStatus.PUBLISHED).select_related("image")
    if kind:
        qs = qs.filter(kind=kind)
    return [
        SiteBlockOut(kind=b.kind, title=b.title, subtitle=b.subtitle, body=b.body, image=_image(b.image),
                     link_url=b.link_url or None, occurred_on=b.occurred_on, position=b.position)
        for b in qs
    ]


# --- Events --------------------------------------------------------------------------------


@events_router.get("", response=list[EventOut], summary="Events")
def list_events(request, when: Literal["upcoming", "past"] = "upcoming", limit: int = Query(20, ge=1, le=100)):
    """Upcoming events soonest first, or past events most recent first.
    Cancelled events are included, marked by `status`."""
    viewer = _viewer(request)
    events = list((services.upcoming_events() if when == "upcoming" else services.past_events())[:limit])
    mine = services.rsvps_for(viewer, events)
    return [_event_out(e, mine.get(e.id)) for e in events]


@events_router.get("/{slug}", response=EventDetailOut, summary="An event")
def get_event(request, slug: str):
    viewer = _viewer(request)
    event = get_object_or_404(services.published_events(), slug=slug)
    return _event_out(event, services.rsvps_for(viewer, [event]).get(event.id), body=event.body)


@events_router.put("/{slug}/rsvp", response=RsvpOut, auth=bearer_auth, summary="Answer an event",
                   description="409 when the event is full or not taking answers.")
def rsvp(request, slug: str, body: RsvpIn):
    event = get_object_or_404(Event.objects.exclude(status=Event.Status.DRAFT), slug=slug)
    try:
        answer = services.rsvp(_viewer(request), event, body.status)
    except RsvpRefused as e:
        raise HttpError(409, str(e)) from None
    going = EventRsvp.objects.filter(event=event, status=EventRsvp.Status.GOING).count()
    return RsvpOut(status=answer.status, going_count=going)


# --- Campaigns -----------------------------------------------------------------------------


@campaigns_router.get("", response=list[CampaignOut], summary="Campaigns taking donations")
def list_campaigns(request):
    campaigns = list(services.active_campaigns())
    totals = payments.campaign_totals(campaigns)
    return [_campaign_out(c, totals) for c in campaigns]


@campaigns_router.get("/{slug}", response=CampaignDetailOut, summary="A campaign")
def get_campaign(request, slug: str):
    campaign = get_object_or_404(services.visible_campaigns(), slug=slug)
    gallery = [i.image.thumbnail for i in campaign.images.select_related("image") if i.image.thumbnail]
    return _campaign_out(campaign, payments.campaign_totals([campaign]), body=campaign.body, gallery=gallery)


# --- Daily inspiration ---------------------------------------------------------------


class RelatedItemOut(Schema):
    channel: str
    slug: str
    title: str


class InspirationAudioOut(Schema):
    provider: str
    provider_id: str
    duration_sec: int | None


class InspirationOut(Schema):
    id: UUID
    date: date
    title: str = Field(description="The headline; the quote when no title was written.")
    quote: str
    author: str
    reflection: str
    cover_image: str | None
    related_item: RelatedItemOut | None = Field(description="A teaching to go deeper, when there is one.")


class InspirationDetailOut(InspirationOut):
    body: str
    prompt_question: str
    audio: InspirationAudioOut | None


def _inspiration_out(i: Inspiration, *, detail: bool = False) -> dict:
    related = i.related_item
    out = dict(
        id=i.id, date=i.date, title=i.title or i.quote, quote=i.quote, author=i.author, reflection=i.reflection,
        cover_image=_image(i.cover),
        related_item=RelatedItemOut(channel=related.channel.code, slug=related.slug, title=related.title)
        if related is not None and related.status == ContentItem.Status.PUBLISHED else None,
    )
    if detail:
        audio = i.audio
        out.update(
            body=i.body, prompt_question=i.prompt_question,
            audio=InspirationAudioOut(provider=audio.provider, provider_id=audio.provider_id,
                                      duration_sec=audio.duration_sec) if audio else None,
        )
    return out


@inspirations_router.get("/today", response={200: InspirationOut, 204: None}, summary="Today's inspiration")
def todays_inspiration(request):
    """Today's (UTC), or the most recent earlier one when today has none;
    204 when there is none at all."""
    inspiration = services.todays_inspiration()
    if inspiration is None:
        return Status(204, None)
    return _inspiration_out(inspiration)


@inspirations_router.get("", response=list[InspirationOut], summary="Recent inspirations")
def recent_inspirations(request, limit: int = Query(7, ge=1, le=60)):
    """Newest first, today's included; days ahead are never listed."""
    return [_inspiration_out(i) for i in services.shown_inspirations()[:limit]]


@inspirations_router.get("/{inspiration_id}", response=InspirationDetailOut, summary="An inspiration")
def get_inspiration(request, inspiration_id: UUID):
    return _inspiration_out(get_object_or_404(services.shown_inspirations(), pk=inspiration_id), detail=True)
