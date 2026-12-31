"""
The app's three sections (teachings, foundation updates, Inner Space studies),
announcements, events, campaigns and website blocks.

Everything here can be read without signing in; signing in adds saved items,
progress, dismissed announcements, RSVPs, and opens SIGNED_IN and members-only
items. Locked items are listed without their body or playable ids (see
apps/content/services.py).
"""

from datetime import date, datetime, timedelta
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from django.conf import settings
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import Field, Query, Router, Schema, Status
from ninja.errors import HttpError

from apps.content import services
from apps.content.models import (
    PHOTO_SHARE_DESIGN as PHOTO_DESIGN, Campaign, Channel, ContentItem, Event, EventRsvp, Inspiration, ShareTemplate,
    SiteBlock, Tag,
)
from apps.content.services import ItemLocked, RsvpRefused
from apps.core.models import PublishStatus
from apps.media.files import file_url
from apps.memberships.services import Viewer
from apps.payments import services as payments

from .security import bearer_auth, optional_bearer_auth, signed_in_account

router = Router(tags=["content"], auth=optional_bearer_auth)
events_router = Router(tags=["events"], auth=optional_bearer_auth)
campaigns_router = Router(tags=["campaigns"], auth=optional_bearer_auth)
inspirations_router = Router(tags=["inspirations"], auth=optional_bearer_auth)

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
    media_kind: str | None = Field(description="The main media's kind (VIDEO or AUDIO); null when it is text only.")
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
    url: str | None = Field(description="A file in our own storage (provider R2): plays or downloads directly. "
                                        "A members-only file's link stops working after an hour.")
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


class OnlineJoinOut(Schema):
    available: bool
    url: str | None = Field(description="Only when available.")
    reason: str = Field(description="Why it is not available: NOT_ONLINE, SIGN_IN, RSVP (places are limited: "
                                    "answer GOING first), NO_LINK, ENDED or CANCELLED. Empty when available.")


class EventOut(Schema):
    id: UUID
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
    format: str = Field(description="IN_PERSON, ONLINE or HYBRID.")
    online_join: OnlineJoinOut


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
        thumbnail=_image(primary) or _image(item.cover), media_kind=primary.kind if primary else None,
        duration_sec=primary.duration_sec if primary else None,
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


# An event with no end time can be joined this long after it starts.
NO_END_JOINABLE_FOR = timedelta(hours=6)


def _online_join(event: Event, viewer: Viewer, my_rsvp: str | None) -> OnlineJoinOut:
    """The join link goes to signed-in people only, and to those going when
    places are limited, while the event has not ended."""
    def no(reason: str) -> OnlineJoinOut:
        return OnlineJoinOut(available=False, url=None, reason=reason)
    if event.format == Event.Format.IN_PERSON:
        return no("NOT_ONLINE")
    if event.status == Event.Status.CANCELLED:
        return no("CANCELLED")
    if (event.ends_at or event.starts_at + NO_END_JOINABLE_FOR) < timezone.now():
        return no("ENDED")
    if not viewer.is_signed_in:
        return no("SIGN_IN")
    if not event.online_url:
        return no("NO_LINK")
    if event.capacity is not None and my_rsvp != EventRsvp.Status.GOING:
        return no("RSVP")
    return OnlineJoinOut(available=True, url=event.online_url, reason="")


