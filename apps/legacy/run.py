"""
One import run against one old system: remembers what was imported
(legacy_record), counts what it did, and collects issues for staff.

Issues can name people and show their phone numbers, so they are only
written to the report file the operator chooses, never to the console.
"""

import csv
from collections import Counter
from dataclasses import dataclass, field

from django.db import models

from .models import LegacyRecord


@dataclass
class Issue:
    source: str
    kind: str
    message: str
    record: str = ""  # e.g. "members_contact:123"
    person_id: str = ""


@dataclass
class Run:
    source: str  # LegacySource value
    counts: Counter = field(default_factory=Counter)
    issues: list[Issue] = field(default_factory=list)
    _known: dict = field(default_factory=dict)

    def __post_init__(self):
        self._known = {
            (r.source_table, r.source_id): r.target_id
            for r in LegacyRecord.objects.filter(source=self.source)
        }

    def target_id(self, table: str, source_id):
        return self._known.get((table, str(source_id)))

    def get(self, table: str, source_id, model: type[models.Model]):
        """The row imported from `table` `source_id`, or None."""
        target = self.target_id(table, source_id)
        return model.objects.get(pk=target) if target else None

    def remember(self, table: str, source_id, obj: models.Model) -> None:
        LegacyRecord.objects.create(source=self.source, source_table=table, source_id=str(source_id),
                                    target_table=obj._meta.db_table, target_id=obj.pk)
        self._known[(table, str(source_id))] = obj.pk

    def count(self, what: str, n: int = 1) -> None:
        self.counts[what] += n

    def issue(self, kind: str, message: str, *, record: str = "", person=None) -> None:
        self.issues.append(Issue(self.source, kind, message, record, str(person.pk) if person else ""))
        self.counts[f"issue: {kind}"] += 1


def write_report(path: str, runs: list[Run]) -> None:
    with open(path, "w", newline="") as f:
        out = csv.writer(f)
        out.writerow(["source", "kind", "message", "old record", "new person id"])
        for run in runs:
            for i in run.issues:
                out.writerow([i.source, i.kind, i.message, i.record, i.person_id])
