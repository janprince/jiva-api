"""
Importing drbaffourjan.com (Next.js, Supabase): students and their sign-in,
payments, Inner Space memberships, courses, lessons, practices and progress.

- Students sign in with the same email, and the same password where they
  had one (Django PBKDF2 hashes from the earlier Django system, and bcrypt).
  Google-only students sign in with an email code until Google sign-in is
  built; it will find them by their verified email.
- Students who signed in with Google keep their link (allauth's
  socialaccount, by Google's account id), so Google finds them directly.
- Phones were never verified there, so they are kept as contact details,
  not for signing in.
- Each module's title becomes its course's subtitle (design section 6).

Not imported: lead subscribers (with the office features), sessions, OTPs,
magic links and the rest of Auth.js's tables (replaced by the new sign-in);
OAuth tokens are never copied.
"""

from allauth.account.models import EmailAddress
from django.contrib.auth.hashers import identify_hasher
from django.utils import timezone

from apps.identity import contacts
from apps.identity.models import Account
from apps.learning.models import Course, Lesson, LessonMedia, LessonPractice, LessonProgress, Practice
from apps.media.models import MediaAsset
from apps.memberships import services as memberships
from apps.memberships.models import Membership, Program
from apps.payments import services as payments
from apps.payments.models import Order, Price, Provider, Purpose, Recipient, Transaction
from apps.people.models import ContactPoint, Person

from . import clean
from .run import Run

PAYMENT_PROVIDERS = {"PAYSTACK": Provider.PAYSTACK, "STRIPE": Provider.STRIPE, "CASH": Provider.CASH}
PAYMENT_STATUSES = {"SUCCESS": Order.Status.PAID, "PENDING": Order.Status.PENDING, "FAILED": Order.Status.FAILED,
                    "REFUNDED": Order.Status.REFUNDED}
MEMBERSHIP_STATUSES = {"ACTIVE": Membership.Status.ACTIVE, "EXPIRED": Membership.Status.EXPIRED,
                       "CANCELED": Membership.Status.CANCELLED}
COURSE_TYPES = {"MAIN_COURSE": "MAIN", "MINI_COURSE": "MINI", "SERIES": "SERIES", "PLAYLIST": "PLAYLIST",
                "ARCHIVE": "ARCHIVE"}


def run(src, ctx: Run, *, media_url: str) -> None:
    students(src, ctx)
    google_links(src, ctx)
    payments_(src, ctx)
    inner_space(src, ctx)
    courses(src, ctx, media_url)
    practices(src, ctx)
    progress(src, ctx)
    access_requests(src, ctx)
    lead_subscribers(src, ctx)


def _stamp(obj, created_at) -> None:
    if created_at:
        type(obj).objects.filter(pk=obj.pk).update(created_at=created_at)


def _password(value) -> str | None:
    """A hash Django can check, or None. bcrypt hashes ($2a$/$2b$) take
    Django's 'bcrypt$' prefix."""
    if not value:
        return None
    if value.startswith(("$2a$", "$2b$", "$2y$")):
        value = "bcrypt$" + value
    try:
        identify_hasher(value)
    except ValueError:
        return None
    return value


def _account(ctx: Run, user_id) -> Account | None:
    return ctx.get("users", user_id, Account)


# --- Students ---------------------------------------------------------------------------


