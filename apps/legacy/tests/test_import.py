"""Importing the old systems, from small in-memory copies of their tables."""

from datetime import UTC, date, datetime, time
from decimal import Decimal

import bcrypt
import pytest
from allauth.account.models import EmailAddress
from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.core.management import call_command

from apps.community.models import CentreAffiliation
from apps.content.models import Campaign, ContentItem, Event, SiteBlock
from apps.identity.models import Account
from apps.learning.models import Course, Lesson, LessonPractice, LessonProgress, Practice
from apps.legacy import dbj, jcf
from apps.legacy.management.commands.import_legacy import possible_duplicates
from apps.legacy.models import LegacyRecord
from apps.legacy.run import Run
from apps.legacy.sources import FakeSource, NotReadOnly, Source
from apps.memberships.models import Membership, MembershipEvent
from apps.payments.models import Order, Transaction
from apps.people.models import ContactPoint, Person
from apps.staff.models import RoleAssignment

pytestmark = pytest.mark.django_db
T0 = datetime(2025, 3, 1, 9, 0, tzinfo=UTC)


def contact(id, name, phone, **extra):
    row = dict(id=id, full_name=name, gender="Male ", date_of_birth=None, day_of_birth="", email="", profession="",
               religion="N/A", residence="", hometown="", country=" America", father_name="", mother_name="",
               referral="", is_member=True, is_active=True, is_student=False, centre_id=None, phone=phone, telephone="",
               created_at=T0)
    return row | extra


def jcf_tables():
    return {
        "centres_centre": [dict(id=1, name="Accra", slug="accra", address="Osu", country="Ghana", description="",
                                leader_name="Kofi", leader_title="Centre Director", leader_avatar="centres/leaders/kofi.jpg",
                                image="centres/accra.jpg", location="Accra", whatsapp_link="https://chat.whatsapp.com/x",
                                contact_email="accra@example.org", contact_phone="+233200000001", latitude=None, longitude=None,
                                is_active=True, created_at=T0)],
        "members_contact": [
            contact(10, " Kwame  Mensah ", "+233244000001", centre_id=1, father_name="Yaw", email="kwame@example.com"),
            contact(11, "Ama Owusu", "+0000", gender="Female", country="Ghana/ America", is_member=False),
            contact(12, "Esi Boateng", "+0244000003", telephone="+233244000003"),
        ],
        "accounts_user": [dict(id=1, email="Office@JCF.example", password=make_password("old-portal-pass"),
                               first_name="Efua", last_name="Asante", is_active=True, is_superuser=True,
                               date_joined=T0)],
        "accounts_profile": [dict(user_id=1, role="secretary")],
        "blog_author": [dict(id=1, name="Dr. Baffour Jan", role="Founder")],
        "blog_tag": [dict(id=1, name="Truth", slug="truth")],
        "blog_category": [dict(id=1, name="Teachings", slug="teachings")],
        "blog_post": [dict(id=1, title="On Truth", slug="on-truth", excerpt="<p>Short</p>",
                           content="<p>Body <strong>bold</strong></p>", image="blog/posts/truth.jpg",
                           video_link="https://youtu.be/vid1", author_id=1, category_id=1, status="published",
                           published_date=T0, created_at=T0)],
        "blog_post_tags": [dict(post_id=1, tag_id=1)],
        "causes_cause": [dict(id=1, title="Water", slug="water", description="<p>Wells</p>", content="<p>Long</p>",
                              image="", gallery=["causes/well-1.jpg", "causes/well-2.jpg"], type="specific", goal_amount=Decimal("60000.00"), currency="GHS",
                              impact_statement="", is_active=True, created_at=T0)],
        "causes_donation": [
            dict(id=1, cause_id=1, donor_name="Kojo", donor_email="kojo@example.com", amount=Decimal("250.50"),
                 currency="GHS", method="online", status="completed", reference="", paystack_reference="JCF-1-1",
                 notes="", is_anonymous=False, donated_at=T0, created_at=T0),
            dict(id=2, cause_id=1, donor_name="Donor 1", donor_email="donor1@seed.example", amount=Decimal("18.72"),
                 currency="GHS", method="online", status="completed", reference="", paystack_reference="",
                 notes="", is_anonymous=False, donated_at=T0, created_at=T0),
        ],
        "events_event": [dict(id=1, title="Retreat", slug="retreat", description="<p>Come</p>", content="",
                              date=date(2026, 8, 1), end_date=date(2026, 8, 3), time=time(9, 0), location="Accra",
                              address="", image="", registration_url="", is_published=True, created_at=T0)],
        "website_testimonial": [dict(id=1, name="Abena", role="Member", avatar="", quote="Changed my life",
                                     is_published=True, order=1, created_at=T0)],
        "website_impactstat": [dict(id=1, label="Lives touched", value=5000, prefix="", suffix="+", order=1)],
        "website_galleryitem": [dict(id=1, title="No picture", description="", image="", thumbnail="",
                                     category="events", is_published=True, created_at=T0),
                                dict(id=2, title="Retreat film", description="", image="", thumbnail="", type="video",
                                     video_url="https://youtu.be/vid2", category="events", date=date(2025, 8, 1),
                                     is_published=True, created_at=T0)],
        **office_tables(),
    }


