"""
Made-up data for trying the staff portal and websites on a local machine:
two centres, a dozen people, two staff accounts, and something of everything
jancosmicfoundation.org shows (articles, events, campaigns, website blocks, a
volunteer opportunity; a locked article, a cancelled event and a closed
campaign among them). Never for production: it refuses to run unless DEBUG is
on, and everything is invented.

Staff accounts it creates (local use only):
- admin@demo.jiva.test, password "demo-office-2026" (Admin)
- secretary@demo.jiva.test, password "demo-office-2026" (Secretary; must
  choose their own password at first sign-in)

Running it again changes nothing.
"""

from datetime import timedelta

from allauth.account.models import EmailAddress
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.community.models import Centre, CentreAffiliation
from apps.content.models import (
    Campaign, Channel, ContentItem, ContentMedia, ContentTag, Event, SiteBlock, Tag, Visibility,
)
from apps.identity import contacts
from apps.identity.models import Account
from apps.media.models import MediaAsset
from apps.memberships import services as memberships
from apps.memberships.models import Level, MembershipSource, Program
from apps.office.models import VolunteerOpportunity
from apps.people.models import ContactPoint, Person
from apps.staff.models import Role, RoleAssignment

PASSWORD = "demo-office-2026"
CENTRES = [("demo-accra", "Accra Centre (demo)", "Accra"), ("demo-kumasi", "Kumasi Centre (demo)", "Kumasi")]
PEOPLE = [
    # given, family, phone, email, centre, inner space level
    ("Akosua", "Demo", "+233200000101", "akosua@demo.jiva.test", "demo-accra", "BEGINNER"),
    ("Kwabena", "Demo", "+233200000102", None, "demo-accra", None),
    ("Efua", "Sample", "+233200000103", "efua@demo.jiva.test", "demo-kumasi", "INTERMEDIATE"),
    ("Yaw", "Sample", "+233200000104", None, "demo-kumasi", None),
    ("Abena", "Example", None, "abena@demo.jiva.test", None, "BEGINNER"),
    ("Kojo", "Example", "+233200000106", None, "demo-accra", None),
    ("Adjoa", "Testing", "+233200000107", "adjoa@demo.jiva.test", "demo-kumasi", "ADVANCED"),
    ("Kofi", "Testing", "+233200000108", None, None, None),
    ("Ama", "Placeholder", "+233200000109", "ama@demo.jiva.test", "demo-accra", None),
    ("Kwame", "Placeholder", "+233200000110", None, "demo-kumasi", None),
]
STAFF = [("Admin", "Demo", "admin@demo.jiva.test", "ADMIN", False),
         ("Secretary", "Demo", "secretary@demo.jiva.test", "SECRETARY", True)]

# A public teaching on the Foundation's own YouTube channel, for its picture too.
VIDEO = "dA1fa8xAyic"
ARTICLE = """The opening paragraph of a made-up article, with **bold** and *italic* words
and [a link](https://example.org).

## A heading

1. First step
2. Second step

> A short quotation.

| Day | Practice |
|---|---|
| Monday | Sitting |

<script>document.title = "unsafe"</script>

### A smaller heading

- One point
- Another point
"""


