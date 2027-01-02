"""Sends queued bulk SMS by hand. The web process already does this by itself
(`messaging.sender`), so nothing needs to run beside it:

    python manage.py sms_worker

Safe to run more than one: recipients are claimed with skip_locked.
"""

import time

from django.core.management.base import BaseCommand

from apps.messaging import services


class Command(BaseCommand):
    help = "Send queued bulk SMS through Arkesel."

    def add_arguments(self, parser):
        parser.add_argument("--loop", action="store_true", help="Keep running, checking every --interval seconds.")
        parser.add_argument("--interval", type=float, default=5.0)
        parser.add_argument("--batch", type=int, default=100, help="Numbers per Arkesel request.")

    def handle(self, *args, loop, interval, batch, **options):
        while True:
            swept = services.sweep_stuck()
            if swept:
                self.stderr.write(f"{swept} number(s) were interrupted while sending; marked failed.")
            for broadcast in services.waiting_broadcasts():
                sent = services.send_broadcast(broadcast.pk, batch=batch)
                if sent:
                    self.stdout.write(f"Broadcast {broadcast.pk}: {sent} sent.")
            if not loop:
                return
            time.sleep(interval)