def office_tables():
    request = dict(full_name="Abena Darko", phone="+233200000009", email="", date_of_birth=None, day_of_birth="",
                   profession="Trader", hometown="Kumasi", religion="Christian", residence="Accra", heard_from="youtube",
                   heard_detail="", preferred_mode="Remote", note="", created_contact=True, handled_by_id=None,
                   handled_at=None, created_at=T0, consultation_id=None, contact_id=None)
    return {
        "members_inquiry": [dict(id=1, contact_id=10, subject="Sleep", remark="Restless", guidance="Rest",
                                 created_at=T0)],
        "members_datafile": [dict(id=1, contact_id=10, file="data-files/scan.pdf", created_at=T0)],
        "consultations_consultation": [
            dict(id=1, contact_id=10, mode="Remote", scheduled_date=date(2026, 1, 5), done=True, sms_sent_at=T0,
                 created_at=T0, updated_at=T0),
        ],
        "consultations_consultationrequest": [
            request | dict(id=1, contact_id=10, status="booked", consultation_id=1, created_contact=False,
                           handled_by_id=1, full_name="Kwame Mensah"),
            request | dict(id=2, status="new"),  # contact deleted: a person is made from the form
            request | dict(id=3, contact_id=12, status="closed"),
        ],
        "website_volunteeropportunity": [dict(id=1, title="Ushering", description="Welcome guests", location="Accra",
                                              commitment="Sundays", skills=["care"], is_active=True, created_at=T0)],
        "website_contactsubmission": [dict(id=1, name="Kojo", email="kojo@example.com", subject="Hello",
                                           message="Hi", is_read=True, created_at=T0)],
        "website_volunteerapplication": [dict(id=1, name="Yaw", email="yaw@example.com", phone="0244111222",
                                              centre_preference="", skills="", availability="Weekends", message="",
                                              status="accepted", created_at=T0)],
        "website_joincentrerequest": [dict(id=1, name="Efe", email="efe@example.com", phone="+233244555666",
                                           centre_id=1, message="", status="pending", created_at=T0)],
        "website_newslettersubscriber": [dict(id=1, email="Reader@Example.com", is_active=True, subscribed_at=T0),
                                         dict(id=2, email="gone@example.com", is_active=False, subscribed_at=T0)],
        "website_foundationregistration": [dict(id=1, name="Kofi", email="kofi@example.com", phone="", country="Ghana",
                                                region="", created_at=T0, reviewed_at=T0, reviewed_by_id=1)],
        "staff_mgmt_serviceunit": [dict(id=1, name="Media", description="", icon="megaphone", lead_id=1,
                                        portal_roles=["media_operations"], is_active=True, created_at=T0)],
        "staff_mgmt_worker": [dict(id=1, contact_id=12, title="Editor", service_type="part_time", status="active",
                                   unit_id=1, started_on=date(2024, 1, 1), ended_on=None, duties="", availability="",
                                   skills="", allowance=Decimal("500.00"), allowance_currency="GHS", emergency_name="",
                                   emergency_phone="", notes="", created_at=T0)],
        "staff_mgmt_worker_other_units": [dict(id=1, worker_id=1, serviceunit_id=1)],
        "staff_mgmt_serviceentry": [dict(id=1, worker_id=1, kind="appreciation", occurred_on=date(2025, 6, 1),
                                         text="Thank you", recorded_by_id=1, created_at=T0)],
        "staff_mgmt_representative": [dict(id=1, contact_id=11, country="United Kingdom", region="London",
                                           created_at=T0)],
        "resources_digitalresource": [dict(id=1, title="Inner Space", url="https://drbaffourjan.com", category="platform",
                                           audience="students", language="", description="", share_privately=False,
                                           position=1, is_active=True, created_at=T0)],
        "teachings_teaching": [dict(id=1, topic="The breath", format="lecture", language="twi", status="archive",
                                    description="", created_at=T0)],
    }


