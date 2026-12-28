"""Groups, guidance requests, testimonies and volunteering in the app, and
the staff side of each: who may decide what, centre leaders limited to
their centre, privacy switches respected, every staff change audited."""

from datetime import time, timedelta

import pytest
from django.utils import timezone

from apps.community import models as community
from apps.community.models import CommunityGroup, GroupMember, GroupWatch, GuidanceCategory, GuidanceRequest
from apps.identity.models import Account
from apps.office.models import VolunteerOpportunity
from apps.service.models import ServiceHours, VolunteerShift
from apps.staff.models import AuditLog

from .test_signup_and_me import sign_up
from .test_staff import URL as STAFF, centres, h, in_centre, staff  # noqa: F401  (fixtures)

pytestmark = pytest.mark.django_db
JSON = {"content_type": "application/json"}
_emails = iter(f"member{n}@example.com" for n in range(1000, 2000))


@pytest.fixture
def member(client, sms_outbox):
    """member("Ama", "Mensah") signs someone up; returns (person, headers)."""

    def make(given="Ama", family="Mensah"):
        email = next(_emails)
        token = sign_up(client, sms_outbox, email=email, given_name=given, family_name=family)
        person = Account.objects.get(person__contact_points__value=email).person
        return person, {"HTTP_AUTHORIZATION": f"Bearer {token}"}

    return make


def codes(r) -> list[str]:
    return [e.get("code") for e in r.json()["detail"]]


# --- Groups ------------------------------------------------------------------------------------


def test_asking_to_join_waits_for_a_leader_of_that_centre(client, member, staff, centres):
    accra, kumasi = centres
    group = CommunityGroup.objects.create(name="Morning study", kind="STUDY", centre=accra, capacity=1,
                                          meeting_weekday=6, meeting_start=time(9), whatsapp_link="https://chat.whatsapp.com/x")
    CommunityGroup.objects.create(name="Kumasi choir", kind="MUSIC", centre=kumasi)
    ama, auth = member()
    in_centre(ama, accra)

    assert client.get("/v1/groups").status_code == 401
    rows = client.get("/v1/groups", **auth).json()
    assert [g["name"] for g in rows] == ["Kumasi choir", "Morning study"]
    assert rows[1]["my_status"] is None and rows[1]["places_left"] == 1 and rows[1]["next_meeting"]
    assert client.get("/v1/groups", {"kind": "study"}, **auth).json()[0]["name"] == "Morning study"

    r = client.post(f"/v1/groups/{group.id}/join", {"message": "I'd love to"}, **JSON, **auth)
    assert r.status_code == 201 and r.json()["my_status"] == "PENDING"
    again = client.post(f"/v1/groups/{group.id}/join", {}, **JSON, **auth)
    assert again.status_code == 422 and codes(again) == ["already_requested"]
    detail = client.get(f"/v1/groups/{group.id}", **auth).json()
    assert detail["whatsapp_link"] is None and detail["latest_note"] is None
    assert client.get(f"/v1/groups/{group.id}/members", **auth).status_code == 404

    # A Kumasi leader cannot see it; an Accra leader decides.
    kumasi_leader = h(staff("CENTRE_LEADER", centre=kumasi))
    assert client.get(f"{STAFF}/groups", **kumasi_leader).json()["total"] == 1
    request_id = GroupMember.objects.get().id
    assert client.post(f"{STAFF}/group-members/{request_id}/approve", **kumasi_leader).status_code == 404
    leader = h(staff("CENTRE_LEADER", centre=accra, name="Kofi"))
    waiting = client.get(f"{STAFF}/groups", {"has_pending": True}, **leader).json()
    assert [g["name"] for g in waiting["items"]] == ["Morning study"] and waiting["items"][0]["pending_count"] == 1
    r = client.post(f"{STAFF}/group-members/{request_id}/approve", **leader)
    assert r.status_code == 200 and (r.json()["status"], r.json()["decided_by"]) == ("APPROVED", "Kofi")
    assert AuditLog.objects.filter(action="group_member.approve").count() == 1
    note = client.post(f"{STAFF}/groups/{group.id}/notes", {"body": "Bring your books"}, **JSON, **leader)
    assert note.status_code == 201

    detail = client.get(f"/v1/groups/{group.id}", **auth).json()
    assert detail["my_status"] == "APPROVED" and detail["member_since"]
    assert detail["whatsapp_link"] == "https://chat.whatsapp.com/x"
    assert detail["latest_note"]["body"] == "Bring your books" and detail["is_full"]
    fellows = client.get(f"/v1/groups/{group.id}/members", **auth).json()
    assert fellows == [{"first_name": "Ama", "hidden": False, "centre": "Accra", "is_you": True}]
    mine = client.get("/v1/groups/mine", **auth).json()
    assert [g["name"] for g in mine["groups"]] == ["Morning study"] and mine["requests"] == []

    # Full: someone else waits for a place, and leaving opens it.
    kwame, kwame_auth = member("Kwame", "Boateng")
    full = client.post(f"/v1/groups/{group.id}/join", {}, **JSON, **kwame_auth)
    assert full.status_code == 422 and codes(full) == ["full"]
    assert client.put(f"/v1/groups/{group.id}/watch", **kwame_auth).json()["watching"] is True
    left = client.post(f"/v1/groups/{group.id}/leave", **auth)
    assert left.status_code == 200 and left.json()["my_status"] is None
    assert not GroupWatch.objects.exists()
    assert codes(client.post(f"/v1/groups/{group.id}/leave", **auth)) == ["not_member"]


