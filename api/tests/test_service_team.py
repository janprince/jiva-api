"""The service team: units, members, the automatic journey, role guardrails."""

import pytest

from apps.people.models import Person
from apps.service.models import ServiceEntry, ServiceUnit
from apps.staff.models import RoleAssignment

from .test_staff import URL, h, staff  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db
JSON = {"content_type": "application/json"}


@pytest.fixture
def units():
    return (ServiceUnit.objects.create(name="Media", allowed_roles=["MEDIA_OPERATIONS"]),
            ServiceUnit.objects.create(name="Ushering"))


def add(client, headers, person, **fields):
    r = client.post(f"{URL}/service/members", {"person_id": str(person.id), **fields}, **JSON, **h(headers))
    assert r.status_code == 201, r.content
    return r.json()


def test_edits_write_the_journey(client, staff, units):
    admin = staff("ADMINISTRATOR", name="Esi")
    ama = Person.objects.create(given_name="Ama")
    m = add(client, admin, ama, title="Editor", type="VOLUNTEER", unit_id=str(units[0].id))
    assert m["journey"] == [] and m["unit"]["name"] == "Media"

    r = client.patch(f"{URL}/service/members/{m['id']}", {
        "type": "PART_TIME", "other_unit_ids": [str(units[1].id)], "allowance_minor": 50000,
        "allowance_currency": "ghs", "duties": "Edits video"}, **JSON, **h(admin)).json()
    (change,) = r["journey"]
    assert change["kind"] == "CHANGE" and change["recorded_by"] == "Esi"
    assert "Type: Volunteer → Part-time" in change["text"]
    assert "Units: Media → Media, Ushering" in change["text"]
    assert "Allowance: none → GHS 500.00" in change["text"]
    assert "Duties" not in change["text"]

    client.patch(f"{URL}/service/members/{m['id']}", {"duties": "Edits and films"}, **JSON, **h(admin))
    assert ServiceEntry.objects.count() == 1  # nothing watched changed

    r = client.patch(f"{URL}/service/members/{m['id']}", {"status": "INACTIVE"}, **JSON, **h(admin)).json()
    assert r["ended_on"] is not None and "Status: Active → Service ended" in r["journey"][0]["text"]

    r = client.post(f"{URL}/service/members/{m['id']}/journey", {"kind": "APPRECIATION", "occurred_on": "2026-12-01",
                                                                  "text": "Thank you"}, **JSON, **h(admin))
    assert r.status_code == 201
    r = client.post(f"{URL}/service/members/{m['id']}/journey", {"kind": "CHANGE", "occurred_on": "2026-12-01",
                                                                  "text": "x"}, **JSON, **h(admin))
    assert r.status_code == 422


def test_units_bound_the_roles_a_member_can_be_given(client, staff, units):
    admin = staff("ADMIN")
    usher = staff(None, name="Kojo")
    add(client, admin, usher["account"].person, unit_id=str(units[1].id))  # Ushering allows no roles
    body = {"person_id": str(usher["account"].person_id), "role": "SECRETARY"}
    r = client.post(f"{URL}/role-assignments", body, **JSON, **h(admin))
    assert r.status_code == 409 and "outside the portal" in r.json()["detail"]

    media = staff(None, name="Yaa")
    add(client, admin, media["account"].person, unit_id=str(units[0].id))
    ok = {"person_id": str(media["account"].person_id), "role": "MEDIA_OPERATIONS"}
    assert client.post(f"{URL}/role-assignments", ok, **JSON, **h(admin)).status_code == 201
    no = {**ok, "role": "SECRETARY"}
    assert "MEDIA_OPERATIONS" in client.post(f"{URL}/role-assignments", no, **JSON, **h(admin)).json()["detail"]


def test_concerns_are_flagged_not_fixed(client, staff, units):
    admin = staff("ADMIN")
    sec = staff("SECRETARY", name="Efua")
    m = add(client, admin, sec["account"].person, unit_id=str(units[0].id))  # Media doesn't allow SECRETARY
    assert "SECRETARY, which their service units" in m["concerns"][0]
    m = client.patch(f"{URL}/service/members/{m['id']}", {"status": "INACTIVE"}, **JSON, **h(admin)).json()
    assert any("service has ended" in c for c in m["concerns"])
    flagged = client.get(f"{URL}/service/members?concerns=true", **h(admin)).json()
    assert flagged["total"] == 1
    assert RoleAssignment.objects.filter(account=sec["account"]).exists()  # never revoked automatically


def test_only_admins_change_a_units_roles(client, staff, units):
    administrator, admin = staff("ADMINISTRATOR"), staff("ADMIN")
    url = f"{URL}/service/units/{units[1].id}"
    assert client.patch(url, {"allowed_roles": ["SECRETARY"]}, **JSON, **h(administrator)).status_code == 403
    assert client.patch(url, {"description": "Welcomes guests"}, **JSON, **h(administrator)).status_code == 200
    r = client.patch(url, {"allowed_roles": ["SECRETARY"]}, **JSON, **h(admin))
    assert r.json()["allowed_roles"] == ["SECRETARY"]
    assert client.patch(url, {"allowed_roles": ["WIZARD"]}, **JSON, **h(admin)).status_code == 422


def test_representatives(client, staff):
    admin = staff("ADMINISTRATOR")
    p = Person.objects.create(given_name="Kwame")
    r = client.post(f"{URL}/service/representatives", {"person_id": str(p.id), "country": "gb", "region": "London"},
                    **JSON, **h(admin))
    assert r.status_code == 201 and r.json()["country"] == "GB"
    assert client.post(f"{URL}/service/representatives", {"person_id": str(p.id)}, **JSON, **h(admin)).status_code == 409
    assert client.delete(f"{URL}/service/representatives/{r.json()['id']}", **h(admin)).status_code == 204


def test_service_team_is_for_office_managers(client, staff):
    for role in ("SECRETARY", "MEDIA_OPERATIONS"):
        assert client.get(f"{URL}/service/members", **h(staff(role))).status_code == 403