def students(src, ctx: Run) -> None:
    for u in src.table("users"):
        if ctx.target_id("users", u["id"]):
            continue
        record = f"users:{u['id']}"
        address = clean.email(u.get("email"))
        existing = (ContactPoint.objects.filter(kind=ContactPoint.Kind.EMAIL, value=address, can_sign_in=True)
                    .select_related("person__account").first() if address else None)
        if existing:
            account = existing.person.account
            ctx.issue("merged", "Signs in with the same email as an account already imported; one person now.",
                      record=record, person=account.person)
        else:
            given, family = clean.text(u.get("first_name"))[:150], clean.text(u.get("last_name"))[:150]
            person = Person.objects.create(
                given_name=given, family_name=family,
                display_name="" if (given or family) else clean.text(u.get("name"))[:255],
                legacy_id=f"dbj:{u['id']}",
            )
            account = Account(person=person, welcomed_at=timezone.now(),
                              onboarded_at=timezone.now() if u.get("has_completed_onboarding") else None)
            password = _password(u.get("password"))
            if password:
                account.password = password
            else:
                account.set_unusable_password()
                if u.get("password"):
                    ctx.issue("password", "Its stored password is in a form we cannot check; the student signs "
                              "in with an email code instead.", record=record, person=person)
            account.save()
            if address:
                EmailAddress.objects.create(user=account, email=address, verified=bool(u.get("email_verified")),
                                            primary=True)
                contacts.sync_emails(account)
            else:
                ctx.issue("no email", "A student without a valid email: they cannot sign in until staff add one.",
                          record=record, person=person)
            if clean.text(u.get("phone")):
                number, repaired = clean.phone(u["phone"])
                if number:
                    ContactPoint.objects.get_or_create(person=person, kind=ContactPoint.Kind.PHONE, value=number,
                                                       defaults={"is_primary": True})
                    ctx.count("contact_point (phone)")
                    if repaired:
                        ctx.issue("phone repaired", f"{u['phone']} was read as {number}; please check.",
                                  record=record, person=person)
                else:
                    ctx.issue("phone unreadable", f"Not kept: {u['phone']}", record=record, person=person)
            _stamp(person, u.get("created_at"))
            ctx.count("account (students)")
        if u.get("role") == "ADMIN":
            ctx.issue("staff role", "A Sanctum admin on drbaffourjan.com: give them a staff role in the portal "
                      "if they still need one (none is given automatically).", record=record, person=account.person)
        ctx.remember("users", u["id"], account)


def google_links(src, ctx: Run) -> None:
    """Auth.js `accounts` rows for Google become allauth social accounts. The
    email Google proved is marked verified, as Auth.js did at sign-in."""
    from allauth.socialaccount.models import SocialAccount

    for row in src.table("accounts"):
        if row["provider"] != "google":
            ctx.count(f"skipped: {row['provider']} sign-in links")
            continue
        if ctx.target_id("accounts", row["id"]):
            continue
        record = f"accounts:{row['id']}"
        account = _account(ctx, row["user_id"])
        if account is None:
            ctx.issue("google link", "A Google link for a student who was not imported.", record=record)
            continue
        link, _ = SocialAccount.objects.get_or_create(provider="google", uid=str(row["provider_account_id"]),
                                                      defaults={"user": account})
        if link.user_id != account.pk:
            ctx.issue("google link", "This Google account is already linked to another person.", record=record,
                      person=account.person)
            continue
        EmailAddress.objects.filter(user=account, verified=False).update(verified=True)
        contacts.sync_emails(account)
        ctx.remember("accounts", row["id"], account)
        ctx.count("social_account (Google)")


def payments_(src, ctx: Run) -> None:
    program = Program.objects.get(code=Program.INNER_SPACE)
    prices = {p.currency: p for p in Price.objects.filter(program=program, is_active=True)}
    for p in src.table("Payment"):
        if ctx.target_id("Payment", p["id"]):
            continue
        record = f"Payment:{p['id']}"
        provider = PAYMENT_PROVIDERS.get(p["provider"])
        account = _account(ctx, p["userId"])
        if provider is None or account is None:
            ctx.issue("payment", f"Not imported: provider {p['provider']} or its student is unknown.", record=record)
            continue
        amount, currency = clean.minor(p["amount"]), (p.get("currency") or "GHS").upper()
        price = prices.get(currency)
        order = payments.import_order(
            reference=f"DBJ-{p['id']}"[:40], purpose=Purpose.MEMBERSHIP, recipient=Recipient.DR_JAN,
            amount_minor=amount, currency=currency, provider=provider,
            status=PAYMENT_STATUSES.get(p["status"], Order.Status.PENDING), created_at=p["createdAt"],
            provider_ref=clean.text(p.get("providerRef")), paid_at=p["createdAt"], person=account.person,
            program=program, price=price if price and price.amount_minor == amount else None,
            raw={"legacy": record},
        )
        ctx.remember("Payment", p["id"], order)
        ctx.count("order (Inner Space payments)")


