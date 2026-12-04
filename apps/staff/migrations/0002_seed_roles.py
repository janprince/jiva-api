from django.db import migrations

ROLES = [
    # The JCF portal's roles today, plus centre leaders (scoped to one centre).
    ("ADMIN", "Admin", "Full access, including staff accounts and settings."),
    ("ADMINISTRATOR", "Administrator", "Runs the office: people, memberships, consultations."),
    ("SECRETARY", "Secretary", "Front office: people, consultations, inquiries."),
    ("MEDIA_OPERATIONS", "Media Operations", "Publishing: content, courses and media. No private records."),
    ("CENTRE_LEADER", "Centre Leader", "Sees and manages the people of their own centre."),
]


def seed(apps, schema_editor):
    Role = apps.get_model("staff", "Role")
    for code, name, description in ROLES:
        Role.objects.update_or_create(code=code, defaults={"name": name, "description": description})


class Migration(migrations.Migration):
    dependencies = [("staff", "0001_initial")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