def dbj_tables():
    pbkdf2 = make_password("student-pass")
    bcrypt_hash = bcrypt.hashpw(b"bcrypt-pass", bcrypt.gensalt(4)).decode()
    user = dict(email_verified=T0, phone=None, first_name=None, last_name=None, name=None, password=None,
                has_completed_onboarding=False,
                accessLevel="ADVANCED", role="STUDENT", created_at=T0)
    return {
        "users": [
            user | dict(id="u1", email="Kwame@Example.com", first_name="Kwame", password=pbkdf2, phone="+0244000001"),
            user | dict(id="u2", email="yaa@example.com", first_name="Yaa", password=bcrypt_hash, accessLevel="BEGINNER",
                        has_completed_onboarding=True),
            user | dict(id="u3", email="google@example.com", name="Google Only", email_verified=None),
            user | dict(id="u4", email="office@jcf.example", first_name="Efua", role="ADMIN"),
        ],
        "accounts": [dict(id="a1", user_id="u3", provider="google", provider_account_id="g-333"),
                     dict(id="a2", user_id="u1", provider="credentials", provider_account_id="u1")],
        "Payment": [dict(id="p1", userId="u1", provider="PAYSTACK", providerRef="IS-ABC", amount=Decimal("3000"),
                         currency="GHS", status="SUCCESS", createdAt=T0)],
        "Membership": [
            dict(id="m1", userId="u1", status="ACTIVE", startedAt=T0, expiresAt=None, provider="PAYSTACK",
                 providerRef="IS-ABC"),
            dict(id="m2", userId="u2", status="ACTIVE", startedAt=T0, expiresAt=None, provider=None, providerRef=None),
            dict(id="m3", userId="u3", status="FREE", startedAt=T0, expiresAt=None, provider=None, providerRef=None),
        ],
        "Course": [dict(id="c1", slug="path-to-truth", title="Path to Truth", description="d",
                        thumbnail="courses/path.jpg", type="MAIN_COURSE", accessLevel="INTERMEDIATE",
                        isSequential=True, sortOrder=2, isPublished=True, createdAt=T0)],
        "Module": [dict(id="mod1", title="2026 JCF Retreat", order=1, courseId="c1")],
        "Lesson": [
            dict(id="l1", title="Introduction", slug=None, description="Blurb", videoProvider="VIMEO", videoId="111",
                 twiVideoId="222", durationSec=600, thumbnail=None, order=1, isPreview=True, summary="## Notes",
                 moduleId="mod1"),
            dict(id="l2", title="Introduction", slug=None, description=None, videoProvider="YOUTUBE", videoId="yt2",
                 twiVideoId=None, durationSec=None, thumbnail="lessons/two.jpg", order=2, isPreview=False,
                 summary=None, moduleId="mod1"),
        ],
        "Practice": [dict(id="pr1", slug="breath", title="Breath", summary=None, instructions="Breathe",
                          videoProvider=None, videoId=None, durationSec=None, thumbnail=None, isPublished=False,
                          createdAt=T0)],
        "LessonPractice": [dict(lessonId="l1", practiceId="pr1", startsAtSec=30, order=0)],
        "LessonProgress": [dict(id="lp1", userId="u1", lessonId="l1", lastPositionSec=120, completed=True,
                                updatedAt=T0)],
        "lead_subscribers": [
            dict(id="ls1", email="Seeker@Example.com", source="exit-intent", subscribed_at=T0, unsubscribed_at=None,
                 sequence_step=0, last_sent_at=None),
            dict(id="ls2", email="left@example.com", source=None, subscribed_at=T0, unsubscribed_at=T0,
                 sequence_step=0, last_sent_at=None),
        ],
        "access_requests": [
            dict(id="ar1", user_id="u2", requested_level="ADVANCED", current_level="BEGINNER", course_id="c1",
                 course_slug="path-to-truth", message="Please", status="PENDING", reviewed_at=None, reviewed_by=None,
                 review_note=None, created_at=T0),
            dict(id="ar2", user_id="u2", requested_level="INTERMEDIATE", current_level="BEGINNER", course_id=None,
                 course_slug=None, message=None, status="CANCELED", reviewed_at=None, reviewed_by=None,
                 review_note=None, created_at=T0),
        ],
    }