def _event_out(event: Event, viewer: Viewer, my_rsvp: str | None, **extra) -> dict:
    return dict(
        id=event.id, format=event.format, online_join=_online_join(event, viewer, my_rsvp),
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


def _values(text: str | None, *, upper: bool = True) -> list[str]:
    """A comma-separated query parameter as a list."""
    parts = [p.strip() for p in (text or "").split(",") if p.strip()]
    return [p.upper() for p in parts] if upper else parts


class LibraryScope(Schema):
    channel: str | None = Field(None, description="Comma-separated: MASTER, FOUNDATION, INNER_SPACE")
    type: str | None = Field(None, description="Comma-separated item types, e.g. TEACHING")
    open: bool = Field(False, description="Only items everyone may open")


class LibraryFilters(LibraryScope):
    kind: str | None = Field(None, description="Comma-separated: VIDEO, AUDIO, WRITTEN (no video or audio)")
    length: str | None = Field(None, description="Comma-separated: SHORT (under 10 min), MEDIUM (10–30), LONG (over 30)")
    language: str | None = Field(None, description="Comma-separated language codes, e.g. en,fr")
    tag: str | None = Field(None, description="Comma-separated tag slugs: any of them")
    q: str | None = Field(None, max_length=100, description="Words in the title or summary")
    sort: Literal["NEWEST", "OLDEST", "SHORTEST", "LONGEST"] = "NEWEST"
    offset: int = Field(0, ge=0)
    limit: int = Field(20, ge=0, le=services.FEED_MAX, description="0 answers only the count")


class LibraryOut(Schema):
    count: int = Field(description="How many items match, on every page.")
    items: list[ItemCardOut]
    next_offset: int | None = Field(description="Pass as `offset` for the next page; null at the end.")


class FacetOut(Schema):
    value: str
    label: str
    count: int


class LibraryFacetsOut(Schema):
    total: int
    topics: list[FacetOut]
    languages: list[FacetOut] = Field(description="`label` is the code; clients name languages themselves.")


def _scope(f: LibraryScope) -> dict:
    return dict(channels=_values(f.channel), types=_values(f.type), open_only=f.open)


@router.get("/library", response=LibraryOut, summary="Browse and search items, filtered and sorted")
def library(request, filters: Query[LibraryFilters]):
    """For catalogues with filters, sorting and a total, a page at a time
    (the app's Learn library). Lists items the viewer may not open as locked
    cards, like the feed. Feeds that only need newest first use /items."""
    viewer = _viewer(request)
    try:
        qs = services.library_items(
            **_scope(filters), kinds=_values(filters.kind), lengths=_values(filters.length),
            languages=_values(filters.language, upper=False), tags=_values(filters.tag, upper=False), query=filters.q,
        )
    except ValueError as error:
        raise HttpError(422, str(error)) from None
    count = qs.count()
    page = list(services.sort_library(qs, filters.sort)[filters.offset:filters.offset + filters.limit]) \
        if filters.limit else []
    end = filters.offset + len(page)
    return LibraryOut(count=count, items=_cards(viewer, page),
                      next_offset=end if filters.limit and end < count else None)


@router.get("/library/facets", response=LibraryFacetsOut, summary="Topics and languages, with how many items each")
def library_facets(request, scope: Query[LibraryScope]):
    facets = services.library_facets(services.library_items(**_scope(scope)))
    return LibraryFacetsOut(
        total=facets["total"],
        topics=[FacetOut(value=slug, label=name, count=n) for slug, name, n in facets["topics"]],
        languages=[FacetOut(value=code, label=code, count=n) for code, n in facets["languages"]],
    )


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
                     url=file_url(m.media_asset), duration_sec=m.media_asset.duration_sec,
                     thumbnail=_image(m.media_asset))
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
def list_events(request, when: Literal["upcoming", "past"] = "upcoming", limit: int = Query(20, ge=1, le=100),
                start: date | None = Query(None, alias="from", description="Starting on or after this day (UTC)."),
                end: date | None = Query(None, alias="to", description="Starting on or before this day (UTC)."),
                centre: str | None = Query(None, description="A centre's slug: only its events.")):
    """Upcoming events soonest first, or past events most recent first.
    Cancelled events are included, marked by `status`. `from` and `to` narrow
    the days, e.g. one month for a calendar."""
    viewer = _viewer(request)
    events = services.upcoming_events() if when == "upcoming" else services.past_events()
    if start:
        events = events.filter(starts_at__date__gte=start)
    if end:
        events = events.filter(starts_at__date__lte=end)
    if centre:
        events = events.filter(centre__slug=centre)
    events = list(events[:limit])
    mine = services.rsvps_for(viewer, events)
    return [_event_out(e, viewer, mine.get(e.id)) for e in events]


def _event_lookup(identifier: str) -> dict:
    """An event by id or slug: the app keeps ids, links use slugs."""
    try:
        return {"pk": UUID(identifier)}
    except ValueError:
        return {"slug": identifier}


@events_router.get("/{identifier}", response=EventDetailOut, summary="An event",
                   description="By id or slug.")
def get_event(request, identifier: str):
    viewer = _viewer(request)
    event = get_object_or_404(services.published_events(), **_event_lookup(identifier))
    return _event_out(event, viewer, services.rsvps_for(viewer, [event]).get(event.id), body=event.body)


@events_router.put("/{identifier}/rsvp", response=RsvpOut, auth=bearer_auth, summary="Answer an event",
                   description="By id or slug. 409 when the event is full or not taking answers.")
