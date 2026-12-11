"""Uploading website and app images (course covers, articles, events,
campaigns, centres, website blocks). The image goes straight to the public
bucket through a signed link; then record it as media (POST /v1/staff/media
with `provider: R2`, the `key` as `storage_key` and the `url` as
`thumbnail`) and use that media's id where the image belongs."""

from ninja import Field, Router, Schema
from ninja.errors import HttpError

from apps.core import storage
from apps.staff.permissions import Perm

from .base import require

router = Router(tags=["staff: uploads"])

FOLDERS = ("courses", "lessons", "practices", "content", "events", "campaigns", "centres", "site")
IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/avif"}
MAX_IMAGE_BYTES = 10 * 1024 * 1024


class UploadIn(Schema):
    folder: str = Field(..., description=", ".join(FOLDERS))
    filename: str = Field(..., min_length=1, max_length=255)
    content_type: str = Field(..., description="image/jpeg, image/png, image/webp or image/avif")
    size_bytes: int = Field(..., ge=1, le=MAX_IMAGE_BYTES)


class UploadOut(Schema):
    key: str
    upload_url: str = Field(..., description="PUT the bytes here, with the same Content-Type, within 15 minutes.")
    url: str = Field(..., description="Where the image will be seen.")
    expires_in: int


@router.post("/uploads", response=UploadOut, summary="Get a link to upload an image")
def start_image_upload(request, body: UploadIn):
    require(request, Perm.LEARNING, Perm.CONTENT, Perm.EVENTS, Perm.CAMPAIGNS, Perm.CENTRES)
    if body.folder not in FOLDERS:
        raise HttpError(422, f"Choose a folder: {', '.join(FOLDERS)}.")
    if body.content_type not in IMAGE_TYPES:
        raise HttpError(422, "Use a JPG, PNG, WebP or AVIF image.")
    if not storage.public_is_configured():
        raise HttpError(503, "Image storage is not set up yet.")
    key = storage.new_key(body.folder, body.filename)
    return UploadOut(key=key, upload_url=storage.public_upload_url(key), url=storage.public_url(key), expires_in=15 * 60)