def import_both():
    jcf_run, dbj_run = Run(source="JCF"), Run(source="DBJ")
    jcf.run(FakeSource(jcf_tables()), jcf_run, media_url="https://files.jcf.example")
    dbj.run(FakeSource(dbj_tables()), dbj_run, media_url="https://img.dbj.example")
    possible_duplicates(dbj_run)
    return jcf_run, dbj_run


def person(legacy_id) -> Person:
    return Person.objects.get(legacy_id=legacy_id)


def kinds(run):
    return [i.kind for i in run.issues]


# --- JCF --------------------------------------------------------------------------------


def test_contacts_become_people_with_contacts_care_membership_and_centre():
    jcf_run, _ = import_both()
    kwame = person("jcf:10")
    assert (kwame.name, kwame.gender, kwame.country) == ("Kwame Mensah", "MALE", "US")
    points = {(p.kind, p.value, p.can_sign_in) for p in kwame.contact_points.all()}
    assert points == {("PHONE", "+233244000001", False), ("EMAIL", "kwame@example.com", False)}
    assert kwame.care_record.father_name == "Yaw" and kwame.care_record.religion == ""
    m = Membership.objects.get(person=kwame)
    assert (m.program.code, m.status, m.source, m.started_at) == ("FOUNDATION", "ACTIVE", "IMPORT", T0)
    assert MembershipEvent.objects.get(membership=m).type == "IMPORTED"
    centre = CentreAffiliation.objects.get(person=kwame).centre
    assert (centre.slug, centre.contact_phone) == ("accra", "+233200000001")
    assert kwame.created_at == T0


def test_inactive_contacts_get_no_membership_but_keep_their_records():
    tables = jcf_tables()
    tables["members_contact"].append(contact(13, "Yaa Asantewaa", "+233244000013", is_active=False))
    tables["members_inquiry"] = [*tables.get("members_inquiry", []),
                                 dict(id=913, contact_id=13, subject="Guidance", remark="", guidance="", created_at=T0)]
    run = Run(source="JCF")
    jcf.run(FakeSource(tables), run, media_url="https://files.example.org")
    yaa = person("jcf:13")
    assert not Membership.objects.filter(person=yaa).exists()
    assert yaa.contact_points.count() == 1 and yaa.inquiries.count() == 1
    assert run.counts["skipped: Foundation memberships of inactive contacts"] == 1
    assert Membership.objects.filter(person=person("jcf:10")).exists()