def test_a_hidden_name_and_a_declined_request(client, member, staff, centres):
    group = CommunityGroup.objects.create(name="Prayer circle", kind="PRAYER")
    ama, auth = member()
    kwame, kwame_auth = member("Kwame", "Boateng")
    type(kwame).objects.filter(pk=kwame.pk).update(show_name_in_groups=False)
    GroupMember.objects.create(group=group, person=kwame, status="APPROVED", requested_at=timezone.now())
    client.post(f"/v1/groups/{group.id}/join", {}, **JSON, **auth)

    # A group without a centre is not a centre leader's to decide.
    assert client.get(f"{STAFF}/groups", **h(staff("CENTRE_LEADER", centre=centres[0]))).json()["total"] == 0
    admin = h(staff("ADMINISTRATOR"))
    pending = client.get(f"{STAFF}/groups/{group.id}/members", {"status": "PENDING"}, **admin).json()
    r = client.post(f"{STAFF}/group-members/{pending[0]['id']}/decline", {"note": "Full this term"}, **JSON, **admin)
    assert r.json()["status"] == "DECLINED"
    mine = client.get("/v1/groups/mine", **auth).json()
    assert mine["requests"][0]["my_request"]["decision_note"] == "Full this term"
    # Asking again after a decline is a fresh request.
    assert client.post(f"/v1/groups/{group.id}/join", {}, **JSON, **auth).json()["my_status"] == "PENDING"
    assert client.delete(f"/v1/groups/{group.id}/join", **auth).json()["my_status"] is None
    assert codes(client.delete(f"/v1/groups/{group.id}/join", **auth)) == ["not_waiting"]

    GroupMember.objects.create(group=group, person=ama, status="APPROVED", requested_at=timezone.now())
    fellows = client.get(f"/v1/groups/{group.id}/members", **auth).json()
    assert {(f["first_name"], f["hidden"]) for f in fellows} == {("Ama", False), ("", True)}


