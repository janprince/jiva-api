"""
What was imported from the old systems, row by row, so an import can run
again (after a failure, or for tables added later) without duplicating
anything, and so any new row can be traced back to where it came from.
"""

from django.db import models

from apps.core.models import Model, one_of


class LegacySource(models.TextChoices):
    JCF = "JCF", "JCF portal (Django, Neon)"
    DBJ = "DBJ", "drbaffourjan.com (Next.js, Supabase)"


class LegacyRecord(Model):
    source = models.CharField(max_length=5, choices=LegacySource.choices)
    source_table = models.CharField(max_length=60)
    source_id = models.CharField(max_length=100)
    target_table = models.CharField(max_length=60)
    target_id = models.UUIDField()

    class Meta:
        db_table = "legacy_record"
        constraints = [
            one_of("source", LegacySource, table="legacy_record"),
            models.UniqueConstraint(fields=["source", "source_table", "source_id"], name="legacy_record_once"),
        ]
        indexes = [models.Index(fields=["target_table", "target_id"], name="legacy_record_by_target")]

    def __str__(self) -> str:
        return f"{self.source}:{self.source_table}:{self.source_id} → {self.target_table}"