def website_content(centres: dict) -> None:
    """Everything the Foundation's website lists. Keyed by slug, title or
    legacy id, so a second run adds nothing."""
    now = timezone.now()
    picture, _ = MediaAsset.objects.get_or_create(legacy_id="demo:picture", defaults=dict(
        kind=MediaAsset.Kind.IMAGE, provider=MediaAsset.Provider.R2, storage_key="demo/picture.jpg",
        title="Demo picture", thumbnail=f"https://i.ytimg.com/vi/{VIDEO}/hqdefault.jpg"))
    video, _ = MediaAsset.objects.get_or_create(legacy_id="demo:video", defaults=dict(
        kind=MediaAsset.Kind.VIDEO, provider=MediaAsset.Provider.YOUTUBE, provider_id=VIDEO, title="Demo teaching",
        language="en", duration_sec=600, thumbnail=picture.thumbnail))

    Centre.objects.filter(pk=centres["demo-accra"].pk, description="", leader_name="").update(
        description="A made-up centre for trying the website.", leader_name="Akosua Demo",
        leader_title="Centre Leader", address="1 Example Street", contact_email="accra@demo.jiva.test",
        contact_phone="+233200000100", latitude="5.603700", longitude="-0.187000", image=picture)

    tags = {slug: Tag.objects.get_or_create(slug=slug, defaults={"name": name})[0]
            for slug, name in (("inner-peace", "Inner Peace"), ("daily-practice", "Daily Practice"))}
    foundation = Channel.objects.get(code=Channel.FOUNDATION)
    for days, slug, title, visibility, names, media in (
        (3, "demo-first-steps", "First steps (demo)", Visibility.PUBLIC, ["inner-peace", "daily-practice"], None),
        (10, "demo-watch-and-read", "Watch and read (demo)", Visibility.PUBLIC, ["inner-peace"], video),
        (20, "demo-no-tags", "An article without tags (demo)", Visibility.PUBLIC, [], None),
        (5, "demo-members-article", "For signed-in readers (demo)", Visibility.SIGNED_IN, ["inner-peace"], None),
    ):
        item, created = ContentItem.objects.get_or_create(channel=foundation, slug=slug, defaults=dict(
            type=ContentItem.Type.ARTICLE, title=title, summary="A made-up summary for the card.", body=ARTICLE,
            cover=picture if media is None and names else None, status=ContentItem.Status.PUBLISHED,
            published_at=now - timedelta(days=days), visibility=visibility))
        if created:
            for name in names:
                ContentTag.objects.create(content_item=item, tag=tags[name])
            if media:
                ContentMedia.objects.create(content_item=item, media_asset=media)

    morning = now.replace(hour=8, minute=30, second=0, microsecond=0)
    for slug, title, starts, ends, status, url in (
        ("demo-retreat", "Retreat (demo)", 30, 35, Event.Status.PUBLISHED, "https://example.org/register"),
        ("demo-sitting", "Evening sitting (demo)", 45, None, Event.Status.PUBLISHED, ""),
        ("demo-cancelled", "Cancelled gathering (demo)", 14, None, Event.Status.CANCELLED, "https://example.org/register"),
        ("demo-past", "A past gathering (demo)", -60, -58, Event.Status.PUBLISHED, ""),
    ):
        Event.objects.get_or_create(slug=slug, defaults=dict(
            title=title, summary="A made-up gathering.", body=ARTICLE, cover=picture if ends else None,
            starts_at=morning + timedelta(days=starts), ends_at=morning + timedelta(days=ends) if ends else None,
            centre=centres["demo-accra"], location="Accra", address="1 Example Street", registration_url=url,
            status=status))

    for slug, title, type_, goal, status in (
        ("demo-library", "A library for the centre (demo)", Campaign.Type.SPECIFIC, 10_000_00, Campaign.Status.ACTIVE),
        ("demo-outreach", "Outreach (demo)", Campaign.Type.ONGOING, 0, Campaign.Status.ACTIVE),
        ("demo-closed", "A finished campaign (demo)", Campaign.Type.SPECIFIC, 500_00, Campaign.Status.CLOSED),
    ):
        Campaign.objects.get_or_create(slug=slug, defaults=dict(
            title=title, summary="A made-up campaign.", body=ARTICLE, cover=picture, type=type_,
            goal_amount_minor=goal, impact_statement="" if goal else "Made-up meals for made-up people.", status=status))

    Kind = SiteBlock.Kind
    for kind, title, subtitle, body, days in (
        (Kind.TESTIMONIAL, "Efua Sample", "Member, Kumasi", "Made-up words of thanks.", None),
        (Kind.TESTIMONIAL, "Kojo Example", "Volunteer, Accra", "More made-up words of thanks.", None),
        (Kind.TEAM_MEMBER, "Ama Placeholder", "Coordinator", "A made-up biography.", None),
        (Kind.IMPACT_STAT, "12+", "Made-up centres", "", None),
        (Kind.GALLERY_IMAGE, "A demo sitting", "events", "A made-up caption.", 40),
        (Kind.GALLERY_IMAGE, "A demo walk", "community", "", 20),
        (Kind.GALLERY_VIDEO, "A demo video", "events", "", 10),
    ):
        SiteBlock.objects.get_or_create(site=SiteBlock.Site.FOUNDATION, kind=kind, title=title, defaults=dict(
            subtitle=subtitle, body=body, image=picture if days else None, status=SiteBlock.Status.PUBLISHED,
            link_url=f"https://youtu.be/{VIDEO}" if kind == Kind.GALLERY_VIDEO else "",
            occurred_on=(now - timedelta(days=days)).date() if days else None))

    VolunteerOpportunity.objects.get_or_create(title="Media helper (demo)", defaults=dict(
        description="Made-up work with the media team.", location="Remote", commitment="2 hours a week",
        skills=["Writing", "Photography"]))


class Command(BaseCommand):
    help = "Add made-up people, centres, website content and staff accounts for local use (DEBUG only)."

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("seed_demo only runs with DEBUG on: it is for local machines.")
        with transaction.atomic():
            centres = {slug: Centre.objects.get_or_create(slug=slug, defaults={"name": name, "city": city, "country": "GH"})[0]
                       for slug, name, city in CENTRES}
            for given, family, phone, email, centre, level in PEOPLE:
                person, created = Person.objects.get_or_create(legacy_id=f"demo:{given}-{family}", defaults={
                    "given_name": given, "family_name": family, "country": "GH"})
                if not created:
                    continue
                if phone:
                    ContactPoint.objects.create(person=person, kind=ContactPoint.Kind.PHONE, value=phone, is_primary=True)
                if email:
                    ContactPoint.objects.create(person=person, kind=ContactPoint.Kind.EMAIL, value=email, is_primary=True)
                if centre:
                    CentreAffiliation.objects.create(person=person, centre=centres[centre], is_primary=True,
                                                     joined_at=timezone.now())
                memberships.join_foundation(person, source=MembershipSource.OFFICE)
                if level:
                    memberships.grant(person, Program.INNER_SPACE, source=MembershipSource.OFFICE, level=Level(level))
            for given, family, email, role, must_change in STAFF:
                if EmailAddress.objects.filter(email=email).exists():
                    continue
                person = Person.objects.create(given_name=given, family_name=family, legacy_id=f"demo:{email}")
                account = Account.objects.create_account(person, PASSWORD, welcomed_at=timezone.now(),
                                                         must_change_password=must_change)
                EmailAddress.objects.create(user=account, email=email, verified=True, primary=True)
                contacts.sync_emails(account)
                RoleAssignment.objects.create(account=account, role=Role.objects.get(code=role))
            website_content(centres)
        self.stdout.write(f"Demo data ready: {Person.objects.filter(legacy_id__startswith='demo:').count()} made-up people.")
