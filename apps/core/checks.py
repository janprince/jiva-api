from django.conf import settings
from django.core.checks import Warning, register


@register(deploy=True)
def real_email_sender(app_configs, **kwargs):
    if not settings.DEBUG and settings.EMAIL_BACKEND.endswith(("console.EmailBackend", "locmem.EmailBackend")):
        return [Warning("Emails are only logged, not sent: nobody can sign in with an emailed code.",
                        hint="Set EMAIL_BACKEND=apps.core.resend.ResendBackend and RESEND_API_KEY.", id="core.W001")]
    if settings.EMAIL_BACKEND.endswith("ResendBackend") and not settings.RESEND_API_KEY:
        return [Warning("Resend is chosen but RESEND_API_KEY is empty.", id="core.W002")]
    return []
