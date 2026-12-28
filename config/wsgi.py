import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
application = get_wsgi_application()

from apps.messaging import sender  # noqa: E402  (needs the apps loaded)

sender.resume()
