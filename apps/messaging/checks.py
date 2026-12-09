from django.conf import settings
from django.core.checks import Warning, register


@register(deploy=True)
def real_sms_sender(app_configs, **kwargs):
    if not settings.DEBUG and settings.SMS_BACKEND.endswith(("ConsoleSMSBackend", "LocmemSMSBackend")):
        return [Warning("Text messages are only logged, not sent.",
                        hint="Set SMS_BACKEND=apps.messaging.sms.ArkeselBackend and ARKESEL_API_KEY.",
                        id="messaging.W001")]
    if settings.SMS_BACKEND.endswith("ArkeselBackend") and not settings.ARKESEL_API_KEY:
        return [Warning("Arkesel is chosen but ARKESEL_API_KEY is empty.", id="messaging.W002")]
    return []
