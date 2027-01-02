"""
/v1/wallpapers and /v1/media-kit: images people save, and the logos,
photos and documents members may use.

Wallpapers follow the content rules (`visibility`): a guest sees the public
ones; those kept for signed-in people or a program's members show only to
them. The media kit is for anyone with a current membership: a guest gets
401, someone signed in without one 403 (`code: members_only`).
"""

from uuid import UUID

from ninja import Field, Router, Schema, Status

from apps.content.models import MediaKitAsset, Visibility, Wallpaper
from apps.core.models import PublishStatus
from apps.media.files import file_url
from apps.memberships.models import Program
from apps.memberships.services import Viewer

from .security import bearer_auth, optional_bearer_auth, signed_in_account

router = Router(tags=["wallpapers"], auth=optional_bearer_auth)
media_kit_router = Router(tags=["wallpapers"], auth=bearer_auth)

PUBLISHED = PublishStatus.PUBLISHED


def _viewer(request) -> Viewer:
    return Viewer.of(signed_in_account(request))


def _url(asset) -> str | None:
    return (file_url(asset) or asset.thumbnail or None) if asset else None


def media_kit_allowed(viewer: Viewer) -> bool:
    """A current membership of any program."""
    return viewer.is_signed_in and any(
        viewer.can_access(code) for code in Program.objects.filter(is_active=True).values_list("code", flat=True))


def visible_wallpapers(viewer: Viewer) -> list[Wallpaper]:
    rows = Wallpaper.objects.filter(status=PUBLISHED).select_related(
        "image_phone", "image_tablet", "image_desktop", "visibility_program")
    out = []
    for w in rows:
        if w.visibility == Visibility.PUBLIC or (w.visibility == Visibility.SIGNED_IN and viewer.is_signed_in) or (
                w.visibility == Visibility.PROGRAM_MEMBERS and viewer.can_access(w.visibility_program.code)):
            out.append(w)
    return out


class WallpapersImageOut(Schema):
    url: str
    width: int | None
    height: int | None


class WallpaperOut(Schema):
    id: UUID
    title: str
    category: str = Field(description="COSMIC, NATURE, LIGHT or SYMBOLS.")
    visibility: str
    thumbnail: str | None = Field(description="The phone size.")
    sizes: dict[str, WallpapersImageOut] = Field(description="PHONE, TABLET, DESKTOP: only the sizes staff uploaded.")


class WallpapersCategoryOut(Schema):
    value: str
    label: str
    count: int


class WallpapersOut(Schema):
    categories: list[WallpapersCategoryOut] = Field(description="Every category with a wallpaper, whatever `category` filters.")
    items: list[WallpaperOut]
    media_kit_allowed: bool


class MediaKitAssetOut(Schema):
    id: UUID
    title: str
    description: str
    kind: str = Field(description="LOGO, PHOTO or DOCUMENT.")
    file_url: str | None
    thumbnail: str | None
    size_bytes: int | None


def _wallpaper(w: Wallpaper) -> WallpaperOut:
    sizes = {}
    for name, asset in (("PHONE", w.image_phone), ("TABLET", w.image_tablet), ("DESKTOP", w.image_desktop)):
        url = _url(asset)
        if url:
            sizes[name] = WallpapersImageOut(url=url, width=asset.width, height=asset.height)
    return WallpaperOut(id=w.id, title=w.title, category=w.category, visibility=w.visibility,
                        thumbnail=_url(w.image_phone), sizes=sizes)


@router.get("", response=WallpapersOut, summary="Wallpapers")
def wallpapers(request, category: Wallpaper.Category | None = None):
    viewer = _viewer(request)
    visible = visible_wallpapers(viewer)
    counts: dict[str, int] = {}
    for w in visible:
        counts[w.category] = counts.get(w.category, 0) + 1
    shown = [w for w in visible if category is None or w.category == category]
    return WallpapersOut(
        categories=[WallpapersCategoryOut(value=value, label=label, count=counts[value])
                    for value, label in Wallpaper.Category.choices if counts.get(value)],
        items=[_wallpaper(w) for w in shown],
        media_kit_allowed=media_kit_allowed(viewer),
    )


class WallpapersRefusedOut(Schema):
    detail: str
    code: str


@media_kit_router.get("", response={200: list[MediaKitAssetOut], 403: WallpapersRefusedOut}, summary="The media kit (members)")
def media_kit(request):
    if not media_kit_allowed(_viewer(request)):
        return Status(403, WallpapersRefusedOut(detail="The media kit is for members.", code="members_only"))
    rows = MediaKitAsset.objects.filter(status=PUBLISHED).select_related("file", "thumbnail")
    return [MediaKitAssetOut(id=a.id, title=a.title, description=a.description, kind=a.kind,
                             file_url=_url(a.file), thumbnail=_url(a.thumbnail), size_bytes=a.file.size_bytes)
            for a in rows]