def rsvp(request, identifier: str, body: RsvpIn):
    event = get_object_or_404(Event.objects.exclude(status=Event.Status.DRAFT), **_event_lookup(identifier))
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
#
# Every app and website reads these; guests too. Signing in adds `saved` and
# `reflected`, and lets someone save one or mark that they paused on its question.

# Share-card designs come from `share_template` (staff switch them on and off);
# the artwork ships with the app.
SHARE_EXCERPT_LIMIT = 220  # a share card never carries the whole page
WORDS_PER_MINUTE = 200
NOT_SHOWN = "This inspiration is no longer available."


class RelatedItemOut(Schema):
    channel: str
    slug: str
    title: str


class InspirationAudioOut(Schema):
    url: str = Field(description="Plays directly; may stop working after an hour, so fetch the page again.")
    title: str
    duration_sec: int | None


class InspirationOut(Schema):
    id: UUID
    slug: str
    date: date
    title: str = Field(description="The headline; the quote when no title was written.")
    category: str
    quote: str
    author: str
    reflection: str
    cover_image: str | None
    related_item: RelatedItemOut | None = Field(description="A teaching to go deeper, when there is one.")


class InspirationCardOut(Schema):
    id: UUID
    slug: str
    date: date
    title: str
    category: str
    cover_image: str | None
    reading_time_minutes: int
    saved: bool


class InspirationDetailOut(InspirationOut):
    body: str = Field(description="Markdown.")
    reading_time_minutes: int
    cover_alt_text: str
    prompt_question: str
    prompt_guidance: str
    share_excerpt: str
    sharing_allowed: bool
    canonical_url: str = Field(description="Its page on the website, for sharing.")
    saved: bool
    reflected: bool
    audio: InspirationAudioOut | None
    more: list[InspirationCardOut] = Field(description="Other recent inspirations.")
    previous: InspirationCardOut | None = Field(description="The day before.")
    next: InspirationCardOut | None = Field(description="The day after (never a day still to come).")


class ShareTemplateOut(Schema):
    id: str
    name: str
    recommended_text_color: Literal["light", "dark"]
    formats: list[str]
    square_image_url: str | None = Field(None, description="Uploaded square artwork. Null: the app's own artwork.")
    story_image_url: str | None = Field(None, description="Uploaded story artwork. Null: the app's own artwork.")


class InspirationShareOut(Schema):
    id: UUID
    slug: str
    share_excerpt: str
    author: str
    category: str
    date: date
    canonical_url: str
    website_label: str
    sharing_allowed: bool
    default_template_id: str | None = Field(description="Null when staff switched every design off.")
    templates: list[ShareTemplateOut]
    photo_url: str | None = Field(None, description="The inspiration's photo, for the photo design. Null: no photo, "
                                                    "and the photo design is not offered.")


def _share_photo(asset) -> str | None:
    """Full size where we keep the file, for a sharp card; else its image link."""
    return (file_url(asset) or asset.thumbnail or None) if asset else None


def _reading_minutes(i: Inspiration) -> int:
    words = len(f"{i.quote} {i.reflection} {i.body}".split())
    return max(1, round(words / WORDS_PER_MINUTE))


def _canonical_url(i: Inspiration) -> str:
    return f"{settings.INSPIRATION_URL.rstrip('/')}/{i.slug}"


def _share_excerpt(i: Inspiration) -> str:
    excerpt = (i.share_excerpt or i.quote).strip()
    if len(excerpt) > SHARE_EXCERPT_LIMIT:
        excerpt = excerpt[:SHARE_EXCERPT_LIMIT].rsplit(" ", 1)[0].rstrip(" ,;:") + "\u2026"
    return excerpt


def _inspiration_out(i: Inspiration) -> dict:
    related = i.related_item
    return dict(
        id=i.id, slug=i.slug, date=i.date, title=i.title or i.quote, category=i.category, quote=i.quote,
        author=i.author, reflection=i.reflection, cover_image=_image(i.cover),
        related_item=RelatedItemOut(channel=related.channel.code, slug=related.slug, title=related.title)
        if related is not None and related.status == ContentItem.Status.PUBLISHED else None,
    )


def _inspiration_card(i: Inspiration, saved: set) -> dict:
    return dict(id=i.id, slug=i.slug, date=i.date, title=i.title or i.quote, category=i.category,
                cover_image=_image(i.cover), reading_time_minutes=_reading_minutes(i), saved=i.id in saved)


def _shown_inspiration(identifier: str) -> Inspiration:
    inspiration = services.shown_inspiration(identifier)
    if inspiration is None:
        raise HttpError(404, NOT_SHOWN)
    return inspiration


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


