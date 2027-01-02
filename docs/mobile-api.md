# JIVA API: guide for the mobile app

Every endpoint the 3-in-1 app needs that is built so far, with a curl command
and the response the API actually gave. The responses were captured on
9 December 2026 (sign-in again after it became email-first) from the real API running on sample data (Paystack replaced by
a test double), so ids, times and tokens will differ on your side.

- **Interactive docs:** `$API/v1/docs` (OpenAPI at `$API/v1/openapi.json`, for
  generating a Dart client). The sign-in endpoints have their own spec at
  `$API/_allauth/openapi.html` (development servers only).
- **Base URL:** `http://localhost:8000` locally. Staging and production
  addresses come later.

```bash
API=http://localhost:8000
```

## The rules in one place

| Topic | Rule |
|---|---|
| Format | JSON in and out. Ids are UUIDs (strings). Times are ISO 8601 in UTC (`2026-12-09T11:53:24.143Z`); show them in the phone's time zone. |
| Money | Whole minor units: `amount_minor: 300000` with `currency: "GHS"` is GH₵3,000.00; `25000` USD is $250.00. |
| Phones | Optional. International form (E.164), e.g. `+233244123456`; send the full number, never `0244…` or `233…`. Only Ghana numbers can receive our texts. |
| Signing in | Email first (emailed 6-digit codes), password optional, Google. Sign-in lives under `/_allauth/app/v1/…`. It gives an `access_token` (15 minutes) and a `refresh_token` (30 days, replaced on each refresh). Keep both in secure storage. |
| Calling the API | `Authorization: Bearer <access_token>`. |
| Optional sign-in | Endpoints marked *optional* work for guests; send the token whenever you have one, because it unlocks members' content, progress and saved state. An expired or broken token gets `401` (refresh and retry), never a guest answer. |
| Locked things | Lists show locked courses, lessons and items with `locked: true` (title, thumbnail and duration only, never a video id). Opening one gives `403` with a `detail` you can show. |
| Errors | `{"detail": "…"}` with `400`, `401`, `403`, `404`, `409` or `503`. Validation problems are `422` with `{"detail": [{"field": "…", "message": "…"}]}`; an entry may add a `code` the app can act on (e.g. `field_pending`, `nothing_changed`). |
| Progress | Save on pause, on leaving the screen and every 30–60 seconds while playing; not every second. |

## Contents

