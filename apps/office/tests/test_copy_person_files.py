"""The old portal's files move to private storage without losing the originals."""

import pytest
from django.core.management import CommandError, call_command

from apps.core import storage
from apps.office.models import PersonFile
from apps.people.models import Person

pytestmark = pytest.mark.django_db


class FakeR2:
    def __init__(self, files):
        self.files, self.calls = files, []

    def __call__(self, method, url, body=None, timeout=60):
        path = url.split("?")[0].removeprefix("https://account.r2.cloudflarestorage.com/")
        self.calls.append((method, path))
        if method == "PUT":
            self.files[path] = body
            return 200, b""
        return (200, self.files[path]) if path in self.files else (404, b"")


@pytest.fixture
def old_file():
    p = Person.objects.create(display_name="Kwame Mensah")
    return PersonFile.objects.create(person=p, storage_key="data-files/kwame.pdf", filename="kwame.pdf", legacy_id="jcf:1")


def test_a_file_is_copied_checked_and_its_original_kept(monkeypatch, old_file):
    r2 = FakeR2({"jiva-images/data-files/kwame.pdf": b"%PDF"})
    monkeypatch.setattr(storage, "exchange", r2)
    call_command("copy_person_files")
    old_file.refresh_from_db()
    assert old_file.size_bytes == 4
    assert r2.files == {f"{b}/data-files/kwame.pdf": b"%PDF" for b in ("jiva-images", "jiva-private")}
    done = len(r2.calls)
    call_command("copy_person_files")  # nothing left to do
    assert len(r2.calls) == done


def test_a_missing_original_is_reported_without_its_name(monkeypatch, old_file, capsys):
    monkeypatch.setattr(storage, "exchange", FakeR2({}))
    with pytest.raises(CommandError):
        call_command("copy_person_files")
    old_file.refresh_from_db()
    assert old_file.size_bytes is None and "kwame" not in capsys.readouterr().err


def test_a_copy_that_differs_is_refused(monkeypatch, old_file):
    r2 = FakeR2({"jiva-images/data-files/kwame.pdf": b"%PDF"})

    def broken(method, url, body=None, timeout=60):
        return r2(method, url, body and body[:1], timeout)

    monkeypatch.setattr(storage, "exchange", broken)
    with pytest.raises(CommandError):
        call_command("copy_person_files")
    old_file.refresh_from_db()
    assert old_file.size_bytes is None
