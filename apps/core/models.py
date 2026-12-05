"""
Building blocks shared by every model in this project.

Conventions (see unified-platform-design-2026-12-04.md, section 5):
- UUIDv7 primary keys: time-ordered, so indexes stay compact, and safe to expose.
- `created_at` / `updated_at` on every table, stored with time zones.
- Statuses and kinds are upper-case text with a database check constraint.
- Every model sets an explicit, plain `db_table`; tests enforce it.
"""

import uuid

from django.db import models


class Model(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid7, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class PublishStatus(models.TextChoices):
    """Shared by everything staff publish: courses, lessons, content, site blocks."""

    DRAFT = "DRAFT", "Draft"
    PUBLISHED = "PUBLISHED", "Published"
    ARCHIVED = "ARCHIVED", "Archived"


def one_of(field: str, choices: type[models.TextChoices], *, table: str, blank: bool = False):
    """A check constraint that keeps `field` to the values of `choices`."""
    allowed = list(choices.values) + ([""] if blank else [])
    return models.CheckConstraint(
        condition=models.Q(**{f"{field}__in": allowed}),
        name=f"{table}_{field}_valid",
    )
