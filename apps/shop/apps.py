from django.apps import AppConfig


class ShopConfig(AppConfig):
    name = "apps.shop"
    label = "shop"

    def ready(self):
        from apps.payments import services as payments
        from apps.payments.models import Purpose

        from . import services

        payments.on_paid(Purpose.SHOP, services.order_paid)
