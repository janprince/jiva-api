from django.apps import AppConfig


class IdentityConfig(AppConfig):
    # Not "account": django-allauth already uses that app label.
    name = "apps.identity"
    label = "identity"

    def ready(self):
        from . import signals  # noqa: F401