def test_staff_create_groups_only_for_their_centre(client, staff, centres):
    accra, kumasi = centres
    leader = h(staff("CENTRE_LEADER", centre=accra))
    assert client.post(f"{STAFF}/groups", {"name": "Online"}, **JSON, **leader).status_code == 403
    assert client.post(f"{STAFF}/groups", {"name": "K", "centre_id": str(kumasi.id)}, **JSON, **leader).status_code == 403
    r = client.post(f"{STAFF}/groups", {"name": "Youth", "kind": "service", "centre_id": str(accra.id),
                                        "meeting_weekday": 3, "meeting_start": "18:00"}, **JSON, **leader)
    assert r.status_code == 201 and r.json()["kind"] == "SERVICE"
    edit = client.patch(f"{STAFF}/groups/{r.json()['id']}", {"is_active": False}, **JSON, **leader)
    assert edit.json()["is_active"] is False
    assert AuditLog.objects.filter(action__startswith="community_group.").count() == 2
    assert client.get(f"{STAFF}/groups", **h(staff("SECRETARY"))).status_code == 403


# --- Guidance ----------------------------------------------------------------------------------


def test_a_guidance_request_answered_as_the_master(client, member, staff):
    category = GuidanceCategory.objects.create(name="Family")
    ama, auth = member()
    options = client.get("/v1/guidance/options", **auth).json()
    assert options["kinds"] == ["GUIDANCE", "PRAYER"] and options["categories"][0]["name"] == "Family"

    r = client.post("/v1/guidance", {"kind": "prayer", "category_id": str(category.id), "title": "My mother",
                                     "body": "Please pray for her health."}, **JSON, **auth)
    assert r.status_code == 201, r.content
    req = r.json()
    assert req["reference"].startswith("G-") and req["status"] == "SENT" and req["can_withdraw"]
    assert [m["author"] for m in req["messages"]] == ["MEMBER"]
    other, other_auth = member("Kwame", "Boateng")
    assert client.get(f"/v1/guidance/{req['id']}", **other_auth).status_code == 404

    added = client.post(f"/v1/guidance/{req['id']}/messages", {"body": "She is in hospital."}, **JSON, **auth)
    assert added.status_code == 201 and len(added.json()["messages"]) == 2

    # Only the guidance team reads letters.
    assert client.get(f"{STAFF}/guidance", **h(staff("ADMINISTRATOR"))).status_code == 403
    team = h(staff("ADMIN", name="Esi"))
    queue = client.get(f"{STAFF}/guidance", {"status": "open"}, **team).json()
    assert queue["total"] == 1 and queue["items"][0]["unread"] == 2
    client.post(f"{STAFF}/guidance/{req['id']}/read", **team)
    assert client.post(f"{STAFF}/guidance/{req['id']}/with-master", **team).json()["status"] == "WITH_MASTER"
    reply = client.post(f"{STAFF}/guidance/{req['id']}/reply", {"body": "She is in our prayers."}, **JSON, **team)
    assert reply.status_code == 200 and reply.json()["messages"][-1]["staff"] == "Esi"
    for entry in AuditLog.objects.filter(action__startswith="guidance_request."):
        assert "title" not in entry.after and "My mother" not in str(entry.after)

    rows = client.get("/v1/guidance", {"status": "answered"}, **auth).json()
    assert rows["counts"] == {"open": 0, "answered": 1, "closed": 0} and rows["results"][0]["unread_replies"] == 1
    detail = client.get(f"/v1/guidance/{req['id']}", **auth).json()
    assert detail["messages"][-1]["author"] == "MASTER" and "Esi" not in str(detail)
    assert detail["messages"][1]["read"] is True  # the team read the addition
    assert client.post(f"/v1/guidance/{req['id']}/read", **auth).json() == {"marked": 1}
    late = client.post(f"/v1/guidance/{req['id']}/messages", {"body": "Thank you"}, **JSON, **auth)
    assert late.status_code == 422 and codes(late) == ["closed"]
    assert codes(client.post(f"/v1/guidance/{req['id']}/withdraw", **auth)) == ["not_open"]
    closed = client.post(f"/v1/guidance/{req['id']}/close", {"helpful": True}, **JSON, **auth).json()
    assert (closed["status"], closed["helpful"], closed["closed_by"], closed["can_follow_up"]) == (
        "CLOSED", True, "MEMBER", True)

    follow = client.post("/v1/guidance", {"kind": "GUIDANCE", "title": "Again", "body": "One more thing",
                                          "follow_up_of": req["id"]}, **JSON, **auth).json()
    assert follow["follow_up_of"]["id"] == req["id"]
    assert client.get(f"/v1/guidance/{req['id']}", **auth).json()["follow_ups"][0]["id"] == follow["id"]