def inner_space(src, ctx: Run) -> None:
    levels = {u["id"]: u.get("accessLevel") for u in src.table("users")}
    for m in src.table("Membership"):
        if ctx.target_id("Membership", m["id"]):
            continue
        account = _account(ctx, m["userId"])
        status = MEMBERSHIP_STATUSES.get(m["status"])
        if account is None or status is None:
            ctx.count("skipped: memberships without a student or with status FREE")
            continue
        payment = None
        if m.get("provider") in PAYMENT_PROVIDERS and m.get("providerRef"):
            payment = Transaction.objects.filter(provider=PAYMENT_PROVIDERS[m["provider"]],
                                                 provider_ref=m["providerRef"]).first()
        membership = memberships.import_membership(
            account.person, Program.INNER_SPACE, status=status, started_at=m["startedAt"],
            expires_at=m.get("expiresAt"), level=levels.get(m["userId"]) or None, payment=payment,
            note=f"Imported from drbaffourjan.com (membership {m['id']}"
                 f"{', paid through ' + m['provider'] if m.get('provider') else ''})",
        )
        ctx.remember("Membership", m["id"], membership)
        ctx.count("membership (Inner Space)")


# --- Learning ---------------------------------------------------------------------------


def _video(ctx: Run, key: str, provider, video_id, *, language: str, duration, thumbnail: str, title: str):
    if not (provider and clean.text(video_id)):
        return None
    asset, created = MediaAsset.objects.get_or_create(
        legacy_id=key[:100],
        defaults=dict(kind=MediaAsset.Kind.VIDEO, provider=provider, provider_id=clean.text(video_id),
                      language=language, duration_sec=duration, thumbnail=thumbnail, title=title[:200],
                      is_private=True),
    )
    if created:
        ctx.count("media_asset (videos)")
    return asset


def _image(ctx: Run, base_url: str, path, title: str):
    path = clean.text(path)
    if not path:
        return None
    asset, created = MediaAsset.objects.get_or_create(
        legacy_id=f"dbj:file:{path}"[:100],
        defaults=dict(kind=MediaAsset.Kind.IMAGE, provider=MediaAsset.Provider.R2, storage_key=path,
                      thumbnail=clean.public_url(base_url, path), title=title[:200]),
    )
    if created:
        ctx.count("media_asset (images)")
    return asset


def courses(src, ctx: Run, media_url: str) -> None:
    program = Program.objects.get(code=Program.INNER_SPACE)
    modules = {m["id"]: m for m in src.table("Module")}
    by_course = {}
    for m in modules.values():
        by_course.setdefault(m["courseId"], []).append(m)
    taken_slugs = set(Course.objects.values_list("slug", flat=True))

    for c in src.table("Course"):
        course = ctx.get("Course", c["id"], Course)
        if course is None:
            title = clean.text(c["title"])[:200]
            module_titles = [clean.text(m["title"]) for m in sorted(by_course.get(c["id"], []), key=lambda m: m["order"])]
            subtitle = next((t for t in module_titles if t and t.lower() != title.lower()), "")
            slug = clean.text(c.get("slug")) or ""
            slug = slug if slug and slug not in taken_slugs else clean.unique_slug(slug or title, taken_slugs)
            taken_slugs.add(slug)
            course = Course.objects.create(
                program=program, slug=slug, title=title, subtitle=subtitle[:200],
                description=clean.text(c.get("description")), cover=_image(ctx, media_url, c.get("thumbnail"), title),
                type=COURSE_TYPES.get(c["type"], "MAIN"), min_level=c.get("accessLevel") or "",
                is_sequential=bool(c.get("isSequential")), position=c.get("sortOrder") or 1000,
                status=Course.Status.PUBLISHED if c.get("isPublished") else Course.Status.DRAFT,
                legacy_id=f"dbj:{c['id']}",
            )
            _stamp(course, c.get("createdAt"))
            ctx.remember("Course", c["id"], course)
            ctx.count("course")
            if len(module_titles) > 1:
                ctx.issue("course modules", f"'{title}' had {len(module_titles)} modules; their lessons are now one "
                          "list (courses have no modules).", record=f"Course:{c['id']}")
        _lessons(src, ctx, course, [m["id"] for m in by_course.get(c["id"], [])], modules, media_url)


