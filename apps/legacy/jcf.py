"""
Importing the JCF portal (Django, Neon): centres, contacts, the portal's
staff, the foundation website's content (articles, causes, events, website
blocks), real donations, and the office's records (apps/legacy/office.py:
inquiries, contact files, consultations, the website inbox, subscribers, the
service team, resources, teaching topics).

Not imported: the website's gallery, team and testimonials beyond what
site_blocks carries, and the portal's own audit trail of Inner Space changes
(drbaffourjan.com's membership history is imported from its own database).
"""

from django.utils import timezone

from apps.community.models import Centre, CentreAffiliation
from apps.content.models import Campaign, CampaignImage, Channel, ContentItem, ContentMedia, ContentTag, Event, SiteBlock, Tag
from apps.identity import contacts
from apps.identity.models import Account
from apps.media.models import MediaAsset
from apps.memberships import services as memberships
from apps.memberships.models import Membership, Program
from apps.payments import services as payments
from apps.payments.models import Order, Provider, Purpose, Recipient
from apps.people.models import CareRecord, ContactPoint, Gender, Person, Weekday
from apps.staff.models import Role, RoleAssignment

from . import clean, office
from .run import Run

# The JCF website's seed command (website/management/commands/seed_website_data.py)
# was run against the live database and left 337 made-up donations behind.
SEED_EMAIL_DOMAIN = "@seed.example"

STAFF_ROLES = {"admin": "ADMIN", "administrator": "ADMINISTRATOR", "secretary": "SECRETARY",
               "media_operations": "MEDIA_OPERATIONS"}
DONATION_PROVIDERS = {"online": Provider.PAYSTACK, "cash": Provider.CASH, "bank_transfer": Provider.BANK,
                      "mobile_money": Provider.MOMO, "other": Provider.CASH}
DONATION_STATUSES = {"completed": Order.Status.PAID, "pending": Order.Status.PENDING,
                     "failed": Order.Status.FAILED, "refunded": Order.Status.REFUNDED}


def run(src, ctx: Run, *, media_url: str) -> None:
    images = Images(ctx, media_url)
    centres(src, ctx, images)
    people(src, ctx)
    staff(src, ctx)
    articles(src, ctx, images)
    campaigns(src, ctx, images)
    donations(src, ctx)
    events(src, ctx, images)
    site_blocks(src, ctx, images)
    office.run(src, ctx)


def _stamp(obj, created_at) -> None:
    """Keep the old record's creation time."""
    if created_at:
        type(obj).objects.filter(pk=obj.pk).update(created_at=created_at)


class Images:
    """One media_asset per image file, pointing at the old site's public file
    host; the files stay where they are."""

    def __init__(self, ctx: Run, base_url: str):
        self.ctx, self.base_url = ctx, base_url

    def __call__(self, path, title: str = "") -> MediaAsset | None:
        path = clean.text(path)
        if not path:
            return None
        asset, created = MediaAsset.objects.get_or_create(
            legacy_id=f"jcf:file:{path}"[:100],
            defaults=dict(kind=MediaAsset.Kind.IMAGE, provider=MediaAsset.Provider.R2, storage_key=path,
                          thumbnail=clean.public_url(self.base_url, path), title=title[:200]),
        )
        if created:
            self.ctx.count("media_asset (images)")
        return asset


# --- Centres and people -----------------------------------------------------------------


