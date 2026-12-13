"""Inquiries and private files on a person (Perm.PEOPLE_PRIVATE)."""

from urllib.parse import parse_qs, urlsplit

import pytest

from apps.office.models import Inquiry, PersonFile
from apps.people.models import Person
from apps.staff.models import AuditLog

from .test_staff import URL, centres, h, in_centre, staff  # noqa: F401  (fixtures)

pytestmark = pytest.mark.django_db
JSON = {"content_type": "application/json"}


@pytest.fixture
def ama():
    return Person.objects.create(given_name="Ama", family_name="Mensah")


def test_inquiries_are_recorded_edited_and_deleted(client, staff, ama):
    secretary = staff("SECRETARY", name="Esi")
    r = client.post(f"{URL}/people/{ama.id}/inquiries", {"subject": " Sleep ", "remark": "Restless"}, **JSON, **h(secretary))
    assert r.status_code == 201, r.content
    body = r.json()
    assert (body["subject"], body["recorded_by"]) == ("Sleep", "Esi")
    r = client.patch(f"{URL}/inquiries/{body['id']}", {"guidance": "Morning practice"}, **JSON, **h(secretary))
    assert r.json()["guidance"] == "Morning practice" and r.json()["subject"] == "Sleep"
    assert [i["id"] for i in client.get(f"{URL}/people/{ama.id}/inquiries", **h(secretary)).json()] == [body["id"]]
    assert client.delete(f"{URL}/inquiries/{body['id']}", **h(secretary)).status_code == 204
    assert not Inquiry.objects.exists()
    assert list(AuditLog.objects.filter(target_type="inquiry").order_by("created_at")
                .values_list("action", flat=True)) == ["inquiry.create", "inquiry.update", "inquiry.delete"]


def test_empty_inquiries_are_refused(client, staff, ama):
    r = client.post(f"{URL}/people/{ama.id}/inquiries", {"subject": "  "}, **JSON, **h(staff("SECRETARY")))
    assert r.status_code == 422


def test_inquiries_and_files_are_private(client, staff, ama, centres):
    in_centre(ama, centres[0])
    for headers in (staff("MEDIA_OPERATIONS"), staff("CENTRE_LEADER", centre=centres[0])):
        assert client.get(f"{URL}/people/{ama.id}/inquiries", **h(headers)).status_code == 403
        assert client.get(f"{URL}/people/{ama.id}/files", **h(headers)).status_code == 403


def test_files_upload_straight_to_private_storage(client, staff, ama, storage_calls):
    secretary = staff("SECRETARY")
    meta = {"filename": "Intake form.pdf", "content_type": "application/pdf", "size_bytes": 120_000}
    up = client.post(f"{URL}/people/{ama.id}/files/upload", meta, **JSON, **h(secretary)).json()
    assert up["key"].startswith(f"person-files/{ama.id}/") and up["key"].endswith(".pdf")
    put = urlsplit(up["upload_url"])
    assert put.netloc == "account.r2.cloudflarestorage.com" and put.path == f"/jiva-private/{up['key']}"
    assert parse_qs(put.query)["X-Amz-Expires"] == ["900"]

    r = client.post(f"{URL}/people/{ama.id}/files", {**meta, "key": up["key"]}, **JSON, **h(secretary))
    assert r.status_code == 201, r.content
    listed = client.get(f"{URL}/people/{ama.id}/files", **h(secretary)).json()
    assert listed[0]["filename"] == "Intake form.pdf"
    assert parse_qs(urlsplit(listed[0]["download_url"]).query)["X-Amz-Expires"] == ["300"]
    assert parse_qs(urlsplit(listed[0]["download_url"]).query)["response-content-disposition"] == [
        "inline; filename*=UTF-8''Intake%20form.pdf"]
    assert client.post(f"{URL}/people/{ama.id}/files", {**meta, "key": up["key"]}, **JSON, **h(secretary)).status_code == 409

    assert client.delete(f"{URL}/files/{r.json()['id']}", **h(secretary)).status_code == 204
    assert storage_calls[0][0] == "DELETE" and up["key"] in storage_calls[0][1]
    assert not PersonFile.objects.exists()


def test_a_key_for_someone_else_is_refused(client, staff, ama):
    other = Person.objects.create(given_name="Kofi")
    meta = {"filename": "a.pdf", "size_bytes": 10, "key": f"person-files/{other.id}/abc.pdf"}
    assert client.post(f"{URL}/people/{ama.id}/files", meta, **JSON, **h(staff("SECRETARY"))).status_code == 422


def test_files_wait_for_storage_to_be_set_up(client, staff, ama, settings):
    settings.R2_PRIVATE_BUCKET = ""
    meta = {"filename": "a.pdf", "size_bytes": 10}
    assert client.post(f"{URL}/people/{ama.id}/files/upload", meta, **JSON, **h(staff("SECRETARY"))).status_code == 503
