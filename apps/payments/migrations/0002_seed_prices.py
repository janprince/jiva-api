"""Today's Inner Space prices on drbaffourjan.com (src/lib/pricing.ts): a
lifetime membership at the top level, GHS 3,000 through Paystack or USD 250
through Stripe. Staff change prices in the portal afterwards."""

from django.db import migrations

PRICES = [
    # program, label, currency, amount_minor, duration_days, level, recipient
    ("INNER_SPACE", "Inner Space lifetime membership", "GHS", 300_000, None, "ADVANCED", "DR_JAN"),
    ("INNER_SPACE", "Inner Space lifetime membership", "USD", 25_000, None, "ADVANCED", "DR_JAN"),
]


def seed(apps, schema_editor):
    Program = apps.get_model("memberships", "Program")
    Price = apps.get_model("payments", "Price")
    for code, label, currency, amount, days, level, recipient in PRICES:
        program = Program.objects.get(code=code)
        if not Price.objects.filter(program=program, currency=currency).exists():
            Price.objects.create(program=program, label=label, currency=currency, amount_minor=amount,
                                 duration_days=days, level=level, recipient=recipient)


class Migration(migrations.Migration):
    dependencies = [("payments", "0001_initial"), ("memberships", "0002_seed_programs")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
