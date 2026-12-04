from django.db import migrations

PROGRAMS = [
    # code, name, requires_payment, has_levels
    ("FOUNDATION", "Jan Cosmic Foundation", False, False),
    ("INNER_SPACE", "Inner Space", True, True),
]


def seed(apps, schema_editor):
    Program = apps.get_model("memberships", "Program")
    for code, name, requires_payment, has_levels in PROGRAMS:
        Program.objects.update_or_create(
            code=code, defaults={"name": name, "requires_payment": requires_payment, "has_levels": has_levels}
        )


class Migration(migrations.Migration):
    dependencies = [("memberships", "0001_initial")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
