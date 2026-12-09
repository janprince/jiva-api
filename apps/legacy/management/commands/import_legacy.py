"""
Import the old systems into this database.

    uv run python manage.py import_legacy --dry-run --report /safe/place/report.csv

Reads LEGACY_JCF_DATABASE_URL and LEGACY_DBJ_DATABASE_URL (or --jcf-url,
--dbj-url) through read-only transactions. Each system is imported in one
database transaction here: it all lands or none of it does. Running it again
skips everything already imported (legacy_record), so it can resume or pick
up tables added later.

The console shows counts only. Issues for staff (unreadable phones, possible
duplicates, staff roles to check) name people, so they go only to --report.
"""

import os

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.legacy import dbj, jcf
from apps.legacy.models import LegacySource
from apps.legacy.run import Run, write_report
from apps.legacy.sources import Source
from apps.people.models import ContactPoint


class DryRun(Exception):
    pass


def possible_duplicates(run: Run) -> None:
    """People from the two systems who share an email or phone: likely the
    same human. Staff review and merge them (design section 6)."""
    points = (ContactPoint.objects.filter(person__legacy_id__isnull=False)
              .values_list("kind", "value", "person_id", "person__legacy_id"))
    by_value: dict = {}
    for kind, value, person_id, legacy in points:
        by_value.setdefault((kind, value), set()).add((person_id, legacy.split(":")[0]))
    pairs = set()
    for (kind, value), people in by_value.items():
        if {"jcf", "dbj"} <= {source for _, source in people}:
            pairs.add((frozenset(p for p, _ in people), kind.lower()))
    for people, kind in sorted(pairs, key=str):
        run.issue("possible duplicate", f"Same {kind} on people {', '.join(sorted(map(str, people)))}")


class Command(BaseCommand):
    help = "Import the JCF portal and drbaffourjan.com databases (read-only) into this one."

    def add_arguments(self, parser):
        parser.add_argument("--only", choices=["jcf", "dbj"], help="Import one system only.")
        parser.add_argument("--jcf-url", default=os.environ.get("LEGACY_JCF_DATABASE_URL", ""))
        parser.add_argument("--dbj-url", default=os.environ.get("LEGACY_DBJ_DATABASE_URL", ""))
        parser.add_argument("--jcf-media-url", default=os.environ.get("LEGACY_JCF_MEDIA_URL", ""),
                            help="Public address of the JCF portal's files (its R2 public domain).")
        parser.add_argument("--dbj-media-url", default=os.environ.get("LEGACY_DBJ_MEDIA_URL", ""),
                            help="Public address of drbaffourjan.com's images (NEXT_PUBLIC_IMAGE_BASE_URL).")
        parser.add_argument("--report", help="Write the issues for staff to this CSV file (it names people).")
        parser.add_argument("--dry-run", action="store_true", help="Do everything, then roll it back.")

    def handle(self, *args, **opts):
        systems = [s for s in ("jcf", "dbj") if opts["only"] in (None, s)]
        for name in systems:
            if not opts[f"{name}_url"]:
                raise CommandError(f"Set LEGACY_{name.upper()}_DATABASE_URL or --{name}-url.")
        runs = []
        try:
            with transaction.atomic():
                for name in systems:
                    run = Run(source=LegacySource.JCF if name == "jcf" else LegacySource.DBJ)
                    source = Source(opts[f"{name}_url"])
                    try:
                        module = jcf if name == "jcf" else dbj
                        module.run(source, run, media_url=opts[f"{name}_media_url"])
                    finally:
                        source.close()
                    runs.append(run)
                if len(runs) == 2:
                    possible_duplicates(runs[-1])
                if opts["dry_run"]:
                    raise DryRun
        except DryRun:
            self.stdout.write(self.style.WARNING("Dry run: everything was rolled back."))
        for run in runs:
            self.stdout.write(self.style.MIGRATE_HEADING(f"\n{run.source}"))
            for what, n in sorted(run.counts.items()):
                self.stdout.write(f"  {what}: {n}")
        if opts["report"]:
            write_report(opts["report"], runs)
            self.stdout.write(f"\nIssues for staff written to {opts['report']}")
        elif any(r.issues for r in runs):
            self.stdout.write("\nThere are issues for staff; run again with --report to see them.")