def test_guidance_refusals(client, member):
    ama, auth = member()
    for body, code in [({"kind": "X", "title": "a", "body": "b"}, "bad_kind"),
                       ({"title": "", "body": "b"}, "title_required"),
                       ({"title": "a" * 121, "body": "b"}, "title_too_long"),
                       ({"title": "a", "body": " "}, "body_required"),
                       ({"title": "a", "body": "b" * 3001}, "body_too_long")]:
        r = client.post("/v1/guidance", body, **JSON, **auth)
        assert r.status_code == 422 and codes(r) == [code], body
    for n in range(5):
        assert client.post("/v1/guidance", {"title": f"t{n}", "body": "b"}, **JSON, **auth).status_code == 201
    assert codes(client.post("/v1/guidance", {"title": "6", "body": "b"}, **JSON, **auth)) == ["too_many"]
    first = GuidanceRequest.objects.order_by("created_at").first()
    w = client.post(f"/v1/guidance/{first.id}/withdraw", **auth).json()
    assert (w["status"], w["can_add"]) == ("WITHDRAWN", False)
    assert codes(client.post(f"/v1/guidance/{first.id}/helpful", {"helpful": True}, **JSON, **auth)) == [
        "not_answered"]
    assert len({r.reference for r in GuidanceRequest.objects.all()}) == 5


# --- Testimonies -------------------------------------------------------------------------------


def test_a_testimony_from_sharing_to_publishing_with_an_approved_edit(client, member, staff, centres):
    ama, auth = member("Ama", "Owusu")
    in_centre(ama, centres[0])
    bad = client.post("/v1/testimonies", {"title": "Peace", "body": "Too short", "consent": True}, **JSON, **auth)
    assert codes(bad) == ["bad_body"]
    assert codes(client.post("/v1/testimonies", {"title": "Peace", "body": "x" * 30}, **JSON, **auth)) == [
        "consent_required"]
    r = client.post("/v1/testimonies", {"title": "Peace at last", "body": "Meditation gave me peace every day.",
                                        "theme": "peace", "name_display": "SHORT", "consent": True}, **JSON, **auth)
    assert r.status_code == 201, r.content
    t = r.json()
    assert (t["status"], t["author_name"], t["centre"], t["theme"]) == ("SUBMITTED", "Ama O.", "Accra", "PEACE")
    assert client.get("/v1/testimonies").json() == {"results": [], "next_page": None}

    editor = h(staff("MEDIA_OPERATIONS", name="Abena"))
    assert client.get(f"{STAFF}/testimonies", **h(staff("CENTRE_LEADER", centre=centres[0]))).status_code == 403
    waiting = client.get(f"{STAFF}/testimonies", {"status": "SUBMITTED"}, **editor).json()
    assert waiting["items"][0]["person"]["name"] == "Ama Owusu"
    s = client.post(f"{STAFF}/testimonies/{t['id']}/suggest", {"body": "Meditation gave me peace.",
                                                               "note": "Shortened"}, **JSON, **editor)
    assert s.json()["status"] == "CHANGES_SUGGESTED"
    assert codes(client.post(f"{STAFF}/testimonies/{t['id']}/publish", {}, **JSON, **editor)) == ["awaiting_writer"]

    mine = client.get(f"/v1/testimonies/mine/{t['id']}", **auth).json()
    assert (mine["suggested_body"], mine["editor_note"]) == ("Meditation gave me peace.", "Shortened")
    approved = client.post(f"/v1/testimonies/mine/{t['id']}/approve-edit", **auth).json()
    assert (approved["status"], approved["body"]) == ("PUBLISHED", "Meditation gave me peace.")
    feed = client.get("/v1/testimonies", {"theme": "PEACE"}).json()["results"]
    assert [(x["title"], x["author_name"]) for x in feed] == [("Peace at last", "Ama O.")]
    assert "Owusu" not in str(feed)
    assert client.get(f"/v1/testimonies/{t['id']}").json()["body"] == "Meditation gave me peace."

    # Withdrawn at any time, also once published.
    assert client.post(f"/v1/testimonies/mine/{t['id']}/withdraw", **auth).json()["status"] == "WITHDRAWN"
    assert client.get(f"/v1/testimonies/{t['id']}").status_code == 404
    assert AuditLog.objects.filter(action="testimony.suggest").count() == 1


