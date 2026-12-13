"""What the old offices did with people every day, on /v1/staff: adding someone
in one go, fixing a phone number, Foundation members, extending a membership,
ended memberships, course progress, deleting a mistake."""

from datetime import datetime, timedelta

import pytest
from django.apps import apps
from django.utils import timezone

from apps.learning.models import LessonProgress
from apps.learning.tests.factories import make_course, make_lesson
from apps.memberships import services as memberships
from apps.memberships.models import Membership, MembershipEvent, Program
from apps.office.models import Consultation, Inquiry
from apps.people import removal
from apps.people.models import ContactPoint, Person
from apps.staff.models import AuditLog

from .test_staff import URL, centres, h, in_centre, staff  # noqa: F401  (fixtures)

pytestmark = pytest.mark.django_db
JSON = {"content_type": "application/json"}
OFFICE = Membership.Source.OFFICE
PHONE = {"kind": "PHONE", "value": "024 412 9999", "is_primary": True}


@pytest.fixture
def ama():
    return Person.objects.create(given_name="Ama", family_name="Mensah")


# --- Adding and editing ------------------------------------------------------------------


def test_a_secretary_adds_someone_in_one_go(client, staff, centres):
    r = client.post(f"{URL}/people", {
        "given_name": " Ama ", "family_name": "Mensah", "country": "gh", "contact_points": [PHONE],
        "centre_id": str(centres[0].id), "care_record": {"father_name": "Kofi Mensah"}, "foundation_member": True,
    }, **JSON, **h(staff("SECRETARY")))
    assert r.status_code == 201, r.content
    ama = r.json()
    assert (ama["name"], ama["country"], ama["care_record"]["father_name"]) == ("Ama Mensah", "GH", "Kofi Mensah")
    assert [(m["program"], m["is_current"]) for m in ama["memberships"]] == [("FOUNDATION", True)]
    assert set(AuditLog.objects.values_list("action", flat=True)) == {"person.create", "care_record.update", "membership.grant"}


def test_centre_leaders_cannot_add_members_or_care_records(client, staff, centres):
    leader = h(staff("CENTRE_LEADER", centre=centres[0]))
    for extra in ({"foundation_member": True}, {"care_record": {"religion": "x"}}):
        r = client.post(f"{URL}/people", {"given_name": "New", "centre_id": str(centres[0].id), **extra}, **JSON, **leader)
        assert r.status_code == 403
    assert not Person.objects.filter(given_name="New").exists()


@pytest.mark.parametrize("body, words", [
    ({"given_name": "  "}, "name"),
    ({"given_name": "A" * 151}, "150"),
    ({"given_name": "A", "date_of_birth": "2999-01-01"}, "future"),
    ({"given_name": "A", "contact_points": [{"kind": "EMAIL", "value": "not-an-email"}]}, "email"),
])
def test_mistakes_in_a_new_record_are_named(client, staff, body, words):
    before = Person.objects.count()
    headers = h(staff("SECRETARY"))
    r = client.post(f"{URL}/people", body, **JSON, **headers)
    assert r.status_code == 422 and words in r.content.decode()
    assert Person.objects.count() == before + 1  # only the staff member


def test_one_record_per_name_and_phone(client, staff):
    headers = h(staff("SECRETARY"))
    assert client.post(f"{URL}/people", {"given_name": "Ama", "contact_points": [PHONE]}, **JSON, **headers).status_code == 201
    again = client.post(f"{URL}/people", {"given_name": "ama", "contact_points": [PHONE]}, **JSON, **headers)
    assert again.status_code == 409
    family = client.post(f"{URL}/people", {"given_name": "Esi", "contact_points": [PHONE]}, **JSON, **headers)
    assert family.status_code == 201  # families share phones


def test_saving_a_care_record_unchanged_records_nothing(client, staff, ama):
    url, headers = f"{URL}/people/{ama.id}/care-record", h(staff("SECRETARY"))
    assert client.put(url, {}, **JSON, **headers).status_code == 200
    for _ in range(2):
        assert client.put(url, {"religion": "None"}, **JSON, **headers).json()["care_record"]["religion"] == "None"
    assert AuditLog.objects.filter(action="care_record.update").count() == 1