1. [Signing up and signing in](#1-signing-up-and-signing-in)
2. [Me and the Foundation](#2-me-and-the-foundation)
3. [Inner Space courses](#3-inner-space-courses)
4. [Content feeds](#4-content-feeds)
5. [Events](#5-events)
6. [Campaigns](#6-campaigns)
7. [Payments](#7-payments)
8. [Centres](#8-centres)
9. [Practice and the journey](#9-practice-and-the-journey)
10. [Live streams and online sessions](#10-live-streams-and-online-sessions)
11. [Giving](#11-giving)
12. [The shop (JCF Organic)](#12-the-shop-jcf-organic)
13. [Community: groups, guidance, testimonies, volunteering](#13-community-groups-guidance-testimonies-volunteering)
14. [Engagement: announcements, inbox, saved, search](#14-engagement-announcements-inbox-saved-search)
15. [App start-up, help and legal](#15-app-start-up-help-and-legal)
16. [Programmes and registrations](#16-programmes-and-registrations)
17. [Consultations](#17-consultations)
18. [My learning](#18-my-learning)
19. [Music & chants](#19-music--chants)
20. [Wallpapers and the media kit](#20-wallpapers-and-the-media-kit)
21. [Not built yet](#21-not-built-yet)

## 1. Signing up and signing in

Email is the main sign-in, as on drbaffourjan.com. A new person gives their
email and name and types the 6-digit code we email them (10 minutes, 5 tries).
Later they sign in with a new emailed code, or with a password if they set
one, or with Google. A phone number is optional: it can be added and verified
later (Ghana numbers only, because texts go through Arkesel), and then also
signs in with an SMS code.

allauth answers a step that is still waiting (here, the emailed code) with
`401` and a `session_token`. That is expected: send the token back as
`X-Session-Token` with the next step.

### Sign up

`email`, `given_name` and `family_name` are required (names at least 2 characters); `password` is optional. The response says `verify_email` is pending; an email with a 6-digit code is on its way. Keep `meta.session_token` as `$SESSION`. If the email already has an account, the answer looks the same and that person is emailed instead (so nobody can find out who has an account).

```bash
curl -X POST "$API/_allauth/app/v1/auth/signup" \
  -H "Content-Type: application/json" \
  -d '{"email": "ama@example.com", "given_name": "Ama", "family_name": "Mensah"}'
```

`401 Unauthorized`

```json
{
  "status": 401,
  "data": {
    "flows": [
      {
        "id": "login"
      },
      {
        "id": "login_by_code"
      },
      {
        "id": "signup"
      },
      {
        "id": "provider_token",
        "providers": [
          "google"
        ]
      },
      {
        "id": "verify_email",
        "is_pending": true
      },
      {
        "id": "password_reset_by_code",
        "is_pending": false
      }
    ]
  },
  "meta": {
    "is_authenticated": false,
    "session_token": "gxdn8vas06z8bt6bs8j9e1jntbdr709d"
  }
}
```

### Confirm the emailed code

Signed in. Keep `meta.access_token` (`$TOKEN`) and `meta.refresh_token` (`$REFRESH`). A wrong code gives `400`; after 5 wrong tries ask for a new one with `POST …/auth/email/verify/resend`. A welcome email follows.

```bash
curl -X POST "$API/_allauth/app/v1/auth/email/verify" \
  -H "X-Session-Token: $SESSION" \
  -H "Content-Type: application/json" \
  -d '{"key": "562642"}'
```

`200 OK`

```json
{
  "status": 200,
  "data": {
    "user": {
      "id": "01a25ce2-5f7a-750e-945f-bb3aff172cd5",
      "display": "Account of Ama Mensah",
      "email": "ama@example.com",
      "has_usable_password": false
    },
    "methods": []
  },
  "meta": {
    "is_authenticated": true,
    "session_token": "rfnjnsvi2kabmjjeak1rpx136fkfcqfh",
    "access_token": "eyJhbGciOiJSUzI1NiIs…",
    "refresh_token": "eyJhbGciOiJSUzI1NiIs…"
  }
}
```

### Sign in with an emailed code: ask for the code

`401` with `login_by_code` pending and a new `session_token`; an email is on its way. One request a minute per address.

```bash
curl -X POST "$API/_allauth/app/v1/auth/code/request" \
  -H "Content-Type: application/json" \
  -d '{"email": "ama@example.com"}'
```

`401 Unauthorized`

```json
{
  "status": 401,
  "data": {
    "flows": [
      {
        "id": "login"
      },
      {
        "id": "login_by_code",
        "is_pending": true
      },
      {
        "id": "signup"
      },
      {
        "id": "provider_token",
        "providers": [
          "google"
        ]
      },
      {
        "id": "password_reset_by_code",
        "is_pending": false
      }
    ]
  },
  "meta": {
    "is_authenticated": false,
    "session_token": "cncagwm3wfzv3v8pvl4mp8klnd1pgtrv"
  }
}
```

### Sign in with an emailed code: confirm it

Same tokens as after sign-up.

```bash
curl -X POST "$API/_allauth/app/v1/auth/code/confirm" \
  -H "X-Session-Token: $SESSION" \
  -H "Content-Type: application/json" \
  -d '{"code": "201982"}'
```

`200 OK`

```json
{
  "status": 200,
  "data": {
    "user": {
      "id": "01a25ce2-5f7a-750e-945f-bb3aff172cd5",
      "display": "Account of Ama Mensah",
      "email": "ama@example.com",
      "has_usable_password": false
    },
    "methods": [
      {
        "method": "code",
        "at": 1796854669.28191,
        "email": "ama@example.com"
      }
    ]
  },
  "meta": {
    "is_authenticated": true,
    "session_token": "oixjp7phkn8w7z747xc37cyk70wlavek",
    "access_token": "eyJhbGciOiJSUzI1NiIs…",
    "refresh_token": "eyJhbGciOiJSUzI1NiIs…"
  }
}
```

### An email with no account

Answered exactly like a known email; the address is emailed a note that it has no account, with a link to sign up. So show "check your email" in both cases.

```bash
curl -X POST "$API/_allauth/app/v1/auth/code/request" \
  -H "Content-Type: application/json" \
  -d '{"email": "nobody@example.com"}'
```

`401 Unauthorized`

```json
{
  "status": 401,
  "data": {
    "flows": [
      {
        "id": "login"
      },
      {
        "id": "login_by_code",
        "is_pending": true
      },
      {
        "id": "signup"
      },
      {
        "id": "provider_token",
        "providers": [
          "google"
        ]
      },
      {
        "id": "password_reset_by_code",
        "is_pending": false
      }
    ]
  },
  "meta": {
    "is_authenticated": false,
    "session_token": "tg3we0fr1sdfxx4n1m78y83ejsxf1qfk"
  }
}
```

### Sign in with a password

For people who set one (and students who had one on drbaffourjan.com: their old passwords still work).

```bash
curl -X POST "$API/_allauth/app/v1/auth/login" \
  -H "Content-Type: application/json" \
  -d '{"email": "ama@example.com", "password": "a-long-passphrase"}'
```

`200 OK`

```json
{
  "status": 200,
  "data": {
    "user": {
      "id": "01a25ce2-5f7a-750e-945f-bb3aff172cd5",
      "display": "Account of Ama Mensah",
      "email": "ama@example.com",
      "has_usable_password": true
    },
    "methods": [
      {
        "method": "password",
        "at": 1796854669.499891,
        "email": "ama@example.com"
      }
    ]
  },
  "meta": {
    "is_authenticated": true,
    "session_token": "bxqo7jwgml2ayfgsr5dr8dwjvkiacuhq",
    "access_token": "eyJhbGciOiJSUzI1NiIs…",
    "refresh_token": "eyJhbGciOiJSUzI1NiIs…"
  }
}
```

### Sign in with Google

Sign in with Google's own SDK on the phone, then send us the ID token it gives, with the client id it was issued for (the iOS or Android client). A first sign-in makes the account (names from Google, email verified, no code step); an existing account with that email is linked, as on drbaffourjan.com.

```bash
curl -X POST "$API/_allauth/app/v1/auth/provider/token" \
  -H "Content-Type: application/json" \
  -d '{"provider": "google", "process": "login", "token": {"client_id": "1234-web.apps.googleusercontent.com", "id_token": "<Google ID token>"}}'
```

`200 OK`

```json
{
  "status": 200,
  "data": {
    "user": {
      "id": "01a25ce2-5fed-7163-96e7-c2cc3da24026",
      "display": "Account of Kofi Asante",
      "email": "kofi@example.com",
      "has_usable_password": false
    },
    "methods": [
      {
        "method": "socialaccount",
        "at": 1796854669.3003368,
        "provider": "google",
        "uid": "1098765"
      }
    ]
  },
  "meta": {
    "is_authenticated": true,
    "session_token": "w6030p40pekdbkqsyjtjaq1fisqbyke7",
    "access_token": "eyJhbGciOiJSUzI1NiIs…",
    "refresh_token": "eyJhbGciOiJSUzI1NiIs…"
  }
}
```

### Add a phone (optional): send the code

Signed in. Ghana numbers only (`+233…`); others get `400`. `202` means an SMS code is on its way. Nothing is saved until the code is confirmed.

```bash
curl -X POST "$API/_allauth/app/v1/account/phone" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"phone": "+233244123456"}'
```

`202 Accepted`

```json
{
  "status": 202,
  "data": [
    {
      "phone": "+233244123456",
      "verified": false
    }
  ]
}
```

### Add a phone: confirm the code

The phone is saved, verified, and can now be used to sign in with an SMS code (`POST …/auth/code/request` with `{"phone": …}`).

```bash
curl -X POST "$API/_allauth/app/v1/auth/phone/verify" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"code": "244083"}'
```

`200 OK`

```json
{
  "status": 200,
  "data": {
    "user": {
      "id": "01a25ce2-5f7a-750e-945f-bb3aff172cd5",
      "display": "Account of Ama Mensah",
      "email": "ama@example.com",
      "has_usable_password": false
    },
    "methods": []
  },
  "meta": {
    "is_authenticated": true
  }
}
```

### Set or change a password (optional)

Without a password yet, send only `new_password`; to change one, also send `current_password`. This starts a new session: sign in again afterwards.

```bash
curl -X POST "$API/_allauth/app/v1/account/password/change" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"new_password": "a-long-passphrase"}'
```

`200 OK`

```json
{
  "status": 200,
  "data": {
    "user": {
      "id": "01a25ce2-5f7a-750e-945f-bb3aff172cd5",
      "display": "Account of Ama Mensah",
      "email": "ama@example.com",
      "has_usable_password": true
    },
    "methods": []
  },
  "meta": {
    "is_authenticated": true,
    "session_token": "rpyyl0mfpwyzn7ku2g1efkbdbsvrr6w1"
  }
}
```

### Refresh the access token

When a call returns `401`, refresh once and retry. Store the new refresh token too: the old one stops working. If refreshing fails, send the person to sign in.

```bash
curl -X POST "$API/_allauth/app/v1/tokens/refresh" \
  -H "Content-Type: application/json" \
  -d "{\"refresh_token\": \"$REFRESH\"}"
```

`200 OK`

```json
{
  "status": 200,
  "data": {
    "access_token": "eyJhbGciOiJSUzI1NiIs…",
    "refresh_token": "eyJhbGciOiJSUzI1NiIs…"
  }
}
```

### Sign out

Send the access token. The answer is `401` with `"is_authenticated": false`:
that is the success answer. The session and both tokens stop working at once;
delete the stored tokens.

```bash
curl -X DELETE "$API/_allauth/app/v1/auth/session" \
  -H "Authorization: Bearer $TOKEN"
```

`401 Unauthorized`

```json
{
  "status": 401,
  "data": {
    "flows": [
      {
        "id": "login"
      },
      {
        "id": "login_by_code"
      },
      {
        "id": "signup"
      },
      {
        "id": "provider_token",
        "providers": [
          "google"
        ]
      },
      {
        "id": "password_reset_by_code",
        "is_pending": false
      }
    ]
  },
  "meta": {
    "is_authenticated": false
  }
}
```

## 2. Me and the Foundation

### Health check

No sign-in.

```bash
curl -X GET "$API/v1/health"
```

`200 OK`

```json
{
  "status": "ok"
}
```

### The signed-in person

`memberships` says what they belong to (`FOUNDATION`, `INNER_SPACE`); use `is_current` to decide what to show. `has_password` tells settings whether to offer "set" or "change password". `roles` is for staff and is empty for most people.

```bash
curl -X GET "$API/v1/me" \
  -H "Authorization: Bearer $TOKEN"
```

`200 OK`

```json
{
  "account_id": "01a25ce2-5f7a-750e-945f-bb3aff172cd5",
  "has_password": true,
  "must_change_password": false,
  "onboarded": false,
  "person": {
    "id": "01a25ce2-5f7a-750e-945f-bb3b3f157259",
    "name": "Ama Mensah",
    "given_name": "Ama",
    "family_name": "Mensah",
    "country": ""
  },
  "contact_points": [
    {
      "kind": "EMAIL",
      "value": "ama@example.com",
      "is_primary": true,
      "is_verified": true,
      "can_sign_in": true
    },
    {
      "kind": "PHONE",
      "value": "+233244123456",
      "is_primary": true,
      "is_verified": true,
      "can_sign_in": true
    }
  ],
  "memberships": [],
  "roles": []
}
```

### What an expired token gets

Refresh the token and try again.

```bash
curl -X GET "$API/v1/me" \
  -H "Authorization: Bearer expired.or.invalid"
```

`401 Unauthorized`

```json
{
  "detail": "Unauthorized"
}
```

### Join the Foundation

Free and immediate, no approval. Calling it again changes nothing.

```bash
curl -X POST "$API/v1/me/memberships/foundation" \
  -H "Authorization: Bearer $TOKEN"
```

`200 OK`

```json
{
  "program": "FOUNDATION",
  "status": "ACTIVE",
  "level": null,
  "started_at": "2026-12-09T11:54:03.262Z",
  "expires_at": null,
  "is_current": true
}
```

### My profile and asking for changes

`GET /v1/me/profile` is what the profile screens show: name, gender
(`FEMALE`, `MALE` or empty), date of birth (`YYYY-MM-DD` or empty), the
sign-in email, the primary phone (E.164), a second phone (`telephone`), profession, residence, hometown,
country (two letters, and `country_name` in English), the primary `centre` (`{id, slug, name}` or null),
`is_member` / `is_student` / `student_level`, `on_record_since`, a five-minute
`photo_url` (null without a photo), `photos_enabled`, `membership_number`, the three privacy
switches, and `pending_fields`: fields with a change waiting for the office.

The privacy switches change at once:

```bash
curl -X PATCH "$API/v1/me/preferences" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"show_name_on_testimonies": true}'
```

`200 OK` with the profile. The switches are `leader_may_contact`,
`show_name_in_groups` and `show_name_on_testimonies`; send only the ones that
change.

Everything else is a request the office approves, field by field:

```bash
curl -X POST "$API/v1/me/changes" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"changes": {"NAME": "Ama Serwaa Mensah", "PHONE": "024 123 4567",
                   "CENTRE": "019b4e2a-6c1d-7a43-9f0e-2d5b8c7a1e31"},
       "note": "Moved to Kumasi"}'
```

`201 Created`

```json
{
  "id": "019b5f10-…",
  "status": "PENDING",
  "note": "Moved to Kumasi",
  "created_at": "2026-12-27T09:12:00Z",
  "reviewed_at": null,
  "changes": [
    {"field": "NAME", "before": "Ama Mensah", "after": "Ama Serwaa Mensah",
     "before_label": "", "after_label": "", "status": "PENDING", "reason": ""},
    {"field": "PHONE", "before": "", "after": "+233241234567",
     "before_label": "", "after_label": "", "status": "PENDING", "reason": ""},
    {"field": "CENTRE", "before": "019b…", "after": "019b4e2a-…",
     "before_label": "Accra", "after_label": "Kumasi", "status": "PENDING", "reason": ""}
  ]
}
```

- Fields: `NAME`, `GENDER`, `DATE_OF_BIRTH`, `PROFESSION`, `RESIDENCE`,
  `HOMETOWN`, `COUNTRY`, `PHONE`, `TELEPHONE` (a second phone; empty removes
  it), `CENTRE` (a centre's id; empty for "no centre yet"), `PHOTO` (the key
  from `POST /v1/me/photo/upload`, below). `COUNTRY` takes an English name or a two-letter code and is
  kept as the code; its changes carry the names in `before_label` /
  `after_label`, as `CENTRE` changes carry centre names. Fields equal to the
  record are dropped; if none are left the
  answer is `422`.
- A field already waiting answers `422` naming it, with `code:
  "field_pending"`; other fields can go in a new request. Nothing left to
  change gives `code: "nothing_changed"`.
- The request's `status` is `PENDING`, `APPROVED`, `PARTLY_APPROVED`,
  `DECLINED` or `WITHDRAWN`; each change's is `PENDING`, `APPROVED`,
  `DECLINED` (with a `reason` to show) or `WITHDRAWN`.
- `GET /v1/me/changes` lists the requests, newest first.
  `POST /v1/me/changes/{id}/withdraw` withdraws what still waits (`409` when
  nothing does).
- The sign-in email is not changed here: see below.

### Changing the sign-in email

Email is how people sign in, so the new address proves itself with a code:

```bash
curl -X POST "$API/v1/me/email/code" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"email": "ama.new@example.com"}'
# {"masked_destination": "a•••••@example.com", "retry_after": 30}

curl -X POST "$API/v1/me/email/confirm" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"email": "ama.new@example.com", "code": "123456"}'
```

`200 OK` with the profile: the change is made at once (no office review).
This device stays signed in; every other device is signed out, the old
address is told, and the change is audited. The old address stays on the
record as an ordinary contact detail.

- `422` codes: `invalid_value`, `nothing_changed` (already their email),
  `email_in_use` (someone else signs in with it), `invalid_code` (wrong or
  older than ten minutes). After five wrong codes the confirm answers `429`:
  ask for a new code. Asking again within 30 s answers the same
  `retry_after` without sending another.

### The photo

The photo goes straight to private storage; the API never sees its bytes.

1. `POST /v1/me/photo/upload` `{"content_type": "image/jpeg", "size_bytes": 182044}`
   → `{key, upload_url, expires_in}` (JPEG, PNG, WebP or HEIC, up to 5 MB;
   `503` while storage is not set up, which `photos_enabled: false` also says).
2. `PUT` the bytes to `upload_url` with the same `Content-Type` and **no**
   `Authorization` header.
3. Send the key as `PHOTO` in `POST /v1/me/changes`. The office sees it and
   approves or declines it; a declined or withdrawn photo's file is deleted.

`DELETE /v1/me/photo` takes the photo down at once (no approval) and
withdraws one still waiting; `200 OK` with the profile.

### Membership card

`GET /v1/me/card`:

```json
{
  "full_name": "Ama Mensah",
  "membership_number": "JCF-M-00042",
  "centre": "Accra",
  "is_member": true,
  "is_student": true,
  "student": {"level_number": 1, "level_title": "Beginner", "lessons_done": 3, "lessons_total": 12},
  "status": "ACTIVE",
  "photo_url": "https://…",
  "qr": "eyJrIjoi…:1tX…:abc…",
  "updated_at": "2026-12-28T10:00:00Z"
}
```

- A member or student gets a number the first time; it never changes.
  `status` is `INACTIVE` (and `qr` empty) without a current membership.
- `qr` is a signed code with no name, phone or email in it. Anyone can check
  it: `GET /v1/cards/{qr}` (no sign-in, limited per address) →
  `{status: "VALID", name, membership_number, centre, is_member, is_student}`,
  `status: "REPLACED"` for an old code, `404` for one we never made.
- `POST /v1/me/card/new-code` ("Get a new code") stops the old code at once.

### My activity

`GET /v1/me/activity?kind=&before=` lists what they did, newest first, 40 at
a time: `{results: [...], next_before}` (send `next_before` as `before` for
older; null at the end).

```json
{"id": "learning:019b…", "source": "learning", "kind": "learning",
 "occurred_at": "2026-12-27T18:02:11Z", "title": "Lesson 1", "route": "/lessons/series/grounding",
 "hideable": true, "reference": "", "status": "", "amount": null, "currency": "",
 "learning_kind": "lesson", "course_title": "Grounding", "starts_at": null}
```

- Sources: `event` (answers to events), `order` (paid payments: `kind`
  `registration` for memberships, `giving` for gifts and offerings, `order`
  for event tickets, with `reference`, `amount` and `currency`), `learning`
  (finished course lessons) and `teaching` (finished teachings).
- `GET /v1/me/activity/{source}/{id}` is one entry (`404` once hidden).
- `POST /v1/me/activity/{source}/{id}/hide` takes a finished lesson or
  teaching off the list (`204`; `403` for other sources); `DELETE` on the same
  path puts it back. The record itself stays.

### Data and privacy

- `GET /v1/me/privacy` → `{data_export, account_deletion}`: the latest of
  each (or null) as `{id, kind, status, created_at, completed_at, due_by,
  grace_ends_at, note}`. Statuses: `PENDING`, `IN_PROGRESS`, `COMPLETED`,
  `DECLINED` (with `note`), `CANCELLED`.
- `POST /v1/me/privacy/data-export` asks for a copy (`201`; `200` with the open
  one when asked again). The office emails it as a JSON file.
- `POST /v1/me/privacy/account-deletion` `{"confirm": true, "reason": "…"}`
  asks to delete the account (`422` code `confirm_required` without
  `confirm`). It can be cancelled until `grace_ends_at` (seven days):
  `POST /v1/me/privacy/account-deletion/cancel` (`404` with none open, `409`
  once the office has started). The office answers by `due_by` (30 days).
  Completing it closes the app account (sign-in stops everywhere); payments and
  history stay with the office as the law requires.

### Downloads

`POST /v1/me/downloads/check` `{"teachings": ["<content item id>", …]}`
answers which downloads may still be kept when their 28 days are up:
`{teachings: [ids still allowed], checked: ["teachings"], expires_in_days: 28,
checked_at}`. Ids left out of `teachings` are removed from the phone. Kinds not
in `checked` (music tracks, until music moves here) are neither renewed nor
removed.

### Certificates

- `GET /v1/me/certificates` → `{results, next_level}`, newest first. Each:
  `{code: "JCF-C-2026-0001", kind: "COURSE" | "LEVEL", title, context_title,
  holder_name, level, course_slug, issued_at, status: "VALID" | "REVOKED",
  revoked_at, verify_url}`. A course certificate is issued when every
  published lesson of the course is finished (reading the list issues any
  still owed); level certificates are issued by the office. `next_level` is
  the Inner Space level they are on (`{level, number, title, percent}`) while
  it has no certificate.
- `GET /v1/me/certificates/{code}` is one (`404` for anyone else's).
- `GET /v1/me/certificates/{code}/pdf` is the A4 PDF (`application/pdf`);
  `410` once revoked.
- Anyone can check one: `GET /v1/certificates/verify/{code}` (no sign-in,
  limited per address) → `{code, status, holder_name, title, context_title,
  issued_at}`; `404` for an unknown code.

## 3. Inner Space courses

Course outlines and preview lessons are open to everyone. The rest needs a
current Inner Space membership at the course's level (`min_level`). Lessons
are listed in order for sequential courses; for others, newest first.

`provider` is `VIMEO` or `YOUTUBE`; `provider_id` is that service's video id.
A lesson may have one video per language (`en`, `tw` for Twi): let the person
pick.

### Courses (guest)

Sign-in optional. `locked: true` here because a guest has no membership.

```bash
curl -X GET "$API/v1/learning/courses"
```

`200 OK`

```json
[
  {
    "id": "01a25aa7-40e0-70e2-88c9-7093655231f5",
    "slug": "foundations-of-awakening",
    "title": "Foundations of Awakening",
    "subtitle": "First Principles",
    "description": "Start here.",
    "type": "MAIN",
    "program": "INNER_SPACE",
    "min_level": null,
    "is_sequential": true,
    "cover_image": null,
    "lesson_count": 2,
    "completed_count": 0,
    "locked": true
  },
  {
    "id": "01a25aa7-40f1-7290-a312-3c9878d7d547",
    "slug": "beyond-illusion",
    "title": "Beyond Illusion",
    "subtitle": "",
    "description": "",
    "type": "MAIN",
    "program": "INNER_SPACE",
    "min_level": "ADVANCED",
    "is_sequential": true,
    "cover_image": null,
    "lesson_count": 0,
    "completed_count": 0,
    "locked": true
  }
]
```

### A course and its lessons

Sign-in optional. Lessons carry `locked`, the thumbnail and duration, and the viewer's progress, but no video id.

```bash
curl -X GET "$API/v1/learning/courses/foundations-of-awakening" \
  -H "Authorization: Bearer $TOKEN"
```

`200 OK`

```json
{
  "id": "01a25aa7-40e0-70e2-88c9-7093655231f5",
  "slug": "foundations-of-awakening",
  "title": "Foundations of Awakening",
  "subtitle": "First Principles",
  "description": "Start here.",
  "type": "MAIN",
  "program": "INNER_SPACE",
  "min_level": null,
  "is_sequential": true,
  "cover_image": null,
  "lesson_count": 2,
  "completed_count": 0,
  "locked": true,
  "lessons": [
    {
      "id": "01a25aa7-40e5-701f-99ad-08dd4cc7cbee",
      "slug": "introduction",
      "title": "Introduction",
      "summary": "What this course is about.",
      "position": 1,
      "is_preview": true,
      "locked": false,
      "thumbnail": "https://img.example/introduction.jpg",
      "duration_sec": 600,
      "position_sec": 0,
      "completed": false
    },
    {
      "id": "01a25aa7-40eb-7720-bf26-240d1e31a8ec",
      "slug": "the-observer",
      "title": "The Observer",
      "summary": "",
      "position": 2,
      "is_preview": false,
      "locked": true,
      "thumbnail": "https://img.example/the-observer.jpg",
      "duration_sec": 600,
      "position_sec": 0,
      "completed": false
    }
  ]
}
```

### Open a lesson

Sign-in optional. Videos per language, Markdown `notes`, practices (with the second they start at) and the slugs of the lessons before and after.

```bash
curl -X GET "$API/v1/learning/courses/foundations-of-awakening/lessons/introduction" \
  -H "Authorization: Bearer $TOKEN"
```

`200 OK`

```json
{
  "id": "01a25aa7-40e5-701f-99ad-08dd4cc7cbee",
  "slug": "introduction",
  "title": "Introduction",
  "summary": "What this course is about.",
  "notes": "## Notes\n\nBreathe first.",
  "is_preview": true,
  "course": {
    "slug": "foundations-of-awakening",
    "title": "Foundations of Awakening"
  },
  "media": [
    {
      "language": "en",
      "provider": "VIMEO",
      "provider_id": "vimeo-introduction-en",
      "duration_sec": 600,
      "thumbnail": "https://img.example/introduction.jpg"
    },
    {
      "language": "tw",
      "provider": "VIMEO",
      "provider_id": "vimeo-introduction-tw",
      "duration_sec": 600,
      "thumbnail": "https://img.example/introduction.jpg"
    }
  ],
  "practices": [
    {
      "slug": "breath-awareness",
      "title": "Breath Awareness",
      "summary": "Five minutes",
      "instructions": "Sit comfortably…",
      "starts_at_sec": 300,
      "media": null
    }
  ],
  "progress": null,
  "previous_lesson": null,
  "next_lesson": "the-observer"
}
```

### Open a locked lesson

Show `detail` and offer Inner Space (section 7).

```bash
curl -X GET "$API/v1/learning/courses/foundations-of-awakening/lessons/the-observer" \
  -H "Authorization: Bearer $TOKEN"
```

`403 Forbidden`

```json
{
  "detail": "This lesson is for Inner Space members at the course's level."
}
```

### Save progress

Sign-in required. Send `completed: true` when the video ends; it stays completed afterwards. Locked lessons answer `403`.

```bash
curl -X PUT "$API/v1/learning/lessons/01a25aa7-40e5-701f-99ad-08dd4cc7cbee/progress" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"position_sec": 120, "completed": false}'
```

`200 OK`

```json
{
  "lesson_id": "01a25aa7-40e5-701f-99ad-08dd4cc7cbee",
  "position_sec": 120,
  "completed_at": null
}
```

### Continue watching

Sign-in required. Started, unfinished lessons, newest first.

```bash
curl -X GET "$API/v1/learning/me/continue" \
  -H "Authorization: Bearer $TOKEN"
```

`200 OK`

```json
[
  {
    "course": {
      "slug": "foundations-of-awakening",
      "title": "Foundations of Awakening"
    },
    "lesson": {
      "id": "01a25aa7-40e5-701f-99ad-08dd4cc7cbee",
      "slug": "introduction",
      "title": "Introduction",
      "summary": "What this course is about.",
      "position": 1,
      "is_preview": true,
      "locked": false,
      "thumbnail": "https://img.example/introduction.jpg",
      "duration_sec": 600,
      "position_sec": 120,
      "completed": false
    }
  }
]
```

## 4. Content feeds

Three sections (`channels`): the master's teachings (`MASTER`), the Foundation
(`FOUNDATION`) and Inner Space (`INNER_SPACE`). Items are teachings, articles,
updates, announcements, quotes and interviews (`type`). Some are for signed-in
people or Inner Space members only: they appear in feeds with `locked: true`.

### The app's sections

Sign-in optional.

```bash
curl -X GET "$API/v1/content/channels" \
  -H "Authorization: Bearer $TOKEN"
```

`200 OK`

```json
[
  {
    "code": "MASTER",
    "name": "Teachings",
    "description": "The master's teachings: talks, videos and writings."
  },
  {
    "code": "FOUNDATION",
    "name": "Foundation",
    "description": "News, updates and announcements from the Jan Cosmic Foundation."
  },
  {
    "code": "INNER_SPACE",
    "name": "Inner Space",
    "description": "Studies and material for Inner Space members."
  }
]
```

### Topics

Sign-in optional.

```bash
curl -X GET "$API/v1/content/tags"
```

`200 OK`

```json
[
  {
    "slug": "meditation",
    "name": "Meditation"
  }
]
```

### A feed

Sign-in optional. Newest first. Filters: `channel`, `type`, `tag`, `q` (search), `limit` (up to 50). When `next_cursor` is not null, pass it back as `cursor` for the next page.

```bash
curl -X GET "$API/v1/content/items?limit=10" \
  -H "Authorization: Bearer $TOKEN"
```

`200 OK`

```json
{
  "items": [
    {
      "id": "01a25aa7-40fe-75f2-a809-66d565a1ef0f",
      "channel": "FOUNDATION",
      "type": "ANNOUNCEMENT",
      "slug": "retreat-registration-open",
      "title": "Retreat Registration Open",
      "summary": "Places for the annual retreat are open.",
      "language": "en",
      "cover_image": null,
      "thumbnail": null,
      "duration_sec": null,
      "published_at": "2026-12-09T11:44:00.318Z",
      "tags": [],
      "link_url": "https://jancosmicfoundation.org/events/annual-retreat",
      "link_label": "Register",
      "locked": false,
      "saved": false,
      "position_sec": 0,
      "completed": false
    },
    {
      "id": "01a25aa7-40fc-768d-9531-65025ba4af23",
      "channel": "INNER_SPACE",
      "type": "TEACHING",
      "slug": "inner-space-q-and-a",
      "title": "Inner Space Q&A",
      "summary": "Questions from members.",
      "language": "en",
      "cover_image": null,
      "thumbnail": "https://img.example/inner-space-q-and-a.jpg",
      "duration_sec": 900,
      "published_at": "2026-12-09T11:24:00.316Z",
      "tags": [],
      "link_url": null,
      "link_label": null,
      "locked": true,
      "saved": false,
      "position_sec": 0,
      "completed": false
    },
    {
      "id": "01a25aa7-40f2-7341-a94a-bd5f30682253",
      "channel": "MASTER",
      "type": "TEACHING",
      "slug": "on-stillness",
      "title": "On Stillness",
      "summary": "A short talk on stillness.",
      "language": "en",
      "cover_image": null,
      "thumbnail": "https://img.example/on-stillness.jpg",
      "duration_sec": 900,
      "published_at": "2026-12-09T10:54:00.306Z",
      "tags": [
        "meditation"
      ],
      "link_url": null,
      "link_label": null,
      "locked": false,
      "saved": false,
      "position_sec": 0,
      "completed": false
    }
  ],
  "next_cursor": null
}
```

### A feed for one section and topic

```bash
curl -X GET "$API/v1/content/items?channel=MASTER&tag=meditation"
```

`200 OK`

```json
{
  "items": [
    {
      "id": "01a25aa7-40f2-7341-a94a-bd5f30682253",
      "channel": "MASTER",
      "type": "TEACHING",
      "slug": "on-stillness",
      "title": "On Stillness",
      "summary": "A short talk on stillness.",
      "language": "en",
      "cover_image": null,
      "thumbnail": "https://img.example/on-stillness.jpg",
      "duration_sec": 900,
      "published_at": "2026-12-09T10:54:00.306Z",
      "tags": [
        "meditation"
      ],
      "link_url": null,
      "link_label": null,
      "locked": false,
      "saved": false,
      "position_sec": 0,
      "completed": false
    }
  ],
  "next_cursor": null
}
```

### Open an item

Sign-in optional. Adds the `body` (Markdown), `author` and `media`. Use `link_url` and `link_label` for a button when present.

```bash
curl -X GET "$API/v1/content/channels/MASTER/items/on-stillness" \
  -H "Authorization: Bearer $TOKEN"
```

`200 OK`

```json
{
  "id": "01a25aa7-40f2-7341-a94a-bd5f30682253",
  "channel": "MASTER",
  "type": "TEACHING",
  "slug": "on-stillness",
  "title": "On Stillness",
  "summary": "A short talk on stillness.",
  "language": "en",
  "cover_image": null,
  "thumbnail": "https://img.example/on-stillness.jpg",
  "duration_sec": 900,
  "published_at": "2026-12-09T10:54:00.306Z",
  "tags": [
    "meditation"
  ],
  "link_url": null,
  "link_label": null,
  "locked": false,
  "saved": false,
  "position_sec": 0,
  "completed": false,
  "body": "Stillness is not the absence of movement…",
  "author": null,
  "media": [
    {
      "role": "PRIMARY",
      "kind": "VIDEO",
      "language": "en",
      "title": "",
      "provider": "YOUTUBE",
      "provider_id": "yt-on-stillness",
      "duration_sec": 900,
      "thumbnail": "https://img.example/on-stillness.jpg"
    }
  ]
}
```

### Open a locked item

```bash
curl -X GET "$API/v1/content/channels/INNER_SPACE/items/inner-space-q-and-a" \
  -H "Authorization: Bearer $TOKEN"
```

`403 Forbidden`

```json
{
  "detail": "Sign in or join the program to open this."
}
```

### Current announcements

Sign-in optional. Ones the person dismissed are left out.

```bash
curl -X GET "$API/v1/content/announcements" \
  -H "Authorization: Bearer $TOKEN"
```

`200 OK`

```json
[
  {
    "id": "01a25aa7-40fe-75f2-a809-66d565a1ef0f",
    "channel": "FOUNDATION",
    "type": "ANNOUNCEMENT",
    "slug": "retreat-registration-open",
    "title": "Retreat Registration Open",
    "summary": "Places for the annual retreat are open.",
    "language": "en",
    "cover_image": null,
    "thumbnail": null,
    "duration_sec": null,
    "published_at": "2026-12-09T11:44:00.318Z",
    "tags": [],
    "link_url": "https://jancosmicfoundation.org/events/annual-retreat",
    "link_label": "Register",
    "locked": false,
    "saved": false,
    "position_sec": 0,
    "completed": false
  }
]
```

### Dismiss an announcement

Sign-in required.

```bash
curl -X POST "$API/v1/content/announcements/01a25aa7-40fe-75f2-a809-66d565a1ef0f/dismiss" \
  -H "Authorization: Bearer $TOKEN"
```

`204 No Content`, no body.

### Save an item

Sign-in required. Saving twice is fine.

```bash
curl -X PUT "$API/v1/content/items/01a25aa7-40f2-7341-a94a-bd5f30682253/saved" \
  -H "Authorization: Bearer $TOKEN"
```

`204 No Content`, no body.

### Saved items

Sign-in required. Newest saved first.

```bash
curl -X GET "$API/v1/content/me/saved" \
  -H "Authorization: Bearer $TOKEN"
```

`200 OK`

```json
[
  {
    "id": "01a25aa7-40f2-7341-a94a-bd5f30682253",
    "channel": "MASTER",
    "type": "TEACHING",
    "slug": "on-stillness",
    "title": "On Stillness",
    "summary": "A short talk on stillness.",
    "language": "en",
    "cover_image": null,
    "thumbnail": "https://img.example/on-stillness.jpg",
    "duration_sec": 900,
    "published_at": "2026-12-09T10:54:00.306Z",
    "tags": [
      "meditation"
    ],
    "link_url": null,
    "link_label": null,
    "locked": false,
    "saved": true,
    "position_sec": 0,
    "completed": false
  }
]
```

### Unsave an item

Sign-in required.

```bash
curl -X DELETE "$API/v1/content/items/01a25aa7-40f2-7341-a94a-bd5f30682253/saved" \
  -H "Authorization: Bearer $TOKEN"
```

`204 No Content`, no body.

### Save watch or listen progress

Sign-in required. Same rules as lesson progress.

```bash
curl -X PUT "$API/v1/content/items/01a25aa7-40f2-7341-a94a-bd5f30682253/progress" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"position_sec": 300, "completed": false}'
```

`200 OK`

```json
{
  "content_item_id": "01a25aa7-40f2-7341-a94a-bd5f30682253",
  "position_sec": 300,
  "completed_at": null
}
```

### Continue watching

Sign-in required.

```bash
curl -X GET "$API/v1/content/me/continue" \
  -H "Authorization: Bearer $TOKEN"
```

`200 OK`

```json
[
  {
    "id": "01a25aa7-40f2-7341-a94a-bd5f30682253",
    "channel": "MASTER",
    "type": "TEACHING",
    "slug": "on-stillness",
    "title": "On Stillness",
    "summary": "A short talk on stillness.",
    "language": "en",
    "cover_image": null,
    "thumbnail": "https://img.example/on-stillness.jpg",
    "duration_sec": 900,
    "published_at": "2026-12-09T10:54:00.306Z",
    "tags": [
      "meditation"
    ],
    "link_url": null,
    "link_label": null,
    "locked": false,
    "saved": false,
    "position_sec": 300,
    "completed": false
  }
]
```

## 5. Events

### Upcoming events

Sign-in optional. `?when=past` for past ones. `?from=2027-01-01&to=2027-01-31` narrows the days the events start on (a calendar month); `?centre=accra` shows one centre's. `spots_left` is null when there is no limit; `my_rsvp` is the person's answer, or null.

`format` is `IN_PERSON`, `ONLINE` or `HYBRID`. `online_join` says whether this person may join online now, and gives the link when they may. Otherwise `reason` says why not:

| `reason` | Meaning |
|---|---|
| `NOT_ONLINE` | The event is in person only. |
| `SIGN_IN` | Sign in to get the link. |
| `RSVP` | Places are limited: answer `GOING` first. |
| `NO_LINK` | The office has not added the link yet. |
| `ENDED` | The event is over. An event with no end time can be joined for 6 hours after it starts. |
| `CANCELLED` | The event was cancelled. |

```bash
curl -X GET "$API/v1/events" \
  -H "Authorization: Bearer $TOKEN"
```

`200 OK`

```json
[
  {
    "id": "019b4e2a-6c1d-7a43-9f0e-2d5b8c7a1e30",
    "slug": "annual-retreat",
    "title": "Annual Retreat",
    "summary": "Three days of practice.",
    "cover_image": null,
    "starts_at": "2027-01-08T11:54:00.319Z",
    "ends_at": null,
    "location": "Accra",
    "address": "",
    "centre": null,
    "capacity": 200,
    "going_count": 0,
    "spots_left": 200,
    "registration_url": null,
    "status": "PUBLISHED",
    "my_rsvp": null,
    "format": "HYBRID",
    "online_join": {"available": false, "url": null, "reason": "RSVP"}
  }
]
```

### An event

Sign-in optional. `body` is Markdown. Opens by id or slug (`/v1/events/<id>` works too), and so does answering it.

```bash
curl -X GET "$API/v1/events/annual-retreat" \
  -H "Authorization: Bearer $TOKEN"
```

`200 OK`

```json
{
  "id": "019b4e2a-6c1d-7a43-9f0e-2d5b8c7a1e30",
  "slug": "annual-retreat",
  "title": "Annual Retreat",
  "summary": "Three days of practice.",
  "cover_image": null,
  "starts_at": "2027-01-08T11:54:00.319Z",
  "ends_at": null,
  "location": "Accra",
  "address": "",
  "centre": null,
  "capacity": 200,
  "going_count": 0,
  "spots_left": 200,
  "registration_url": null,
  "status": "PUBLISHED",
  "my_rsvp": null,
  "format": "HYBRID",
  "online_join": {"available": false, "url": null, "reason": "RSVP"},
  "body": ""
}
```

### Answer an event

Sign-in required. `GOING`, `INTERESTED` or `NOT_GOING`. `409` when the event is full or cancelled.

```bash
curl -X PUT "$API/v1/events/annual-retreat/rsvp" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"status": "GOING"}'
```

`200 OK`

```json
{
  "status": "GOING",
  "going_count": 1
}
```

## 6. Campaigns

### Campaigns taking donations

Sign-in optional. `raised_minor` and `gift_count` count confirmed gifts only.

```bash
curl -X GET "$API/v1/campaigns"
```

`200 OK`

```json
[
  {
    "slug": "clean-water",
    "title": "Clean Water",
    "summary": "Wells for three villages.",
    "cover_image": null,
    "type": "SPECIFIC",
    "goal_amount_minor": 6000000,
    "currency": "GHS",
    "impact_statement": "",
    "status": "ACTIVE",
    "raised_minor": 0,
    "gift_count": 0
  }
]
```

### A campaign

```bash
curl -X GET "$API/v1/campaigns/clean-water"
```

`200 OK`

```json
{
  "slug": "clean-water",
  "title": "Clean Water",
  "summary": "Wells for three villages.",
  "cover_image": null,
  "type": "SPECIFIC",
  "goal_amount_minor": 6000000,
  "currency": "GHS",
  "impact_statement": "",
  "status": "ACTIVE",
  "raised_minor": 0,
  "gift_count": 0,
  "body": ""
}
```

## 7. Payments

Cedis (`GHS`) go through Paystack (cards and Mobile Money); dollars (`USD`)
through Stripe. Prices come from the API: the app never sends a membership
amount.

**The flow:**

1. `POST /v1/payments/checkout`. You get a `reference` and a `checkout_url`
   (and for Paystack, an `access_code` for its mobile SDK).
2. Open `checkout_url` in an in-app browser, or use the Paystack SDK with
   `access_code`.
3. The provider sends the person to `return_url?reference=…`. Catch that deep
   link, close the browser, and call
   `POST /v1/payments/orders/{reference}/verify`.
4. `PAID`: done (the membership is already given; reload `/v1/me`).
   `PENDING`: Mobile Money can take a minute; check again with
   `GET /v1/payments/orders/{reference}`. `FAILED`: offer to try again.

The provider also tells the API directly, so a person who closes the app
mid-payment still gets what they paid for.

`return_url` must start with an allowed origin. For the app that will be
`jiva://payments` (so `jiva://payments/done`); tell the backend team if the
app uses another scheme.

### Inner Space prices

No sign-in. Show the price in the person's currency.

```bash
curl -X GET "$API/v1/payments/prices?program=INNER_SPACE"
```

`200 OK`

```json
[
  {
    "id": "01a25aa7-3b89-723a-9f46-10b5fb5ffd7b",
    "program": "INNER_SPACE",
    "label": "Inner Space lifetime membership",
    "currency": "GHS",
    "amount_minor": 300000,
    "duration_days": null,
    "level": "ADVANCED"
  },
  {
    "id": "01a25aa7-3b8a-7270-846e-5832d128c1df",
    "program": "INNER_SPACE",
    "label": "Inner Space lifetime membership",
    "currency": "USD",
    "amount_minor": 25000,
    "duration_days": null,
    "level": "ADVANCED"
  }
]
```

### Pay for Inner Space

Sign-in required for memberships. `422` if something is refused (with the reason), `503` if the payment provider is down or not set up.

```bash
curl -X POST "$API/v1/payments/checkout" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"purpose": "MEMBERSHIP", "program": "INNER_SPACE", "currency": "GHS", "return_url": "jiva://payments/done"}'
```

`201 Created`

```json
{
  "reference": "JIVA-415281A5C798E846",
  "purpose": "MEMBERSHIP",
  "status": "PENDING",
  "amount_minor": 300000,
  "currency": "GHS",
  "provider": "PAYSTACK",
  "program": "INNER_SPACE",
  "campaign": null,
  "paid_at": null,
  "created_at": "2026-12-09T11:54:04.026Z",
  "checkout_url": "https://checkout.paystack.com/jiva-415281a5c798e846",
  "paystack": {
    "access_code": "ac_jiva-415281a5c798e846",
    "public_key": null
  }
}
```

### An order's status

No sign-in. Shows nothing personal.

```bash
curl -X GET "$API/v1/payments/orders/JIVA-415281A5C798E846"
```

`200 OK`

```json
{
  "reference": "JIVA-415281A5C798E846",
  "purpose": "MEMBERSHIP",
  "status": "PENDING",
  "amount_minor": 300000,
  "currency": "GHS",
  "provider": "PAYSTACK",
  "program": "INNER_SPACE",
  "campaign": null,
  "paid_at": null,
  "created_at": "2026-12-09T11:54:04.026Z"
}
```

### Check the payment after returning

No sign-in. Asks the provider; when paid, confirms the order and gives the membership. Safe to call more than once.

```bash
curl -X POST "$API/v1/payments/orders/JIVA-415281A5C798E846/verify"
```

`200 OK`

```json
{
  "reference": "JIVA-415281A5C798E846",
  "purpose": "MEMBERSHIP",
  "status": "PAID",
  "amount_minor": 300000,
  "currency": "GHS",
  "provider": "PAYSTACK",
  "program": "INNER_SPACE",
  "campaign": null,
  "paid_at": "2026-12-09T11:54:04.032Z",
  "created_at": "2026-12-09T11:54:04.026Z"
}
```

### The membership is there

```bash
curl -X GET "$API/v1/me" \
  -H "Authorization: Bearer $TOKEN"
```

`200 OK`

```json
{
  "account_id": "01a25aa7-4a31-7678-8f95-ceced30f267d",
  "person": {
    "id": "01a25aa7-4a32-70e6-a6bb-4f37fd4e673a",
    "name": "Ama Mensah",
    "given_name": "Ama",
    "family_name": "Mensah",
    "country": ""
  },
  "contact_points": [
    {
      "kind": "EMAIL",
      "value": "ama@example.com",
      "is_primary": true,
      "is_verified": false,
      "can_sign_in": true
    },
    {
      "kind": "PHONE",
      "value": "+233244123456",
      "is_primary": true,
      "is_verified": true,
      "can_sign_in": true
    }
  ],
  "memberships": [
    {
      "program": "FOUNDATION",
      "status": "ACTIVE",
      "level": null,
      "started_at": "2026-12-09T11:54:03.262Z",
      "expires_at": null,
      "is_current": true
    },
    {
      "program": "INNER_SPACE",
      "status": "ACTIVE",
      "level": "ADVANCED",
      "started_at": "2026-12-09T11:54:04.038Z",
      "expires_at": null,
      "is_current": true
    }
  ],
  "roles": []
}
```

### And the locked lesson now opens

```bash
curl -X GET "$API/v1/learning/courses/foundations-of-awakening/lessons/the-observer" \
  -H "Authorization: Bearer $TOKEN"
```

`200 OK`

```json
{
  "id": "01a25aa7-40eb-7720-bf26-240d1e31a8ec",
  "slug": "the-observer",
  "title": "The Observer",
  "summary": "",
  "notes": "",
  "is_preview": false,
  "course": {
    "slug": "foundations-of-awakening",
    "title": "Foundations of Awakening"
  },
  "media": [
    {
      "language": "en",
      "provider": "VIMEO",
      "provider_id": "vimeo-the-observer-en",
      "duration_sec": 600,
      "thumbnail": "https://img.example/the-observer.jpg"
    }
  ],
  "practices": [],
  "progress": null,
  "previous_lesson": "introduction",
  "next_lesson": null
}
```

### My payments

Sign-in required.

```bash
curl -X GET "$API/v1/payments/me/orders" \
  -H "Authorization: Bearer $TOKEN"
```

`200 OK`

```json
[
  {
    "reference": "JIVA-415281A5C798E846",
    "purpose": "MEMBERSHIP",
    "status": "PAID",
    "amount_minor": 300000,
    "currency": "GHS",
    "provider": "PAYSTACK",
    "program": "INNER_SPACE",
    "campaign": null,
    "paid_at": "2026-12-09T11:54:04.032Z",
    "created_at": "2026-12-09T11:54:04.026Z"
  }
]
```

### Give to a campaign (guest)

Sign-in optional. Leave out `campaign` for general giving, or use `purpose: "OFFERING"`. `amount_minor` is required for gifts: GH₵1 to GH₵50,000 for donations, GH₵10 to GH₵100,000 for offerings, or $1 to $10,000. A guest gives an `email` for the receipt; `donor` is optional (`name`, `email`, `phone`, `is_anonymous`, `message`).

```bash
curl -X POST "$API/v1/payments/checkout" \
  -H "Content-Type: application/json" \
  -d '{"purpose": "DONATION", "campaign": "clean-water", "currency": "GHS", "amount_minor": 5000, "return_url": "jiva://payments/done", "email": "kofi@example.com", "donor": {"name": "Kofi", "message": "For the wells"}}'
```

`201 Created`

```json
{
  "reference": "JIVA-506F5A258AC907D3",
  "purpose": "DONATION",
  "status": "PENDING",
  "amount_minor": 5000,
  "currency": "GHS",
  "provider": "PAYSTACK",
  "program": null,
  "campaign": "clean-water",
  "paid_at": null,
  "created_at": "2026-12-09T11:54:04.064Z",
  "checkout_url": "https://checkout.paystack.com/jiva-506f5a258ac907d3",
  "paystack": {
    "access_code": "ac_jiva-506f5a258ac907d3",
    "public_key": null
  }
}
```

## 8. Centres

### Centres

Sign-in optional. By name, or nearest first with `?lat=5.6&lng=-0.2` (centres without a map pin come last). `service_times` are the regular weekly sittings (`weekday` 1 Monday … 7 Sunday, `time` in the centre's own clock) with when each next starts. Signing in adds `is_my_centre` (the person's primary centre), `is_following`, and the group chat links; guests get `has_group_links` only.

```bash
curl -X GET "$API/v1/centres?lat=5.6&lng=-0.2" \
  -H "Authorization: Bearer $TOKEN"
```

`200 OK`

```json
[
  {
    "id": "019b5a10-2f3e-7c41-8a9d-4e6f1b2c3d4e",
    "slug": "accra",
    "name": "Accra Centre",
    "city": "Accra",
    "address": "Osu",
    "country": "GH",
    "description": "",
    "image": null,
    "leader": {"name": "Kofi Mensah", "title": "Centre Director", "image": null},
    "member_count": 120,
    "contact_email": "accra@example.org",
    "contact_phone": "+233200000000",
    "latitude": "5.603700",
    "longitude": "-0.187000",
    "distance_km": 1.4,
    "service_times": [
      {"title": "Sunday meditation", "weekday": 7, "time": "08:00", "duration_minutes": 60,
       "next_starts_at": "2027-01-03T08:00:00Z"}
    ],
    "upcoming_events_count": 2,
    "has_group_links": true,
    "whatsapp_link": "https://chat.whatsapp.com/…",
    "telegram_link": null,
    "is_my_centre": true,
    "is_following": false
  }
]
```

### A centre

Sign-in optional. By id or slug; `?lat=&lng=` adds `distance_km`. Its events: `GET /v1/events?centre=<slug>`.

### Follow a centre

Sign-in required. `PUT` follows, `DELETE` stops; both answer `{"is_following": …}` and are safe to repeat.

```bash
curl -X PUT "$API/v1/centres/accra/follow" \
  -H "Authorization: Bearer $TOKEN"
```

## 9. Practice and the journey

The practice library is open to guests; tracking and the journey are the
signed-in person's own. Days are calendar days in the server's time zone
(UTC, Ghana's time). Ids are UUIDs.

### The practice library

Sign-in optional. `GET /v1/practice/practices` lists every published practice
in the office's order; `?category=` (`MEDITATION`, `BREATH`, `BODY`, `SLEEP`)
and `?length=` (`short` up to 10 minutes, `medium` 11–20, `long` over 20)
narrow it. `GET /v1/practice/practices/{slug}` is one practice.

```json
{
  "id": "019b6a…",
  "slug": "deep-stillness",
  "title": "Deep Stillness",
  "summary": "…",
  "instructions": "Markdown",
  "category": "MEDITATION",
  "minutes": 30,
  "length": "long",
  "audience": "PROGRAM_MEMBERS",
  "program": "INNER_SPACE",
  "min_level": "INTERMEDIATE",
  "is_free": false,
  "image": "https://…/cover.jpg",
  "guide": "Dr. Baffour Jan",
  "languages": ["en", "tw"],
  "steps": [{"title": "Settle", "detail": "", "start_seconds": 0}],
  "level": {"number": 2, "title": "Going Deeper", "course": "going-deeper", "level_id": "019b…"},
  "locked": true,
  "audio_url": null,
  "media": null
}
```

- `audience`: `PUBLIC` (free, guests too), `SIGNED_IN` (anyone signed in) or
  `PROGRAM_MEMBERS` (a current member of `program`, at `min_level` or above).
- A practice the viewer may not open is still listed, with `locked: true`
  and no `audio_url` or `media`. Never cache a practice's audio across
  sign-outs.
- `audio_url` is a link to the guided audio file (it expires after an hour
  for members-only files); `media` also names YouTube or Vimeo media.
- `level` is the journey level (Inner Space main course) the practice is
  taught in, or null.

### Practice home, today, calendar, streak, statistics, history

Sign-in required; all `GET`.

| Path | What |
|---|---|
| `/v1/practice/summary` | `streak_days`, `week` (Monday first: `date`, `minutes`, `count`, `done`), `week_total`, `week_days_done`, `weekly_goal`, `goal_percent`, `done_today`, `todays_practice` (one they can begin, changes daily), `practices` (the library). |
| `/v1/practice/today` | `date`, `minutes`, `sessions` (logs, by time), `streak_days`, `week`, `week_days_done`, `week_minutes`, `weekly_goal`, `goal_met`, `goal_percent`. |
| `/v1/practice/calendar?month=YYYY-MM` | `month`, `days` (practised days only: `date`, `minutes`, `count`), `days_practised`, `total_minutes`, `sessions`. A bad month is `422`. |
| `/v1/practice/streak` | `current`, `longest`, `total_days`, `done_today`, `last_practised`, `milestones` (7, 21, 40, 108 days: `reached`, `reached_on`, `to_go`). |
| `/v1/practice/stats?range=week\|month\|year` | `start`, `end`, `total_minutes`, `sessions`, `days`, `average_minutes`, `most_practised` (top 5: `practice_id`, `title`, `kind`, `count`, `minutes`), `time_of_day` (`early_morning` 4–7, `morning` 7–12, `afternoon` 12–17, `evening` 17–21, `night`), `peak_time_of_day`, `series` (bars: days of the week, weeks of the month, months of the year). |
| `/v1/practice/history?kind=&date=YYYY-MM-DD&page=1` | `results` (30 a page, newest first), `page`, `has_next`, `months` (`{"2026-12": {days, minutes, sessions}}` for the months on the page). |

A streak counts consecutive practised days ending today, or yesterday while
today is still open. Any log keeps the day.

### Log a session

```bash
curl -X POST "$API/v1/practice/logs" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"kind": "GUIDED", "practice_id": "019b6a…", "minutes": 15,
       "started_at": "2026-12-28T06:10:00Z", "mood": "CALM", "note": ""}'
```

`201 Created`: `{"id": "019b…", "streak_days": 4, "log": {…}}`. A log is
`{id, kind, practice_id, practice_title, practice_category, date, started_at,
created_at, minutes, mood, note}`.

- `kind`: `GUIDED` (needs `practice_id`), `TIMER` or `LOGGED` (by hand).
  `mood`: `RESTLESS`, `TIRED`, `STEADY`, `CALM`, `CLEAR` or empty. Any case
  is accepted; answers are upper case.
- Without `minutes` the practice's own length is used; a timer or hand log
  needs them (1–600). The day is `started_at`'s, else today; a start in the
  future is `422`. A locked practice is `403`.
- `PATCH /v1/practice/logs/{id}` with `mood` and/or `note` (an empty value
  clears it); `DELETE` removes it (`204`). Someone else's log is `404`.
- The note and mood are private: staff see totals only.

### The weekly goal

`GET /v1/practice/preferences` → `{"weekly_goal": 5}` (5 until set).
`PATCH` with `{"weekly_goal": 1–7}`; outside that is `422`.

### The journey

Sign-in required. The journey is built from the Inner Space **main** courses
in order: each course is one level. A level is `done` when all its lessons
are completed, `locked` when the course is above the student's membership
level (staff raise levels, e.g. after an access request), `current` for the
first other one and `open` for the rest.

- `GET /v1/journey`: `has_journey`, `reason` (`no_enrolment` without a
  current Inner Space membership, `no_curriculum` without main courses),
  `program_title`, `level_number`, `level_count`, `current_level_id`,
  `percent` (lessons done across the journey) and `levels` (`id` = the
  course id, `number`, `title`, `summary`, `state`, `percent`,
  `lessons_done`, `lessons_total`, `started_at`, `completed_at`).
- `GET /v1/journey/levels/{id}`: the level plus `description`, `course` (its
  slug: open lessons at `/v1/learning/courses/{course}/lessons/{slug}`),
  `requirements` (lessons only for now), `lessons` (course outline rows; locked
  ones without playable ids), `practices`, `next_lesson`, `primary_action`
  (`start`, `continue`, `review`, or null when locked) and, when locked,
  `unlock` (`after_level`, `after_title`, `after_level_id`, `lessons_left`,
  `min_level`). An id that is not a journey level is `404`.
- `GET /v1/journey/completed`: `results` (done levels with `days_taken` and
  `practice_days` between start and finish) and `next` (the level they are on).
- `GET /v1/journey/progress`: `enrolment` (the Inner Space membership:
  `program_title`, `status` `active`/`paused`/`expired`/`ended`,
  `enrolled_at`, `expires_at`, `level`; null without one), the current level,
  `percent`, `lessons_done`, `lessons_total`, `practice_days`, `streak_days`,
  `completed_levels`.

Staff: practices (with category, minutes, guide, languages, steps, audience,
program, min_level, cover, position) are edited at `/v1/staff/practices`;
`GET /v1/staff/people/{id}/practice` shows a person's practice totals
(`memberships.manage`), never moods or notes.

## 10. Live streams and online sessions

A live stream and an online session are both an online (or hybrid) event
from [Events](#5-events): the same id and slug open it under `/v1/live`,
`/v1/sessions` and `/v1/events`. The office sets each one up in the staff
portal: whether it streams in the app ("JCF Live") or opens an outside
meeting (Zoom, Meet, ...), who may join (`PUBLIC`, `SIGNED_IN` or the members
of a program), the host, chat and questions.

- **Nothing playable leaks.** Lists never carry a stream address, a replay
  file or a meeting link. `GET /v1/live/<id>` gives `stream.playback_url`
  only to someone who may watch, from 15 minutes before the start until the
  end, and `replay_detail.url` once the replay is ready. The meeting link,
  id and passcode come only from `POST /v1/sessions/<id>/join`.
- **No sockets.** Poll the chat (every 5 seconds) and the questions (every
  10–15 seconds) while the player is open; the cursor contract works the same
  if a socket replaces polling later.
- **States** are server-decided; show the `status` the API gives:
  `SCHEDULED`, `STARTING_SOON` (within the hour), `LIVE`, `UNAVAILABLE` (should
  be live but has no stream yet), `ENDED`, `REPLAY_PROCESSING`,
  `REPLAY_AVAILABLE`, `CANCELLED`, `RESCHEDULED`.
- **Access** comes as `access: {allowed, visibility, program, sign_in_required}`;
  a stream the viewer may not watch is still listed, with `allowed: false`.

Example responses below follow the API's schemas; ids and times will differ.

### The Live hub

Sign-in optional. What is on now, the next five streams and recent replays.
`viewer_count` only while live (and when the host shows it); `replay` only on
replays, with where this person stopped.

```bash
curl -X GET "$API/v1/live" -H "Authorization: Bearer $TOKEN"
```

`200 OK`

```json
{
  "live_now": [],
  "upcoming": [
    {
      "id": "019b6a10-1c2d-7e3f-8a9b-0c1d2e3f4a5b",
      "slug": "evening-meditation",
      "title": "Evening Meditation",
      "status": "STARTING_SOON",
      "starts_at": "2027-01-08T18:00:00Z",
      "ends_at": "2027-01-08T19:00:00Z",
      "cover_image": null,
      "category": "Meditation",
      "host_name": "Dr. Baffour Jan",
      "access": {"allowed": true, "visibility": "PUBLIC", "program": null, "sign_in_required": false},
      "viewer_count": null,
      "replay": null
    }
  ],
  "replays": [
    {
      "id": "019b5f02-...",
      "slug": "new-year-talk",
      "title": "New Year Talk",
      "status": "REPLAY_AVAILABLE",
      "...": "...",
      "replay": {"duration_sec": 3600, "chapters_count": 4, "position_sec": 610, "completed": false}
    }
  ]
}
```

`GET /v1/live/upcoming?category=Meditation` (the next 50) and
`GET /v1/live/replays?category=&page=2` (20 a page, `next_page` null at the
end) answer `{"results": [...], "categories": ["Meditation", ...], "next_page": null}`.

### The player

Sign-in optional. By id or slug. Everything the player needs; `stream` is null
outside the join window or for someone who may not watch.

```bash
curl -X GET "$API/v1/live/evening-meditation" -H "Authorization: Bearer $TOKEN"
```

`200 OK`

```json
{
  "id": "019b6a10-1c2d-7e3f-8a9b-0c1d2e3f4a5b",
  "slug": "evening-meditation",
  "title": "Evening Meditation",
  "status": "LIVE",
  "starts_at": "2027-01-08T18:00:00Z",
  "ends_at": "2027-01-08T19:00:00Z",
  "cover_image": null,
  "category": "Meditation",
  "host_name": "Dr. Baffour Jan",
  "access": {"allowed": true, "visibility": "PUBLIC", "program": null, "sign_in_required": false},
  "viewer_count": 42,
  "replay": null,
  "summary": "Thirty minutes of guided practice.",
  "body": "",
  "language": "en",
  "location": "",
  "viewer_count_visible": true,
  "joined_count": 57,
  "host": {"name": "Dr. Baffour Jan", "role": "Founder", "portrait": null},
  "stream": {"playback_url": "https://.../live.m3u8", "playback_type": "HLS", "dvr_enabled": false, "low_latency": false, "captions_url": ""},
  "replay_detail": null,
  "chat": {"enabled": true, "visible_to_guests": true, "slow_mode_seconds": 0, "max_message_length": 300, "muted": false},
  "questions": {"enabled": true, "open": true},
  "giving": {"enabled": false, "campaign": null},
  "saved": false,
  "sharing_allowed": true,
  "share_url": "https://www.jancosmicfoundation.org/live/evening-meditation",
  "rescheduled_note": "",
  "updated_at": "2027-01-08T17:40:00Z"
}
```

After the stream, `replay_detail` is `{status, url, duration_sec, thumbnail,
captions_url, available_until, chapters: [{at_sec, title}], position_sec,
completed}`; `url` plays directly (a members-only file's link stops working
after an hour, so read the player again for a new one). `giving` says whether
the office wants Give on the player; gifts during a stream are not built yet
(send people to the campaigns).

### Watching, reacting, saving

| Call | What it does |
|---|---|
| `POST /v1/live/<id>/viewers` `{"key": "<random per device>"}` | Counts this device as watching; send when playback starts and about every minute. Answers `{"viewer_count": 42}`. Sign-in optional. |
| `DELETE /v1/live/<id>/viewers?key=...` | Stopped playing. |
| `POST /v1/live/<id>/reactions` `{"kind": "APPRECIATE" \| "THANKS" \| "INSIGHT"}` | Signed in. `201 {"counts": {"APPRECIATE": 3, "THANKS": 1, "INSIGHT": 0}}`; `429` when faster than one every 3 seconds. |
| `PUT` / `DELETE /v1/live/<id>/saved` | Signed in. Save or unsave the stream (`204`). |
| `PUT /v1/live/<id>/replay-progress` `{"position_sec": 610, "completed": false}` | Signed in. Where they stopped in the replay (never past its end). |

### Chat

`GET /v1/live/<id>/chat` (sign-in optional, unless the office closed the chat
to guests: `401`) gives the latest 50 messages; `?after=<message id>` gives
the ones since (ids sort in time order). `pinned` is the message pinned by a
moderator. A message a moderator hid keeps its place with `hidden: true` and
empty `text`. `author_key` stands for the author within this stream (never
their id), so the app can hide their messages after blocking them.

```json
{
  "enabled": true,
  "results": [
    {"id": "019b6a12-...", "display_name": "Ama", "role": "PARTICIPANT", "text": "Hello from Kumasi",
     "hidden": false, "pinned": false, "mine": false, "author_key": "3f2a9c0d1e4b5a6c",
     "created_at": "2027-01-08T18:02:11Z"}
  ],
  "pinned": null
}
```

`POST /v1/live/<id>/chat` `{"text": "..."}` (signed in) answers `201` with the
message. Tags are removed; the length limit is `chat.max_message_length`.
`429` `{"code": "slow_mode", "retry_after": 4}` in slow mode (and at most one
message every 2 seconds); `403` with `code` `muted` or `chat_closed`; `400`
`duplicate` for the same text twice in a row.

`POST /v1/live/<id>/chat/<message id>/report` reports a message to the
moderators (`204`, once per person). `POST /v1/live/<id>/chat/<message id>/block`
hides that message's author from this person's chat in every stream (`204`).

### Online sessions

`GET /v1/sessions` (sign-in optional): upcoming and running sessions soonest
first, or `?when=past`; `?kind=QA|MEETING|STUDY_CIRCLE`. `platform` names
where it happens (`jcf_live` in the app, or `zoom`, `meet`, `jitsi`, `teams`,
`whereby`, `other` from the link's address) without giving the link.

```json
[
  {
    "id": "019b6b20-...",
    "slug": "questions-with-dr-jan",
    "title": "Questions with Dr. Jan",
    "kind": "QA",
    "starts_at": "2027-01-10T17:00:00Z",
    "ends_at": "2027-01-10T18:00:00Z",
    "cover_image": null,
    "in_app": false,
    "platform": {"key": "zoom", "label": "Zoom"},
    "cancelled": false,
    "ended": false,
    "questions_enabled": true,
    "questions_open": true,
    "question_count": 6,
    "rsvp": {"status": "INTERESTED", "going_count": 12, "interested_count": 4},
    "access": {"allowed": true, "visibility": "SIGNED_IN", "program": null, "sign_in_required": false},
    "join": {"opens_at": "2027-01-10T16:45:00Z", "closes_at": "2027-01-10T18:00:00Z", "allowed": false, "reason": "NOT_OPEN_YET"}
  }
]
```

`GET /v1/sessions/<id or slug>` adds `summary`, `body`, `language`, `host`,
`questions: {enabled, open, count, answered_count, top}`, `attendance:
{attended, source, can_confirm, opened_at, feedback}`, `recording: {available,
kind, locked, duration_sec}`, `live_status` (the stream's status for an in-app
session) and `rescheduled_note`.

`join.reason` when not allowed: `SIGN_IN`, `NOT_ALLOWED`, `RSVP` (limited
places: answer `GOING` first), `NOT_OPEN_YET`, `ENDED`, `CANCELLED`, `NO_LINK`.

| Call | What it does |
|---|---|
| `PUT /v1/sessions/<id>/rsvp` `{"status": "GOING" \| "INTERESTED" \| "NOT_GOING"}` | Signed in. The event's answer (the same as `PUT /v1/events/<id>/rsvp`); answers the session. `409` when over, cancelled or full. |
| `DELETE /v1/sessions/<id>/rsvp` | Clears the answer. |
| `POST /v1/sessions/<id>/join` `{"opening": true}` | `{"in_app": false, "event_id", "url", "platform", "meeting_id", "passcode"}` inside the window; `403` with `code` (a reason above) otherwise. `in_app: true` means open the player. `opening: true` notes that the app handed them over (for attendance). |
| `PUT /v1/sessions/<id>/attendance` `{"attended": true, "feedback": "HELPFUL" \| "VERY_HELPFUL" \| "HARD_TO_FOLLOW", "opened_at", "returned_at"}` | Signed in. "Did you attend?", until 14 days after the end; the host's list (`source: "HOST"`) wins. In-app sessions record attendance themselves (`source: "STREAM"`). |
| `GET /v1/sessions/<id>/recording` | `{session, kind, url, duration_sec, answered_count, chapters: [{question_id, at_sec, text, upvoted, mine}]}`. `kind: "REPLAY"` plays in the stream's player; `EXTERNAL` opens `url`. `404` before there is one, `403` for someone who may not watch. |

### Questions

Questions wait for the office's review (`PENDING`) before anyone else sees
them; then they are `APPROVED` (in the queue, `queue_position` from 1),
`ANSWERED`, or `HIDDEN` with a `hidden_reason` (`MERGED`, `NOT_REACHED`,
`OFF_TOPIC`, `OTHER`) and `hidden_note` the asker alone sees. An anonymous
question shows `author_name: ""` to other members.

| Call | What it does |
|---|---|
| `GET /v1/sessions/<id>/questions?sort=TOP \| NEW \| ANSWERED` | `{session_id, open, count, answered_count, answering_now, results}`. The one being answered now is `answering_now`, not in `results`. Your own questions show in any state. |
| `POST /v1/sessions/<id>/questions` `{"text", "topic": "MEDITATION" \| "DAILY_LIFE" \| "PATH" \| "OTHER" \| "", "is_anonymous"}` | Signed in. `201` with the question. `400` `duplicate`; `409` `closed`; `429` `too_many` with 3 still in review. |
| `GET /v1/questions/mine`, `GET /v1/questions/upvoted` | Signed in. With `session: {id, title, starts_at, kind}`. |
| `GET /v1/questions/<id>` | A question someone may see. |
| `PATCH` / `DELETE /v1/questions/<id>` | Signed in. Edit or withdraw your own while it is `PENDING` (`409 not_pending` after). |
| `PUT` / `DELETE /v1/questions/<id>/vote` | Signed in. Upvote a question in the queue (not your own), or take it back: `{"upvoted": true, "upvotes": 5}`. |

### The staff side

Staff with `events.manage` (administrators and media operations) run all of
this from the portal; every change is audited.

| Call | What it does |
|---|---|
| `/v1/staff/online-sessions` (list, get, create, edit, delete; `?event_id=`) | An online event's session settings: `kind`, `questions_enabled`, host, `visibility`, meeting id and passcode, the outside recording, `streams_in_app` with `playback_url`, `replay_id` (a video in our own storage), replay status and chapters, chat settings, `giving_enabled` and `campaign_id`. |
| `GET /v1/staff/chat-reports` | Reported messages still waiting. |
| `GET /v1/staff/events/<id>/chat?reported=true` | A stream's chat, with who wrote each message. |
| `POST /v1/staff/chat-messages/<id>/moderate` `{"action": "HIDE" \| "SHOW" \| "PIN" \| "UNPIN" \| "DISMISS_REPORTS"}` | Hiding closes its reports. |
| `GET`, `POST /v1/staff/events/<id>/mutes` `{"person_id", "until"}`, `DELETE .../mutes/<person id>` | Who may not post in a stream's chat. |
| `GET /v1/staff/events/<id>/questions?status=` | The queue, with every asker's name. |
| `POST /v1/staff/questions/<id>/decide` `{"action": "APPROVE" \| "HIDE" \| "ANSWERING_NOW" \| "ANSWERED", "hidden_reason", "hidden_note", "merged_into_id", "answer_text", "answer_at_sec"}` | Review, pin the one being answered, mark answered (with its time in the recording, which makes it a chapter). |
| `GET /v1/staff/events/<id>/attendance`, `PUT .../attendance/<person id>` `{"attended": true}` | The host's attendance list (`null` clears a mark). |

## 11. Giving

Giving in the app: causes, one-time gifts, my giving and receipts, and monthly partnerships. A cause is a campaign taking donations (the same ones as `/v1/campaigns`), with the app's extras: a category, featured, the amounts offered and what an amount does, progress notes. A gift is a payment (`purpose: DONATION`): start it here, open `checkout_url` in the in-app browser, and when the page reaches `callback_url` call `…/verify` until `status` is no longer `PENDING`. Paystack's webhook confirms it too, so closing the page early loses nothing. Only the server decides paid.

Send `return_url: "jiva://payments/return"` (the app's own link; it must be in the server's `PAYMENT_RETURN_ORIGINS`). Refusals are `422` with a `code` in the detail entry: `bad_amount`, `bad_name`, `bad_email`, `cause_closed`, `bad_plan`, `bad_day`, `already_partner`, `not_active`, `bad_months`, `no_email`, `refused`. Gifts are between GHS 10 and GHS 100,000.

| Endpoint | Sign-in | What |
|---|---|---|
| `GET /v1/giving/home` | optional | `featured`, the first `causes`, `causes_count`, `standard_amounts_minor`; signed in, `me` (this year's total, the monthly partnership). |
| `GET /v1/giving/causes?category=` | no | Open causes and the category chips that have some. |
| `GET /v1/giving/causes/{slug}` | no | One cause: `content` (Markdown), `latest_update`, `suggested_amounts_minor`, `amount_impacts`. |
| `GET /v1/giving/plans` | no | Monthly amounts offered, the days offered (any 1–28 is accepted), limits. |
| `POST /v1/giving/gifts` | optional | Start a one-time gift. Guests send `name` and `email`. |
| `POST /v1/giving/gifts/{reference}/verify` | optional | Ask the provider; the gift's `status`, receipt and the cause's progress now. |
| `GET /v1/giving/receipts/{reference}` | optional | A gift by its reference (a member's only to them). |
| `GET /v1/giving/mine/summary?year=` | yes | The year: total, by cause, recent gifts, years with gifts, partnership. |
| `GET /v1/giving/mine/history?year=&cause=` | yes | The year's gifts; `cause` is a cause id, `general` or `monthly`. Refunds are listed. |
| `GET /v1/giving/mine/gifts/{id}` | yes | One gift. |
| `POST /v1/giving/mine/summary/{year}/email` | yes | Emails the year's summary to the person's own address. |
| `GET /v1/giving/monthly` | yes | `{"monthly": … or null}`: the running partnership. |
| `POST /v1/giving/monthly` | yes | Start one: pays the first gift through checkout. |
| `POST /v1/giving/monthly/{reference}/verify` | yes | The first gift's status, the partnership and `monthly_started`. |
| `PATCH /v1/giving/monthly/{id}` | yes | Change `amount_minor`, `plan_id`, `day_of_month`, `cause_id` (`null`: where it is needed most). |
| `POST /v1/giving/monthly/{id}/pause` `{months: 1–3}`, `/resume`, `/cancel` `{reason}` | yes | Pause, resume, stop. |

Monthly gifts after the first are not charged automatically yet (`charged_automatically: false`, D-400). Receipts as PDF files are not built; the receipt number is the order reference.

### Start a gift (guest)

```bash
curl -X POST "$API/v1/giving/gifts" \
  -H "Content-Type: application/json" \
  -d '{"amount_minor": 20000, "cause_id": "019b5a10-2f3e-7c41-8a9d-4e6f1b2c3d4e", "name": "Kofi Asante", "email": "kofi@example.com", "is_anonymous": false, "return_url": "jiva://payments/return"}'
```

`201 Created`

```json
{
  "reference": "JIVA-3F9A1C2B7D4E5F60",
  "checkout_url": "https://checkout.paystack.com/jiva-3f9a1c2b7d4e5f60",
  "callback_url": "jiva://payments/return",
  "amount_minor": 20000,
  "currency": "GHS",
  "access_code": "ac_jiva-3f9a1c2b7d4e5f60",
  "monthly_id": null
}
```

### Check the gift

```bash
curl -X POST "$API/v1/giving/gifts/JIVA-3F9A1C2B7D4E5F60/verify"
```

`200 OK`

```json
{
  "reference": "JIVA-3F9A1C2B7D4E5F60",
  "status": "PAID",
  "amount_minor": 20000,
  "currency": "GHS",
  "receipt_number": "JIVA-3F9A1C2B7D4E5F60",
  "gift_id": "019b5a20-1111-7c41-8a9d-4e6f1b2c3d4e",
  "channel": "mobile_money",
  "last4": "",
  "cause": {"id": "019b5a10-2f3e-7c41-8a9d-4e6f1b2c3d4e", "title": "Aburi Retreat House", "has_goal": true, "raised_minor": 9360000, "goal_minor": 15000000, "progress_percent": 62},
  "donor_name": "Kofi Asante",
  "is_anonymous": false,
  "monthly": null,
  "monthly_started": false
}
```

### My giving this year

```bash
curl -X GET "$API/v1/giving/mine/summary?year=2026" \
  -H "Authorization: Bearer $TOKEN"
```

`200 OK`

```json
{
  "year": 2026,
  "currency": "GHS",
  "total_minor": 250000,
  "count": 2,
  "causes_count": 2,
  "by_cause": [
    {"key": "cause-019b5a10-2f3e-7c41-8a9d-4e6f1b2c3d4e", "kind": "cause", "label": "Aburi Retreat House", "amount_minor": 200000, "count": 1},
    {"key": "general", "kind": "general", "label": "Where it is needed most", "amount_minor": 50000, "count": 1}
  ],
  "is_final": false,
  "receipt_numbers": ["JIVA-3F9A1C2B7D4E5F60", "JIVA-0A1B2C3D4E5F6071"],
  "years": [2026],
  "recent": [],
  "monthly": null,
  "name": "Ama Mensah"
}
```

### Start a monthly partnership

```bash
curl -X POST "$API/v1/giving/monthly" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"plan_id": "019b5a30-2222-7c41-8a9d-4e6f1b2c3d4e", "day_of_month": 3, "return_url": "jiva://payments/return"}'
```

`201 Created`: the same as a gift, with `monthly_id`. After paying, `POST /v1/giving/monthly/{reference}/verify`:

```json
{
  "reference": "JIVA-7C1D2E3F40516273",
  "status": "PAID",
  "monthly_started": true,
  "monthly": {
    "id": "019b5a31-3333-7c41-8a9d-4e6f1b2c3d4e",
    "status": "ACTIVE",
    "amount_minor": 20000,
    "currency": "GHS",
    "plan": {"id": "019b5a30-2222-7c41-8a9d-4e6f1b2c3d4e", "name": "Partner"},
    "cause": null,
    "day_of_month": 3,
    "next_charge_date": "2027-01-03",
    "paused_until": null,
    "card": {"brand": "visa", "last4": "2290"},
    "charged_automatically": false,
    "since": "2026-12-03T09:00:00Z",
    "gifts_count": 1,
    "gifts_total_minor": 20000
  }
}
```

## 12. The shop (JCF Organic)

Anyone may browse and buy. Prices and stock are the server's: the app keeps the cart on the phone, `POST /v1/shop/quote` prices it, and `POST /v1/shop/orders` prices it again and holds the stock for 30 minutes. Send `expected_total_minor` (the total the person saw): a different total answers `409` `price_changed` with the new quote. Fresh produce is pickup only. Statuses and kinds are upper case (`DELIVERY`, `PICKUP`, `PAID`, `READY_FOR_PICKUP` …).

A guest's order answers once with `access_key`: keep it on the phone and send it as `X-Shop-Order-Key` for that order, or many as `X-Shop-Order-Keys: REF:key,REF:key` to list them. Signed in, a person sees their own orders (and guest orders made with their email) without keys.

Refusals: `{"detail": "…", "code": "…", "quote": {…}?}`, `409` for `out_of_stock`, `price_changed`, `confirmed`, `expired`, `cancelled`, `too_late`; `422` for `empty_cart`, `bad_lines`, `bad_fulfilment`, `fresh_pickup_only`, `no_delivery_zone`, `no_pickup_point`, `bad_name`, `bad_email`, `bad_phone`, `bad_address`, `bad_gps`, `refused`.

| Endpoint | Sign-in | What |
|---|---|---|
| `GET /v1/shop/home` | optional | Categories, popular products, and signed in, `buy_again`. |
| `GET /v1/shop/categories` | no | Categories that have products (`pickup_only` when all are fresh). |
| `GET /v1/shop/products?category=&q=&sort=&price=&in_stock=&deliverable=` | no | `sort`: popular, newest, price_asc, price_desc. `price`: under_30, 30_60, over_60. |
| `GET /v1/shop/products/{slug}` | no | Sizes with price and stock, photos. |
| `GET /v1/shop/checkout-options` | optional | Delivery zones (fee by region) and pickup centres, the person's own first. |
| `POST /v1/shop/quote` | no | `{lines: [{variant_id, quantity}], fulfilment, region, pickup_centre_id}`. |
| `POST /v1/shop/orders` | optional | The quote's body plus `name`, `email`, `phone`, the address (`area`, `address_line`, `landmark`, `ghanapost_gps`) and `expected_total_minor`. Signed in, name and email default to the person's. |
| `GET /v1/shop/orders` | optional | My orders (paid ones), newest first. |
| `GET /v1/shop/orders/{reference}` | key or owner | With tracking `steps` (`done`, `now`, `todo`) and, once ready, `pickup_code`. |
| `POST /v1/shop/orders/{reference}/pay` | key or owner | `{return_url}`: opens checkout for the order's total; the hold restarts. |
| `POST /v1/shop/orders/{reference}/verify` | key or owner | `state`: `PENDING`, `CONFIRMED`, `FAILED`, `EXPIRED`, `CANCELLED` or `PAID_NOT_CONFIRMED` (paid after the stock had gone: refunded by the shop). |
| `POST /v1/shop/orders/{reference}/cancel` | key or owner | Before packing only; a paid order is refunded by the shop. |

### Order the cart

```bash
curl -X POST "$API/v1/shop/orders" \
  -H "Content-Type: application/json" \
  -d '{"lines": [{"variant_id": "019b5b00-aaaa-7c41-8a9d-4e6f1b2c3d4e", "quantity": 2}], "fulfilment": "DELIVERY", "region": "Greater Accra", "area": "Osu", "address_line": "12 Oxford Street", "name": "Kofi Asante", "email": "kofi@example.com", "phone": "+233244000000", "expected_total_minor": 7500}'
```

`201 Created` (shortened)

```json
{
  "reference": "SHOP-1A2B3C4D5E",
  "status": "PENDING_PAYMENT",
  "fulfilment": "DELIVERY",
  "items": [{"title": "Wildflower honey", "variant_label": "250 g", "quantity": 2, "unit_price_minor": 2500, "line_total_minor": 5000, "product_slug": "honey", "variant_id": "019b5b00-aaaa-7c41-8a9d-4e6f1b2c3d4e", "tone": "HONEY", "is_fresh": false, "image": "https://images.example.org/h.jpg"}],
  "subtotal_minor": 5000,
  "delivery_fee_minor": 2500,
  "total_minor": 7500,
  "currency": "GHS",
  "steps": [{"key": "placed", "state": "done", "at": "2026-12-28T10:00:00Z"}, {"key": "paid", "state": "todo", "at": null}],
  "can_cancel": true,
  "expires_at": "2026-12-28T10:30:00Z",
  "hold_active": true,
  "access_key": "k3y-only-shown-once"
}
```

### Pay and check

```bash
curl -X POST "$API/v1/shop/orders/SHOP-1A2B3C4D5E/pay" \
  -H "X-Shop-Order-Key: k3y-only-shown-once" -H "Content-Type: application/json" \
  -d '{"return_url": "jiva://payments/return"}'
```

`200 OK`: `{"reference": "JIVA-…", "checkout_url": "https://checkout.paystack.com/…", "callback_url": "jiva://payments/return", "amount_minor": 7500, "currency": "GHS", "access_code": "…", "expires_at": "…"}`. Then `POST /v1/shop/orders/SHOP-1A2B3C4D5E/verify` until `state` is not `PENDING`; the receipt number is the payment's reference.

## 13. Community: groups, guidance, testimonies, volunteering

Sign-in required, except reading published testimonies. Refusals the app
shows a message for are `422` with a `code`:

```json
{"detail": [{"field": null, "message": "This group is full.", "code": "full"}]}
```

Someone else's request, testimony or shift answers `404`. Nothing here sends
a notification yet (push is planned); the app shows each status when opened.

### Groups

`GET /v1/groups?kind=STUDY&q=` lists active groups by name (`kind`: `STUDY`,
`SERVICE`, `MUSIC`, `PRAYER`, `OTHER`), each with the caller's own status.
`GET /v1/groups/mine` gives `{"groups": [...], "requests": [...]}`: groups
I belong to, and requests waiting or declined.

```bash
curl -X GET "$API/v1/groups/019b6a00-…" -H "Authorization: Bearer $TOKEN"
```

`200 OK`

```json
{
  "id": "019b6a00-…",
  "name": "Morning study",
  "description": "",
  "kind": "STUDY",
  "image": null,
  "centre": {"id": "019b5a10-…", "name": "Accra Centre"},
  "is_online": false,
  "location": "Library room",
  "meeting_weekday": 6,
  "meeting_start": "09:00",
  "meeting_end": "10:30",
  "meeting_note": "",
  "next_meeting": "2027-01-02T09:00:00Z",
  "next_meeting_end": "2027-01-02T10:30:00Z",
  "leader_name": "Kofi Mensah",
  "capacity": 12,
  "member_count": 11,
  "places_left": 1,
  "is_full": false,
  "my_status": "APPROVED",
  "my_request": {"status": "APPROVED", "message": "I'd love to", "requested_at": "2026-12-20T10:00:00Z",
                 "decided_at": "2026-12-21T08:00:00Z", "decision_note": ""},
  "watching": false,
  "member_since": "2026-12-21T08:00:00Z",
  "whatsapp_link": "https://chat.whatsapp.com/…",
  "latest_note": {"body": "Bring your books", "author_name": "Kofi Mensah", "created_at": "2026-12-22T18:00:00Z"},
  "similar": []
}
```

- `whatsapp_link`, `latest_note` and the member list are for members only;
  `similar` (up to three open groups of the same kind) is for everyone else.
- `POST /v1/groups/{id}/join` with `{"message": "…"}` (255 characters kept)
  asks to join: `201` with the group, `my_status: "PENDING"`. Codes:
  `already_member`, `already_requested`, `full`. After a decline, asking
  again makes a fresh request.
- `DELETE /v1/groups/{id}/join` withdraws a waiting request (`not_waiting`).
- `POST /v1/groups/{id}/leave` leaves (`not_member`); they may ask again.
- `PUT` / `DELETE /v1/groups/{id}/watch`: "tell me when a place opens" on a
  full group. It ends when they ask to join or a place opens.
- `GET /v1/groups/{id}/members`: `[{"first_name", "hidden", "centre",
  "is_you"}]`. Someone who switched off `show_name_in_groups` comes with
  `first_name: ""` and `hidden: true`.

### Guidance and prayer requests

Private letters to the master; only the writer and the guidance team read
them. Replies come signed as the master's (`author: "MASTER"`).

`GET /v1/guidance/options` gives the `kinds` (`GUIDANCE`, `PRAYER`), the
`categories` (`{id, name, description}`), `title_max_length` (120),
`body_max_length` (3000), `reply_days` (the reply time to promise) and
`attachments_enabled` (false).

```bash
curl -X POST "$API/v1/guidance" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"kind": "PRAYER", "category_id": "019b6b00-…", "title": "My mother",
       "body": "Please pray for her health.", "follow_up_of": null}'
```

`201 Created`

```json
{
  "id": "019b6b10-…",
  "reference": "G-2026-0001",
  "kind": "PRAYER",
  "category": "Family",
  "title": "My mother",
  "status": "SENT",
  "created_at": "2026-12-28T09:00:00Z",
  "updated_at": "2026-12-28T09:00:00Z",
  "answered_at": null,
  "unread_replies": 0,
  "last_reply_at": null,
  "category_id": "019b6b00-…",
  "with_master_at": null,
  "closed_at": null,
  "closed_by": "",
  "helpful": null,
  "follow_up_of": null,
  "follow_ups": [],
  "messages": [
    {"id": "019b6b11-…", "author": "MEMBER", "body": "Please pray for her health.",
     "created_at": "2026-12-28T09:00:00Z", "read": false, "suggested_teaching": null}
  ],
  "can_add": true,
  "can_withdraw": true,
  "can_close": false,
  "can_follow_up": false,
  "reply_days": 14
}
```

- Codes on sending: `bad_kind`, `title_required`, `title_too_long`,
  `body_required`, `body_too_long`, `too_many` (five are already waiting).
- `status`: `SENT`, `WITH_MASTER`, `ANSWERED`, `CLOSED`, `WITHDRAWN`.
  A message's `read` says the other side has read it. A reply may carry
  `suggested_teaching: {"slug", "title", "duration_minutes"}` (open it as a
  teaching by its slug).
- `GET /v1/guidance?status=open|answered|closed` gives
  `{"counts": {"open", "answered", "closed"}, "results": [...]}` (the rows
  without `messages`), most recently active first.
- `POST /v1/guidance/{id}/read` marks the replies read (`{"marked": 1}`).
- `POST /v1/guidance/{id}/messages` with `{"body"}` adds to an open request
  (`closed` once answered: ask a follow-up with `follow_up_of`).
- `POST /v1/guidance/{id}/withdraw` until a reply arrives (`not_open`).
- `POST /v1/guidance/{id}/close` with `{"helpful": true}` (optional):
  "Thank you, close", for an answered request (`not_answered`).
- `POST /v1/guidance/{id}/helpful` with `{"helpful": false}` answers "was it
  helpful" later.

### Testimonies

`GET /v1/testimonies?theme=PEACE&page=1` (sign-in optional) gives
`{"results": [...], "next_page": 2}`, newest first, 30 a page. Themes:
`PEACE`, `PRACTICE`, `FAMILY`, `GRATITUDE`, `OTHER`. `GET /v1/testimonies/{id}`
gives one.

```json
{
  "id": "019b6c00-…",
  "title": "Peace at last",
  "body": "Meditation gave me peace.",
  "theme": "PEACE",
  "author_name": "Ama O.",
  "anonymous": false,
  "centre": "Accra Centre",
  "published_at": "2026-12-28T10:00:00Z",
  "health_note": false
}
```

An anonymous testimony has `author_name: null`. Show "A personal experience,
not medical advice" when `health_note` is true.

```bash
curl -X POST "$API/v1/testimonies" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"title": "Peace at last", "body": "Meditation gave me peace every day.",
       "theme": "PEACE", "name_display": "SHORT", "website_consent": false, "consent": true}'
```

`201 Created` with the writer's view: the fields above plus `status`
(`SUBMITTED`, `IN_REVIEW`, `CHANGES_SUGGESTED`, `PUBLISHED`, `DECLINED`,
`WITHDRAWN`), `name_display`, `website_consent`, `submitted_at`,
`suggested_body` and `editor_note` (while an edit waits for them),
`decline_reason`, `can_withdraw`.

- `name_display`: `SHORT` ("Ama O."), `FULL` or `ANONYMOUS` ("A member").
  Left out, the person's `show_name_on_testimonies` switch decides (`SHORT`
  when on, `ANONYMOUS` when off). Codes: `consent_required` (send
  `consent: true`), `bad_title` (1–120 characters), `bad_body` (20–2000),
  `bad_name`.
- `GET /v1/testimonies/mine` lists mine (every status);
  `GET /v1/testimonies/mine/{id}` gives one.
- An editor may suggest a shorter version (`CHANGES_SUGGESTED`): it goes live
  only with `POST /v1/testimonies/mine/{id}/approve-edit`;
  `POST …/keep-original` sends it back to the editor (`no_suggestion` when
  there is none).
- `POST /v1/testimonies/mine/{id}/withdraw` at any time, also after
  publishing (`closed` once declined).

### Volunteering

`GET /v1/volunteer` is the home: `{"year": 2026, "year_hours": "12.5",
"next_shift": <my next sign-up or null>, "soon": [up to three opportunities
needing help in the next 30 days]}`. Hours are decimal strings.

`GET /v1/volunteer/opportunities?category=FARM` (`RETREAT`, `FARM`, `CENTRE`,
`ONLINE`); `GET /v1/volunteer/opportunities/{id}` adds its upcoming `shifts`.

```json
{
  "id": "019b6d00-…",
  "title": "Farm day",
  "description": "Help on the farm",
  "category": "FARM",
  "location": "Aburi",
  "commitment": "A morning",
  "image": null,
  "centre": {"id": "019b5a10-…", "name": "Accra Centre"},
  "needs_approval": true,
  "min_age": 16,
  "bring": ["Hat"],
  "coordinator_name": "Yaw",
  "coordinator_role": "Farm lead",
  "open_shifts": 2,
  "places_needed": 4,
  "next_shift_at": "2026-12-31T06:00:00Z",
  "offers_transport": true,
  "shifts": [
    {"id": "019b6d01-…", "starts_at": "2026-12-31T06:00:00Z", "ends_at": "2026-12-31T09:00:00Z",
     "capacity": 4, "places_left": 4, "is_full": false, "note": "", "meeting_point": "Gate",
     "transport_note": "Bus at 6", "my_signup": null}
  ]
}
```

```bash
curl -X POST "$API/v1/volunteer/opportunities/019b6d00-…/signup" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"shift_ids": ["019b6d01-…"], "needs_transport": true}'
```

`201 Created` with a list of sign-ups:

```json
[
  {
    "id": "019b6d20-…",
    "status": "PENDING",
    "needs_transport": true,
    "created_at": "2026-12-28T11:00:00Z",
    "shift": {"id": "019b6d01-…", "starts_at": "…", "ends_at": "…", "capacity": 4, "places_left": 3,
              "is_full": false, "note": "", "meeting_point": "Gate", "transport_note": "Bus at 6",
              "my_signup": null},
    "opportunity": {"id": "019b6d00-…", "title": "Farm day", "category": "FARM", "location": "Aburi",
                    "needs_approval": true, "bring": ["Hat"], "coordinator_name": "Yaw",
                    "coordinator_role": "Farm lead", "coordinator_phone": ""},
    "upcoming": true,
    "can_cancel": true,
    "hours": null
  }
]
```

- All or nothing. Codes: `no_shift`, `bad_shift`, `too_young`, `closed`
  (cancelled or started), `already`, `full`. Waiting and confirmed sign-ups
  both hold a place. `needs_approval` roles start `PENDING` until a
  coordinator confirms; the coordinator's phone shows once `CONFIRMED`.
- `GET /v1/volunteer/shifts?when=upcoming|past` lists my sign-ups;
  `GET /v1/volunteer/shifts/{id}` gives one (the id is the sign-up's).
  A shift staff called off shows `status: "CANCELLED"`.
- `POST /v1/volunteer/shifts/{id}/cancel`: "I can't come" (`not_active`,
  `started`).
- `GET /v1/volunteer/hours?year=2026` gives `{"year", "years": [2026, 2025],
  "results": [{"id", "title", "date", "hours": "2.5", "source": "SHIFT" or
  "SELF", "status": "PENDING" | "CONFIRMED", "note", "area"}]}` (declined
  entries left out). Hours from a shift are confirmed when the coordinator
  marks it done.
- `POST /v1/volunteer/hours` with `{"title", "date": "2026-12-27", "hours":
  "2.5", "note", "opportunity_id"}` logs hours by hand; they count once
  staff confirm them. Codes: `no_title`, `bad_date` (the last 90 days),
  `bad_hours` (half hours, 0.5 to 12).

### On the staff side

The staff portal decides all of this under `/v1/staff` (every change
audited): `groups` and `group-members` (Perm `groups.manage`; centre leaders
for their centre's groups), `guidance` and `guidance-categories`
(`guidance.manage`; the audit log never holds a title or a letter),
`testimonies` (`content.manage`: review, suggest, publish, decline), and
`volunteering/…` shifts, sign-ups and hours (`volunteering.manage`; centre
leaders for their centre's opportunities). See the OpenAPI spec.

## 14. Engagement: announcements, inbox, saved, search

Announcements are content items of type `ANNOUNCEMENT` (the same ones `GET /v1/content/announcements` lists for
the home and the websites), with the app's extras: a centre that narrows who sees them, a pin, and read dots.
Ids are UUIDs. Lists page by `offset` and `limit`; `next_offset` is null at the end.

### Announcements

Sign-in optional (a guest sees those for everyone, with no unread dots). `?audience=` is the app's chip:
`everyone`, `members`, `students` or `centre` (anything else lists them all); `?pinned=true` only those pinned now.
Pinned now first, then newest first. Someone sees an announcement when they may open it (its visibility and
program) and, when it names a centre, only if they currently belong to that centre.

```bash
curl "$API/v1/announcements?audience=members&limit=20" -H "Authorization: Bearer $TOKEN"
```

`200 OK`

```json
{
  "items": [
    {
      "id": "019b5a10-2f3e-7c41-8a9d-4e6f1b2c3d4e",
      "channel": "FOUNDATION",
      "slug": "retreat-dates",
      "title": "Retreat dates",
      "summary": "The retreat moves to March.",
      "body": "The retreat moves to **March**…",
      "audience": "members",
      "visibility": "SIGNED_IN",
      "program": null,
      "centre": {"id": "019b…", "slug": "accra", "name": "Accra Centre"},
      "image": "https://images.example.org/…",
      "link_url": null,
      "link_label": null,
      "pinned": true,
      "pinned_until": "2027-02-01T00:00:00Z",
      "is_read": false,
      "published_at": "2027-01-04T09:00:00Z"
    }
  ],
  "count": 1,
  "next_offset": null
}
```

`audience` is `public`, `members` or `students` (Inner Space). `summary` is the authored one, else the start of
the text. `GET /v1/announcements/{id}` answers one (404 for anything the reader may not see).
`POST /v1/announcements/{id}/read` clears one dot (`204`); `POST /v1/announcements/read-all` clears every dot the
reader can see now and answers `{"marked": 3}`. Both need sign-in.

### The inbox

Sign-in required. Newest first; `?unread=true` only unread ones.

```bash
curl "$API/v1/notifications?limit=20" -H "Authorization: Bearer $TOKEN"
```

```json
{
  "items": [
    {
      "id": "019b…",
      "title": "Retreat dates",
      "body": "The retreat moves to March.",
      "data": {"type": "announcement", "id": "019b5a10-…", "route": "/announcements/019b5a10-…"},
      "is_read": false,
      "created_at": "2027-01-04T09:00:00Z"
    }
  ],
  "count": 1,
  "next_offset": null
}
```

`data.type` is one of `announcement` (`id`), `event_reminder` (`event_id`) or `message` (no screen of its own;
open the notification's own page). Build the destination from the type and ids; don't follow `route` blindly.

| Call | What it does |
|---|---|
| `GET /v1/notifications/unread-count` | `{"unread_count": 2}` for the bell. |
| `GET /v1/notifications/{id}` | One of mine (404 otherwise). |
| `POST /v1/notifications/{id}/read` | `{"updated": 1}` (0 when it was already read). |
| `POST /v1/notifications/read-all` | `{"marked": 2, "ids": […]}`: keep the ids for Undo. |
| `POST /v1/notifications/mark-unread` `{"ids": […]}` | The Undo. Only my own; at most 500. |
| `DELETE /v1/notifications/{id}` | `204`. |

### What I want pushed

Sign-in required. `GET /v1/notifications/preferences`; `PATCH` changes only the fields sent and answers all of
them. Topics decide pushes; the inbox keeps everything.

```json
{"announcements": true, "replies": true, "reminders": true, "daily_inspiration": false, "giving": false,
 "sms_bookings": true, "email": false, "quiet_hours_enabled": true, "quiet_start": "22:00", "quiet_end": "06:00"}
```

### Register the phone for pushes

Sign-in optional: a guest's phone gets announcements for everyone; signed in, the phone gets that person's pushes
too. The token goes in the body, never in a URL. `registration_key` is the app's own random id for the install:
a new token from the same install replaces the old one.

```bash
curl -X POST "$API/v1/devices" -H "Content-Type: application/json" -H "Authorization: Bearer $TOKEN" \
  -d '{"token": "<fcm token>", "platform": "android", "registration_key": "8f1c…", "locale": "en-GH",
       "timezone": "Africa/Accra", "permission_status": "granted"}'
```

`200 {"registered": true}`. `platform` is `IOS` or `ANDROID`, any case (422 otherwise). On sign-out:
`POST /v1/devices/unregister {"registration_key": "8f1c…"}` → `204`.

Pushes are not sent from development or production until Firebase is set up; the inbox works regardless.

### Saved things

Sign-in required. Save a teaching (content item, by id), an inspiration, event, course, practice, music
track or JCF playlist (by id or slug). `PUT` saves, `DELETE` unsaves; both answer `{"kind": "event", "id": "…", "saved": true}` and are safe to
repeat. 404 for something not shown; 422 for another kind.

```bash
curl -X PUT "$API/v1/saved/event/new-year-retreat" -H "Authorization: Bearer $TOKEN"
curl "$API/v1/saved?kind=event" -H "Authorization: Bearer $TOKEN"
```

```json
{
  "counts": {"teaching": 3, "inspiration": 1, "event": 1, "course": 0, "practice": 0, "track": 0, "playlist": 0},
  "total": 5,
  "items": [
    {"kind": "event", "id": "019b…", "saved_at": "2027-01-04T09:00:00Z", "title": "New Year retreat",
     "image": null, "duration_sec": 7200, "item": null, "inspiration": null,
     "event": {"…": "as in GET /v1/events"}, "course": null, "practice": null}
  ]
}
```

Newest first; things taken down are left out. Exactly one of `item` (a feed card, never the body), `inspiration`,
`event`, `course` (`slug`, `title`, `subtitle`, `program`, `cover_image`, `locked`) or `practice` (`slug`, `title`,
`summary`, `duration_sec`, `locked`) is set, by `kind`. `counts` counts every kind whatever `?kind=` asks for. A saved `track` (`slug`, `title`, `kind`, `credit`, `duration_sec`,
`cover_image`, `locked`) carries no audio: play it from `GET /v1/music/tracks/<id>`; a `playlist` gives `slug`,
`title`, `description`.

### Remind me before an event

Sign-in required. `PUT /v1/events/{id or slug}/reminder` asks for a push about 30 minutes before it starts
(409 for a cancelled event); `DELETE` takes it back. Both answer `{"saved": false, "reminder": true}`, as does
`GET /v1/events/{id or slug}/mine` (have I saved it, asked to be reminded). `GET /v1/reminders` lists my upcoming
reminded events: `[{"event_id": "…", "starts_at": "…", "title": "…"}]`. Reminders arrive in the inbox as
`event_reminder`.

### Search

Sign-in optional. `GET /v1/search?q=stillness` (two characters or more) searches teachings and courses, practices,
upcoming events, centres and announcements, up to ten of each. `&kind=` narrows to `teachings`, `practices`,
`events`, `centres` or `announcements`; a `kind` with no `q` lists that kind (up to 30).

```json
{
  "query": "stillness",
  "total": 2,
  "results": [
    {"kind": "video", "id": "019b…", "slug": "on-stillness", "channel": "MASTER", "title": "On stillness",
     "subtitle": "", "description": "A short talk.", "thumbnail": "https://…", "duration_sec": 900,
     "date": "2026-11-02", "audience": "public", "locked": false},
    {"kind": "course", "id": "019b…", "slug": "foundations", "channel": null, "title": "Foundations",
     "subtitle": "", "description": "…", "thumbnail": null, "duration_sec": null, "date": null,
     "audience": "students", "locked": true}
  ]
}
```

`kind` is `video`, `audio`, `written`, `course`, `practice`, `event` (with `date` its start), `centre` or
`announcement`. Locked things are listed with their summary only. `GET /v1/search/popular` answers the five most
searched words of the last 60 days: `{"results": ["peace", "stillness"]}`.

### For staff

Write the announcement as a content item (`/v1/staff/content-items`, type `ANNOUNCEMENT`; its visibility and
program are the audience). Its centre and pin are `/v1/staff/announcement-settings` (`content_item_id`,
`centre_id`, `pinned`, `pinned_until`). `POST /v1/staff/announcements/{id}/send` sends it once (content.manage):
into the inbox of everyone it is for and to their phones, or, for everyone with no centre, to every phone without
inbox entries; 409 when it is not published or was already sent (clear `sent_at` in its settings to send again).
`GET /v1/staff/people/{id}/devices` lists a person's phones (people.view), without tokens.

## 15. App start-up, help and legal

### Start-up check

`GET /v1/app/bootstrap`, sent with `X-App-Version` and `X-Platform` (`ios` or
`android`), and the token if there is one. It never answers `401`: a missing,
expired or invalid token is a guest.

```json
{
  "server_time": "2026-12-28T10:00:00Z",
  "maintenance": {"enabled": false, "title": null, "message": null, "allow_offline": true, "expected_back": null},
  "version": {"minimum_supported": "1.0.0", "latest": "1.0.0", "update_required": false,
              "store_url": "https://play.google.com/store/apps/details?id=com.jcf.mobile"},
  "session": {"authenticated": true, "user_type": "member"},
  "initial_route": "/home"
}
```

`user_type`: `guest`, `contact` (signed in, no membership), `member`
(Foundation) or `student` (Inner Space). Versions and maintenance are set with
a deploy (`APP_*` settings), not from the console, so maintenance works while
the database is the problem.

### Terms and privacy policy

`GET /v1/app/legal/terms` or `/v1/app/legal/privacy` (no sign-in) → `{kind,
version, language, language_fallback, title, body (Markdown), effective_from,
updated_at}`: the newest published version in force, in the
`Accept-Language` language or else English. `404` when none is published: show
"not published yet", never text of your own. Staff publish them at
`/v1/staff/legal-documents`.

### Contacting the office

`GET /v1/support` (sign-in optional) → `{channels: {whatsapp, email, phone},
office_days: [1,2,3,4,5], office_opens: "09:00", office_closes: "17:00",
about: {centres, teachings, languages, website, story_url, social: [{name,
url}]}, centre}`; `centre` is the signed-in person's centre (`{id, name, phone,
email, whatsapp_link}`) or null. A blank channel should be hidden.

### Help centre (FAQ)

`GET /v1/support/faq?q=&category=` (no sign-in) → `{language, fallback,
results: [{id, category, question, answer}]}` in the `Accept-Language`
language, else English (`fallback: true`). Categories: `ACCOUNT`, `PAYMENTS`,
`PRACTICE`, `LEARNING`, `PROGRAMMES`, `APP`.
`POST /v1/support/faq/{id}/helpful` `{"helpful": true}` → `204`.

### Report a problem

```bash
curl -X POST "$API/v1/support/problems" -H "Content-Type: application/json" \
  -d '{"category": "BROKEN", "details": "The player froze", "include_context": true,
       "app_version": "1.0.3", "platform": "android", "os_version": "14",
       "device_model": "Pixel 7", "locale": "en", "screen": "/lessons"}'
```

`201 Created` → `{id, reference: "JCF-PR-000012", category, details, status,
created_at, reply, replied_at}`. Guests may report (limited per address).
Device details are kept only with `include_context: true`. `422` codes:
`invalid_category`, `details_required`, `details_too_long`,
`invalid_screenshot`.

- A screenshot (signed in only): `POST /v1/support/problems/screenshot`
  `{"content_type": "image/jpeg", "size_bytes": 81234}` → `{key, upload_url,
  expires_in}`; `PUT` the bytes there (no `Authorization` header) and send the
  key as `screenshot_key`.
- `GET /v1/support/problems` (signed in) lists their reports, newest first,
  with the office's `reply`. The reply is also emailed to them.

## 16. Programmes and registrations

Retreats, courses, workshops and gatherings people register for. Money is in
minor units (`*_minor`, pesewas or cents); kinds and statuses are upper case.
Refusals answer `{"code", "detail"}`; act on `code`:

| Code | Status | When |
|---|---|---|
| `full`, `rooms_sold_out` | 409 | No places, or no rooms of that type, left. |
| `too_many_people`, `invalid_options`, `invalid_tier` | 409 | More people than `max_people_per_registration`; an add-on or room type no longer offered. |
| `not_open`, `closed`, `consent_required`, `not_eligible` | 409 / 403 | Registration window; both agreements needed; a students-only programme for a non-student. |
| `expired`, `cancelled`, `confirmed`, `free` | 409 | Paying something that is gone, already paid, or free. |
| `contact_centre` | 403 | Cancelling a paid place after free cancellation ended (refunds go through the centre). |
| `invalid` | 422 | Answers to the programme's questions: `fields` (`{name: required/invalid/choice}`) and `participants` (`{"1": {"full_name": "required"}}`, by position from 0). |

### Programmes

Sign-in optional. Guests see `PUBLIC` programmes; signed-in people also see
`MEMBERS` and `STUDENTS` ones (students-only ones have `eligible: false`
unless the person is an Inner Space student). Soonest first; ended ones only
with `include_past=true`. Filters: `type` (comma-separated), `centre` (ids or
slugs), `city`, `include_online`, `online`, `from`, `to` (`YYYY-MM-DD`),
`cost` (`free`/`paid`), `eligible_only`, `featured`, `q`, `page`, `size`.
`state` is for the reader: `open`, `opening_soon`, `closed`, `full` or
`registered`. `GET /v1/programmes/facets` gives the types and cities with
counts.

```bash
curl -X GET "$API/v1/programmes?type=RETREAT&city=Accra" -H "Authorization: Bearer $TOKEN"
```

`200 OK`

```json
{"items": [{"id": "019b…", "slug": "harmattan-2027", "title": "Harmattan Retreat", "year": 2027,
  "type": "RETREAT", "audience": "MEMBERS", "summary": "", "cover_image": null,
  "centre": {"id": "019b…", "slug": "accra", "name": "Accra", "city": "Accra"},
  "is_online": false, "is_featured": true, "starts_on": "2027-01-10", "ends_on": "2027-01-12",
  "venue": "Aburi Retreat House", "location": "Aburi", "venue_address": "", "requires_payment": true,
  "currency": "GHS", "from_price_minor": 125000, "price_varies": true, "state": "open",
  "places_left": 12, "capacity": 40, "registration_opens_at": null, "registration_closes_at": null,
  "eligible": true}],
 "total": 1, "page": 1, "size": 20}
```

### A programme

`GET /v1/programmes/{slug}`: the card plus `description`, `form_schema` (the
questions: `name`, `label`, `type` text/textarea/number/email/phone/yes_no/
choice, `required`, `options`, `per_person`), `tiers` (room types:
`price_per_person_minor`, `beds_per_room`, `rooms_available`, `is_sold_out`,
`on_waitlist`), `costs` (`FLAT` or `PER_PERSON`, `is_optional` add-ons,
`age_groups`), `guidelines_text`, `cancellation_policy_text`,
`free_cancellation_until`, `session_count`, and for signed-in readers
`my_registration_reference` and `prefill` (`full_name`, `phone`, `email`,
earlier `answers`). `online_link` is only given once the reader's place is
confirmed. `GET /v1/programmes/{slug}/schedule` gives `{days: [{date,
sessions: [{start_time, end_time, title, leader, location}]}]}`.

### Quote and register

`POST /v1/programmes/{slug}/quote` and `…/register` take the same people:

```bash
curl -X POST "$API/v1/programmes/harmattan-2027/register" -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"participants": [{"full_name": "Ama Mensah", "age_group": "ADULT", "options": ["<cost id>"], "answers": {"diet": "None"}},
                        {"full_name": "Kofi Mensah", "age_group": "CHILD", "relationship": "child"}],
       "tier_id": "<tier id>", "answers": {"emergency_name": "Yaw"},
       "consent": {"guidelines": true, "cancellation_policy": true}}'
```

The quote answers `{currency, people, rooms, lines: [{kind fee/option/room,
id, label, unit_amount_minor, quantity, amount_minor, rooms}], total_minor}`;
registering charges exactly that. `201 Created`: `{requires_payment,
registration}` (the registration as below). A paid registration holds its
places and rooms for 24 hours (`expires_at`); a free one is `CONFIRMED` at
once.

Waiting for a sold-out room type: `PUT` (body `{"people": 2}`) or `DELETE`
`/v1/programmes/{slug}/tiers/{tier_id}/waitlist`.

### Paying

1. `POST /v1/registrations/{reference}/pay` (`{"channel": "card"}` optional,
   `return_url` defaults to `jiva://payments/done`) answers
   `{order_reference, checkout_url, return_url, amount_minor, currency,
   expires_at}`. Open `checkout_url`; the checkout is over when the page
   reaches `return_url`. Each call starts a new attempt.
2. Poll `GET /v1/registrations/{reference}/payment`: `state` is `pending`,
   `confirmed`, `failed`, `expired`, `cancelled` or `paid_not_confirmed` (the
   money came after the places had gone; the centre refunds it). The server
   asks the provider itself, so the app never decides "paid".
3. `POST /v1/registrations/{reference}/verify` asks the provider now and
   answers the registration (`503` if it cannot be asked).

The provider's webhook confirms too, so closing the app mid-payment loses
nothing.

### My registrations

Sign-in required. `GET /v1/registrations?when=upcoming|past` answers
`{results, counts: {upcoming, past}}`. `GET /v1/registrations/{reference}`:

```json
{"id": "019b…", "reference": "REG-2027-00001", "status": "CONFIRMED",
 "programme": {"id": "019b…", "slug": "harmattan-2027", "title": "Harmattan Retreat", "starts_on": "2027-01-10",
   "ends_on": "2027-01-12", "venue": "Aburi Retreat House", "venue_address": "", "location": "Aburi",
   "latitude": null, "longitude": null, "cover_image": null, "free_cancellation_until": null,
   "before_you_go": "Bring a shawl."},
 "quantity": 2, "amount_minor": 174000, "currency": "GHS", "tier_name": "Twin room", "expires_at": null,
 "created_at": "2026-12-28T10:00:00Z", "confirmed_at": "2026-12-28T10:05:00Z", "receipt_number": "R-2026-00001",
 "attended": false,
 "participants": [{"position": 1, "full_name": "Ama Mensah", "age_group": "ADULT", "relationship": "self",
   "code": "REG-2027-00001-1", "addons": ["Shuttle"], "checked_in_at": null}],
 "rooms": {"tier_name": "Twin room", "beds_per_room": 2, "count": 1},
 "price_lines": [{"kind": "room", "id": "019b…", "label": "Twin room", "unit_amount_minor": 75000, "quantity": 2,
   "amount_minor": 150000, "rooms": 1}],
 "payment": {"paid_at": "2026-12-28T10:05:00Z", "amount_paid_minor": 174000, "channel": "mobile_money",
   "method": "Mobile money"},
 "receipt": {"number": "R-2026-00001", "pdf_path": "registrations/REG-2027-00001/receipt.pdf"},
 "cancel_rule": "contact_centre", "online_link": ""}
```

Each participant's `code` is what their QR card shows. `POST
/v1/registrations/{reference}/cancel` cancels while `cancel_rule` is
`allowed`. `GET /v1/registrations/{reference}/receipt.pdf` is the receipt.

Staff run programmes in the console under `/v1/staff/programmes`,
`/programme-tiers`, `/programme-costs`, `/programme-sessions` (editing),
`/programme-registrations` (list, cancel, resolve a payment issue),
`/programme-participants/…/check-in` and `/programme-waitlist`.

## 17. Consultations

A signed-in member's own consultations with Dr. Baffour Jan, in person at a
centre or by video, under `/v1/me/consultations` (sign-in required). The member
asks for one of the free times; the office confirms it, or suggests another
time the member must accept (a time never changes silently). Moving or
cancelling in the app is allowed up to 24 hours before (`can_change`,
`change_deadline`); a suggestion can always be answered. Times are cut every 30
minutes from the weekly hours staff set (`/v1/staff/consultation-hours`), from
24 hours ahead to 60 days ahead. A member holds at most 3 open ones. A request
whose time passed unconfirmed, or a suggestion left unanswered past
`answer_by`, is released (`CANCELLED`, `cancel_reason: RELEASED`); a booked
time a suggestion would have moved stays booked.

Upper case throughout: `mode` `REMOTE`/`ONSITE`; `status` `REQUESTED`,
`PROPOSED` (answer needed), `SCHEDULED` (booked), `DONE`, `CANCELLED`; `topic`
`PRACTICE`, `PERSONAL`, `HEALTH`, `PATH`, `OTHER`; weekdays 1 Monday … 7
Sunday. Refusals answer `{"code", "detail"}`; act on `code`:

| Code | Status | When |
|---|---|---|
| `not_a_slot` | 422 | Not one of the free times (or inside the 24 hours). |
| `slot_taken` | 409 | Someone took that time a moment ago. |
| `too_many` | 429 | Three open consultations already. |
| `centre_required`, `centre_closed`, `remote_closed`, `bad_mode`, `bad_topic`, `note_too_long`, `bad_reason`, `same_time` | 422 | What was sent cannot be used. |
| `too_late` | 403 | Inside the 24 hours: call the office (`office_phone`). |
| `no_proposal`, `proposal_expired` | 409 | Nothing to accept, or it expired. |

The public booking form (`POST /v1/consultations`, no time, the office books a
day) is separate. A form request shows in `/v1/me/consultations` once the
office has booked its day.

### What booking offers

```bash
curl -X GET "$API/v1/me/consultations/options" -H "Authorization: Bearer $TOKEN"
```

`200 OK`

```json
{"slot_minutes": 30, "change_cutoff_hours": 24, "confirm_days": 2, "booking_horizon_days": 60,
 "time_zone": "UTC", "remote_available": true, "remote_weekdays": [1, 2, 3, 4, 5],
 "centres": [{"id": "019b…", "slug": "accra", "name": "Accra", "city": "Accra", "address": "…",
              "phone": "+233302000000", "latitude": 5.6, "longitude": -0.2, "weekdays": [6]}],
 "preferred_centre_id": "019b…", "topics": ["PRACTICE", "PERSONAL", "HEALTH", "PATH", "OTHER"],
 "contact_phone": "+233 24 ••• 3456", "office_phone": "+233…"}
```

### Free days and times

`GET /v1/me/consultations/availability?mode=ONSITE&centre=<centre id>&month=2027-01`
gives every day of the month as `FREE`, `FULL` or `CLOSED`.
`GET /v1/me/consultations/slots?mode=REMOTE&date=2027-01-12` gives the times of
one day, taken ones included. When moving one of mine, add
`&consultation=<id>` so its own time counts as free.

```json
{"month": "2027-01", "weekdays": [6], "days": [{"date": "2027-01-01", "state": "CLOSED"}, …]}
{"date": "2027-01-12", "slot_minutes": 30, "slots": [{"starts_at": "2027-01-12T09:00:00Z", "taken": false}, …]}
```

### Ask for a time

```bash
curl -X POST "$API/v1/me/consultations" -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"mode": "REMOTE", "starts_at": "2027-01-12T09:00:00Z", "topic": "PRACTICE",
       "note": "About my practice", "first_time": true}'
```

`centre_id` for `ONSITE`; `contact_phone` only when it is not the member's own;
`follow_up_of` an earlier consultation of theirs. `201 Created` with the
consultation:

```json
{"id": "019b…", "mode": "REMOTE", "status": "REQUESTED", "date": "2027-01-12",
 "starts_at": "2027-01-12T09:00:00Z", "confirmed": false, "pending_start": null, "proposal": null,
 "duration_minutes": 30, "centre": null, "location_note": "", "topic": "PRACTICE",
 "note": "About my practice", "first_time": true, "contact_phone": "+233 24 ••• 3456",
 "upcoming": true, "can_change": true, "change_deadline": "2027-01-11T09:00:00Z",
 "cancelled_by": "", "cancel_reason": "", "office_phone": "+233…",
 "join": {"opens_at": null, "closes_at": null, "allowed": false, "reason": "not_confirmed"},
 "follow_up_of": null,
 "history": [{"kind": "REQUESTED", "actor": "MEMBER", "at": "…", "starts_at": "2027-01-12T09:00:00Z"}],
 "created_at": "…"}
```

`starts_at` is the time the member holds (booked, else asked for); `confirmed`
says it is booked. While booked, a move the member asked for is
`pending_start` (the booked time stands until the office answers). A
suggestion is `proposal: {starts_at, note, answer_by}`. History kinds:
`REQUESTED`, `CONFIRMED`, `PROPOSED`, `ACCEPTED`, `CHANGE_REQUESTED`,
`RESCHEDULED`, `CHANGE_DECLINED`, `CANCELLED`, `RELEASED`, `COMPLETED`; the
actor is `MEMBER` or `OFFICE`, never a staff name. The office's notes are never
sent.

### Mine, one, and changes

- `GET /v1/me/consultations?when=upcoming|past` → `{"results": [...]}` (upcoming soonest first, past latest first, at most 50).
- `GET /v1/me/consultations/{id}` (someone else's is 404).
- `POST /v1/me/consultations/{id}/reschedule` `{"starts_at": "…"}` asks for another free time.
- `POST /v1/me/consultations/{id}/cancel` `{"reason": "CANT_MAKE|NOT_NEEDED|OTHER", "note": ""}`.
- `POST /v1/me/consultations/{id}/accept` takes the office's suggestion.

Each answers the consultation as above.

### Join a video consultation

`POST /v1/me/consultations/{id}/join` gives `{"url", "office_phone"}` from 15
minutes before the start to its end, only when booked. Otherwise `403`
`{"code": "not_allowed", "reason": "not_remote|not_confirmed|not_open_yet|ended|no_link", "office_phone"}`.
The link is never in the consultation itself.

### Staff side

In the staff console (`consultations.manage`), all audited:
`/v1/staff/consultation-hours` (weekly hours, `centre_id` empty for video;
filters `centre_id`, `video=true`), `GET /v1/staff/consultations?needs_office=true`
(times asked for and moves waiting), `POST …/{id}/confirm` (`meeting_url`,
`location_note`, `send_sms`), `POST …/{id}/propose` (`starts_at`, `note`,
`answer_by`), `POST …/{id}/decline-move`, `PATCH …/{id}` (`meeting_url`,
`location_note`, `duration_minutes`, `staff_note`), `POST …/{id}/schedule`
(a day, or a time with `starts_at`), `done`, `cancel`, `reopen`, and
`GET /v1/staff/consultation-slots?mode=&centre_id=&day=` (the app's times on a
day). The detail has the history with staff names.

## 18. My learning

Sign-in required for everything here. One place for what someone is
learning across teachings (content items) and Inner Space course lessons.
Progress itself is still saved where it was: `PUT /v1/content/items/{id}/progress`
for teachings, `PUT /v1/learning/lessons/{id}/progress` for lessons. Rows
never carry a body or a playable id: open a row with its own endpoint
(`kind: ITEM` → `/v1/content/channels/{channel}/items/{slug}`, `kind: LESSON`
→ `/v1/learning/courses/{course.slug}/lessons/{slug}`), which checks access.

### The learning hub

`?status=NOT_STARTED|IN_PROGRESS|COMPLETED` narrows `courses`;
`?kind=VIDEO|AUDIO|WRITTEN` narrows `up_next`. `resume` is the one thing to
open now (the last thing started, else the next lesson of the last course).
`in_progress` leaves out what the person may no longer open (a lapsed
membership); history still shows it, `locked`.

```bash
curl -X GET "$API/v1/me/learning" \
  -H "Authorization: Bearer $TOKEN"
```

`200 OK`

```json
{
  "summary": {"completed_lessons": 1, "completed_items": 0, "completed_courses": 0, "active_courses": 1,
              "streak_days": 1, "total_seconds": 1020},
  "resume": {
    "kind": "ITEM", "id": "019b5a20-…", "slug": "a-talk", "title": "A Talk", "summary": "About a-talk",
    "channel": "MASTER", "course": null, "media_kind": "VIDEO", "thumbnail": "https://img.example/a-talk.jpg",
    "duration_sec": 900, "position_sec": 300, "completed": false, "locked": false,
    "last_viewed_at": "2026-12-28T09:12:00Z"
  },
  "in_progress": [{"kind": "ITEM", "slug": "a-talk", "…": "…"},
                  {"kind": "LESSON", "slug": "the-breath", "channel": null,
                   "course": {"slug": "path-to-truth", "title": "Path To Truth"}, "…": "…"}],
  "courses": [
    {"id": "019b5a10-…", "slug": "path-to-truth", "title": "Path To Truth", "subtitle": "", "cover_image": null,
     "lesson_count": 3, "completed_count": 1, "status": "IN_PROGRESS", "locked": false,
     "current_lesson": {"kind": "LESSON", "slug": "the-breath", "…": "…"},
     "last_viewed_at": "2026-12-28T09:02:00Z"}
  ],
  "up_next": [{"kind": "LESSON", "slug": "the-breath", "…": "…"}, {"kind": "LESSON", "slug": "stillness", "…": "…"}],
  "recommended": [{"id": "…", "slug": "inner-light", "title": "Inner Light", "subtitle": "", "cover_image": null,
                   "lesson_count": 6, "locked": true}]
}
```

### Viewing and listening history

Newest first, a page at a time (`?offset=0&limit=30`, up to 100). The rows
are the hub's.

```bash
curl -X GET "$API/v1/me/learning/history?limit=30" \
  -H "Authorization: Bearer $TOKEN"
```

`200 OK`: `{"items": [ …rows… ], "next_offset": 30}` (`null` at the end).

### Take one out, or clear history

`DELETE /v1/me/learning/history/items/{item_id}` (a teaching) or
`DELETE /v1/me/learning/history/lessons/{lesson_id}` answer `204`;
`POST /v1/me/learning/history/clear` answers `{"hidden": 12}`. Progress and
completion are kept (courses still count them); a row comes back once it is
played again.

## 19. Music & chants

Sign-in optional; signing in adds `saved`, "Recently played" and your own
playlists (private: anyone else gets `404`). A track or teaching you may not
open is listed `locked` with `audio_url: null`; play `audio_url` directly (a
members-only file's link stops working after an hour: fetch again). Ids are
UUIDs; `kind` is `CHANT`, `SONG`, `INSTRUMENTAL` or `SLEEP`.

| Method and path | What it does |
|---|---|
| `GET /v1/music/home` | `featured` (the playlist of the week, or null), `kinds` with counts, `recent` (signed in) |
| `GET /v1/music/tracks?kind=CHANT&q=peace` | Tracks, up to 200 |
| `GET /v1/music/tracks/{id}` | Adds `words`, `meaning`, `share_url` |
| `POST /v1/music/tracks/{id}/played` | Sign-in required; feeds "Recently played": `{"track_id", "play_count"}` |
| `PUT` / `DELETE /v1/music/tracks/{id}/saved` | Save or unsave (`204`) |
| `GET /v1/music/playlists` | JCF's playlists, the playlist of the week first |
| `GET /v1/music/playlists/mine` | Your own, last changed first |
| `POST /v1/music/playlists/mine` | `{"title", "description"?}` → `201` with `items: []` |
| `GET /v1/music/playlists/{id}` | A JCF playlist or your own, with `items` |
| `PATCH` / `DELETE /v1/music/playlists/{id}` | Rename (`{"title"}`), delete; your own only |
| `PUT` / `DELETE /v1/music/playlists/{id}/saved` | Save or unsave a playlist |
| `POST /v1/music/playlists/{id}/items` | `{"kind": "TRACK" or "TEACHING", "id"}`: `201` added, `200` with `added: false` when it was there, `409` when full (500) |
| `PUT /v1/music/playlists/{id}/items/order` | `{"item_ids": [...]}`, every entry once (`409` otherwise) |
| `DELETE /v1/music/playlists/{id}/items/{item_id}` | Take an entry out; answers the playlist |

```bash
curl -X GET "$API/v1/music/playlists/019b5a40-…" \
  -H "Authorization: Bearer $TOKEN"
```

`200 OK`

```json
{
  "id": "019b5a40-…", "slug": "morning", "title": "Morning", "description": "", "cover_image": null,
  "is_curated": true, "is_mine": false, "is_featured": true, "saved": false,
  "item_count": 2, "track_count": 1, "teaching_count": 1, "chant_count": 1,
  "total_duration_sec": 780, "total_size_bytes": 3000000, "size_complete": false,
  "updated_at": "2026-12-28T08:00:00Z",
  "items": [
    {"id": "019b5a41-…", "kind": "TRACK", "position": 0, "teaching": null,
     "track": {"id": "019b5a30-…", "slug": "om-chant", "title": "Om Chant", "kind": "CHANT", "credit": "JCF Choir",
               "duration_sec": 180, "size_bytes": 3000000, "cover_image": null,
               "audio_url": "https://images.example.org/music/om-chant.mp3", "language": "", "locked": false,
               "saved": false}},
    {"id": "019b5a42-…", "kind": "TEACHING", "position": 1, "track": null,
     "teaching": {"id": "019b5a20-…", "channel": "MASTER", "slug": "a-talk", "title": "A Talk",
                  "summary": "About a-talk", "thumbnail": null, "media_kind": "AUDIO", "duration_sec": 600,
                  "locked": false, "audio_url": "https://images.example.org/content/a-talk.mp3"}}
  ]
}
```

## 20. Wallpapers and the media kit

`GET /v1/wallpapers?category=COSMIC` (sign-in optional): `categories` (every
category with a wallpaper, with counts, whatever `category` filters), `items`
and `media_kit_allowed`. Signing in, and a program's membership, show more.
Each wallpaper has `sizes` keyed `PHONE`, `TABLET`, `DESKTOP` (only those
uploaded): `{"url", "width", "height"}`.

`GET /v1/media-kit` (sign-in required): logos, photos and documents
(`kind` `LOGO`, `PHOTO`, `DOCUMENT`) with `file_url`, `thumbnail` and
`size_bytes`. For anyone with a current membership; others get `403` with
`{"detail": "The media kit is for members.", "code": "members_only"}`.

Staff edit tracks, JCF's playlists and their entries, wallpapers and the
media kit at `/v1/staff/tracks`, `/v1/staff/playlists`,
`/v1/staff/playlist-items`, `/v1/staff/wallpapers` and `/v1/staff/media-kit`
(content permission; upload files first with `/v1/staff/uploads`, folders
`music`, `wallpapers`, `media-kit`).

## 21. Not built yet

| What | Notes |
|---|---|
| Sign in with Apple | Planned (Google is built, above). |
| Password reset by emailed code | Available from allauth (see `$API/_allauth/openapi.html`), not shown here. |
| Sending pushes to phones | Devices register and the inbox works; pushes go out once Firebase is set up and an FCM push backend is written (`PUSH_BACKEND`). Event reminders also need `send_event_reminders` on a schedule. |
| Journey extras | "Notify me when a level opens", practice-day and reflection requirements, level completion records and level certificates are not built. |
| Monthly giving charges | A monthly gift is a plan started by a paid first gift; the providers have no subscriptions, so later months are not charged automatically. |
| Receipt and yearly-summary PDFs | Not built; the yearly summary can be emailed as text. |
| Giving during a live stream | The stream keeps its campaign and `giving_enabled`; the gift itself is not linked to the stream yet. |
| My activity: practice sessions, volunteering hours | Not in the activity list yet. |
| Office requests in this guide | Built but not written up here yet: asking for a consultation on the website form (`POST /v1/consultations`), joining a centre (`POST /v1/centre-requests`), asking for a higher level (`POST /v1/learning/access-requests`). See the OpenAPI spec. |
| Paying in the app through Apple or Google | Not decided yet; checkout is web-based for now. |
| Real emails and texts on development servers | Codes are only printed in the server's log there. Ask the backend team for a code while testing. Production sends emails by SMTP and texts through Arkesel. |
