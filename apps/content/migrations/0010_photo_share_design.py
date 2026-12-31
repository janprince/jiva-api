from django.db import migrations


def add_photo_design(apps, schema_editor):
    # The photo above a white band with the words. Drawn by the app, so it
    # needs no artwork; offered only for inspirations that have a photo.
    ShareTemplate = apps.get_model("content", "ShareTemplate")
    ShareTemplate.objects.get_or_create(code="photo", defaults=dict(
        name="Photo", recommended_text_color="DARK", square=True, story=True, is_default=False, position=4))


def remove_photo_design(apps, schema_editor):
    apps.get_model("content", "ShareTemplate").objects.filter(code="photo").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("content", "0009_historyhide_mediakitasset_wallpaper"),
    ]

    operations = [migrations.RunPython(add_photo_design, remove_photo_design)]
