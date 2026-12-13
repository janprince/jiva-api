"""The staff API as the portal uses it: who may do what, and what it records."""

import pytest

from apps.community.models import Centre, CentreAffiliation
from apps.content.models import ContentItem
from apps.content.tests.factories import make_event
from apps.identity.models import Account
from apps.learning.models import LessonProgress
from apps.learning.tests.factories import make_course, make_lesson
from apps.memberships.models import Program
from apps.people.models import Person
from apps.staff.models import AuditLog, Role, RoleAssignment

from .test_signup_and_me import sign_up

pytestmark = pytest.mark.django_db
URL = "/v1/staff"
JSON = {"content_type": "application/json"}
_emails = iter(f"staff{n}@example.com" for n in range(1000, 2000))


@pytest.fixture
def staff(client, sms_outbox):
    """staff("SECRETARY") signs up a new account with that role and returns its headers."""

    def make(role: str | None, *, centre=None, name="Staff"):
        email = next(_emails)
        token = sign_up(client, sms_outbox, email=email, given_name=name)
        account = Account.objects.get(person__contact_points__value=email)
        # Tests below name staff by first name only.
        type(account.person).objects.filter(pk=account.person_id).update(family_name="")
        if role:
            RoleAssignment.objects.create(account=account, role=Role.objects.get(code=role), centre=centre)
        headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"}
        headers["account"] = account
        return headers

    return make


def h(headers):
    return {k: v for k, v in headers.items() if k != "account"}


@pytest.fixture
def centres():
    return Centre.objects.create(name="Accra", slug="accra"), Centre.objects.create(name="Kumasi", slug="kumasi")


def in_centre(person, centre):
    CentreAffiliation.objects.create(person=person, centre=centre, is_primary=True)
    return person


# --- Who gets in ----------------------------------------------------------------------


def test_staff_endpoints_need_a_token_and_a_role(client, staff):
    assert client.get(f"{URL}/me").status_code == 401
    assert client.get(f"{URL}/me", **h(staff(None))).status_code == 403
    me = client.get(f"{URL}/me", **h(staff("ADMIN", name="Esi"))).json()
    assert me["name"] == "Esi" and [a["role"] for a in me["assignments"]] == ["ADMIN"]
    assert me["permissions"]["team.manage"] is None  # everywhere


@pytest.mark.parametrize("role, allowed, refused", [
    ("SECRETARY", "/people", "/courses"),
    ("MEDIA_OPERATIONS", "/courses", "/people"),
    ("ADMINISTRATOR", "/audit", "/team"),
    ("CENTRE_LEADER", "/people", "/events"),
])
def test_each_role_reaches_only_its_own_areas(client, staff, centres, role, allowed, refused):
    headers = h(staff(role, centre=centres[0] if role == "CENTRE_LEADER" else None))
    assert client.get(f"{URL}{allowed}", **headers).status_code == 200
    assert client.get(f"{URL}{refused}", **headers).status_code == 403


def test_lookups(client, staff, centres):
    body = client.get(f"{URL}/lookups", **h(staff("SECRETARY"))).json()
    assert {p["code"] for p in body["programs"]} == {"FOUNDATION", "INNER_SPACE"}
    assert [c["name"] for c in body["centres"]] == ["Accra", "Kumasi"]


# --- People ----------------------------------------------------------------------------


def test_adding_and_finding_people(client, staff):
    headers = h(staff("SECRETARY"))
    r = client.post(f"{URL}/people", {
        "given_name": "Ama", "family_name": "Mensah", "country": "GH",
        "contact_points": [{"kind": "PHONE", "value": "024 412 9999", "is_primary": True},
                           {"kind": "EMAIL", "value": "Ama@Example.com"}],
    }, **JSON, **headers)
    assert r.status_code == 201, r.content
    ama = r.json()
    assert {(p["kind"], p["value"], p["can_sign_in"]) for p in ama["contact_points"]} == {
        ("PHONE", "+233244129999", False), ("EMAIL", "ama@example.com", False),
    }
    for q in ("Ama Mensah", "mensah", "0244129999", "ama@example"):
        found = client.get(f"{URL}/people", {"q": q}, **headers).json()
        assert [p["id"] for p in found["items"]] == [ama["id"]], q
    assert client.get(f"{URL}/people", {"has_account": False}, **headers).json()["total"] == 1


