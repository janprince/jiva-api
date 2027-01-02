import pytest
from django.core.management import CommandError, call_command

from apps.people.models import Person
from apps.staff.models import RoleAssignment


@pytest.mark.django_db
def test_demo_data_is_local_only_and_runs_once(settings):
    settings.DEBUG = False
    with pytest.raises(CommandError):
        call_command("seed_demo")
    settings.DEBUG = True
    call_command("seed_demo")
    call_command("seed_demo")
    assert Person.objects.filter(legacy_id__startswith="demo:").count() == 12
    assert {a.role.code for a in RoleAssignment.objects.all()} == {"ADMIN", "SECRETARY"}


@pytest.mark.django_db
def test_demo_data_fills_every_page_of_the_foundation_website(client, settings):
    settings.DEBUG = True
    call_command("seed_demo")
    call_command("seed_demo")
    items = client.get("/v1/content/items?channel=FOUNDATION&type=ARTICLE").json()["items"]
    assert len(items) == 4 and [i["slug"] for i in items if i["locked"]] == ["demo-members-article"]
    assert {e["status"] for e in client.get("/v1/events").json()} == {"PUBLISHED", "CANCELLED"}
    assert len(client.get("/v1/events?when=past").json()) == 1
    assert len(client.get("/v1/campaigns").json()) == 2
    assert client.get("/v1/campaigns/demo-closed").json()["status"] == "CLOSED"
    assert len(client.get("/v1/content/site-blocks?site=FOUNDATION").json()) == 7
    assert len(client.get("/v1/volunteer-opportunities").json()) == 1
    assert client.get("/v1/centres/demo-accra").json()["leader"]["name"] == "Akosua Demo"
