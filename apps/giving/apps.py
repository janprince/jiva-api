from django.apps import AppConfig


class GivingConfig(AppConfig):
    name = "apps.giving"
    label = "giving"

    def ready(self):
        from apps.payments import services as payments
        from apps.payments.models import Purpose

        from . import services

        payments.on_paid(Purpose.DONATION, services._first_gift_paid)