def _lessons(src, ctx: Run, course: Course, module_ids: list, modules: dict, media_url: str) -> None:
    rows = [lesson for lesson in src.table("Lesson") if lesson["moduleId"] in module_ids]
    # Lessons keep their order across modules: module order first, then lesson order.
    rows.sort(key=lambda r: (modules[r["moduleId"]]["order"], r["order"]))
    taken = set(course.lessons.values_list("slug", flat=True))
    for position, row in enumerate(rows, start=1):
        if ctx.target_id("Lesson", row["id"]):
            continue
        title = clean.text(row["title"])[:200]
        slug = clean.text(row.get("slug"))
        slug = slug if slug and slug not in taken else clean.unique_slug(slug or title, taken)
        taken.add(slug)
        lesson = Lesson.objects.create(
            course=course, slug=slug, title=title, summary=clean.text(row.get("description")),
            notes=(row.get("summary") or "").strip(), position=position, is_preview=bool(row.get("isPreview")),
            status=Lesson.Status.PUBLISHED, legacy_id=f"dbj:{row['id']}",
        )
        thumbnail = clean.public_url(media_url, row.get("thumbnail"))
        for language, video_id in (("en", row.get("videoId")), ("tw", row.get("twiVideoId"))):
            asset = _video(ctx, f"dbj:lesson:{row['id']}:{language}", row.get("videoProvider"), video_id,
                           language=language, duration=row.get("durationSec") if language == "en" else None,
                           thumbnail=thumbnail, title=title)
            if asset:
                LessonMedia.objects.create(lesson=lesson, media_asset=asset, language=language)
        ctx.remember("Lesson", row["id"], lesson)
        ctx.count("lesson")


def practices(src, ctx: Run) -> None:
    # The website's practices were taught in Inner Space lessons: for its students only.
    inner_space = Program.objects.get(code=Program.INNER_SPACE)
    for p in src.table("Practice"):
        if ctx.target_id("Practice", p["id"]):
            continue
        title = clean.text(p["title"])[:200]
        practice = Practice.objects.create(
            slug=p["slug"][:120], title=title, summary=clean.text(p.get("summary")),
            instructions=(p.get("instructions") or "").strip(),
            media_asset=_video(ctx, f"dbj:practice:{p['id']}", p.get("videoProvider"), p.get("videoId"),
                               language="en", duration=p.get("durationSec"), thumbnail=clean.text(p.get("thumbnail")),
                               title=title),
            minutes=max(1, round((p.get("durationSec") or 600) / 60)),
            audience=Practice.Audience.PROGRAM_MEMBERS, program=inner_space,
            status=Practice.Status.PUBLISHED if p.get("isPublished") else Practice.Status.DRAFT,
            legacy_id=f"dbj:{p['id']}",
        )
        _stamp(practice, p.get("createdAt"))
        ctx.remember("Practice", p["id"], practice)
        ctx.count("practice")
    for lp in src.table("LessonPractice"):
        key = f"{lp['lessonId']}:{lp['practiceId']}"
        if ctx.target_id("LessonPractice", key):
            continue
        lesson, practice = ctx.get("Lesson", lp["lessonId"], Lesson), ctx.get("Practice", lp["practiceId"], Practice)
        if not (lesson and practice):
            ctx.issue("lesson practice", "Links a lesson or practice that was not imported.", record=f"LessonPractice:{key}")
            continue
        link = LessonPractice.objects.create(lesson=lesson, practice=practice, starts_at_sec=lp.get("startsAtSec"),
                                             position=lp.get("order") or 0)
        ctx.remember("LessonPractice", key, link)
        ctx.count("lesson_practice")