def test_the_privacy_switch_names_a_testimony_and_editors_decline(client, member, staff):
    ama, auth = member("Ama", "Owusu")
    body = {"title": "Grateful", "body": "I am grateful for the teachings.", "consent": True}
    t = client.post("/v1/testimonies", body, **JSON, **auth).json()  # switch off (default): anonymous
    assert (t["name_display"], t["author_name"]) == ("ANONYMOUS", "A member")
    type(ama).objects.filter(pk=ama.pk).update(show_name_on_testimonies=True)
    named = client.post("/v1/testimonies", body, **JSON, **auth).json()
    assert named["name_display"] == "SHORT"
    full = client.post("/v1/testimonies", {**body, "name_display": "full"}, **JSON, **auth).json()
    assert full["author_name"] == "Ama Owusu"

    editor = h(staff("MEDIA_OPERATIONS"))
    published = client.post(f"{STAFF}/testimonies/{t['id']}/publish", {"health_note": True}, **JSON, **editor)
    assert published.json()["status"] == "PUBLISHED"
    public = client.get(f"/v1/testimonies/{t['id']}").json()
    assert (public["author_name"], public["anonymous"], public["health_note"]) == (None, True, True)
    d = client.post(f"{STAFF}/testimonies/{named['id']}/decline", {"reason": "Please add more"}, **JSON, **editor)
    assert d.json()["status"] == "DECLINED"
    mine = {x["id"]: x for x in client.get("/v1/testimonies/mine", **auth).json()}
    assert (mine[named["id"]]["decline_reason"], mine[named["id"]]["can_withdraw"]) == ("Please add more", False)
    assert codes(client.post(f"/v1/testimonies/mine/{named['id']}/withdraw", **auth)) == ["closed"]
    assert codes(client.post(f"/v1/testimonies/mine/{full['id']}/approve-edit", **auth)) == ["no_suggestion"]
    assert community.Testimony.objects.count() == 3


# --- Volunteering ------------------------------------------------------------------------------


@pytest.fixture
def farm(centres):
    o = VolunteerOpportunity.objects.create(title="Farm day", description="Help on the farm", category="FARM",
                                            centre=centres[0], needs_approval=True, min_age=16, bring=["Hat"],
                                            coordinator_name="Yaw", coordinator_phone="+233200000000")
    soon = timezone.now() + timedelta(days=3)
    s1 = VolunteerShift.objects.create(opportunity=o, starts_at=soon, ends_at=soon + timedelta(hours=3), capacity=1,
                                       transport_note="Bus at 6")
    s2 = VolunteerShift.objects.create(opportunity=o, starts_at=soon + timedelta(days=7),
                                       ends_at=soon + timedelta(days=7, hours=2))
    return o, s1, s2