def centres(src, ctx: Run, images: Images) -> None:
    for c in src.table("centres_centre"):
        if ctx.target_id("centres_centre", c["id"]):
            continue
        code, raw_country = clean.country(c.get("country"))
        centre = Centre.objects.create(
            name=clean.text(c["name"]), slug=c["slug"], country=code, address=clean.text(c.get("address")),
            city=clean.text(c.get("location"))[:255], whatsapp_link=clean.text(c.get("whatsapp_link"))[:500],
            telegram_link=clean.text(c.get("telegram_link"))[:500], image=images(c.get("image"), c["name"]),
            leader_name=clean.text(c.get("leader_name"))[:255], leader_title=clean.text(c.get("leader_title"))[:255],
            leader_image=images(c.get("leader_avatar"), clean.text(c.get("leader_name"))),
            description=clean.text(c.get("description")), contact_email=clean.email(c.get("contact_email")) or "",
            contact_phone=clean.text(c.get("contact_phone"))[:20],
            latitude=c.get("latitude"), longitude=c.get("longitude"), is_active=c.get("is_active", True),
            legacy_id=f"jcf:{c['id']}",
        )
        _stamp(centre, c.get("created_at"))
        ctx.remember("centres_centre", c["id"], centre)
        ctx.count("centre")
        if clean.text(c.get("leader_name")):
            ctx.issue("centre leader", f"{centre.name}: '{clean.text(c['leader_name'])}' is shown as its leader on the "
                      "website; give them the Centre Leader role in the portal once their person record is found.",
                      record=f"centres_centre:{c['id']}")


def _add_phone(ctx: Run, person: Person, value, *, label: str, primary: bool, record: str, notes: list) -> bool:
    if not clean.text(value):
        return False
    number, repaired = clean.phone(value)
    if number is None:
        notes.append(f"Phone in the old portal that is not a valid number: {clean.text(value)}")
        ctx.issue("phone unreadable", f"Kept in staff notes: {clean.text(value)}", record=record, person=person)
        return False
    if repaired:
        ctx.issue("phone repaired", f"{clean.text(value)} was read as {number}; please check.", record=record,
                  person=person)
    _, created = ContactPoint.objects.get_or_create(
        person=person, kind=ContactPoint.Kind.PHONE, value=number,
        defaults={"label": label, "is_primary": primary and not person.contact_points.filter(
            kind=ContactPoint.Kind.PHONE, is_primary=True).exists()},
    )
    if created:
        ctx.count("contact_point (phone)")
    return True


def people(src, ctx: Run) -> None:
    """Every contact becomes a person, with their phones and email as contact
    details (not for signing in), their care record, a Foundation membership
    when they were an active member, and their centre.

    The old portal's "member" began as "client" and its "active" as "initiate",
    so its inactive members are people who came for consultations. The owner
    decided (27 December 2026) that they arrive without a membership."""
    for c in src.table("members_contact"):
        if ctx.target_id("members_contact", c["id"]):
            continue
        record = f"members_contact:{c['id']}"
        code, raw_country = clean.country(c.get("country"))
        person = Person.objects.create(
            display_name=clean.text(c["full_name"])[:255],
            gender=clean.choice(c.get("gender"), Gender.values),
            date_of_birth=c.get("date_of_birth"),
            day_of_birth=clean.choice(c.get("day_of_birth"), Weekday.values),
            country=code, residence=clean.text(c.get("residence"))[:255],
            hometown=clean.text(c.get("hometown"))[:255], profession=clean.text(c.get("profession"))[:255],
            legacy_id=f"jcf:{c['id']}",
        )
        notes = []
        if raw_country:
            notes.append(f"Country in the old portal: {raw_country}")
        _add_phone(ctx, person, c.get("phone"), label="mobile", primary=True, record=record, notes=notes)
        _add_phone(ctx, person, c.get("telephone"), label="telephone", primary=False, record=record, notes=notes)
        if clean.text(c.get("email")):
            address = clean.email(c["email"])
            if address:
                ContactPoint.objects.get_or_create(person=person, kind=ContactPoint.Kind.EMAIL, value=address,
                                                   defaults={"is_primary": True})
                ctx.count("contact_point (email)")
            else:
                notes.append(f"Email in the old portal that is not valid: {clean.text(c['email'])}")
                ctx.issue("email unreadable", "Kept in staff notes", record=record, person=person)

        religion = clean.text(c.get("religion"))
        care = dict(father_name=clean.text(c.get("father_name"))[:255], mother_name=clean.text(c.get("mother_name"))[:255],
                    religion="" if religion.upper() in ("N/A", "NA", "NONE") else religion[:255],
                    referral=clean.text(c.get("referral"))[:255], staff_notes="\n".join(notes))
        if any(care.values()):
            CareRecord.objects.create(person=person, **care)
            ctx.count("care_record")

        if c.get("is_member") and not c.get("is_active", True):
            ctx.count("skipped: Foundation memberships of inactive contacts")
        elif c.get("is_member"):
            memberships.import_membership(
                person, Program.FOUNDATION, status=Membership.Status.ACTIVE, started_at=c["created_at"],
                note=f"Imported from the JCF portal (contact {c['id']})",
            )
            ctx.count("membership (Foundation)")
        centre = ctx.get("centres_centre", c["centre_id"], Centre) if c.get("centre_id") else None
        if centre:
            CentreAffiliation.objects.create(person=person, centre=centre, is_primary=True, joined_at=c["created_at"])
            ctx.count("centre_affiliation")
        _stamp(person, c.get("created_at"))
        ctx.remember("members_contact", c["id"], person)
        ctx.count("person (contacts)")