def test_unreadable_values_are_kept_for_staff_not_lost():
    jcf_run, _ = import_both()
    ama = person("jcf:11")
    assert not ama.contact_points.exists() and not Membership.objects.filter(person=ama).exists()
    assert "+0000" in ama.care_record.staff_notes and "Ghana/ America" in ama.care_record.staff_notes
    esi = person("jcf:12")
    assert list(esi.contact_points.values_list("value", flat=True)) == ["+233244000003"]  # repaired, once
    assert {"phone unreadable", "phone repaired", "centre leader"} <= set(kinds(jcf_run))


def test_portal_staff_keep_their_password_and_get_their_roles():
    import_both()
    account = person("jcf:user:1").account
    assert account.check_password("old-portal-pass")
    assert EmailAddress.objects.get(user=account).email == "office@jcf.example"
    assert set(RoleAssignment.objects.filter(account=account).values_list("role__code", flat=True)) == {"ADMIN", "SECRETARY"}


def test_website_content_and_real_donations_only():
    jcf_run, _ = import_both()
    article = ContentItem.objects.get(slug="on-truth")
    assert (article.channel.code, article.type, article.status, article.summary) == ("FOUNDATION", "ARTICLE", "PUBLISHED", "Short")
    assert article.body == "Body **bold**" and article.author.name == "Dr. Baffour Jan"
    assert article.cover.thumbnail == "https://files.jcf.example/blog/posts/truth.jpg"
    assert article.media.get().media_asset.provider_id == "vid1"
    assert sorted(article.content_tags.values_list("tag__slug", flat=True)) == ["teachings", "truth"]

    water = Campaign.objects.get(slug="water")
    assert (water.goal_amount_minor, water.summary, water.status) == (6_000_000, "Wells", "ACTIVE")
    order = Order.objects.get(purpose="DONATION")  # the seed donation was left out
    assert (order.reference, order.amount_minor, order.status, order.campaign) == ("JCF-DON-1", 25_050, "PAID", water)
    assert order.transactions.get().provider_ref == "JCF-1-1" and order.donation_detail.donor_name == "Kojo"
    assert jcf_run.counts["skipped: made-up donations from the seed command"] == 1

    event = Event.objects.get(slug="retreat")
    assert event.starts_at.isoformat() == "2026-08-01T09:00:00+00:00" and event.ends_at.day == 3
    assert {(b.kind, b.title) for b in SiteBlock.objects.all()} == {
        ("TESTIMONIAL", "Abena"), ("IMPACT_STAT", "5,000+"), ("GALLERY_VIDEO", "Retreat film")}
    assert "gallery" in kinds(jcf_run)


# --- drbaffourjan -----------------------------------------------------------------------


def test_students_sign_in_with_the_same_email_and_password():
    import_both()
    kwame = person("dbj:u1").account
    assert kwame.check_password("student-pass")
    yaa = person("dbj:u2").account
    assert yaa.check_password("bcrypt-pass")
    google = person("dbj:u3")
    assert not google.account.has_usable_password() and google.name == "Google Only"
    sign_in = ContactPoint.objects.get(person=person("dbj:u1"), kind="EMAIL")
    assert (sign_in.value, sign_in.can_sign_in, sign_in.is_verified) == ("kwame@example.com", True, True)
    phone = ContactPoint.objects.get(person=person("dbj:u1"), kind="PHONE")
    assert (phone.value, phone.can_sign_in) == ("+233244000001", False)  # never verified there


def test_google_links_carry_over_and_prove_the_email():
    from allauth.socialaccount.models import SocialAccount

    _, dbj_run = import_both()
    google = person("dbj:u3")
    assert SocialAccount.objects.get().user == google.account and SocialAccount.objects.get().uid == "g-333"
    assert ContactPoint.objects.get(person=google, kind="EMAIL").is_verified
    assert dbj_run.counts["skipped: credentials sign-in links"] == 1


