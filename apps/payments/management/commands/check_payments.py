"""Asks Paystack and Stripe about online payments that are still waiting. Run
it every 10 minutes or so:

    python manage.py check_payments

It finds the money of anyone who paid and never came back to the website,
which matters while the provider's webhook still belongs to an old website.
Confirming goes through payments.services like everything else, so running it
beside a webhook, a return trip or another copy of itself changes nothing twice.
"""

from django.core.management.base import BaseCommand

from apps.payments import services


class Command(BaseCommand):
    help = "Ask the payment providers about online payments still waiting."

    def add_arguments(self, parser):
        parser.add_argument("--after-minutes", type=int, default=5, help="Leave newer payments to the return trip.")
        parser.add_argument("--days", type=int, default=3, help="Stop asking about payments older than this.")

    def handle(self, *args, after_minutes, days, **options):
        counts = services.check_waiting(after_minutes=after_minutes, days=days)
        # References and amounts only: this goes to the host's logs.
        self.stdout.write(", ".join(f"{n} {what}" for what, n in counts.items()))