def test_removing_the_main_phone_makes_the_next_one_main(client, staff, ama):
    headers = h(staff("SECRETARY"))
    ama.contact_points.filter(kind="PHONE").delete()
    url = f"{URL}/people/{ama.id}/contact-points"
    for phone, main in [("0244000001", False), ("0244000002", True)]:
        assert client.post(url, {"kind": "PHONE", "value": phone, "is_primary": main}, **JSON, **headers).status_code == 201
    old = ama.contact_points.get(value="+233244000002")
    left = [c for c in client.delete(f"{url}/{old.id}", **headers).json()["contact_points"] if c["kind"] == "PHONE"]
    assert [(c["value"], c["is_primary"]) for c in left] == [("+233244000001", True)]


def test_a_phone_number_can_be_corrected(client, staff, ama):
    point = ContactPoint.objects.create(person=ama, kind="PHONE", value="+233244000001", verified_at=timezone.now())
    ContactPoint.objects.create(person=ama, kind="PHONE", value="+233244000003")
    url, headers = f"{URL}/people/{ama.id}/contact-points/{point.id}", h(staff("SECRETARY"))
    assert client.patch(url, {"label": "home"}, **JSON, **headers).json()["contact_points"][0]["is_verified"]
    fixed = client.patch(url, {"value": "0244000002"}, **JSON, **headers).json()["contact_points"][0]
    assert (fixed["value"], fixed["is_verified"], fixed["label"]) == ("+233244000002", False, "home")
    assert client.patch(url, {"value": "0244000003"}, **JSON, **headers).status_code == 409
    assert client.patch(url, {"value": "12"}, **JSON, **headers).status_code == 422


def test_what_someone_signs_in_with_cannot_be_edited(client, staff):
    member = staff(None)["account"].person
    point = member.contact_points.get(can_sign_in=True)
    url, headers = f"{URL}/people/{member.id}/contact-points/{point.id}", h(staff("SECRETARY"))
    assert client.patch(url, {"value": "other@example.com"}, **JSON, **headers).status_code == 409
    assert client.patch(url, {"value": point.value, "label": "work"}, **JSON, **headers).status_code == 200
    account = client.get(f"{URL}/people/{member.id}", **headers).json()["account"]
    assert account["signs_in_with"] in ([], ["PASSWORD"]) and account["onboarded"] is False


def test_people_are_listed_by_the_name_shown_and_found_by_any_of_it(client, staff):
    headers = h(staff("SECRETARY", name="Zed"))
    Person.objects.create(given_name="Kofi", family_name="Boateng")
    Person.objects.create(display_name="Abena Serwaa Osei")  # imported: no given name
    Person.objects.create(given_name="yaw")
    names = [p["name"] for p in client.get(f"{URL}/people", **headers).json()["items"]]
    assert names == ["Abena Serwaa Osei", "Kofi Boateng", "yaw", "Zed"]
    found = client.get(f"{URL}/people", {"q": "osei abena"}, **headers).json()["items"]
    assert [p["name"] for p in found] == ["Abena Serwaa Osei"]


# --- Memberships ----------------------------------------------------------------------------


def test_a_secretary_records_foundation_members_only(client, staff, ama, centres):
    in_centre(ama, centres[0])
    secretary, leader = h(staff("SECRETARY")), h(staff("CENTRE_LEADER", centre=centres[0]))
    base = f"{URL}/people/{ama.id}/memberships"
    assert client.post(f"{base}/FOUNDATION/grant", {}, **JSON, **leader).status_code == 403
    assert client.post(f"{base}/FOUNDATION/grant", {}, **JSON, **secretary).json()["memberships"][0]["is_current"]
    assert client.post(f"{base}/FOUNDATION/revoke", {}, **JSON, **secretary).status_code == 200
    assert client.post(f"{base}/FOUNDATION/revoke", {}, **JSON, **secretary).status_code == 409  # already ended
    for action in ("grant", "revoke"):
        assert client.post(f"{base}/INNER_SPACE/{action}", {}, **JSON, **secretary).status_code == 403


def test_months_count_from_the_current_end(client, staff, ama):
    admin, base = h(staff("ADMINISTRATOR")), f"{URL}/people/{ama.id}/memberships/INNER_SPACE"
    ends = timezone.make_aware(datetime(timezone.now().year + 1, 1, 31, 12))
    memberships.grant(ama, Program.INNER_SPACE, source=OFFICE, expires_at=ends)
    r = client.post(f"{base}/grant", {"months": 1}, **JSON, **admin).json()["memberships"][0]
    assert datetime.fromisoformat(r["expires_at"]).strftime("%d %m") in ("28 02", "29 02")

    Membership.objects.update(expires_at=timezone.now() - timedelta(days=40))  # lapsed: from today
    r = client.post(f"{base}/grant", {"months": 12}, **JSON, **admin).json()["memberships"][0]
    assert timedelta(days=364) < datetime.fromisoformat(r["expires_at"]) - timezone.now() < timedelta(days=367)

    client.post(f"{base}/grant", {}, **JSON, **admin)  # never ends now
    assert client.post(f"{base}/grant", {"months": 1}, **JSON, **admin).status_code == 409
    assert client.post(f"{base}/grant", {"expires_at": "2020-01-01T00:00:00Z"}, **JSON, **admin).status_code == 422
    assert client.post(f"{base}/grant", {"expires_at": ends.isoformat(), "months": 1}, **JSON, **admin).status_code == 422


