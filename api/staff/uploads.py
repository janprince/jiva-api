"""Uploading files for the websites and the app: images (course covers,
articles, events, campaigns, centres, website blocks, share-card artwork) and audio or video
(teachings, lessons, practices, inspiration readings).

The file goes straight to storage through a signed link; the API never sees
its bytes. Then record it as media (POST /v1/staff/media with `provider: R2`,
the returned `kind`, the `key` as `storage_key`, `is_private` as sent, and for
an image the `url` as `thumbnail`) and use that media's id where it belongs.

Images and public audio or video go to the public bucket. Members-only audio
or video (`private: true`) goes to the private bucket: it has no public
address, and the API hands out a link that expires only to someone allowed to
play it."""

from ninja import Field, Router, Schema
from ninja.errors import HttpError

from apps.core import storage
from apps.staff.permissions import Perm

from .base import require

router = Router(tags=["staff: uploads"])

FOLDERS = ("courses", "lessons", "practices", "content", "inspirations", "share-cards", "events", "campaigns", "centres",
           "site", "music", "wallpapers", "media-kit")
MB = 1024 * 1024
# kind → (content types, largest file, what to call them in an error)
KINDS = {
    "IMAGE": ({"image/jpeg", "image/png", "image/webp", "image/avif"}, 10 * MB, "a JPG, PNG, WebP or AVIF image"),
    "AUDIO": ({"audio/mpeg", "audio/mp4", "audio/x-m4a", "audio/aac", "audio/wav", "audio/x-wav", "audio/ogg"},
              500 * MB, "MP3, M4A, AAC, WAV or OGG audio"),
    "VIDEO": ({"video/mp4", "video/webm", "video/quicktime"}, 4 * 1024 * MB, "MP4, WebM or MOV video"),
    # The media kit's documents.
    "DOCUMENT": ({"application/pdf", "application/zip"}, 100 * MB, "a PDF or ZIP document"),
}
MAX_BYTES = max(limit for _, limit, _ in KINDS.values())


class UploadIn(Schema):
    folder: str = Field(..., description=", ".join(FOLDERS))
    filename: str = Field(..., min_length=1, max_length=255)
    content_type: str = Field(..., description="An image (jpeg, png, webp, avif; up to 10 MB), audio (mpeg, mp4, "
                                               "x-m4a, aac, wav, ogg; up to 500 MB) or video (mp4, webm, quicktime; "
                                               "up to 4 GB), or a document for the media kit (pdf, zip; up to 100 MB).")
    size_bytes: int = Field(..., ge=1, le=MAX_BYTES)
    private: bool = Field(False, description="Members-only audio or video: kept in the private bucket. Images are "
                                             "always public.")


class UploadOut(Schema):
    key: str
    kind: str = Field(..., description="IMAGE, AUDIO, VIDEO or DOCUMENT: the media kind to record.")
    upload_url: str = Field(..., description="PUT the bytes here, with the same Content-Type, before it expires.")
    url: str = Field(..., description="Where everyone will see or play it; empty for a private file.")
    expires_in: int


@router.post("/uploads", response=UploadOut, summary="Get a link to upload an image, audio or video")
def start_image_upload(request, body: UploadIn):
    require(request, Perm.LEARNING, Perm.CONTENT, Perm.EVENTS, Perm.CAMPAIGNS, Perm.CENTRES)
    if body.folder not in FOLDERS:
        raise HttpError(422, f"Choose a folder: {', '.join(FOLDERS)}.")
    kind = next((k for k, (types, _, _) in KINDS.items() if body.content_type in types), None)
    if kind is None:
        raise HttpError(422, "Use " + ", ".join(what for _, _, what in KINDS.values()) + ".")
    _, limit, what = KINDS[kind]
    if body.size_bytes > limit:
        raise HttpError(422, f"That file is too large for {what} (up to {limit // MB:,} MB).")
    private = body.private and kind not in ("IMAGE", "DOCUMENT")
    if not (storage.is_configured() if private else storage.public_is_configured()):
        raise HttpError(503, "File storage is not set up yet.")
    key = storage.new_key(body.folder, body.filename)
    expires = 15 * 60 if kind == "IMAGE" else 60 * 60  # a large file takes a while to start
    if private:
        return UploadOut(key=key, kind=kind, upload_url=storage.upload_url(key, expires), url="", expires_in=expires)
    return UploadOut(key=key, kind=kind, upload_url=storage.public_upload_url(key, expires),
                     url=storage.public_url(key), expires_in=expires)