def test_bad_phone_numbers_are_a_422_naming_the_problem(client, staff):
    r = client.post(f"{URL}/people", {"given_name": "X", "contact_points": [{"kind": "PHONE", "value": "123"}]},
                    **JSON, **h(staff("SECRETARY")))
    assert r.status_code == 422 and r.json()["detail"][0]["message"]
    assert not Person.objects.filter(given_name="X").exists()  # nothing half-saved


def test_editing_a_person_is_audited(client, staff):
    headers = h(staff("SECRETARY"))
    person = Person.objects.create(given_name="Kofi")
    r = client.patch(f"{URL}/people/{person.id}", {"family_name": "Boateng"}, **JSON, **headers)
    assert r.json()["name"] == "Kofi Boateng"
    entry = AuditLog.objects.get(action="person.update")
    assert (entry.before["family_name"], entry.after["family_name"], entry.target_id) == ("", "Boateng", person.id)


def test_sign_in_details_cannot_be_removed_by_staff(client, staff):
    member = staff(None)["account"].person
    point = member.contact_points.get(can_sign_in=True)
    r = client.delete(f"{URL}/people/{member.id}/contact-points/{point.id}", **h(staff("SECRETARY")))
    assert r.status_code == 409


def test_one_primary_phone_at_a_time(client, staff):
    headers = h(staff("SECRETARY"))
    person = Person.objects.create(given_name="Yaa")
    for phone in ("0244000001", "0244000002"):
        client.post(f"{URL}/people/{person.id}/contact-points", {"kind": "PHONE", "value": phone, "is_primary": True},
                    **JSON, **headers)
    primaries = [p["value"] for p in client.get(f"{URL}/people/{person.id}", **headers).json()["contact_points"]
                 if p["is_primary"]]
    assert primaries == ["+233244000002"]
    dup = client.post(f"{URL}/people/{person.id}/contact-points", {"kind": "PHONE", "value": "0244000001"}, **JSON, **headers)
    assert dup.status_code == 409


def test_care_records_need_the_private_permission(client, staff, centres):
    person = in_centre(Person.objects.create(given_name="Abena"), centres[0])
    secretary, leader = h(staff("SECRETARY")), h(staff("CENTRE_LEADER", centre=centres[0]))
    r = client.put(f"{URL}/people/{person.id}/care-record", {"staff_notes": "Prefers calls."}, **JSON, **secretary)
    assert r.json()["care_record"]["staff_notes"] == "Prefers calls."
    assert client.get(f"{URL}/people/{person.id}", **leader).json()["care_record"] is None
    assert client.put(f"{URL}/people/{person.id}/care-record", {}, **JSON, **leader).status_code == 403


def test_centre_leaders_see_only_their_centre(client, staff, centres):
    accra, kumasi = centres
    mine = in_centre(Person.objects.create(given_name="Mine"), accra)
    theirs = in_centre(Person.objects.create(given_name="Theirs"), kumasi)
    leader = h(staff("CENTRE_LEADER", centre=accra))

    assert [p["name"] for p in client.get(f"{URL}/people", **leader).json()["items"]] == ["Mine"]
    assert client.get(f"{URL}/people/{theirs.id}", **leader).status_code == 404
    assert client.post(f"{URL}/people", {"given_name": "New"}, **JSON, **leader).status_code == 403
    r = client.post(f"{URL}/people", {"given_name": "New", "centre_id": str(accra.id)}, **JSON, **leader)
    assert r.status_code == 201

    assert client.delete(f"{URL}/people/{mine.id}/centres/{accra.id}", **leader).status_code == 200
    assert client.get(f"{URL}/people/{mine.id}", **leader).status_code == 404  # left the centre
    assert CentreAffiliation.objects.get(person=mine).left_at is not None  # kept, with a leaving date


# --- Memberships ------------------------------------------------------------------------


