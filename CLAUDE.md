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
- **Locked lessons never leak a playable id** (`provider_id`/`storage_key`).
  Outlines are built without them; only `learning.services.playable_media`
  returns them, and it raises `LessonLocked` first. Tests check the raw JSON.
- **Many access checks at once:** use `memberships.services.access_checker`
  (one query) rather than calling `can_access` in a loop.
- **Auth for endpoints:** `api/security.py` (`bearer_auth`, or
  `optional_bearer_auth` for things guests may see). Not allauth's class
  directly; its OpenAPI description is unusable for client generators.
- **Staff access** needs a `role_assignment`; having an account is not enough.
- No app may use the label `account` (allauth owns it).

## Commands

- Tests: `uv run pytest` (needs local Postgres with a `jiva_api` database)
- Migrations: `uv run python manage.py makemigrations`
- OpenAPI: `uv run python manage.py export_openapi_schema --api api.v1.api --output openapi.json`
