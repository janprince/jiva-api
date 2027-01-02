"""
Importing the JCF portal's office records: inquiries, contact files,
consultations and booking requests, the website inbox, newsletter
subscribers, volunteer opportunities, the service team, digital resources
and teaching topics. Runs after people and staff (jcf.run), because these
point at contacts and portal users.

Contact files keep their storage key (`data-files/…`). The files themselves
stay in the old bucket until they are copied to the private bucket under the
same keys; the import counts them but does not move them.
"""

import posixpath

from django.utils import timezone

from apps.community.models import Centre
from apps.content.models import TeachingFormat, TeachingTopic
from apps.media.teaching import import_topics
from apps.identity.models import Account
from apps.office import consultations as booking
from apps.office.models import (
    Consultation, ConsultationMode, DigitalResource, HeardFrom, Inquiry, PersonFile, Request, RequestKind,
    RequestStatus, ResourceAudience, ResourceCategory, Subscription, SubscriptionList, VolunteerOpportunity,
)
from apps.people.models import Person, Weekday
from apps.service.models import (
    EntryKind, Representative, ServiceEntry, ServiceMember, ServiceMemberUnit, ServiceStatus, ServiceType, ServiceUnit,
)

from . import clean
from .run import Run

MODES = {"remote": ConsultationMode.REMOTE, "onsite": ConsultationMode.ONSITE}
VOLUNTEER_STATUSES = {"pending": RequestStatus.NEW, "reviewed": RequestStatus.REVIEWED,
                      "accepted": RequestStatus.ACCEPTED, "declined": RequestStatus.DECLINED}
JOIN_STATUSES = {"pending": RequestStatus.NEW, "approved": RequestStatus.ACCEPTED, "declined": RequestStatus.DECLINED}
TOPIC_STATUSES = {"pending": "PENDING", "archive": "ARCHIVED", "published": "PUBLISHED"}
LANGUAGES = {"english": "en", "twi": "tw"}
FOUNDATION_SITE = "jancosmicfoundation.org"


def run(src, ctx: Run) -> None:
    inquiries(src, ctx)
    files(src, ctx)
    consultations(src, ctx)
    booking_requests(src, ctx)
    volunteer_opportunities(src, ctx)
    inbox(src, ctx)
    subscribers(src, ctx)
    service_team(src, ctx)
    representatives(src, ctx)
    resources(src, ctx)
    teaching_topics(src, ctx)
    import_topics()


def _stamp(obj, created_at) -> None:
    if created_at:
        type(obj).objects.filter(pk=obj.pk).update(created_at=created_at)


def _person(ctx: Run, contact_id) -> Person | None:
    return ctx.get("members_contact", contact_id, Person) if contact_id else None


def _staff(ctx: Run, user_id) -> Account | None:
    return ctx.get("accounts_user", user_id, Account) if user_id else None


def _phone(ctx: Run, value, record: str) -> str:
    number, _ = clean.phone(value)
    if clean.text(value) and number is None:
        ctx.issue("phone unreadable", f"Phone '{clean.text(value)}' is not a valid number; left out.", record=record)
    return number or ""


def _new(ctx: Run, table: str, row) -> bool:
    return not ctx.target_id(table, row["id"])


def _missing_contact(ctx: Run, table: str, row) -> None:
    ctx.issue("no contact", "Points at a contact that was not imported; skipped.", record=f"{table}:{row['id']}")


# --- Contacts' records -------------------------------------------------------------------


def inquiries(src, ctx: Run) -> None:
    for row in src.table("members_inquiry"):
        if not _new(ctx, "members_inquiry", row):
            continue
        person = _person(ctx, row["contact_id"])
        if person is None:
            _missing_contact(ctx, "members_inquiry", row)
            continue
        inquiry = Inquiry.objects.create(person=person, subject=clean.text(row.get("subject")),
                                         remark=(row.get("remark") or "").strip(),
                                         guidance=(row.get("guidance") or "").strip(), legacy_id=f"jcf:{row['id']}")
        _stamp(inquiry, row.get("created_at"))
        ctx.remember("members_inquiry", row["id"], inquiry)
        ctx.count("inquiry")


