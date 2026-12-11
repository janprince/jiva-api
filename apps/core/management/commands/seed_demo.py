"""
Made-up data for trying the staff portal and websites on a local machine:
two centres, a dozen people, and two staff accounts. Never for production:
it refuses to run unless DEBUG is on, and every person is invented.

Staff accounts it creates (local use only):
- admin@demo.jiva.test, password "demo-office-2026" (Admin)
- secretary@demo.jiva.test, password "demo-office-2026" (Secretary; must
  choose their own password at first sign-in)

Running it again changes nothing.
"""

from allauth.account.models import EmailAddress
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.community.models import Centre, CentreAffiliation
from apps.identity import contacts
from apps.identity.models import Account
from apps.memberships import services as memberships
from apps.memberships.models import Level, MembershipSource, Program
from apps.people.models import ContactPoint, Person
from apps.staff.models import Role, RoleAssignment

PASSWORD = "demo-office-2026"
CENTRES = [("demo-accra", "Accra Centre (demo)", "Accra"), ("demo-kumasi", "Kumasi Centre (demo)", "Kumasi")]
PEOPLE = [
    # given, family, phone, email, centre, inner space level
    ("Akosua", "Demo", "+233200000101", "akosua@demo.jiva.test", "demo-accra", "BEGINNER"),
    ("Kwabena", "Demo", "+233200000102", None, "demo-accra", None),
    ("Efua", "Sample", "+233200000103", "efua@demo.jiva.test", "demo-kumasi", "INTERMEDIATE"),
    ("Yaw", "Sample", "+233200000104", None, "demo-kumasi", None),
    ("Abena", "Example", None, "abena@demo.jiva.test", None, "BEGINNER"),
    ("Kojo", "Example", "+233200000106", None, "demo-accra", None),
    ("Adjoa", "Testing", "+233200000107", "adjoa@demo.jiva.test", "demo-kumasi", "ADVANCED"),
    ("Kofi", "Testing", "+233200000108", None, None, None),
    ("Ama", "Placeholder", "+233200000109", "ama@demo.jiva.test", "demo-accra", None),
    ("Kwame", "Placeholder", "+233200000110", None, "demo-kumasi", None),
]
STAFF = [("Admin", "Demo", "admin@demo.jiva.test", "ADMIN", False),
         ("Secretary", "Demo", "secretary@demo.jiva.test", "SECRETARY", True)]


class Command(BaseCommand):
    help = "Add made-up people, centres and staff accounts for local use (DEBUG only)."

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("seed_demo only runs with DEBUG on: it is for local machines.")
        with transaction.atomic():
            centres = {slug: Centre.objects.get_or_create(slug=slug, defaults={"name": name, "city": city, "country": "GH"})[0]
                       for slug, name, city in CENTRES}
            for given, family, phone, email, centre, level in PEOPLE:
                person, created = Person.objects.get_or_create(legacy_id=f"demo:{given}-{family}", defaults={
                    "given_name": given, "family_name": family, "country": "GH"})
                if not created:
                    continue
                if phone:
                    ContactPoint.objects.create(person=person, kind=ContactPoint.Kind.PHONE, value=phone, is_primary=True)
                if email:
                    ContactPoint.objects.create(person=person, kind=ContactPoint.Kind.EMAIL, value=email, is_primary=True)
                if centre:
                    CentreAffiliation.objects.create(person=person, centre=centres[centre], is_primary=True,
                                                     joined_at=timezone.now())
                memberships.join_foundation(person, source=MembershipSource.OFFICE)
                if level:
                    memberships.grant(person, Program.INNER_SPACE, source=MembershipSource.OFFICE, level=Level(level))
            for given, family, email, role, must_change in STAFF:
                if EmailAddress.objects.filter(email=email).exists():
                    continue
                person = Person.objects.create(given_name=given, family_name=family, legacy_id=f"demo:{email}")
                account = Account.objects.create_account(person, PASSWORD, welcomed_at=timezone.now(),
                                                         must_change_password=must_change)
                EmailAddress.objects.create(user=account, email=email, verified=True, primary=True)
                contacts.sync_emails(account)
                RoleAssignment.objects.create(account=account, role=Role.objects.get(code=role))
        self.stdout.write(f"Demo data ready: {Person.objects.filter(legacy_id__startswith='demo:').count()} made-up people.")