def staff(src, ctx: Run) -> None:
    """Portal users become accounts that sign in with the same email and
    password, with their portal role (and Admin for a superuser)."""
    profiles = {p["user_id"]: p for p in src.table("accounts_profile")}
    for u in src.table("accounts_user"):
        if ctx.target_id("accounts_user", u["id"]):
            continue
        record = f"accounts_user:{u['id']}"
        address = clean.email(u["email"])
        existing = ContactPoint.objects.filter(kind=ContactPoint.Kind.EMAIL, value=address, can_sign_in=True).first()
        if existing:
            account = existing.person.account
            ctx.issue("merged", "This portal user signs in with the same email as an imported account; "
                      "they are one person now.", record=record, person=existing.person)
        else:
            person = Person.objects.create(given_name=clean.text(u.get("first_name"))[:150],
                                           family_name=clean.text(u.get("last_name"))[:150],
                                           legacy_id=f"jcf:user:{u['id']}")
            if not person.name:
                person.display_name = address.split("@")[0]
                person.save(update_fields=["display_name"])
            account = Account(person=person, is_active=u.get("is_active", True), welcomed_at=timezone.now())
            account.password = u["password"]  # Django's own hash: the same password keeps working
            account.save()
            from allauth.account.models import EmailAddress

            EmailAddress.objects.create(user=account, email=address, verified=True, primary=True)
            contacts.sync_emails(account)
            _stamp(person, u.get("date_joined"))
            ctx.count("account (portal staff)")
        roles = set()
        profile = profiles.get(u["id"])
        if profile and STAFF_ROLES.get(profile["role"]):
            roles.add(STAFF_ROLES[profile["role"]])
        if u.get("is_superuser"):
            roles.add("ADMIN")
        for code in sorted(roles):
            RoleAssignment.objects.get_or_create(account=account, role=Role.objects.get(code=code), centre=None)
            ctx.count(f"role_assignment ({code})")
        if roles:
            ctx.issue("staff role", f"Given {', '.join(sorted(roles))} (from the portal"
                      f"{' and Django superuser' if u.get('is_superuser') else ''}); check before launch.",
                      record=record, person=account.person)
        ctx.remember("accounts_user", u["id"], account)


# --- Website content --------------------------------------------------------------------


def _tag(slug, name) -> Tag:
    return Tag.objects.get_or_create(slug=slug[:100], defaults={"name": clean.text(name)[:100]})[0]