def files(src, ctx: Run) -> None:
    for row in src.table("members_datafile"):
        if not _new(ctx, "members_datafile", row):
            continue
        person, key = _person(ctx, row["contact_id"]), clean.text(row.get("file"))
        if person is None:
            _missing_contact(ctx, "members_datafile", row)
            continue
        if not key:
            continue
        f, created = PersonFile.objects.get_or_create(storage_key=key, defaults=dict(
            person=person, filename=posixpath.basename(key)[:255], legacy_id=f"jcf:{row['id']}"))
        if created:
            _stamp(f, row.get("created_at"))
            ctx.count("person_file (to copy to the private bucket)")
        ctx.remember("members_datafile", row["id"], f)


# --- Consultations -------------------------------------------------------------------------


def consultations(src, ctx: Run) -> None:
    for row in src.table("consultations_consultation"):
        if not _new(ctx, "consultations_consultation", row):
            continue
        person = _person(ctx, row["contact_id"])
        if person is None:
            _missing_contact(ctx, "consultations_consultation", row)
            continue
        done = bool(row.get("done"))
        c = Consultation.objects.create(
            person=person, status=Consultation.Status.DONE if done else Consultation.Status.SCHEDULED,
            mode=MODES.get(clean.text(row.get("mode")).lower(), ConsultationMode.ONSITE),
            scheduled_for=row["scheduled_date"], sms_sent_at=row.get("sms_sent_at"),
            done_at=row.get("updated_at") if done else None, legacy_id=f"jcf:{row['id']}")
        _stamp(c, row.get("created_at"))
        ctx.remember("consultations_consultation", row["id"], c)
        ctx.count(f"consultation ({c.status.lower()})")


def _form(row) -> dict:
    keep = ("full_name", "phone", "email", "date_of_birth", "day_of_birth", "profession", "hometown", "religion",
            "residence", "heard_from", "heard_detail", "preferred_mode", "note")
    return {k: (row[k].isoformat() if hasattr(row.get(k), "isoformat") else str(row[k]))
            for k in keep if row.get(k) not in (None, "")}


def _request_person(ctx: Run, row, record: str) -> Person | None:
    person = _person(ctx, row.get("contact_id"))
    if person:
        return person
    phone = _phone(ctx, row.get("phone"), record)
    if not phone:
        return None
    form = booking.BookingForm(
        full_name=clean.text(row["full_name"]), phone=phone, email=clean.email(row.get("email")) or "",
        profession=clean.text(row.get("profession")), hometown=clean.text(row.get("hometown")),
        religion=clean.text(row.get("religion")), residence=clean.text(row.get("residence")),
        date_of_birth=row.get("date_of_birth"), day_of_birth=clean.choice(row.get("day_of_birth"), Weekday.values),
        heard_from=clean.choice(row.get("heard_from"), HeardFrom.values), heard_detail=clean.text(row.get("heard_detail")))
    ctx.issue("request without contact", "A booking request whose contact was deleted; made a new person from the "
              "form.", record=record)
    return booking._new_person(form)


