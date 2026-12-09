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
               referral="", is_member=True, is_student=False, centre_id=None, phone=phone, telephone="",
               created_at=T0)
    return row | extra


def jcf_tables():
    return {
        "centres_centre": [dict(id=1, name="Accra", slug="accra", address="Osu", country="Ghana", description="",
                                leader_name="Kofi", contact_email="accra@example.org", latitude=None, longitude=None,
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
                              image="", type="specific", goal_amount=Decimal("60000.00"), currency="GHS",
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
                                     category="events", is_published=True, created_at=T0)],
    }


def dbj_tables():
    pbkdf2 = make_password("student-pass")
    bcrypt_hash = bcrypt.hashpw(b"bcrypt-pass", bcrypt.gensalt(4)).decode()
    user = dict(email_verified=T0, phone=None, first_name=None, last_name=None, name=None, password=None,
                accessLevel="ADVANCED", role="STUDENT", created_at=T0)
    return {
        "users": [
            user | dict(id="u1", email="Kwame@Example.com", first_name="Kwame", password=pbkdf2, phone="+0244000001"),
            user | dict(id="u2", email="yaa@example.com", first_name="Yaa", password=bcrypt_hash, accessLevel="BEGINNER"),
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
    assert CentreAffiliation.objects.get(person=kwame).centre.slug == "accra"
    assert kwame.created_at == T0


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
    assert {(b.kind, b.title) for b in SiteBlock.objects.all()} == {("TESTIMONIAL", "Abena"), ("IMPACT_STAT", "5,000+")}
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