def test_granting_renewing_and_revoking_inner_space(client, staff):
    admin = h(staff("ADMINISTRATOR"))
    person = Person.objects.create(given_name="Kwesi")
    base = f"{URL}/people/{person.id}/memberships/INNER_SPACE"

    m = client.post(f"{base}/grant", {"level": "INTERMEDIATE", "note": "Paid at the office"}, **JSON, **admin).json()
    assert [(x["program"], x["level"], x["is_current"]) for x in m["memberships"]] == [("INNER_SPACE", "INTERMEDIATE", True)]
    renewed = client.post(f"{base}/grant", {"expires_at": "2099-01-01T00:00:00Z"}, **JSON, **admin).json()
    assert renewed["memberships"][0]["level"] == "INTERMEDIATE"  # a renewal keeps the level
    client.post(f"{base}/level", {"level": "ADVANCED"}, **JSON, **admin)
    revoked = client.post(f"{base}/revoke", {"note": "Asked to stop"}, **JSON, **admin).json()
    assert revoked["memberships"][0]["is_current"] is False

    history = client.get(f"{base}/history", **admin).json()
    assert [e["type"] for e in history] == ["GRANTED", "RENEWED", "LEVEL_CHANGED", "REVOKED"]
    assert history[0]["note"] == "Paid at the office" and history[0]["actor_name"] == "Staff"
    assert AuditLog.objects.filter(action__startswith="membership.").count() == 4


def test_membership_rules_are_enforced(client, staff):
    person = Person.objects.create(given_name="Efua")
    foundation = f"{URL}/people/{person.id}/memberships/FOUNDATION"
    assert client.post(f"{foundation}/grant", {"level": "BEGINNER"}, **JSON, **h(staff("ADMINISTRATOR"))).status_code == 409
    inner = f"{URL}/people/{person.id}/memberships/INNER_SPACE"
    assert client.post(f"{inner}/grant", {}, **JSON, **h(staff("SECRETARY"))).status_code == 403
    assert client.post(f"{URL}/people/{person.id}/memberships/NOPE/grant", {}, **JSON,
                       **h(staff("ADMINISTRATOR"))).status_code == 404


# --- Team and audit ---------------------------------------------------------------------


def test_giving_and_taking_staff_roles(client, staff, centres):
    admin = staff("ADMIN", name="Admin")
    newcomer = staff(None, name="Newcomer")["account"].person
    url = f"{URL}/role-assignments"

    r = client.post(url, {"person_id": str(newcomer.id), "role": "SECRETARY"}, **JSON, **h(admin))
    assert r.status_code == 201
    assert client.post(url, {"person_id": str(newcomer.id), "role": "SECRETARY"}, **JSON, **h(admin)).status_code == 409
    assert client.post(url, {"person_id": str(newcomer.id), "role": "CENTRE_LEADER"}, **JSON, **h(admin)).status_code == 422
    office_only = Person.objects.create(given_name="No account")
    assert client.post(url, {"person_id": str(office_only.id), "role": "SECRETARY"}, **JSON, **h(admin)).status_code == 409

    team = {m["name"]: [a["role"] for a in m["assignments"]] for m in client.get(f"{URL}/team", **h(admin)).json()}
    assert team == {"Admin": ["ADMIN"], "Newcomer": ["SECRETARY"]}

    client.delete(f"{url}/{r.json()['id']}", **h(admin))
    assert not RoleAssignment.objects.filter(account__person=newcomer).exists()
    last_admin = RoleAssignment.objects.get(role__code="ADMIN")
    assert client.delete(f"{url}/{last_admin.id}", **h(admin)).status_code == 409


def test_audit_log_is_filterable(client, staff):
    admin = h(staff("ADMINISTRATOR"))
    person = Person.objects.create(given_name="Adjoa")
    client.patch(f"{URL}/people/{person.id}", {"country": "GH"}, **JSON, **admin)
    client.post(f"{URL}/people", {"given_name": "Other"}, **JSON, **admin)
    entries = client.get(f"{URL}/audit", {"target_id": str(person.id)}, **admin).json()
    assert [e["action"] for e in entries["items"]] == ["person.update"]
    assert entries["items"][0]["actor_name"] == "Staff" and entries["items"][0]["ip"]