def progress(src, ctx: Run) -> None:
    for p in src.table("LessonProgress"):
        if ctx.target_id("LessonProgress", p["id"]):
            continue
        account, lesson = _account(ctx, p["userId"]), ctx.get("Lesson", p["lessonId"], Lesson)
        if not (account and lesson):
            ctx.count("skipped: progress for a missing student or lesson")
            continue
        row = LessonProgress.objects.create(account=account, lesson=lesson, position_sec=max(0, p.get("lastPositionSec") or 0),
                                            completed_at=p.get("updatedAt") if p.get("completed") else None)
        ctx.remember("LessonProgress", p["id"], row)
        ctx.count("lesson_progress")


def access_requests(src, ctx: Run) -> None:
    """Level-up requests. A cancelled one (the student withdrew it) is kept as
    declined with a note. Who reviewed it is kept in the note: the old column
    holds a name or id, not something we can match to an account."""
    from apps.memberships.models import AccessRequest, Level, Program

    program = Program.objects.get(code=Program.INNER_SPACE)
    for r in src.table("access_requests"):
        if ctx.target_id("access_requests", r["id"]):
            continue
        account = ctx.get("users", r["user_id"], Account)
        if account is None:
            continue
        status = clean.text(r.get("status")).upper()
        notes = [clean.text(r.get("review_note"))]
        if status == "CANCELED":
            status, notes = AccessRequest.Status.DECLINED, notes + ["Withdrawn by the student."]
        if clean.text(r.get("reviewed_by")):
            notes.append(f"Reviewed by {clean.text(r['reviewed_by'])} on drbaffourjan.com.")
        if status not in AccessRequest.Status.values:
            status = AccessRequest.Status.DECLINED
        course = ctx.get("Course", r["course_id"], Course) if r.get("course_id") else None
        req = AccessRequest(person=account.person, program=program,
                            requested_level=clean.choice(r.get("requested_level"), Level.values) or Level.ADVANCED,
                            current_level=clean.choice(r.get("current_level"), Level.values), course=course,
                            message=(r.get("message") or "").strip(), status=status, decided_at=r.get("reviewed_at"),
                            decision_note="\n".join(n for n in notes if n), legacy_id=f"dbj:{r['id']}")
        if status == AccessRequest.Status.PENDING and AccessRequest.objects.filter(
                person=req.person, program=program, status=AccessRequest.Status.PENDING).exists():
            req.status, req.decision_note = AccessRequest.Status.DECLINED, "A second request while one was waiting."
        req.save()
        _stamp(req, r.get("created_at"))
        ctx.remember("access_requests", r["id"], req)
        ctx.count(f"access_request ({req.status.lower()})")


def lead_subscribers(src, ctx: Run) -> None:
    """The Inner Space letters list. The first letter already went out to
    them (sequence_step 1), so none is sent again."""
    from apps.office.models import Subscription, SubscriptionList

    for r in src.table("lead_subscribers"):
        if ctx.target_id("lead_subscribers", r["id"]):
            continue
        address = clean.email(r.get("email"))
        if not address:
            ctx.issue("email unreadable", "A letters subscriber with an email that is not valid; skipped.",
                      record=f"lead_subscribers:{r['id']}")
            continue
        sub, created = Subscription.objects.get_or_create(
            list=SubscriptionList.INNER_SPACE_LEADS, email=address,
            defaults=dict(source=clean.text(r.get("source"))[:50], consented_at=r.get("subscribed_at") or timezone.now(),
                          unsubscribed_at=r.get("unsubscribed_at"), sequence_step=max(r.get("sequence_step") or 0, 1),
                          legacy_id=f"dbj:{r['id']}"))
        ctx.remember("lead_subscribers", r["id"], sub)
        if created:
            ctx.count("subscription (Inner Space letters)" if sub.unsubscribed_at is None
                      else "subscription (Inner Space letters, unsubscribed)")
