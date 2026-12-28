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
- [Programmes and registrations](#programmes-and-registrations)
- [Consultations](#consultations)
9. [Not built yet](#9-not-built-yet)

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
sign-in email, the primary phone (E.164), profession, residence, hometown,
country (two letters, and `country_name` in English), the primary `centre` (`{id, slug, name}` or null),
`is_member` / `is_student` / `student_level`, `on_record_since`, a five-minute
`photo_url` (null without a photo), `photos_enabled`, the three privacy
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
  `HOMETOWN`, `COUNTRY`, `PHONE`, `CENTRE` (a centre's id; empty for "no
  centre yet"). `COUNTRY` takes an English name or a two-letter code and is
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
- The email (a code to the new address) and the photo are not changed here
  yet.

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

Sign-in optional. Leave out `campaign` for general giving, or use `purpose: "OFFERING"`. `amount_minor` is required for gifts: GH₵0.10 to GH₵100,000, or $0.01 to $10,000. A guest gives an `email` for the receipt; `donor` is optional (`name`, `email`, `phone`, `is_anonymous`, `message`).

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

## Programmes and registrations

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

## Consultations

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

## 9. Not built yet

| What | Notes |
|---|---|
| Sign in with Apple | Planned (Google is built, above). |
| Password reset by emailed code, changing the email | Available from allauth (see `$API/_allauth/openapi.html`), not shown here. |
| Push notifications, device registration | Planned. |
| Account deletion | Planned (needed for the app stores). |
| Office requests in this guide | Built but not written up here yet: asking for a consultation on the website form (`POST /v1/consultations`; the app's booking is under [Consultations](#consultations)), joining a centre (`POST /v1/centre-requests`), asking for a higher level (`POST /v1/learning/access-requests`). See the OpenAPI spec. Prayer requests are not built. |
| Paying in the app through Apple or Google | Not decided yet; checkout is web-based for now. |
| Real emails and texts on development servers | Codes are only printed in the server's log there. Ask the backend team for a code while testing. Production sends emails by SMTP and texts through Arkesel. |