def booking_requests(src, ctx: Run) -> None:
    """A waiting request becomes a REQUESTED consultation; a booked one adds
    what the form said to the consultation it led to; a closed one is a
    CANCELLED consultation, so its history stays with the person."""
    for row in src.table("consultations_consultationrequest"):
        if not _new(ctx, "consultations_consultationrequest", row):
            continue
        record = f"consultations_consultationrequest:{row['id']}"
        status = clean.text(row.get("status")).lower()
        fields = dict(preferred_mode=MODES.get(clean.text(row.get("preferred_mode")).lower(), ""),
                      heard_from=clean.choice(row.get("heard_from"), HeardFrom.values),
                      heard_detail=clean.text(row.get("heard_detail"))[:255], note=(row.get("note") or "").strip(),
                      submitted=_form(row), created_person=bool(row.get("created_contact")),
                      requested_at=row.get("created_at"), source=Consultation.Source.FORM,
                      handled_by=_staff(ctx, row.get("handled_by_id")))
        booked = ctx.get("consultations_consultation", row["consultation_id"], Consultation) \
            if row.get("consultation_id") else None
        if status == "booked" and booked and not booked.requested_at:
            for k, v in fields.items():
                setattr(booked, k, v)
            booked.save()
            ctx.remember("consultations_consultationrequest", row["id"], booked)
            ctx.count("consultation (booked from a request)")
            continue
        person = booked.person if booked else _request_person(ctx, row, record)
        if person is None:
            ctx.issue("request unusable", "No contact and no readable phone; skipped.", record=record)
            continue
        waiting = status == "new"
        c = Consultation.objects.create(
            person=person, status=Consultation.Status.REQUESTED if waiting else Consultation.Status.CANCELLED,
            staff_note="" if waiting else "Closed in the old portal.", legacy_id=f"jcf:request:{row['id']}", **fields)
        _stamp(c, row.get("created_at"))
        ctx.remember("consultations_consultationrequest", row["id"], c)
        ctx.count(f"consultation ({c.status.lower()}, from a request)")


# --- Website inbox ---------------------------------------------------------------------------


def volunteer_opportunities(src, ctx: Run) -> None:
    for row in src.table("website_volunteeropportunity"):
        if not _new(ctx, "website_volunteeropportunity", row):
            continue
        o = VolunteerOpportunity.objects.create(
            title=clean.text(row["title"]), description=(row.get("description") or "").strip(),
            location=clean.text(row.get("location")), commitment=clean.text(row.get("commitment")),
            skills=row.get("skills") or [], is_active=row.get("is_active", True), legacy_id=f"jcf:{row['id']}")
        _stamp(o, row.get("created_at"))
        ctx.remember("website_volunteeropportunity", row["id"], o)
        ctx.count("volunteer_opportunity")


def _inbox_row(ctx: Run, table: str, row, kind: str, status: str, **fields) -> None:
    record = f"{table}:{row['id']}"
    req = Request.objects.create(
        kind=kind, status=status, name=clean.text(row.get("name"))[:255], email=clean.email(row.get("email")) or "",
        phone=_phone(ctx, row.get("phone"), record), legacy_id=f"jcf:{table}:{row['id']}", **fields)
    _stamp(req, row.get("created_at"))
    ctx.remember(table, row["id"], req)
    ctx.count(f"request ({kind.lower()})")


def inbox(src, ctx: Run) -> None:
    for row in src.table("website_contactsubmission"):
        if _new(ctx, "website_contactsubmission", row):
            _inbox_row(ctx, "website_contactsubmission", row, RequestKind.CONTACT,
                       RequestStatus.REVIEWED if row.get("is_read") else RequestStatus.NEW,
                       message=(row.get("message") or "").strip(),
                       details={"subject": clean.text(row.get("subject")), "site": "FOUNDATION"})
    for row in src.table("website_volunteerapplication"):
        if _new(ctx, "website_volunteerapplication", row):
            _inbox_row(ctx, "website_volunteerapplication", row, RequestKind.VOLUNTEER,
                       VOLUNTEER_STATUSES.get(clean.text(row.get("status")).lower(), RequestStatus.NEW),
                       message=(row.get("message") or "").strip(),
                       details={"availability": clean.text(row.get("availability")),
                                "skills": (row.get("skills") or "").strip(),
                                "centre_preference": clean.text(row.get("centre_preference"))})
    for row in src.table("website_joincentrerequest"):
        if not _new(ctx, "website_joincentrerequest", row):
            continue
        centre = ctx.get("centres_centre", row["centre_id"], Centre)
        if centre is None:
            ctx.issue("no centre", "A centre request for a centre that was not imported; skipped.",
                      record=f"website_joincentrerequest:{row['id']}")
            continue
        _inbox_row(ctx, "website_joincentrerequest", row, RequestKind.JOIN_CENTRE,
                   JOIN_STATUSES.get(clean.text(row.get("status")).lower(), RequestStatus.NEW), centre=centre,
                   message=(row.get("message") or "").strip())
    for row in src.table("website_foundationregistration"):
        if _new(ctx, "website_foundationregistration", row):
            reviewed = row.get("reviewed_at")
            _inbox_row(ctx, "website_foundationregistration", row, RequestKind.JOIN_FOUNDATION,
                       RequestStatus.REVIEWED if reviewed else RequestStatus.NEW, handled_at=reviewed,
                       handled_by=_staff(ctx, row.get("reviewed_by_id")),
                       details={"country": clean.text(row.get("country")), "region": clean.text(row.get("region"))})


