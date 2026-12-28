"""Sends "remind me" pushes for events starting within the next half hour.
Run it every few minutes (a Railway cron); a second run sends nothing twice."""

from django.core.management.base import BaseCommand

from apps.engagement.services import send_due_reminders


class Command(BaseCommand):
    help = "Send event reminders that are due."

    def handle(self, *args, **options):
        self.stdout.write(f"Sent {send_due_reminders()} reminder(s).")
