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

- API docs: http://localhost:8000/v1/docs
- Sign-in API spec (allauth): http://localhost:8000/_allauth/openapi.html (development only)

## Commands

| What | Command |
|---|---|
| Tests | `uv run pytest` |
| New migrations | `uv run python manage.py makemigrations` |
| Export the OpenAPI spec (for client generation) | `uv run python manage.py export_openapi_schema --api api.v1.api --output openapi.json` |
| Production checks | `DJANGO_DEBUG=false uv run python manage.py check --deploy` |

## Signing in (mobile app)

Sign-in is handled by allauth under `/_allauth/app/v1/`. Phone numbers are sent
in international form (`+233…`).

1. `POST /_allauth/app/v1/auth/signup` with `phone`, `password`, optional `email`, `given_name`, `family_name`.
   The response is `401` with a pending `verify_phone` step and a `meta.session_token`.
2. `POST /_allauth/app/v1/auth/phone/verify` with the 6-digit SMS `code`, sending the
   session token as `X-Session-Token`. The response carries `meta.access_token` and `meta.refresh_token`.
3. Call this API with `Authorization: Bearer <access_token>`. Access tokens last 15 minutes;
   refresh with `POST /_allauth/app/v1/tokens/refresh`.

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

## Payments (`/v1/payments`)

Paystack takes cedis (cards, Mobile Money), Stripe takes dollars. Amounts are
whole pesewas or cents (`amount_minor`). To take a payment:

1. `POST /v1/payments/checkout` with `purpose` (`MEMBERSHIP` with `program`,
   `DONATION` with an optional `campaign` slug, or `OFFERING`), `currency`,
   `amount_minor` (gifts only; membership prices come from the price list) and
   a `return_url` on one of our sites or the app (`PAYMENT_RETURN_ORIGINS`).
2. Open `checkout_url` (or, for Paystack, use `paystack.access_code` with its
   popup or mobile SDK).
3. The person comes back to `return_url?reference=…`: call
   `POST /v1/payments/orders/{reference}/verify` and show its `status`
   (`PENDING`: check again shortly; `PAID`: done). The provider's webhook
   confirms it too, so an early-closed page loses nothing.

| Endpoint | Sign-in | Notes |
|---|---|---|
| `GET /v1/payments/prices?program=INNER_SPACE` | none | Membership prices per currency |
| `POST /v1/payments/checkout` | optional | Guests may give; memberships need sign-in. `422` refused, `503` provider not set up or down |
| `GET /v1/payments/orders/{reference}` | none | Status only, nothing personal |
| `POST /v1/payments/orders/{reference}/verify` | none | Asks the provider; confirms and gives the membership when paid |
| `GET /v1/payments/me/orders` | required | The caller's payments |
| `POST /v1/payments/webhooks/paystack`, `…/stripe` | signature | For the providers only; not in the OpenAPI spec |

## Staff portal (`/v1/staff`)

Needs an access token from an account with a staff role (`401` without a token,
`403` without a role or the permission). Start with `GET /v1/staff/me`: it lists
the caller's roles and, for each permission, `null` (everywhere) or the centres
it is limited to. Roles and their permissions: design doc, section 5.3.

| Area | Endpoints |
|---|---|
| Caller, form choices | `GET /me`, `GET /lookups` |
| People | `GET/POST /people` (search `q` by name, phone or email; `centre_id`, `program`, `has_account`), `GET/PATCH /people/{id}` |
| Contact details | `POST /people/{id}/contact-points`, `PATCH/DELETE /people/{id}/contact-points/{point_id}` |
| Care record | `PUT /people/{id}/care-record` |
| Centres | `PUT/DELETE /people/{id}/centres/{centre_id}` (leaving keeps the row, with a date) |
| Memberships | `POST /people/{id}/memberships/{program}/grant`, `/revoke`, `/level`; `GET …/history` |
| Team, audit | `GET /team`, `POST /role-assignments`, `DELETE /role-assignments/{id}`, `GET /audit` |
| Payments | `GET /orders` (`status`, `purpose`, `provider`, `recipient`, `currency`, `campaign_id`, `person_id`, `paid_from`, `paid_to`, `q`), `GET /orders/{id}` (transactions, refunds, donor), `POST /orders/{id}/check`, `POST /payments` (cash, MoMo, bank), `POST /transactions/{id}/refunds`, `GET /webhook-events?failed=true`; prices at `/prices` |
| Editing | `GET/POST /courses`, `GET/PATCH/DELETE /courses/{id}`, and the same for `lessons`, `lesson-media`, `practices`, `lesson-practices`, `media`, `content-items`, `content-media`, `tags`, `content-tags`, `site-blocks`, `events`, `campaigns`, `centres`; `GET /events/{id}/rsvps` |

Lists take `page` and `size` (max 200) and return `items` and `total`. Foreign
keys are sent and returned as `…_id`. Validation problems return `422` with
`detail: [{field, message}]`. Only drafts can be deleted (`409` otherwise:
archive by setting the status).

## Layout

```
config/            settings, URLs
api/               the /v1 API (Django Ninja): one module per area
apps/core          base model (UUIDv7 id, timestamps), naming-rule tests
apps/people        person, contact_point, care_record
apps/identity      account (the Django user), allauth adapter, SMS sending
apps/community     centre, centre_affiliation
apps/memberships   program, membership, membership_event, and the membership rules (services.py)
apps/media         media_asset (videos, audio, images, documents, wherever hosted)
apps/learning      course, lesson, lesson_media, practice, lesson_practice, lesson_progress, and the access rules (services.py)
apps/staff         role, role_assignment, audit_log, permissions per role (permissions.py), audit writing (audit.py)
apps/content       channel, content_item, content_media, tag, content_tag, saved_item, content_progress,
                   dismissal, event, event_rsvp, campaign, site_block, and who may open what (services.py)
apps/payments      price, order, donation_detail, transaction, refund, webhook_event; the payment rules
                   (services.py) and the Paystack and Stripe clients (providers/)
apps/legacy        legacy_record and the import of the old systems (jcf.py, dbj.py, clean.py)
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
- What is imported, and what is left for the office features: design doc section 6.
