"""A person's own profile: the privacy switches change at once; everything
else is a request the office decides field by field."""

import pytest

from apps.community.models import CentreAffiliation
from apps.identity.models import Account
from apps.people.models import ContactPoint, ProfileChange
from apps.staff.models import AuditLog

from .test_signup_and_me import sign_up
from .test_staff import URL as STAFF, centres, h, in_centre, staff  # noqa: F401  (fixtures)

pytestmark = pytest.mark.django_db
JSON = {"content_type": "application/json"}
ME = "/v1/me"


@pytest.fixture
def ama(client, sms_outbox):
    token = sign_up(client, sms_outbox, email="ama@example.com", given_name="Ama", family_name="Mensah")
    person = Account.objects.get(person__contact_points__value="ama@example.com").person
    return person, {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def test_the_profile_shows_the_record(client, ama, centres):
    person, auth = ama
    in_centre(person, centres[0])
    p = client.get(f"{ME}/profile", **auth).json()
    assert (p["name"], p["email"], p["centre"]["slug"], p["is_member"], p["is_student"]) == (
        "Ama Mensah", "ama@example.com", "accra", False, False)
    assert p["pending_fields"] == [] and p["photo_url"] is None
    assert (p["leader_may_contact"], p["show_name_in_groups"], p["show_name_on_testimonies"]) == (True, True, False)


def test_privacy_switches_change_at_once(client, ama):
    person, auth = ama
    r = client.patch(f"{ME}/preferences", {"show_name_on_testimonies": True, "leader_may_contact": False},
                     **JSON, **auth)
    assert r.status_code == 200
    assert (r.json()["show_name_on_testimonies"], r.json()["leader_may_contact"]) == (True, False)
    person.refresh_from_db()
    assert person.show_name_on_testimonies and not person.leader_may_contact and person.show_name_in_groups


def test_a_change_waits_for_the_office_then_is_written(client, ama, centres, staff):
    person, auth = ama
    in_centre(person, centres[0])
    r = client.post(f"{ME}/changes", {"changes": {
        "NAME": "Ama  Serwaa Mensah", "PHONE": "024 123 4567", "CENTRE": str(centres[1].id),
        "PROFESSION": "Nurse", "COUNTRY": " ghana ", "HOMETOWN": "",  # unchanged: dropped
    }, "note": "Moved to Kumasi"}, **JSON, **auth)
    assert r.status_code == 201, r.content
    sent = {c["field"]: c for c in r.json()["changes"]}
    assert set(sent) == {"NAME", "PHONE", "CENTRE", "PROFESSION", "COUNTRY"}
    assert sent["PHONE"]["after"] == "+233241234567" and sent["COUNTRY"]["after"] == "GH"
    assert (sent["COUNTRY"]["before_label"], sent["COUNTRY"]["after_label"]) == ("", "Ghana")
    assert (sent["CENTRE"]["before_label"], sent["CENTRE"]["after_label"]) == ("Accra", "Kumasi")
    person.refresh_from_db()
    assert person.profession == ""  # nothing written yet
    assert client.get(f"{ME}/profile", **auth).json()["pending_fields"] == [
        "CENTRE", "COUNTRY", "NAME", "PHONE", "PROFESSION"]

    # The same field again while it waits: refused, naming the field.
    again = client.post(f"{ME}/changes", {"changes": {"PROFESSION": "Teacher"}}, **JSON, **auth)
    assert again.status_code == 422
    assert again.json()["detail"] == [{"field": "profession", "code": "field_pending",
                                       "message": "A change to this is already waiting for the office."}]

    secretary = h(staff("SECRETARY", name="Esi"))
    queue = client.get(f"{STAFF}/profile-changes", **secretary).json()
    assert queue["total"] == 1 and queue["items"][0]["person"]["name"] == "Ama Mensah"
    req_id = queue["items"][0]["id"]

    no_reason = client.post(f"{STAFF}/profile-changes/{req_id}/decide",
                            {"decisions": [{"field": "PROFESSION", "approve": False}]}, **JSON, **secretary)
    assert no_reason.status_code == 422

    r = client.post(f"{STAFF}/profile-changes/{req_id}/decide", {"decisions": [
        {"field": "NAME", "approve": True}, {"field": "PHONE", "approve": True},
        {"field": "CENTRE", "approve": True}, {"field": "COUNTRY", "approve": True},
        {"field": "PROFESSION", "approve": False, "reason": "Bring your staff ID to the office."},
    ]}, **JSON, **secretary)
    assert r.status_code == 200, r.content
    assert r.json()["status"] == "PARTLY_APPROVED" and r.json()["reviewed_by"] == "Esi"
    person.refresh_from_db()
    assert (person.given_name, person.family_name, person.country, person.profession) == (
        "Ama Serwaa", "Mensah", "GH", "")
    phone = person.contact_points.get(kind=ContactPoint.Kind.PHONE)
    assert (phone.value, phone.is_primary) == ("+233241234567", True)
    primary = CentreAffiliation.objects.get(person=person, is_primary=True)
    assert primary.centre == centres[1]

    mine = client.get(f"{ME}/changes", **auth).json()[0]
    declined = next(c for c in mine["changes"] if c["field"] == "PROFESSION")
    assert (declined["status"], declined["reason"]) == ("DECLINED", "Bring your staff ID to the office.")
    entry = AuditLog.objects.get(action="profile_change.decide")
    assert entry.before["person"]["given_name"] == "Ama" and entry.after["person"]["given_name"] == "Ama Serwaa"
    # Decided: nothing left to decide or withdraw.
    assert client.post(f"{STAFF}/profile-changes/{req_id}/decide",
                       {"decisions": [{"field": "NAME", "approve": True}]}, **JSON, **secretary).status_code == 409
    assert client.post(f"{ME}/changes/{req_id}/withdraw", **auth).status_code == 409


def test_withdrawing_and_refusals(client, ama):
    person, auth = ama
    same = client.post(f"{ME}/changes", {"changes": {"NAME": "Ama Mensah"}}, **JSON, **auth)
    assert same.status_code == 422 and same.json()["detail"][0]["code"] == "nothing_changed"
    for wrong in ({"DATE_OF_BIRTH": "2999-01-01"}, {"GENDER": "OTHER"}, {"COUNTRY": "Narnia"}, {"PHONE": "12"}):
        assert client.post(f"{ME}/changes", {"changes": wrong}, **JSON, **auth).status_code == 422, wrong
    bad = client.post(f"{ME}/changes", {"changes": {"DATE_OF_BIRTH": "2999-01-01", "GENDER": "OTHER"}},
                      **JSON, **auth)
    assert bad.status_code == 422
    assert client.post(f"{ME}/changes", {"changes": {"EMAIL": "x@example.com"}}, **JSON, **auth).status_code == 422
    r = client.post(f"{ME}/changes", {"changes": {"GENDER": "FEMALE"}}, **JSON, **auth).json()
    w = client.post(f"{ME}/changes/{r['id']}/withdraw", **auth)
    assert w.status_code == 200 and w.json()["status"] == "WITHDRAWN"
    assert not ProfileChange.objects.filter(status="PENDING").exists()
    # Withdrawn: the field can be asked for again.
    assert client.post(f"{ME}/changes", {"changes": {"GENDER": "FEMALE"}}, **JSON, **auth).status_code == 201


def test_a_centre_leader_sees_only_their_centre(client, ama, centres, staff):
    person, auth = ama
    in_centre(person, centres[1])
    client.post(f"{ME}/changes", {"changes": {"PROFESSION": "Nurse"}}, **JSON, **auth)
    accra = h(staff("CENTRE_LEADER", centre=centres[0]))
    kumasi = h(staff("CENTRE_LEADER", centre=centres[1]))
    assert client.get(f"{STAFF}/profile-changes", **accra).json()["total"] == 0
    assert client.get(f"{STAFF}/profile-changes", **kumasi).json()["total"] == 1


def test_the_office_is_warned_when_the_record_changed_since(client, ama, staff):
    person, auth = ama
    client.post(f"{ME}/changes", {"changes": {"PROFESSION": "Nurse"}}, **JSON, **auth)
    type(person).objects.filter(pk=person.pk).update(profession="Teacher")  # the office edited it meanwhile
    row = client.get(f"{STAFF}/profile-changes", **h(staff("SECRETARY"))).json()["items"][0]
    assert row["changes"][0]["record_changed"] is True


def test_country_names_and_codes():
    from apps.people.countries import country_code, country_name
    assert [country_code(x) for x in ("Ghana", "gh", "UK", "Côte d’Ivoire", "Narnia")] == ["GH", "GH", "GB", "CI", None]
    assert (country_name("NG"), country_name("CI", "fr"), country_name("")) == ("Nigeria", "Côte d'Ivoire", "")