def test_a_student_with_the_portal_staff_email_is_the_same_person():
    _, dbj_run = import_both()
    assert not Person.objects.filter(legacy_id="dbj:u4").exists()
    assert LegacyRecord.objects.get(source="DBJ", source_table="users", source_id="u4").target_id == \
        person("jcf:user:1").account.pk
    assert {"merged", "staff role"} <= set(kinds(dbj_run))


def test_payments_and_inner_space_memberships():
    import_both()
    kwame = person("dbj:u1")
    order = Order.objects.get(reference="DBJ-p1")
    assert (order.person, order.amount_minor, order.status, order.price.currency) == (kwame, 300_000, "PAID", "GHS")
    m = Membership.objects.get(person=kwame)
    assert (m.program.code, m.level, m.expires_at, m.source) == ("INNER_SPACE", "ADVANCED", None, "IMPORT")
    assert MembershipEvent.objects.get(membership=m).transaction == Transaction.objects.get(provider_ref="IS-ABC")
    assert Membership.objects.get(person=person("dbj:u2")).level == "BEGINNER"
    assert not Membership.objects.filter(person=person("dbj:u3")).exists()  # FREE is no membership


def test_courses_lessons_practices_and_progress():
    import_both()
    course = Course.objects.get(slug="path-to-truth")
    assert (course.subtitle, course.type, course.min_level, course.status) == ("2026 JCF Retreat", "MAIN", "INTERMEDIATE", "PUBLISHED")
    assert course.cover.thumbnail == "https://img.dbj.example/courses/path.jpg"
    first, second = course.lessons.order_by("position")
    assert (first.slug, second.slug) == ("introduction", "introduction-2")
    assert (first.summary, first.notes, first.is_preview) == ("Blurb", "## Notes", True)
    assert {(m.language, m.media_asset.provider_id, m.media_asset.is_private) for m in first.media.all()} == {
        ("en", "111", True), ("tw", "222", True)}
    assert second.media.get().media_asset.thumbnail == "https://img.dbj.example/lessons/two.jpg"
    assert Practice.objects.get().status == "DRAFT" and LessonPractice.objects.get().starts_at_sec == 30
    progress = LessonProgress.objects.get()
    assert (progress.lesson, progress.position_sec, progress.completed_at) == (first, 120, T0)


def test_people_in_both_systems_are_listed_for_staff():
    _, dbj_run = import_both()
    duplicates = [i for i in dbj_run.issues if i.kind == "possible duplicate"]
    assert len(duplicates) == 2  # Kwame's email and phone
    assert all(str(person("jcf:10").pk) in i.message and str(person("dbj:u1").pk) in i.message for i in duplicates)


def test_the_office_records_come_across():
    from apps.content.models import TeachingTopic
    from apps.office.models import Consultation, DigitalResource, Inquiry, PersonFile, Request, Subscription
    from apps.service.models import Representative, ServiceEntry, ServiceMember, ServiceUnit

    import_both()
    kwame = person("jcf:10")
    assert Inquiry.objects.get().person == kwame and PersonFile.objects.get().storage_key == "data-files/scan.pdf"
    booked = Consultation.objects.get(legacy_id="jcf:1")
    assert (booked.status, booked.mode, booked.heard_from, booked.preferred_mode) == ("DONE", "REMOTE", "YOUTUBE", "REMOTE")
    assert booked.handled_by.person.given_name == "Efua"
    waiting = Consultation.objects.get(status="REQUESTED")
    assert waiting.person.name == "Abena Darko" and waiting.created_person
    assert Consultation.objects.get(status="CANCELLED").person == person("jcf:12")

    by_kind = {r.kind: r for r in Request.objects.all()}
    assert by_kind["CONTACT"].status == "REVIEWED" and by_kind["VOLUNTEER"].phone == "+233244111222"
    assert by_kind["JOIN_CENTRE"].centre.slug == "accra" and by_kind["JOIN_FOUNDATION"].status == "REVIEWED"
    assert {(s.email, s.unsubscribed_at is None) for s in Subscription.objects.filter(list="FOUNDATION_NEWS")} == {
        ("reader@example.com", True), ("gone@example.com", False)}

    member = ServiceMember.objects.get()
    assert (member.person, member.type, member.allowance_minor) == (person("jcf:12"), "PART_TIME", 50000)
    unit = ServiceUnit.objects.get()
    assert unit.allowed_roles == ["MEDIA_OPERATIONS"] and unit.lead == member
    assert not member.other_units.exists()  # the main unit is not repeated
    assert ServiceEntry.objects.get().kind == "APPRECIATION"
    assert Representative.objects.get().country == "GB"
    assert DigitalResource.objects.get().audience == "STUDENTS"
    topic = TeachingTopic.objects.get()
    assert (topic.language, topic.status) == ("tw", "ARCHIVED")


