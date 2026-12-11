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
