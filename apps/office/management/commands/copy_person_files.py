"""Copies the old portal's contact files into the private bucket, under the
same names, after `import_legacy`:

    python manage.py copy_person_files

The old portal kept them in its public bucket (R2_PUBLIC_BUCKET). Each copy is
read back and compared; the originals are never touched, so delete them from
the public bucket by hand once staff can open the copies. Safe to run again.
"""

from django.core.management.base import BaseCommand, CommandError

from apps.core import storage
from apps.office.models import PersonFile


class Command(BaseCommand):
    help = "Copy the old portal's contact files to the private bucket."

    def handle(self, *args, **options):
        copied, failed = 0, 0
        for f in PersonFile.objects.filter(legacy_id__startswith="jcf:", size_bytes=None).order_by("created_at"):
            try:
                f.size_bytes = storage.copy_to_private(f.storage_key)
            except storage.StorageError as e:
                failed += 1
                self.stderr.write(f"File {f.pk}: {e}")  # its name may name a person
                continue
            f.save(update_fields=["size_bytes", "updated_at"])
            copied += 1
        self.stdout.write(f"{copied} copied, {failed} failed.")
        if failed:
            raise CommandError("Some files were not copied; run it again once that is fixed.")