def test_signing_up_waiting_for_the_coordinator_and_recording_hours(client, member, staff, centres, farm):
    o, s1, s2 = farm
    ama, auth = member()
    home = client.get("/v1/volunteer", **auth).json()
    assert home["year_hours"] == "0" and home["soon"][0]["title"] == "Farm day" and home["next_shift"] is None
    listed = client.get("/v1/volunteer/opportunities", {"category": "farm"}, **auth).json()
    assert (listed[0]["open_shifts"], listed[0]["places_needed"], listed[0]["offers_transport"]) == (2, 1, True)
    assert "coordinator_phone" not in listed[0]

    young, young_auth = member("Kofi", "Junior")
    type(young).objects.filter(pk=young.pk).update(date_of_birth=timezone.localdate().replace(year=2015))
    tooyoung = client.post(f"/v1/volunteer/opportunities/{o.id}/signup", {"shift_ids": [str(s1.id)]}, **JSON,
                           **young_auth)
    assert codes(tooyoung) == ["too_young"]

    r = client.post(f"/v1/volunteer/opportunities/{o.id}/signup",
                    {"shift_ids": [str(s1.id), str(s2.id)], "needs_transport": True}, **JSON, **auth)
    assert r.status_code == 201, r.content
    made = r.json()
    assert [x["status"] for x in made] == ["PENDING", "PENDING"]
    assert made[0]["needs_transport"] and not made[1]["needs_transport"]  # only s1 offers transport
    assert made[0]["opportunity"]["coordinator_phone"] == ""
    kwame, kwame_auth = member("Kwame", "Boateng")
    full = client.post(f"/v1/volunteer/opportunities/{o.id}/signup", {"shift_ids": [str(s2.id), str(s1.id)]},
                       **JSON, **kwame_auth)
    assert codes(full) == ["full"]
    assert not kwame.volunteer_signups.exists()  # all or nothing
    detail = client.get(f"/v1/volunteer/opportunities/{o.id}", **auth).json()
    assert detail["shifts"][0]["my_signup"]["status"] == "PENDING" and detail["shifts"][0]["is_full"]

    # The coordinator is a leader of the farm's centre.
    assert client.get(f"{STAFF}/volunteering/shifts", **h(staff("CENTRE_LEADER", centre=centres[1]))).json()[
        "total"] == 0
    leader = h(staff("CENTRE_LEADER", centre=centres[0], name="Yaw"))
    signups = client.get(f"{STAFF}/volunteering/shifts/{s1.id}/signups", **leader).json()
    c = client.post(f"{STAFF}/volunteering/signups/{signups[0]['id']}/confirm", **leader)
    assert c.json()["status"] == "CONFIRMED" and c.json()["decided_by"] == "Yaw"
    shift = client.get(f"/v1/volunteer/shifts/{made[0]['id']}", **auth).json()
    assert shift["status"] == "CONFIRMED" and shift["opportunity"]["coordinator_phone"] == "+233200000000"

    # Cancelling frees the place; the second shift is called off by staff.
    cancelled = client.post(f"/v1/volunteer/shifts/{made[1]['id']}/cancel", **auth).json()
    assert (cancelled["status"], cancelled["can_cancel"]) == ("CANCELLED", False)
    assert codes(client.post(f"/v1/volunteer/shifts/{made[1]['id']}/cancel", **auth)) == ["not_active"]
    upcoming = client.get("/v1/volunteer/shifts", {"when": "upcoming"}, **auth).json()
    assert [x["id"] for x in upcoming] == [made[0]["id"]]

    # Done: confirmed hours for those who came.
    VolunteerShift.objects.filter(pk=s1.pk).update(starts_at=timezone.now() - timedelta(hours=4),
                                                   ends_at=timezone.now() - timedelta(hours=1))
    done = client.post(f"{STAFF}/volunteering/shifts/{s1.id}/complete", {"absent": []}, **JSON, **leader)
    assert done.json() == {"count": 1}
    assert AuditLog.objects.filter(action="volunteer_shift.complete").exists()
    past = client.get("/v1/volunteer/shifts", {"when": "past"}, **auth).json()
    assert past[0]["hours"] == "3.0"
    hours = client.get("/v1/volunteer/hours", **auth).json()
    assert [(e["source"], e["status"], e["area"]) for e in hours["results"]] == [("SHIFT", "CONFIRMED", "Accra")]
    assert client.get("/v1/volunteer", **auth).json()["year_hours"] == "3.0"


