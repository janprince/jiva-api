# JIVA API

One backend and one database for the Jan Cosmic Foundation platform: the 3-in-1
mobile app, drbaffourjan.com, jancosmicfoundation.org and the staff portal all
use this API. Design: [`../unified-platform-design-2026-12-04.md`](../unified-platform-design-2026-12-04.md).

Django 6 · Django Ninja · django-allauth (headless) · PostgreSQL (Neon in production) · Python 3.14

## Run it locally

Needs [uv](https://docs.astral.sh/uv/) and a local PostgreSQL.

```bash
createdb jiva_api
cp .env.example .env          # then set DJANGO_SECRET_KEY
uv sync
uv run python manage.py migrate
uv run python manage.py runserver
```

- Emails and texts are printed to the console unless `EMAIL_BACKEND` and
  `SMS_BACKEND` say otherwise (see `.env.example`: Resend, Arkesel, Google client ids).
- Made-up people, centres and two staff accounts for trying the portal or the
  websites: `uv run python manage.py seed_demo` (refuses unless `DEBUG` is on;
  the demo accounts and password are in the command's docstring).
- API docs: http://localhost:8000/v1/docs
- Sign-in API spec (allauth): http://localhost:8000/_allauth/openapi.html (development only)

## Commands

| What | Command |
|---|---|
| Tests | `uv run pytest` |
| New migrations | `uv run python manage.py makemigrations` |
| Export the OpenAPI spec (for client generation) | `uv run python manage.py export_openapi_schema --api api.v1.api --output openapi.json` |
| Production checks | `DJANGO_DEBUG=false uv run python manage.py check --deploy` |
| Send queued bulk SMS by hand (the web process does it by itself) | `uv run python manage.py sms_worker` |
| Ask Paystack and Stripe about payments still waiting (every 10 minutes in production) | `uv run python manage.py check_payments` |

## Signing in

Sign-in is handled by allauth under `/_allauth/app/v1/` (apps; tokens) and
`/_allauth/browser/v1/` (websites; cookies). Email is the identity; codes are 6
digits and last 10 minutes. Full walk-through with responses:
[`docs/mobile-api.md`](docs/mobile-api.md).

1. Sign up: `POST /_allauth/app/v1/auth/signup` with `email`, `given_name`,
   `family_name` and optionally `password`. The answer is `401` with a pending
   `verify_email` step and a `meta.session_token`.
2. `POST /_allauth/app/v1/auth/email/verify` with `{"key": "<code from the email>"}`
   and the session token as `X-Session-Token`. The answer carries
   `meta.access_token` and `meta.refresh_token`.
3. Later sign-ins: `POST /auth/code/request` with `email`, then
   `POST /auth/code/confirm` with the `code`; or `POST /auth/login` with `email`
   and `password`.
4. Call this API with `Authorization: Bearer <access_token>`. Access tokens last
   15 minutes; refresh with `POST /_allauth/app/v1/tokens/refresh`. Tokens are
   checked against their session, so signing out (or being signed out by staff)
   stops them at once.

- **Google:** get an ID token from Google's own sign-in, then
  `POST /_allauth/app/v1/auth/provider/token` with
  `{"provider": "google", "process": "login", "token": {"client_id": "…", "id_token": "…"}}`.
  An account with the same email is linked, as on drbaffourjan.com.
- **Phone (optional, Ghana only):** `POST /_allauth/app/v1/account/phone` with
  `phone` while signed in, then `POST /auth/phone/verify` with the SMS `code`.
  Nothing is stored until the code is entered.
- **One-time links:** after a guest checkout the buyer is emailed a link to
  `SIGN_IN_LINK_URL<token>`; that page sends `POST /v1/auth/sign-in-link`
  `{"token": "…"}` and gets tokens (`410` when used or expired).
- `GET /v1/me` has `has_password` and `must_change_password`.

## Courses and lessons (`/v1/learning`)

Course outlines and free preview lessons work without signing in; send the token
when there is one. An invalid or expired token gets `401` (refresh it), never
a guest view.

| Endpoint | Sign-in | Notes |
|---|---|---|
| `GET /v1/learning/courses` | optional | `locked` and `completed_count` per course |
| `GET /v1/learning/courses/{slug}` | optional | Lessons with `locked`, thumbnail and duration; no video ids |
| `GET /v1/learning/courses/{slug}/lessons/{lesson_slug}` | optional | Video ids per language, notes, practices; `403` when locked |
| `PUT /v1/learning/lessons/{id}/progress` | required | `{"position_sec": 120, "completed": false}`; send on pause and every 30–60 s |
| `GET /v1/learning/me/continue` | required | Started, unfinished lessons, newest first |

## Content, events and campaigns

Public content works without signing in; the token adds saved items, progress,
dismissals and RSVPs, and opens signed-in and members-only items. Feeds list
locked items (`locked: true`) without their body or video ids.

| Endpoint | Sign-in | Notes |
|---|---|---|
| `GET /v1/content/channels`, `GET /v1/content/tags` | optional | The app's sections; topics |
| `GET /v1/content/items` | optional | Newest first; `channel`, `type`, `tag`, `q`, `limit` (max 50); pass `next_cursor` back as `cursor` |
| `GET /v1/content/channels/{channel}/items/{slug}` | optional | Body, media with video ids, author; `403` when locked |
| `GET /v1/content/announcements` | optional | Current ones, minus those the viewer dismissed |
| `POST /v1/content/announcements/{id}/dismiss` | required | |
| `PUT`/`DELETE /v1/content/items/{id}/saved` | required | Save or unsave |
| `PUT /v1/content/items/{id}/progress` | required | Same body and timing as lesson progress |
| `GET /v1/content/me/saved`, `GET /v1/content/me/continue` | required | |
| `GET /v1/content/site-blocks?site=FOUNDATION&kind=TESTIMONIAL` | none | Website blocks |
| `GET /v1/events?when=upcoming` (or `past`), `GET /v1/events/{slug}` | optional | `going_count`, `spots_left`, `my_rsvp` |
| `PUT /v1/events/{slug}/rsvp` | required | `{"status": "GOING"}`; `409` when full or cancelled |
| `GET /v1/campaigns`, `GET /v1/campaigns/{slug}` | optional | Active campaigns; closed ones open by link; `raised_minor`, `gift_count` |

## Websites in the browser

jancosmicfoundation.org sends its forms and donations to `/v1` straight from
the visitor's browser. List its addresses in `CORS_ALLOWED_ORIGINS`: browsers
on those sites may then `GET` and `POST` everything public, without cookies,
and never `/v1/staff`, `/v1/auth` or `/v1/me`. Behind a proxy, set
`TRUSTED_CLIENT_IP_HEADER` as well (Railway: `X-Real-IP`). Without it every
visitor shares the proxy's address, so one busy visitor uses up the rate limit
for all, and the audit log shows the proxy.

## Payments (`/v1/payments`)

Paystack takes cedis (cards, Mobile Money), Stripe takes dollars. Amounts are
whole pesewas or cents (`amount_minor`). To take a payment:

1. `POST /v1/payments/checkout` with `purpose` (`MEMBERSHIP` with `program`,
   `DONATION` with an optional `campaign` slug, or `OFFERING`), `currency`,
   `amount_minor` (gifts only, within `GIFT_LIMITS_MINOR` in the settings;
   membership prices come from the price list) and
   a `return_url` on one of our sites or the app (`PAYMENT_RETURN_ORIGINS`).
2. Open `checkout_url` (or, for Paystack, use `paystack.access_code` with its
   popup or mobile SDK).
3. The person comes back to `return_url?reference=…`: call
   `POST /v1/payments/orders/{reference}/verify` and show its `status`
   (`PENDING`: check again shortly; `PAID`: done). The provider's webhook
   confirms it too, so an early-closed page loses nothing.

**Guests buying Inner Space** (drbaffourjan.com pays first): send
`buyer: {email, given_name, family_name, phone}` instead of signing in. The
checkout answer has a one-time `checkout_key`: keep it in an httpOnly cookie
and send `{"checkout_key": "…"}` to `verify`. When the payment made a new
account, `verify` answers with `sign_in` tokens for it, once. If the email
already belonged to someone, only the emailed sign-in link gets them in.

| Endpoint | Sign-in | Notes |
|---|---|---|
| `GET /v1/payments/prices?program=INNER_SPACE` | none | Membership prices per currency |
| `POST /v1/payments/checkout` | optional | Guests may give, or buy a membership with `buyer`. `422` refused, `503` provider not set up or down |
| `GET /v1/payments/orders/{reference}` | none | Status only, nothing personal |
| `POST /v1/payments/orders/{reference}/verify` | none | Asks the provider; confirms and gives the membership when paid; `sign_in` for a guest's `checkout_key` |
| `GET /v1/payments/me/orders` | required | The caller's payments |
| `POST /v1/payments/webhooks/paystack`, `…/stripe` | signature | For the providers only; not in the OpenAPI spec |

## Staff portal (`/v1/staff`)

Needs an access token from an account with a staff role (`401` without a token,
`403` without a role or the permission). Start with `GET /v1/staff/me`: it lists
the caller's roles and, for each permission, `null` (everywhere) or the centres
it is limited to. Roles and their permissions: design doc, section 5.3.

| Area | Endpoints |
|---|---|
| Caller, form choices, overview | `GET /me`, `GET /lookups`, `GET /overview` (counts the caller's role can act on), `GET /insights/inner-space` (students, money, learning, course health; each part only for roles allowed to see it) |
| Images | `POST /uploads` (`folder`, `filename`, `content_type`, `size_bytes`): PUT the image to `upload_url`, then record it with `POST /media` (`provider: R2`, `storage_key` = `key`, `thumbnail` = `url`) |
| People | `GET/POST /people` (search `q` by name, phone or email; `centre_id`, `program` with `level` or `ended`, `has_account`), `GET/PATCH /people/{id}`, `GET /people/{id}/learning` (courses they have started), `DELETE /people/{id}` (a record added by mistake; `409` with the reasons while anything that matters points at it) |
| Contact details | `POST /people/{id}/contact-points`, `PATCH/DELETE /people/{id}/contact-points/{point_id}` |
| Care record | `PUT /people/{id}/care-record` |
| Centres | `PUT/DELETE /people/{id}/centres/{centre_id}` (leaving keeps the row, with a date) |
| Memberships | `POST /people/{id}/memberships/{program}/grant`, `/revoke`, `/level`; `GET …/history`. Grant takes `months` (added to the current end date) or `expires_at`, and `payment` (amount, method, receipt; needs `payments.manage`): both are saved or neither. History shows the payment to those roles. `FOUNDATION` is also open to anyone with office-wide `people.edit` |
| Level requests | `GET /access-requests` (defaults to `status=PENDING`; empty status shows all, optional `person_id` shows one student’s history). Waiting rows give an `approval_refusal` when approval is unavailable. `POST /access-requests/{id}/approve` or `/decline` accepts a `note` for the student’s email. Decisions are audited, and approval only raises a current membership’s level. |
| Inquiries, files | `GET/POST /people/{id}/inquiries`, `PATCH/DELETE /inquiries/{id}`; `POST /people/{id}/files/upload` (gives an R2 upload link: PUT the bytes there), `POST /people/{id}/files` (records it), `GET /people/{id}/files` (with 5-minute download links), `DELETE /files/{id}` |
| Consultations | `GET /consultations` (`status`, `scheduled_from`, `scheduled_to`, `person_id`, `q`), `GET /consultations/counts`, `GET /consultations/{id}`, `POST /consultations` (book for someone), `POST /consultations/{id}/schedule` (book or move; `send_sms`), `/text`, `/done`, `/cancel`, `/reopen` (a request closed without a date), `DELETE /consultations/{id}` (spam: only while `removable`, deletes the person the form made too) |
| Inbox | `GET /inbox` (`kind`, `status`, `centre_id`, `q`), `GET /inbox/counts`, `GET /inbox/{id}`, `POST /inbox/{id}/review`, `/accept` (a centre or Foundation sign-up becomes a member; centre welcome by SMS or email), `/decline`; newsletter: `GET /subscribers`, `POST /subscribers/{id}/unsubscribe` |
| Service team | `GET/POST /service/units`, `PATCH /service/units/{id}` (only Admins change `allowed_roles`); `GET/POST /service/members` (`concerns=true` for those to review), `GET/PATCH /service/members/{id}` (changes to type, status, units or allowance are added to the journey), `POST /service/members/{id}/journey`; `GET/POST /service/representatives`, `PATCH/DELETE /service/representatives/{id}` |
| Team, audit | `GET /team`, `POST /role-assignments`, `DELETE /role-assignments/{id}`, `GET /audit` (giving or taking a role signs the person out everywhere) |
| Staff accounts | `POST /accounts` (starting password; they must choose their own first), `POST /accounts/{id}/password`, `/deactivate`, `/activate`, `/sign-out`, `PUT /accounts/{id}/email`. Not for your own account or an Admin's. Until the password is changed, everything but `GET /me` answers `403` with `code: password_change_required` |
| Bulk SMS | `POST /sms/preview`, `POST /sms/broadcasts` (with a fresh `client_token`), `GET /sms/broadcasts`, `GET /sms/broadcasts/{id}`, `GET …/recipients?status=`, `POST …/cancel`, `POST …/retry`. Admin and Administrator only. Sent in the background by the web process, which carries on after a restart |
| Payments | `GET /orders` (`status`, `purpose`, `provider`, `recipient`, `currency`, `campaign_id`, `person_id`, `paid_from`, `paid_to`, `general=true` for gifts to no campaign, `q`), `GET /orders/summary` (same filters: counts by status, money received less refunds), `GET /orders/{id}` (transactions, refunds, donor, buyer), `POST /orders/{id}/check` (`503` when the provider can't be asked), `PATCH /orders/{id}` (note, campaign, donor; the money itself only on unrefunded office payments), `DELETE /orders/{id}` (an office payment recorded by mistake; `409` once refunded or behind a membership), `POST /payments` (cash, MoMo, bank; a receipt number is accepted once per method), `POST /transactions/{id}/refunds`, `GET /webhook-events?failed=true`; prices at `/prices` |
| Editing | `GET/POST /courses`, `GET/PATCH/DELETE /courses/{id}`, and the same for `lessons`, `lesson-media`, `practices`, `lesson-practices`, `media`, `content-items`, `content-media`, `tags`, `content-tags`, `site-blocks`, `events`, `campaigns`, `centres`, `volunteer-opportunities`, `teaching-topics`, `resources` (every role may read resources), `campaign-images`; `GET /events/{id}/rsvps`; `GET /event-summaries` (with answers) and `GET /campaign-summaries` (with amounts raised). A campaign is saved with its gallery as `image_ids`, in order. Those who edit events or campaigns may read and add images in `media`. A lesson can be saved with its `videos` and `practices`, a practice with its `video` and `lessons`, and a content item with its `video` and `tag_ids`, all or nothing. An empty `slug` is made from the title. Roles without `content.manage` read only active resources |
| Courses and authors | `GET /course-summaries`, `GET /courses/{id}/outline`, `PUT /courses/{id}/lesson-order` (`lesson_ids`, all of them; `409` if the lessons changed meanwhile), `GET /lesson-options?q=`, `GET/POST /authors` |
| Video details | `POST /video-metadata` (title, length and picture of a YouTube or Vimeo link), `POST /courses/{id}/video-durations` (fills in missing lengths). YouTube lengths need `YOUTUBE_API_KEY` |

Lists take `page` and `size` (max 200) and return `items` and `total`. Foreign
keys are sent and returned as `…_id`. Validation problems return `422` with
`detail: [{field, message}]`. Only drafts can be deleted (`409` otherwise:
archive by setting the status).

## Public forms (`/v1`)

No sign-in needed (a signed-in caller is used as themselves); each is limited
per address and answers `429` when it is used too often.

| Form | Endpoint |
|---|---|
| Ask for a consultation | `POST /consultations` (a repeat while the first waits answers `200` with `received: false`) |
| Contact form | `POST /messages` (`site`: FOUNDATION or DR_JAN; emailed to that site's team) |
| Volunteer | `GET /volunteer-opportunities`, `POST /volunteer-applications` |
| Join a centre | `POST /centre-requests` (`centre` is its slug) |
| Join the Foundation | `POST /foundation-registrations` (signed in: joins at once) |
| Newsletter, Inner Space letters | `POST /subscriptions` (`list`: FOUNDATION_NEWS, or INNER_SPACE_LEADS, which sends the first letter once), `POST /subscriptions/unsubscribe` (token from the letter) |
| Centres | `GET /centres`, `GET /centres/{slug}` |
| Ask for a higher level (signed in) | `POST /learning/access-requests` (`course` slug), `GET /learning/access-requests` |

## Layout

```
config/            settings, URLs
api/               the /v1 API (Django Ninja): one module per area
apps/core          base model (UUIDv7 id, timestamps), naming-rule tests
apps/people        person, contact_point, care_record
apps/identity      account (the Django user), sign_in_link, allauth adapters (email, phone, Google),
                   tokens from our own endpoints (tokens.py), sign out everywhere (sessions.py)
apps/messaging     Arkesel SMS (sms.py), sms_broadcast, sms_recipient, bulk sending (services.py) in the background (sender.py)
apps/community     centre, centre_affiliation
apps/office        inquiry, person_file, consultation (rules and texts: consultations.py), request (the
                   website inbox: inbox.py), subscription, volunteer_opportunity, digital_resource
apps/service       service_unit, service_member, service_member_unit, service_entry, representative (rules.py)
apps/memberships   program, membership, membership_event, access_request; the membership rules (services.py)
                   and level-up requests (access_requests.py)
apps/media         media_asset (videos, audio, images, documents, wherever hosted)
apps/learning      course, lesson, lesson_media, practice, lesson_practice, lesson_progress, and the access rules (services.py)
apps/staff         role, role_assignment, audit_log, permissions per role (permissions.py), audit writing (audit.py)
apps/content       channel, content_item, content_media, tag, content_tag, saved_item, content_progress,
                   dismissal, event, event_rsvp, campaign, site_block, and who may open what (services.py)
apps/payments      price, order, donation_detail, transaction, refund, webhook_event; the payment rules
                   (services.py) and the Paystack and Stripe clients (providers/)
apps/legacy        legacy_record and the import of the old systems (jcf.py, office.py, dbj.py, clean.py)
```

## Importing the old systems

```
LEGACY_JCF_DATABASE_URL=… LEGACY_DBJ_DATABASE_URL=… \
LEGACY_JCF_MEDIA_URL=https://… LEGACY_DBJ_MEDIA_URL=https://… \
uv run python manage.py import_legacy --dry-run --report /somewhere/private/report.csv
```

- Reads the JCF portal and drbaffourjan.com databases in read-only transactions;
  it refuses a connection that is not read-only.
- Each system lands in one transaction; `--dry-run` rolls everything back.
- Running it again skips what is already imported (`legacy_record`), so it can
  resume. `--only jcf|dbj` imports one system.
- The console shows counts only. Issues for staff (repaired or unreadable
  phones, possible duplicates, roles to check) name people, so they go only to
  the `--report` CSV: keep it out of the repository.
- Contacts the old portal marked inactive (its former "clients") arrive with
  their records but no Foundation membership; the summary counts them.
- Staff files keep their old keys (`data-files/…`). After the import, run
  `manage.py copy_person_files` to copy them from the public bucket to the
  private one; then delete the originals, which anyone with the link can open.
- What is imported, and what is not: design doc section 6.
