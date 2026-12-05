from django.db import migrations

CHANNELS = [
    ("MASTER", "Teachings", "The master's teachings: talks, videos and writings.", 1),
    ("FOUNDATION", "Foundation", "News, updates and announcements from the Jan Cosmic Foundation.", 2),
    ("INNER_SPACE", "Inner Space", "Studies and material for Inner Space members.", 3),
]


def seed(apps, schema_editor):
    Channel = apps.get_model("content", "Channel")
    for code, name, description, position in CHANNELS:
        Channel.objects.update_or_create(code=code, defaults={"name": name, "description": description, "position": position})


class Migration(migrations.Migration):
    dependencies = [("content", "0001_initial")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