def subscribers(src, ctx: Run) -> None:
    for row in src.table("website_newslettersubscriber"):
        if not _new(ctx, "website_newslettersubscriber", row):
            continue
        address = clean.email(row.get("email"))
        if not address:
            ctx.issue("email unreadable", "A newsletter subscriber with an email that is not valid; skipped.",
                      record=f"website_newslettersubscriber:{row['id']}")
            continue
        sub, created = Subscription.objects.get_or_create(
            list=SubscriptionList.FOUNDATION_NEWS, email=address,
            defaults=dict(consented_at=row.get("subscribed_at") or timezone.now(), source=FOUNDATION_SITE,
                          unsubscribed_at=None if row.get("is_active", True) else timezone.now(),
                          legacy_id=f"jcf:{row['id']}"))
        ctx.remember("website_newslettersubscriber", row["id"], sub)
        if created:
            ctx.count("subscription" if sub.unsubscribed_at is None else "subscription (unsubscribed)")


# --- Service team ----------------------------------------------------------------------------


def service_team(src, ctx: Run) -> None:
    from .jcf import STAFF_ROLES

    units = src.table("staff_mgmt_serviceunit")
    for row in units:
        if not _new(ctx, "staff_mgmt_serviceunit", row):
            continue
        unit = ServiceUnit.objects.create(
            name=clean.text(row["name"])[:120], description=clean.text(row.get("description"))[:255],
            icon=clean.text(row.get("icon"))[:30], is_active=row.get("is_active", True),
            allowed_roles=sorted({STAFF_ROLES[r] for r in (row.get("portal_roles") or []) if r in STAFF_ROLES}),
            legacy_id=f"jcf:{row['id']}")
        _stamp(unit, row.get("created_at"))
        ctx.remember("staff_mgmt_serviceunit", row["id"], unit)
        ctx.count("service_unit")

    for row in src.table("staff_mgmt_worker"):
        if not _new(ctx, "staff_mgmt_worker", row):
            continue
        record = f"staff_mgmt_worker:{row['id']}"
        person = _person(ctx, row["contact_id"])
        if person is None:
            _missing_contact(ctx, "staff_mgmt_worker", row)
            continue
        allowance = row.get("allowance")
        m = ServiceMember.objects.create(
            person=person, title=clean.text(row.get("title"))[:255],
            type=clean.choice(row.get("service_type"), ServiceType.values) or ServiceType.VOLUNTEER,
            status=clean.choice(row.get("status"), ServiceStatus.values) or ServiceStatus.ACTIVE,
            unit=ctx.get("staff_mgmt_serviceunit", row["unit_id"], ServiceUnit) if row.get("unit_id") else None,
            started_on=row.get("started_on"), ended_on=row.get("ended_on"), duties=(row.get("duties") or "").strip(),
            availability=clean.text(row.get("availability"))[:255], skills=clean.text(row.get("skills"))[:255],
            allowance_minor=clean.minor(allowance) if allowance is not None else None,
            allowance_currency=clean.text(row.get("allowance_currency")).upper()[:3] if allowance is not None else "",
            emergency_name=clean.text(row.get("emergency_name"))[:255],
            emergency_phone=_phone(ctx, row.get("emergency_phone"), record), notes=(row.get("notes") or "").strip(),
            legacy_id=f"jcf:{row['id']}")
        _stamp(m, row.get("created_at"))
        ctx.remember("staff_mgmt_worker", row["id"], m)
        ctx.count("service_member")

    for row in src.table("staff_mgmt_worker_other_units"):
        member = ctx.get("staff_mgmt_worker", row["worker_id"], ServiceMember)
        unit = ctx.get("staff_mgmt_serviceunit", row["serviceunit_id"], ServiceUnit)
        if member and unit and unit.pk != member.unit_id:
            _, created = ServiceMemberUnit.objects.get_or_create(member=member, unit=unit)
            ctx.count("service_member_unit", int(created))

    for row in units:  # leads, now that members exist
        lead = ctx.get("staff_mgmt_worker", row["lead_id"], ServiceMember) if row.get("lead_id") else None
        if lead:
            ServiceUnit.objects.filter(pk=ctx.target_id("staff_mgmt_serviceunit", row["id"]), lead__isnull=True) \
                .update(lead=lead)

    for row in src.table("staff_mgmt_serviceentry"):
        if not _new(ctx, "staff_mgmt_serviceentry", row):
            continue
        member = ctx.get("staff_mgmt_worker", row["worker_id"], ServiceMember)
        if member is None:
            continue
        e = ServiceEntry.objects.create(
            member=member, kind=clean.choice(row.get("kind"), EntryKind.values) or EntryKind.NOTE,
            occurred_on=row["occurred_on"], text=(row.get("text") or "").strip() or "-",
            recorded_by=_staff(ctx, row.get("recorded_by_id")), legacy_id=f"jcf:{row['id']}")
        _stamp(e, row.get("created_at"))
        ctx.remember("staff_mgmt_serviceentry", row["id"], e)
        ctx.count("service_entry")