def articles(src, ctx: Run, images: Images) -> None:
    authors = {}
    for a in src.table("blog_author"):
        person = ctx.get("blog_author", a["id"], Person)
        if person is None:
            person = Person.objects.create(display_name=clean.text(a["name"])[:255],
                                           profession=clean.text(a.get("role"))[:255],
                                           legacy_id=f"jcf:author:{a['id']}")
            ctx.remember("blog_author", a["id"], person)
            ctx.count("person (article authors)")
        authors[a["id"]] = person
    tags = {t["id"]: t for t in src.table("blog_tag")}
    categories = {c["id"]: c for c in src.table("blog_category")}
    post_tags = {}
    for pt in src.table("blog_post_tags"):
        post_tags.setdefault(pt["post_id"], []).append(tags[pt["tag_id"]])
    channel = Channel.objects.get(code=Channel.FOUNDATION)

    for p in src.table("blog_post"):
        if ctx.target_id("blog_post", p["id"]):
            continue
        published = p["status"] == "published"
        item = ContentItem.objects.create(
            channel=channel, type=ContentItem.Type.ARTICLE, slug=p["slug"][:200], title=clean.text(p["title"])[:255],
            summary=clean.plain(p.get("excerpt")), body=clean.markdown(p.get("content")),
            cover=images(p.get("image"), p["title"]), author=authors.get(p.get("author_id")),
            status=ContentItem.Status.PUBLISHED if published else ContentItem.Status.DRAFT,
            published_at=(p.get("published_date") or p["created_at"]) if published else p.get("published_date"),
            legacy_id=f"jcf:post:{p['id']}",
        )
        video = clean.youtube_id(p.get("video_link"))
        if video:
            asset = MediaAsset.objects.create(kind=MediaAsset.Kind.VIDEO, provider=MediaAsset.Provider.YOUTUBE,
                                              provider_id=video, language="en", title=item.title[:200])
            ContentMedia.objects.create(content_item=item, media_asset=asset)
        elif clean.text(p.get("video_link")):
            ctx.issue("video link", f"Article '{item.title}': {p['video_link']} is not a YouTube link; not attached.",
                      record=f"blog_post:{p['id']}")
        for t in post_tags.get(p["id"], []) + ([categories[p["category_id"]]] if p.get("category_id") else []):
            ContentTag.objects.get_or_create(content_item=item, tag=_tag(t["slug"], t["name"]))
        _stamp(item, p.get("created_at"))
        ctx.remember("blog_post", p["id"], item)
        ctx.count("content_item (articles)")


def campaigns(src, ctx: Run, images: Images) -> None:
    for c in src.table("causes_cause"):
        if ctx.target_id("causes_cause", c["id"]):
            continue
        campaign = Campaign.objects.create(
            slug=c["slug"][:200], title=clean.text(c["title"])[:255], summary=clean.plain(c.get("description")),
            body=clean.markdown(c.get("content")), cover=images(c.get("image"), c["title"]),
            type=Campaign.Type.SPECIFIC if c.get("type") == "specific" else Campaign.Type.ONGOING,
            goal_amount_minor=clean.minor(c.get("goal_amount") or 0), currency=c.get("currency") or "GHS",
            impact_statement=clean.text(c.get("impact_statement"))[:255],
            status=Campaign.Status.ACTIVE if c.get("is_active") else Campaign.Status.CLOSED,
            legacy_id=f"jcf:{c['id']}",
        )
        _stamp(campaign, c.get("created_at"))
        ctx.remember("causes_cause", c["id"], campaign)
        ctx.count("campaign")
        for position, path in enumerate(c.get("gallery") or []):
            image = images(path, campaign.title)
            if image:
                CampaignImage.objects.get_or_create(campaign=campaign, image=image, defaults={"position": position})
                ctx.count("campaign_image")


def donations(src, ctx: Run) -> None:
    for d in src.table("causes_donation"):
        if ctx.target_id("causes_donation", d["id"]):
            continue
        if (d.get("donor_email") or "").lower().endswith(SEED_EMAIL_DOMAIN):
            ctx.count("skipped: made-up donations from the seed command")
            continue
        record = f"causes_donation:{d['id']}"
        provider = DONATION_PROVIDERS.get(d["method"], Provider.CASH)
        provider_ref = clean.text(d.get("paystack_reference")) or clean.text(d.get("reference"))
        if provider == Provider.PAYSTACK and not clean.text(d.get("paystack_reference")):
            ctx.issue("donation reference", "An online donation without a Paystack reference; recorded under "
                      "its old record number.", record=record)
        order = payments.import_order(
            reference=f"JCF-DON-{d['id']}", purpose=Purpose.DONATION, recipient=Recipient.FOUNDATION,
            amount_minor=clean.minor(d["amount"]), currency=d.get("currency") or "GHS", provider=provider,
            status=DONATION_STATUSES.get(d["status"], Order.Status.PENDING), created_at=d["created_at"],
            provider_ref=provider_ref or f"JCF-DON-{d['id']}", paid_at=d["donated_at"],
            campaign=ctx.get("causes_cause", d["cause_id"], Campaign) if d.get("cause_id") else None,
            email=clean.email(d.get("donor_email")) or "", note=clean.text(d.get("notes")),
            donor=payments.Donor(name=clean.text(d.get("donor_name")), email=clean.email(d.get("donor_email")) or "",
                                 is_anonymous=bool(d.get("is_anonymous"))),
            raw={"legacy": record, "method": d["method"]},
        )
        ctx.remember("causes_donation", d["id"], order)
        ctx.count("order (donations)")