def test_website_presentation_comes_across():
    from apps.community.models import Centre
    from apps.content.models import Campaign, SiteBlock

    import_both()
    accra = Centre.objects.get(slug="accra")
    assert (accra.city, accra.leader_name, accra.leader_title) == ("Accra", "Kofi", "Centre Director")
    assert accra.image.thumbnail == "https://files.jcf.example/centres/accra.jpg" and accra.leader_image
    water = Campaign.objects.get(slug="water")
    assert [i.image.storage_key for i in water.images.all()] == ["causes/well-1.jpg", "causes/well-2.jpg"]
    video = SiteBlock.objects.get(kind="GALLERY_VIDEO")
    assert (video.link_url, str(video.occurred_on), video.image) == ("https://youtu.be/vid2", "2025-08-01", None)


def test_letters_subscribers_and_onboarding_come_across(mailoutbox):
    from apps.office.models import Subscription

    import_both()
    subs = {s.email: s for s in Subscription.objects.filter(list="INNER_SPACE_LEADS")}
    assert subs["seeker@example.com"].sequence_step == 1 and subs["left@example.com"].unsubscribed_at
    assert mailoutbox == []  # the first letter went out from the old site already
    assert person("dbj:u2").account.onboarded_at and not person("dbj:u3").account.onboarded_at


def test_level_up_requests_come_across():
    from apps.memberships.models import AccessRequest

    import_both()
    waiting = AccessRequest.objects.get(status="PENDING")
    assert waiting.course.slug == "path-to-truth" and waiting.person.legacy_id.startswith("dbj")
    withdrawn = AccessRequest.objects.get(status="DECLINED")
    assert "Withdrawn" in withdrawn.decision_note


def test_running_again_imports_nothing_twice():
    import_both()
    before = {m: m.objects.count() for m in (Person, ContactPoint, Account, Order, Course, Lesson, LessonProgress,
                                              Membership, ContentItem, SiteBlock, LegacyRecord)}
    jcf_run, dbj_run = import_both()
    assert {m: m.objects.count() for m in before} == before
    assert not [k for k in jcf_run.counts | dbj_run.counts if not k.startswith(("skipped", "issue"))]


# --- Reading the old databases ----------------------------------------------------------


def test_sources_are_read_only():
    db = settings.DATABASES["default"]
    url = f"postgresql://{db['USER'] or ''}@{db['HOST'] or 'localhost'}:{db['PORT'] or 5432}/{db['NAME']}"
    source = Source(url)
    try:
        with pytest.raises(Exception, match="read-only"):
            source.conn.execute("CREATE TABLE should_not_exist (id int)")
    finally:
        source.close()
    assert NotReadOnly


def test_the_command_needs_sources():
    with pytest.raises(Exception, match="LEGACY_JCF_DATABASE_URL"):
        call_command("import_legacy", jcf_url="", dbj_url="")
