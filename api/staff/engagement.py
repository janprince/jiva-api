"""The app's announcements and push devices, for staff.

An announcement is a content item of type ANNOUNCEMENT, written at
/staff/content-items (title, text, cover, audience, publishing times). Its
app extras (a centre, a pin) are edited at /staff/announcement-settings, and
`send` puts it in inboxes and on phones once (Perm.CONTENT).

People's phones are listed for those who may see the person (Perm.PEOPLE_VIEW;
centre leaders their centre's people), without the tokens themselves.
"""

from datetime import datetime
from uuid import UUID

from django.db import transaction
from django.shortcuts import get_object_or_404
from ninja import Router, Schema
from ninja.errors import HttpError

from apps.content.models import ContentItem
from apps.engagement import services
from apps.engagement.models import AnnouncementSetting, PushDevice
from apps.staff import audit
from apps.staff.permissions import Perm

from .base import require
from .publishing import editable

router = Router(tags=["staff: announcements"])

editable("/announcement-settings", AnnouncementSetting, perms=(Perm.CONTENT,),
         filters={"content_item_id": "content_item_id", "centre_id": "centre_id", "pinned": "pinned"},
         ordering=("-created_at",), select=("content_item", "centre"), drafts_only_delete=False)


class StaffEngagementSentOut(Schema):
    reached: int
    sent_at: datetime


@router.post("/announcements/{object_id}/send", response=StaffEngagementSentOut, summary="Send an announcement",
             description="Into the inboxes of everyone it is for, and to their phones as their settings allow. "
                         "For everyone with no centre: to every phone, without inbox entries. Once only: "
                         "409 when it is not published yet or was already sent.")
def send_announcement(request, object_id: UUID):
    require(request, Perm.CONTENT)
    item = get_object_or_404(ContentItem, id=object_id, type=ContentItem.Type.ANNOUNCEMENT)
    with transaction.atomic():
        before = audit.snapshot(AnnouncementSetting.objects.filter(content_item=item).first())
        try:
            reached = services.send_announcement(item)
        except services.SendRefused as e:
            raise HttpError(409, str(e)) from None
        setting = AnnouncementSetting.objects.get(content_item=item)
        audit.record(request, "announcement.send", setting, before=before, after=audit.snapshot(setting))
    return StaffEngagementSentOut(reached=reached, sent_at=setting.sent_at)


class DeviceOut(Schema):
    id: UUID
    platform: str
    app_version: str
    locale: str
    timezone: str
    permission_status: str
    is_active: bool
    created_at: datetime
    last_seen_at: datetime


@router.get("/people/{person_id}/devices", response=list[DeviceOut], summary="A person's phones",
            description="Phones registered for pushes, newest first. Tokens are never shown.")
def person_devices(request, person_id: UUID):
    require(request, Perm.PEOPLE_VIEW)
    person = get_object_or_404(request.staff.people(Perm.PEOPLE_VIEW), id=person_id)
    return list(PushDevice.objects.filter(account__person=person).order_by("-last_seen_at"))
