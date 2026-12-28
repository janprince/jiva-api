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
- [Engagement: announcements, inbox, saved, search](#engagement-announcements-inbox-saved-search)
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

## Engagement: announcements, inbox, saved, search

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

Sign-in required. Save a teaching (content item, by id), an inspiration, event, course or practice (by id or
slug). `PUT` saves, `DELETE` unsaves; both answer `{"kind": "event", "id": "…", "saved": true}` and are safe to
repeat. 404 for something not shown; 422 for another kind.

```bash
curl -X PUT "$API/v1/saved/event/new-year-retreat" -H "Authorization: Bearer $TOKEN"
curl "$API/v1/saved?kind=event" -H "Authorization: Bearer $TOKEN"
```

```json
{
  "counts": {"teaching": 3, "inspiration": 1, "event": 1, "course": 0, "practice": 0},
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
`summary`, `duration_sec`, `locked`) is set, by `kind`. `counts` counts every kind whatever `?kind=` asks for.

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

## 9. Not built yet

| What | Notes |
|---|---|
| Sign in with Apple | Planned (Google is built, above). |
| Password reset by emailed code, changing the email | Available from allauth (see `$API/_allauth/openapi.html`), not shown here. |
| Sending pushes to phones | Devices register and the inbox works; pushes are sent once Firebase is set up. |
| Account deletion | Planned (needed for the app stores). |
| Office requests in this guide | Built but not written up here yet: asking for a consultation (`POST /v1/consultations`), joining a centre (`POST /v1/centre-requests`), asking for a higher level (`POST /v1/learning/access-requests`). See the OpenAPI spec. Prayer requests are not built. |
| Paying in the app through Apple or Google | Not decided yet; checkout is web-based for now. |
| Real emails and texts on development servers | Codes are only printed in the server's log there. Ask the backend team for a code while testing. Production sends emails by SMTP and texts through Arkesel. |