def representatives(src, ctx: Run) -> None:
    for row in src.table("staff_mgmt_representative"):
        if not _new(ctx, "staff_mgmt_representative", row):
            continue
        person = _person(ctx, row["contact_id"])
        if person is None:
            _missing_contact(ctx, "staff_mgmt_representative", row)
            continue
        code, raw = clean.country(row.get("country"))
        region = ", ".join(p for p in (clean.text(row.get("region")), raw) if p)
        r = Representative.objects.create(person=person, country=code, region=region[:255], legacy_id=f"jcf:{row['id']}")
        _stamp(r, row.get("created_at"))
        ctx.remember("staff_mgmt_representative", row["id"], r)
        ctx.count("representative")


# --- Publishing lists ---------------------------------------------------------------------------


def resources(src, ctx: Run) -> None:
    for row in src.table("resources_digitalresource"):
        if not _new(ctx, "resources_digitalresource", row):
            continue
        r = DigitalResource.objects.create(
            title=clean.text(row["title"])[:120], url=clean.text(row["url"])[:500],
            category=clean.choice(row.get("category"), ResourceCategory.values) or ResourceCategory.OTHER,
            audience=clean.choice(row.get("audience"), ResourceAudience.values) or ResourceAudience.EVERYONE,
            language=clean.text(row.get("language"))[:40], description=clean.text(row.get("description"))[:255],
            share_privately=bool(row.get("share_privately")), position=row.get("position") or 0,
            is_active=row.get("is_active", True), legacy_id=f"jcf:{row['id']}")
        _stamp(r, row.get("created_at"))
        ctx.remember("resources_digitalresource", row["id"], r)
        ctx.count("digital_resource")


def teaching_topics(src, ctx: Run) -> None:
    for row in src.table("teachings_teaching"):
        if not _new(ctx, "teachings_teaching", row):
            continue
        t, created = TeachingTopic.objects.get_or_create(topic=clean.text(row["topic"])[:255], defaults=dict(
            format=clean.choice(row.get("format"), TeachingFormat.values) or TeachingFormat.LECTURE,
            language=LANGUAGES.get(clean.text(row.get("language")).lower(), "en"),
            status=TOPIC_STATUSES.get(clean.text(row.get("status")).lower(), "PENDING"),
            description=(row.get("description") or "").strip(), legacy_id=f"jcf:{row['id']}"))
        if created:
            _stamp(t, row.get("created_at"))
            ctx.count("teaching_topic")
        ctx.remember("teachings_teaching", row["id"], t)