def events(src, ctx: Run, images: Images) -> None:
    for e in src.table("events_event"):
        if ctx.target_id("events_event", e["id"]):
            continue
        starts = clean.accra(e["date"], e.get("time"))
        event = Event.objects.create(
            slug=e["slug"][:200], title=clean.text(e["title"])[:255], summary=clean.plain(e.get("description")),
            body=clean.markdown(e.get("content")), cover=images(e.get("image"), e["title"]), starts_at=starts,
            ends_at=clean.accra(e["end_date"], e.get("time")) if e.get("end_date") else None,
            location=clean.text(e.get("location"))[:255], address=clean.text(e.get("address"))[:500],
            registration_url=clean.text(e.get("registration_url")),
            status=Event.Status.PUBLISHED if e.get("is_published") else Event.Status.DRAFT,
            legacy_id=f"jcf:{e['id']}",
        )
        _stamp(event, e.get("created_at"))
        ctx.remember("events_event", e["id"], event)
        ctx.count("event")


def site_blocks(src, ctx: Run, images: Images) -> None:
    Status, Kind = SiteBlock.Status, SiteBlock.Kind

    def block(table, row, **fields):
        if ctx.target_id(table, row["id"]):
            return
        obj = SiteBlock.objects.create(site=SiteBlock.Site.FOUNDATION, **fields)
        _stamp(obj, row.get("created_at"))
        ctx.remember(table, row["id"], obj)
        ctx.count(f"site_block ({fields['kind']})")

    for t in src.table("website_testimonial"):
        block("website_testimonial", t, kind=Kind.TESTIMONIAL, title=clean.text(t["name"])[:255],
              subtitle=clean.text(t.get("role"))[:255], body=clean.text(t.get("quote")),
              image=images(t.get("avatar"), t["name"]), position=t.get("order") or 0,
              status=Status.PUBLISHED if t.get("is_published") else Status.DRAFT)
    for m in src.table("website_teammember"):
        block("website_teammember", m, kind=Kind.TEAM_MEMBER, title=clean.text(m["name"])[:255],
              subtitle=clean.text(m.get("role"))[:255], body=clean.text(m.get("bio")),
              image=images(m.get("image"), m["name"]), position=m.get("order") or 0,
              status=Status.PUBLISHED if m.get("is_active") else Status.ARCHIVED)
    for s in src.table("website_impactstat"):
        figure = f"{clean.text(s.get('prefix'))}{s['value']:,}{clean.text(s.get('suffix'))}"
        block("website_impactstat", s, kind=Kind.IMPACT_STAT, title=figure, subtitle=clean.text(s["label"])[:255],
              position=s.get("order") or 0, status=Status.PUBLISHED)
    for g in src.table("website_galleryitem"):
        if ctx.target_id("website_galleryitem", g["id"]):
            continue
        image = images(g.get("image") or g.get("thumbnail"), g["title"])
        video = clean.text(g.get("video_url")) if clean.text(g.get("type")).lower() == "video" else ""
        if image is None and not video:
            ctx.issue("gallery", f"Gallery item '{clean.text(g['title'])}' has no image or video; not imported.",
                      record=f"website_galleryitem:{g['id']}")
            continue
        block("website_galleryitem", g, kind=Kind.GALLERY_VIDEO if video else Kind.GALLERY_IMAGE,
              title=clean.text(g["title"])[:255], subtitle=clean.text(g.get("category"))[:255],
              body=clean.text(g.get("description")), image=image, link_url=video[:500], occurred_on=g.get("date"),
              position=0, status=Status.PUBLISHED if g.get("is_published") else Status.DRAFT)

