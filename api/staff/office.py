"""What the office keeps on a person: inquiries (what they came about, the
guidance given) and private files. Both need Perm.PEOPLE_PRIVATE, like care
records.

Files go straight to private storage, never through the API:
1. `POST /people/{id}/files/upload` with the file's name, type and size gives
   an `upload_url` (PUT the bytes there within 15 minutes) and a `key`.
2. `POST /people/{id}/files` with that `key` (and the same name, type, size)
   records it.
Listing files gives each a `download_url` that works for 5 minutes.
"""

from datetime import datetime
from uuid import UUID

from django.db import transaction
from django.shortcuts import get_object_or_404
from ninja import Field, Router, Schema, Status
from ninja.errors import HttpError

from apps.core import storage
from apps.office.models import Inquiry, PersonFile
from apps.staff import audit
from apps.staff.permissions import Perm

from .base import require
from .people import _person

router = Router(tags=["staff: office"])
PRIVATE = Perm.PEOPLE_PRIVATE
MAX_FILE_BYTES = 50 * 1024 * 1024


# --- Inquiries ----------------------------------------------------------------------


class InquiryIn(Schema):
    subject: str = Field("", max_length=5000)
    remark: str = Field("", max_length=20000)
    guidance: str = Field("", max_length=20000)


class InquiryPatch(Schema):
    subject: str | None = Field(None, max_length=5000)
    remark: str | None = Field(None, max_length=20000)
    guidance: str | None = Field(None, max_length=20000)


class InquiryOut(Schema):
    id: UUID
    person_id: UUID
    subject: str
    remark: str
    guidance: str
    recorded_by: str | None
    created_at: datetime
    updated_at: datetime


def _inquiry_out(i: Inquiry) -> InquiryOut:
    return InquiryOut(id=i.id, person_id=i.person_id, subject=i.subject, remark=i.remark, guidance=i.guidance,
                      recorded_by=i.recorded_by.person.name if i.recorded_by else None, created_at=i.created_at,
                      updated_at=i.updated_at)


def _inquiry(request, inquiry_id: UUID) -> Inquiry:
    require(request, PRIVATE)
    inquiry = get_object_or_404(Inquiry.objects.select_related("recorded_by__person"), id=inquiry_id)
    _person(request, inquiry.person_id, PRIVATE)  # within the caller's people
    return inquiry


@router.get("/people/{person_id}/inquiries", response=list[InquiryOut], summary="A person's inquiries")
def list_inquiries(request, person_id: UUID):
    person = _person(request, person_id, PRIVATE)
    return [_inquiry_out(i) for i in person.inquiries.select_related("recorded_by__person")]


@router.post("/people/{person_id}/inquiries", response={201: InquiryOut}, summary="Record an inquiry")
def create_inquiry(request, person_id: UUID, body: InquiryIn):
    person = _person(request, person_id, PRIVATE)
    if not any(v.strip() for v in body.dict().values()):
        raise HttpError(422, "Write at least the subject, a remark or the guidance.")
    with transaction.atomic():
        inquiry = Inquiry.objects.create(person=person, recorded_by=request.user,
                                         **{k: v.strip() for k, v in body.dict().items()})
        audit.record(request, "inquiry.create", inquiry, after=audit.snapshot(inquiry))
    return Status(201, _inquiry_out(inquiry))


@router.patch("/inquiries/{inquiry_id}", response=InquiryOut, summary="Edit an inquiry")
def update_inquiry(request, inquiry_id: UUID, body: InquiryPatch):
    with transaction.atomic():
        inquiry = _inquiry(request, inquiry_id)
        before = audit.snapshot(inquiry)
        for field, value in body.dict(exclude_unset=True).items():
            if value is not None:
                setattr(inquiry, field, value.strip())
        inquiry.save()
        audit.record(request, "inquiry.update", inquiry, before=before, after=audit.snapshot(inquiry))
    return _inquiry_out(inquiry)


@router.delete("/inquiries/{inquiry_id}", response={204: None}, summary="Delete an inquiry")
def delete_inquiry(request, inquiry_id: UUID):
    with transaction.atomic():
        inquiry = _inquiry(request, inquiry_id)
        audit.record(request, "inquiry.delete", inquiry, before=audit.snapshot(inquiry))
        inquiry.delete()
    return Status(204, None)


# --- Files --------------------------------------------------------------------------


class FileIn(Schema):
    filename: str = Field(..., min_length=1, max_length=255)
    content_type: str = Field("", max_length=100)
    size_bytes: int = Field(..., ge=1, le=MAX_FILE_BYTES)


class UploadOut(Schema):
    key: str
    upload_url: str
    expires_in: int


class FileRecordIn(FileIn):
    key: str = Field(..., max_length=500)


class FileOut(Schema):
    id: UUID
    filename: str
    content_type: str
    size_bytes: int | None
    uploaded_by: str | None
    created_at: datetime
    download_url: str


def _prefix(person_id) -> str:
    return f"person-files/{person_id}"


def _file_out(f: PersonFile) -> FileOut:
    return FileOut(id=f.id, filename=f.filename, content_type=f.content_type, size_bytes=f.size_bytes,
                   uploaded_by=f.uploaded_by.person.name if f.uploaded_by else None, created_at=f.created_at,
                   download_url=storage.download_url(f.storage_key, filename=f.filename))


def _storage_ready():
    if not storage.is_configured():
        raise HttpError(503, "File storage is not set up yet.")


@router.post("/people/{person_id}/files/upload", response=UploadOut, summary="Get a link to upload a file")
def start_upload(request, person_id: UUID, body: FileIn):
    person = _person(request, person_id, PRIVATE)
    _storage_ready()
    key = storage.new_key(_prefix(person.id), body.filename)
    return UploadOut(key=key, upload_url=storage.upload_url(key), expires_in=15 * 60)


@router.post("/people/{person_id}/files", response={201: FileOut}, summary="Record an uploaded file")
def record_file(request, person_id: UUID, body: FileRecordIn):
    person = _person(request, person_id, PRIVATE)
    _storage_ready()
    if not body.key.startswith(_prefix(person.id) + "/"):
        raise HttpError(422, "This key was not issued for this person.")
    with transaction.atomic():
        if PersonFile.objects.filter(storage_key=body.key).exists():
            raise HttpError(409, "This file is already recorded.")
        f = PersonFile.objects.create(person=person, storage_key=body.key, filename=body.filename.strip(),
                                      content_type=body.content_type, size_bytes=body.size_bytes,
                                      uploaded_by=request.user)
        audit.record(request, "person_file.create", f, after=audit.snapshot(f))
    return Status(201, _file_out(f))


@router.get("/people/{person_id}/files", response=list[FileOut], summary="A person's files, with download links")
def list_files(request, person_id: UUID):
    person = _person(request, person_id, PRIVATE)
    _storage_ready()
    return [_file_out(f) for f in person.files.select_related("uploaded_by__person")]


@router.delete("/files/{file_id}", response={204: None}, summary="Delete a file")
def delete_file(request, file_id: UUID):
    require(request, PRIVATE)
    f = get_object_or_404(PersonFile, id=file_id)
    _person(request, f.person_id, PRIVATE)
    _storage_ready()
    try:
        storage.delete(f.storage_key)
    except storage.StorageError as e:
        raise HttpError(503, str(e)) from None
    with transaction.atomic():
        audit.record(request, "person_file.delete", f, before=audit.snapshot(f))
        f.delete()
    return Status(204, None)
