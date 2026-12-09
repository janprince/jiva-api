"""Staff accounts as the JCF portal runs them: admin-made accounts with a
starting password that must be changed, resets, switching off, and signing
out everywhere, which stops tokens at once."""

import pytest

from apps.identity.models import Account
from apps.people.models import ContactPoint, Person
from apps.staff.models import AuditLog

from .test_staff import URL, h, staff  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db
AUTH = "/_allauth/app/v1"
JSON = {"content_type": "application/json"}
START = "Starting-pass-2026"


def login(client, email, password):
    r = client.post(f"{AUTH}/auth/login", {"email": email, "password": password}, **JSON)
    return r.json()["meta"]["access_token"] if r.status_code == 200 else None


def bearer(token):
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def create(client, admin, **overrides):
    body = {"given_name": "Abena", "family_name": "Owusu", "email": "Abena@Example.com", "role": "SECRETARY",
            "password": START} | overrides
    return client.post(f"{URL}/accounts", body, **JSON, **h(admin))


def test_a_new_staff_member_must_choose_their_own_password_first(client, staff):
    admin = staff("ADMIN")
    r = create(client, admin)
    assert r.status_code == 201, r.content
    body = r.json()
    assert (body["email"], body["roles"], body["must_change_password"]) == ("abena@example.com", ["SECRETARY"], True)

    token = login(client, "abena@example.com", START)
    assert token
    # Everything but /staff/me waits for the new password.
    refused = client.get(f"{URL}/people", **bearer(token))
    assert refused.status_code == 403 and refused.json()["code"] == "password_change_required"
    assert client.get(f"{URL}/me", **bearer(token)).json()["must_change_password"] is True
    assert client.get("/v1/me", **bearer(token)).json()["must_change_password"] is True

    r = client.post(f"{AUTH}/account/password/change", {"current_password": START, "new_password": "My-own-pass-99"},
                    **JSON, **bearer(token))
    assert r.status_code in (200, 401), r.content  # allauth rotates the session: sign in again
    token = login(client, "abena@example.com", "My-own-pass-99")
    assert client.get(f"{URL}/people", **bearer(token)).status_code == 200
    assert not Account.objects.get(pk=body["account_id"]).must_change_password


def test_creating_reuses_an_imported_person_and_refuses_a_taken_email(client, staff):
    admin = staff("ADMIN")
    person = Person.objects.create(display_name="A. Owusu", legacy_id="jcf:9")
    ContactPoint.objects.create(person=person, kind="EMAIL", value="abena@example.com")
    assert create(client, admin).json()["person_id"] == str(person.id)
    assert create(client, admin).status_code == 409


def test_weak_starting_passwords_and_centre_rules_are_refused(client, staff):
    admin = staff("ADMIN")
    assert create(client, admin, password="12345678").status_code == 422
    assert create(client, admin, role="CENTRE_LEADER").status_code == 422
    assert not Account.objects.filter(emailaddress__email="abena@example.com").exists()


def test_only_the_team_permission_creates_accounts(client, staff):
    assert create(client, staff("ADMINISTRATOR")).status_code == 403


def test_reset_signs_them_out_and_forces_a_new_password(client, staff):
    admin = staff("ADMIN")
    account_id = create(client, admin).json()["account_id"]
    token = login(client, "abena@example.com", START)
    assert client.get("/v1/me", **bearer(token)).status_code == 200

    r = client.post(f"{URL}/accounts/{account_id}/password", {"password": "Another-start-7"}, **JSON, **h(admin))
    assert r.status_code == 200 and r.json()["must_change_password"]
    assert client.get("/v1/me", **bearer(token)).status_code == 401  # the old token stops at once
    assert login(client, "abena@example.com", START) is None
    assert login(client, "abena@example.com", "Another-start-7")


def test_deactivate_stops_tokens_and_sign_in_until_activated(client, staff):
    admin = staff("ADMIN")
    account_id = create(client, admin).json()["account_id"]
    token = login(client, "abena@example.com", START)

    assert client.post(f"{URL}/accounts/{account_id}/deactivate", **h(admin)).json()["is_active"] is False
    assert client.get("/v1/me", **bearer(token)).status_code == 401
    assert login(client, "abena@example.com", START) is None

    assert client.post(f"{URL}/accounts/{account_id}/activate", **h(admin)).json()["is_active"] is True
    assert login(client, "abena@example.com", START)


def test_sign_out_everywhere_and_role_changes_end_sessions(client, staff):
    admin = staff("ADMIN")
    account_id = create(client, admin).json()["account_id"]
    token = login(client, "abena@example.com", START)
    assert client.post(f"{URL}/accounts/{account_id}/sign-out", **h(admin)).status_code == 200
    assert client.get("/v1/me", **bearer(token)).status_code == 401

    token = login(client, "abena@example.com", START)
    person_id = Account.objects.get(pk=account_id).person_id
    r = client.post(f"{URL}/role-assignments", {"person_id": str(person_id), "role": "MEDIA_OPERATIONS"},
                    **JSON, **h(admin))
    assert r.status_code == 201
    assert client.get("/v1/me", **bearer(token)).status_code == 401


def test_changing_a_staff_email(client, staff):
    admin = staff("ADMIN")
    account_id = create(client, admin).json()["account_id"]
    r = client.put(f"{URL}/accounts/{account_id}/email", {"email": "abena.owusu@example.com"}, **JSON, **h(admin))
    assert r.status_code == 200 and r.json()["email"] == "abena.owusu@example.com"
    assert login(client, "abena@example.com", START) is None
    assert login(client, "abena.owusu@example.com", START)
    taken = staff("SECRETARY")["account"].emailaddress_set.get().email
    assert client.put(f"{URL}/accounts/{account_id}/email", {"email": taken}, **JSON, **h(admin)).status_code == 409


def test_nobody_changes_their_own_account_or_an_admin_here(client, staff):
    admin = staff("ADMIN")
    other_admin = staff("ADMIN")
    for target in (admin["account"], other_admin["account"]):
        r = client.post(f"{URL}/accounts/{target.pk}/deactivate", **h(admin))
        assert r.status_code == 409
    assert Account.objects.get(pk=other_admin["account"].pk).is_active


def test_account_changes_are_audited_without_passwords(client, staff):
    admin = staff("ADMIN")
    account_id = create(client, admin).json()["account_id"]
    client.post(f"{URL}/accounts/{account_id}/password", {"password": "Another-start-7"}, **JSON, **h(admin))
    client.post(f"{URL}/accounts/{account_id}/deactivate", **h(admin))
    actions = list(AuditLog.objects.filter(target_id=account_id).order_by("created_at").values_list("action", flat=True))
    assert actions == ["account.create", "account.password_reset", "account.deactivate"]
    for entry in AuditLog.objects.all():
        assert "password" not in (entry.before or {}) and "password" not in (entry.after or {})
    team = client.get(f"{URL}/team", **h(admin)).json()
    abena = next(m for m in team if m["account_id"] == account_id)
    assert abena["email"] == "abena@example.com" and abena["must_change_password"] and not abena["is_active"]