def test_logged_hours_wait_for_staff(client, member, staff, centres, farm):
    ama, auth = member()
    today = timezone.localdate()
    for body, code in [({"title": "", "date": str(today), "hours": "2"}, "no_title"),
                       ({"title": "Cleaning", "date": str(today + timedelta(days=1)), "hours": "2"}, "bad_date"),
                       ({"title": "Cleaning", "date": "soon", "hours": "2"}, "bad_date"),
                       ({"title": "Cleaning", "date": str(today), "hours": "2.3"}, "bad_hours"),
                       ({"title": "Cleaning", "date": str(today), "hours": "13"}, "bad_hours")]:
        assert codes(client.post("/v1/volunteer/hours", body, **JSON, **auth)) == [code], body
    r = client.post("/v1/volunteer/hours", {"title": "Cleaning", "date": str(today), "hours": "2.5"}, **JSON, **auth)
    assert r.status_code == 201 and (r.json()["status"], r.json()["hours"]) == ("PENDING", "2.5")
    o = farm[0]
    on_farm = client.post("/v1/volunteer/hours", {"title": "Weeding", "date": str(today), "hours": "1",
                                                  "opportunity_id": str(o.id)}, **JSON, **auth).json()

    # Hours with no opportunity have no centre: not a centre leader's to decide.
    leader = h(staff("CENTRE_LEADER", centre=centres[0]))
    seen = client.get(f"{STAFF}/volunteering/hours", {"status": "PENDING"}, **leader).json()
    assert [x["id"] for x in seen["items"]] == [on_farm["id"]]
    assert client.post(f"{STAFF}/volunteering/hours/{r.json()['id']}/confirm", **leader).status_code == 404
    admin = h(staff("ADMINISTRATOR"))
    assert client.post(f"{STAFF}/volunteering/hours/{r.json()['id']}/confirm", **admin).json()["status"] == "CONFIRMED"
    declined = client.post(f"{STAFF}/volunteering/hours/{on_farm['id']}/decline", **leader)
    assert declined.json()["status"] == "DECLINED"
    assert codes(client.post(f"{STAFF}/volunteering/hours/{on_farm['id']}/confirm", **leader)) == ["decided"]
    mine = client.get("/v1/volunteer/hours", **auth).json()
    assert [e["title"] for e in mine["results"]] == ["Cleaning"] and mine["years"] == [today.year]
    assert ServiceHours.objects.count() == 2


def test_staff_add_and_call_off_shifts(client, member, staff, centres, farm):
    o, s1, s2 = farm
    leader = h(staff("CENTRE_LEADER", centre=centres[0]))
    start = timezone.now() + timedelta(days=20)
    r = client.post(f"{STAFF}/volunteering/shifts", {"opportunity_id": str(o.id), "starts_at": start.isoformat(),
                                                     "ends_at": (start + timedelta(hours=2)).isoformat(),
                                                     "capacity": 5}, **JSON, **leader)
    assert r.status_code == 201 and r.json()["taken"] == 0
    backwards = client.post(f"{STAFF}/volunteering/shifts", {"opportunity_id": str(o.id),
                                                             "starts_at": start.isoformat(),
                                                             "ends_at": start.isoformat()}, **JSON, **leader)
    assert backwards.status_code == 422
    other = h(staff("CENTRE_LEADER", centre=centres[1]))
    assert client.post(f"{STAFF}/volunteering/shifts", {"opportunity_id": str(o.id), "starts_at": start.isoformat(),
                                                        "ends_at": (start + timedelta(hours=1)).isoformat()},
                       **JSON, **other).status_code == 404

    ama, auth = member()
    su = client.post(f"/v1/volunteer/opportunities/{o.id}/signup", {"shift_ids": [str(s2.id)]}, **JSON, **auth).json()
    off = client.post(f"{STAFF}/volunteering/shifts/{s2.id}/cancel", **leader)
    assert off.json()["is_cancelled"] is True
    assert client.get(f"/v1/volunteer/shifts/{su[0]['id']}", **auth).json()["status"] == "CANCELLED"
    assert [x["title"] for x in client.get(f"{STAFF}/volunteering/opportunities", **leader).json()] == ["Farm day"]
    assert AuditLog.objects.filter(action__startswith="volunteer_shift.").count() == 2