# --- Publishing ---------------------------------------------------------------------------


def test_creating_and_editing_a_course(client, staff):
    media = h(staff("MEDIA_OPERATIONS"))
    inner = Program.objects.get(code=Program.INNER_SPACE)
    body = {"program_id": str(inner.id), "slug": "path-to-truth", "title": "Path to Truth", "type": "MAIN"}
    r = client.post(f"{URL}/courses", body, **JSON, **media)
    assert r.status_code == 201, r.content
    course = r.json()
    assert (course["status"], course["subtitle"]) == ("DRAFT", "")

    assert client.post(f"{URL}/courses", body, **JSON, **media).status_code == 422  # slug taken
    bad = client.post(f"{URL}/courses", {**body, "slug": "other", "type": "NOVEL"}, **JSON, **media)
    assert bad.status_code == 422 and bad.json()["detail"][0]["field"] == "type"

    r = client.patch(f"{URL}/courses/{course['id']}", {"status": "PUBLISHED", "min_level": "ADVANCED"}, **JSON, **media)
    assert (r.json()["status"], r.json()["min_level"], r.json()["title"]) == ("PUBLISHED", "ADVANCED", "Path to Truth")
    assert client.get(f"{URL}/courses", {"q": "truth"}, **media).json()["total"] == 1
    assert client.delete(f"{URL}/courses/{course['id']}", **media).status_code == 409  # archive instead


def test_drafts_can_be_deleted_unless_something_depends_on_them(client, staff):
    media = h(staff("MEDIA_OPERATIONS"))
    course = make_course("drafty", status="DRAFT")
    lesson = make_lesson(course, 1, status="DRAFT")
    learner = Account.objects.create_account(Person.objects.create(given_name="L"))
    LessonProgress.objects.create(account=learner, lesson=lesson, position_sec=5)
    assert client.delete(f"{URL}/lessons/{lesson.id}", **media).status_code == 409
    empty = make_course("empty", status="DRAFT")
    assert client.delete(f"{URL}/courses/{empty.id}", **media).status_code == 204
    assert AuditLog.objects.filter(action="course.delete", target_id=empty.id).exists()


def test_publishing_content_stamps_the_time(client, staff):
    media = h(staff("MEDIA_OPERATIONS"))
    from apps.content.models import Channel
    channel = Channel.objects.get(code=Channel.FOUNDATION)
    r = client.post(f"{URL}/content-items", {"channel_id": str(channel.id), "type": "UPDATE", "slug": "news",
                                              "title": "News", "status": "PUBLISHED"}, **JSON, **media)
    assert r.status_code == 201, r.content
    assert r.json()["published_at"] is not None
    assert ContentItem.objects.get(slug="news").published_at is not None
    members_only = client.post(f"{URL}/content-items", {"channel_id": str(channel.id), "type": "UPDATE", "slug": "secret",
                                                       "title": "S", "visibility": "PROGRAM_MEMBERS"}, **JSON, **media)
    assert members_only.status_code == 422  # needs a program


def test_event_answers(client, staff, sms_outbox):
    event = make_event("retreat")
    member = staff(None, name="Guest")
    client.put("/v1/events/retreat/rsvp", {"status": "GOING"}, **JSON, **h(member))
    rows = client.get(f"{URL}/events/{event.id}/rsvps", **h(staff("MEDIA_OPERATIONS"))).json()
    assert [(r["name"], r["status"]) for r in rows] == [("Guest", "GOING")]


def test_practice_needs_instructions_to_publish(client, staff):
    editor = h(staff("MEDIA_OPERATIONS"))
    body = {"title": "Daily practice", "slug": "daily-practice", "status": "PUBLISHED"}
    r = client.post(f"{URL}/practices", body, **JSON, **editor)
    assert r.status_code == 422
    assert client.post(f"{URL}/practices", {**body, "instructions": "Start here."}, **JSON, **editor).status_code == 201
