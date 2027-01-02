# JIVA API: working notes

The single backend for the JIVA platform. The design is in
`../unified-platform-design-2026-12-04.md`; follow it, and update it when a
decision changes.

## Rules that are easy to break

- **Table names:** every model sets `Meta.db_table` to plain lower-case words
  (`person`, `contact_point`), no app prefix, no automatic many-to-many tables
  (write link tables as models). `apps/core/tests/test_naming.py` enforces this.
- **Base model:** inherit `apps.core.models.Model` (UUIDv7 `id`, `created_at`,
  `updated_at`). Statuses and kinds are upper-case `TextChoices` defined at module
  level (a model's `Meta` cannot see enums nested in the class) plus a
  `one_of(...)` check constraint.
- **People:** one `person` per human. `account` holds sign-in details only and
  has no username or email column. Emails and phones live in `contact_point`
  (allauth's email table is mirrored into it by `apps/identity/signals.py`).
- **Memberships change only through `apps/memberships/services.py`**, which
  locks the row and writes a `membership_event` in the same transaction. Access
  decisions go through `services.can_access`. Never trust membership claims from
  a token or a client.
- **Locked lessons and content never leak a playable id or body**
  (`provider_id`/`storage_key`, `content_item.body`). Lists are built without
  them; only `learning.services.playable_media` and `content.services.open_item`
  hand them out, and they raise `LessonLocked`/`ItemLocked` first. Tests check
  the raw JSON.
- **The viewer:** `memberships.services.Viewer.of(account_or_None)` loads
  memberships once; pass it to the access functions instead of re-checking.
- **Routes:** two path parameters in a row (`/items/{a}/{b}`) catch every
  `/items/{id}/action` route too and answer 405; give detail routes a
  distinct shape (`/channels/{channel}/items/{slug}`).
- **Many access checks at once:** use `memberships.services.access_checker`
  (one query) rather than calling `can_access` in a loop.
- **Auth for endpoints:** `api/security.py` (`bearer_auth`, or
  `optional_bearer_auth` for things guests may see). Not allauth's class
  directly; its OpenAPI description is unusable for client generators.
- **Staff access** needs a `role_assignment`; having an account is not enough.
  Staff endpoints live in `api/staff/`, use `staff_auth`, and call
  `require(request, Perm.X)` first. People queries go through
  `request.staff.people(perm)` so centre leaders only reach their centre.
- **Every staff write calls `apps.staff.audit.record`** with before/after
  `snapshot`s, in the same transaction as the change.
- **Editing endpoints come from `editable(...)`** in `api/staff/publishing.py`
  (list, get, create, edit, delete, audited, validated with `full_clean`).
  Add a model there rather than writing CRUD by hand; only drafts delete.
- **Model `ValidationError` becomes 422** `{"detail": [{field, message}]}`
  (handler in `api/v1.py`), so raise it rather than returning error bodies.
- **Browsers on other sites reach only public endpoints** (`CORS_URLS_REGEX`
  leaves out staff, auth and me). Read a visitor's address with
  `core.ratelimit.client_ip`, never from a header directly.
- **Money moves only through `apps/payments/services.py`.** Prices come from
  `price`, never from the client. Every confirmation (return trip, webhook,
  office) ends in `services.confirm`, which locks the order, checks provider,
  amount and currency, records the `transaction` (unique per provider and
  provider ref) and gives the membership, all in one database transaction.
  A mismatch gives nothing and is kept on the `webhook_event` for staff.
- **Paystack's webhook belongs to drbaffourjan.com until it moves here**, so
  `check_payments` (every 10 minutes) confirms payments whose payer never came
  back. Keep it running.
- **Provider calls go through `apps/payments/providers/`** (`start_checkout`,
  `fetch`, `parse_webhook`); tests replace their `request` function with the
  fakes in `apps/payments/tests/fakes.py`, so no test reaches a provider.
- **The old databases are read-only to us.** `apps/legacy` reads them only
  through `sources.Source` (a checked `READ ONLY` transaction); never write to
  them. Imports go through the same services as the API
  (`memberships.services.import_membership`, `payments.services.import_order`)
  and record each row in `legacy_record`, so a second run imports nothing.
  Never print people's details from the old data: counts to the console,
  issues to the `--report` file. Tests use `FakeSource`.
- **Email is the identity.** Sign-up and sign-in are by email (code or
  password) or Google; a phone is optional and Ghana-only. Don't build flows
  that need a phone.
- **Account changes end sessions:** anything that changes who someone is or
  what they may do (role, password reset, switching off, staff email) calls
  `identity.sessions.end_all_sessions` and is audited. Audit snapshots skip
  `password`.
- **Tokens from our own endpoints come only from `identity.tokens.issue_tokens`**
  (it mirrors allauth internals; allauth is pinned for that reason).
- **Every SMS goes through `apps/messaging`** (`sms.send_sms` or a backend's
  `send_many`). Tests replace `messaging.arkesel.request` with the `arkesel`
  fixture; an autouse fixture fails any test that would reach Arkesel.
- **Bulk sends claim only PENDING rows** (`messaging.services`). Never resend
  SENDING or FAILED rows automatically: they may have been delivered. The web
  process sends them in a background thread (`messaging.sender`), started by
  the staff API and on server start; no separate worker.
- Our own emails use `apps.core.mail.send_templated` with templates in
  `templates/`; send them with `transaction.on_commit`.
- **Public forms** (`api/forms.py`) call `limited(request, scope)` first and
  never edit a record the office keeps: a guest is matched only on name +
  phone (or a sign-in email) and linked, never changed.
- **Private files** go straight to R2 through links from `apps.core.storage`
  (no file bytes through the API, no public bucket). Tests never reach R2: an
  autouse fixture signs with made-up keys; `storage_calls` shows deletes.
- **Service units bound roles**: giving a role or creating a staff account
  checks `service.rules.role_refusal`. It never grants anything.
- **Level-up approvals never lower a level** (`memberships.access_requests`).
- Locking a row that was `select_related` through a nullable join needs
  `select_for_update(of=("self",))` (Postgres refuses otherwise).
- No app may use the label `account` (allauth owns it).

## Commands

- Tests: `uv run pytest` (needs local Postgres with a `jiva_api` database)
- Migrations: `uv run python manage.py makemigrations`
- OpenAPI: `uv run python manage.py export_openapi_schema --api api.v1.api --output openapi.json`
- Railway services: `.railway/railway.ts` (jiva-api, and the jiva-reminders cron
  that runs `send_event_reminders` every 5 minutes). Preview with
  `railway config plan`, change with `railway config apply`; both need Node 22.6+
  and `npm install` inside `.railway/` (kept there so the API still builds as
  Python). Variables are not managed by the file: jiva-reminders references
  jiva-api's (`${{jiva-api.NAME}}`).