def test_setting_the_level_they_have_changes_nothing(client, staff, ama):
    memberships.grant(ama, Program.INNER_SPACE, source=OFFICE, level="ADVANCED")
    r = client.post(f"{URL}/people/{ama.id}/memberships/INNER_SPACE/level", {"level": "ADVANCED"}, **JSON, **h(staff("ADMIN")))
    assert r.status_code == 409 and "Advanced" in r.json()["detail"]
    assert MembershipEvent.objects.count() == 1


def test_finding_levels_and_ended_memberships(client, staff):
    headers = h(staff("SECRETARY"))
    for name, level, days in (("Now", "ADVANCED", None), ("New", "BEGINNER", 5), ("Lapsed", "BEGINNER", -5)):
        memberships.grant(Person.objects.create(given_name=name), Program.INNER_SPACE, source=OFFICE, level=level,
                          expires_at=timezone.now() + timedelta(days=days) if days else None)
    revoked = Person.objects.create(given_name="Revoked")
    memberships.grant(revoked, Program.INNER_SPACE, source=OFFICE)
    memberships.revoke(revoked, Program.INNER_SPACE)

    def names(**filters):
        items = client.get(f"{URL}/people", {"program": "INNER_SPACE", **filters}, **headers).json()["items"]
        return [p["name"] for p in items]

    assert names() == ["New", "Now"]
    assert names(level="BEGINNER") == ["New"]
    assert names(ended=True) == ["Lapsed", "Revoked"]


def test_course_progress_is_for_those_who_manage_memberships(client, staff):
    account = staff(None)["account"]
    course = make_course()
    lessons = [make_lesson(course, n) for n in (1, 2, 3)]
    LessonProgress.objects.create(account=account, lesson=lessons[0], completed_at=timezone.now())
    LessonProgress.objects.create(account=account, lesson=lessons[1])
    url = f"{URL}/people/{account.person_id}/learning"
    (row,) = client.get(url, **h(staff("ADMINISTRATOR"))).json()
    assert (row["title"], row["lessons"], row["started"], row["completed"]) == (course.title, 3, 2, 1)
    assert client.get(url, **h(staff("SECRETARY"))).status_code == 403


# --- Deleting a mistake ---------------------------------------------------------------------


def test_a_record_added_by_mistake_can_be_deleted(client, staff, ama, centres):
    in_centre(ama, centres[0])
    memberships.join_foundation(ama)
    ContactPoint.objects.create(person=ama, kind="PHONE", value="+233244000001")
    Inquiry.objects.create(person=ama, subject="Sleep")
    assert client.delete(f"{URL}/people/{ama.id}", **h(staff("CENTRE_LEADER", centre=centres[0]))).status_code == 403
    assert client.delete(f"{URL}/people/{ama.id}", **h(staff("SECRETARY"))).status_code == 204
    assert not Person.objects.filter(id=ama.id).exists()
    assert AuditLog.objects.get(action="person.delete").before["given_name"] == "Ama"
    assert AuditLog.objects.filter(action="inquiry.delete").count() == 1


def test_someone_with_history_cannot_be_deleted(client, staff, ama):
    memberships.grant(ama, Program.INNER_SPACE, source=OFFICE)
    Consultation.objects.create(person=ama, status="REQUESTED")
    r = client.delete(f"{URL}/people/{ama.id}", **h(staff("ADMIN")))
    assert r.status_code == 409 and "an Inner Space membership and consultations" in r.json()["detail"]
    assert Person.objects.filter(id=ama.id).exists() and not AuditLog.objects.exists()
    member = staff(None)["account"].person
    assert removal.blockers(member) == ["a sign-in account"]


def test_the_removal_rules_name_real_tables():
    tables = {m._meta.db_table for m in apps.get_models()}
    assert removal.GOES_WITH_THEM | removal.STAYS_UNLINKED | set(removal.WORDS) <= tables