@inspirations_router.get("/{identifier}", response=InspirationDetailOut, summary="An inspiration's page")
def get_inspiration(request, identifier: str):
    """By id or slug. 404 for a draft, an archived one or a day still to come."""
    viewer = _viewer(request)
    inspiration = _shown_inspiration(identifier)
    more = services.related_inspirations(inspiration)
    previous, following = services.inspiration_neighbours(inspiration)
    around = [i for i in (inspiration, previous, following, *more) if i is not None]
    saved = services.saved_inspiration_ids(viewer, around)
    audio = inspiration.audio
    audio_url = file_url(audio)  # YouTube and Vimeo readings are not offered
    return dict(
        _inspiration_out(inspiration),
        body=inspiration.body, reading_time_minutes=_reading_minutes(inspiration),
        cover_alt_text=inspiration.cover_alt_text, prompt_question=inspiration.prompt_question,
        prompt_guidance=inspiration.prompt_guidance, share_excerpt=_share_excerpt(inspiration),
        sharing_allowed=inspiration.sharing_allowed, canonical_url=_canonical_url(inspiration),
        saved=inspiration.id in saved, reflected=services.has_reflected(viewer, inspiration),
        audio=InspirationAudioOut(url=audio_url, title=audio.title or inspiration.title or inspiration.quote,
                                  duration_sec=audio.duration_sec) if audio_url else None,
        more=[_inspiration_card(i, saved) for i in more],
        previous=_inspiration_card(previous, saved) if previous else None,
        next=_inspiration_card(following, saved) if following else None,
    )


@inspirations_router.get("/{identifier}/share-data", response=InspirationShareOut, summary="What a share card shows")
def inspiration_share_data(request, identifier: str):
    """A short excerpt (never the whole page), the link to its website page and
    the card designs that may be used. Check `sharing_allowed` first."""
    inspiration = _shown_inspiration(identifier)
    url = _canonical_url(inspiration)
    photo = _share_photo(inspiration.cover)
    designs = [d for d in ShareTemplate.objects.filter(enabled=True).select_related("square_image", "story_image")
               if d.code != PHOTO_DESIGN or photo]
    # With a photo, the photo design comes first and is chosen first.
    designs.sort(key=lambda d: d.code != PHOTO_DESIGN)
    default = (designs[0] if photo and designs and designs[0].code == PHOTO_DESIGN
               else next((d for d in designs if d.is_default), designs[0] if designs else None))
    return dict(
        id=inspiration.id, slug=inspiration.slug, share_excerpt=_share_excerpt(inspiration),
        author=inspiration.author, category=inspiration.category, date=inspiration.date, canonical_url=url,
        website_label=urlsplit(url).netloc.removeprefix("www."), sharing_allowed=inspiration.sharing_allowed,
        default_template_id=default.code if default else None,
        templates=[
            dict(id=d.code, name=d.name, recommended_text_color=d.recommended_text_color.lower(),
                 formats=[f for f, has in (("square", d.square), ("story", d.story)) if has],
                 square_image_url=_share_photo(d.square_image), story_image_url=_share_photo(d.story_image))
            for d in designs
        ],
        photo_url=photo,
    )


@inspirations_router.put("/{identifier}/saved", response={204: None}, auth=bearer_auth, summary="Save an inspiration")
def save_inspiration(request, identifier: str):
    services.set_inspiration_saved(_viewer(request), _shown_inspiration(identifier), True)
    return Status(204, None)


@inspirations_router.delete("/{identifier}/saved", response={204: None}, auth=bearer_auth,
                            summary="Unsave an inspiration")
def unsave_inspiration(request, identifier: str):
    services.set_inspiration_saved(_viewer(request), _shown_inspiration(identifier), False)
    return Status(204, None)


@inspirations_router.put("/{identifier}/reflection", response={204: None}, auth=bearer_auth,
                         summary="Mark that you paused on its question")
def reflect_on_inspiration(request, identifier: str):
    """Only the fact is kept; nothing someone thought or wrote is sent."""
    services.set_reflected(_viewer(request), _shown_inspiration(identifier), True)
    return Status(204, None)


@inspirations_router.delete("/{identifier}/reflection", response={204: None}, auth=bearer_auth,
                            summary="Unmark it")
def unreflect_on_inspiration(request, identifier: str):
    services.set_reflected(_viewer(request), _shown_inspiration(identifier), False)
    return Status(204, None)
