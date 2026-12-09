"""
Settings for the JIVA API.

Every value that differs between machines comes from the environment (or a local
`.env` file in development). See `.env.example` for the full list.
"""

from pathlib import Path

import environ
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent

env = environ.Env()
if (BASE_DIR / ".env").exists():
    environ.Env.read_env(BASE_DIR / ".env")

DEBUG = env.bool("DJANGO_DEBUG", default=False)
SECRET_KEY = env("DJANGO_SECRET_KEY")
ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "ninja",
    "allauth",
    "allauth.account",
    "allauth.headless",
    "allauth.usersessions",
    # Ours. Every model sets an explicit, plain db_table (see apps/core/tests).
    "apps.core",
    "apps.people",
    "apps.identity",
    "apps.community",
    "apps.memberships",
    "apps.staff",
    "apps.media",
    "apps.learning",
    "apps.content",
    "apps.payments",
    "apps.legacy",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "allauth.account.middleware.AccountMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

TEMPLATES = [
    {
        # Only used for allauth's email and SMS message templates.
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {"context_processors": ["django.template.context_processors.request"]},
    }
]

# --- Production security (HTTPS is terminated by the host's load balancer) -----

if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = env.bool("SECURE_SSL_REDIRECT", default=True)
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    # Opt in once HTTPS is confirmed everywhere; browsers remember it for this long.
    SECURE_HSTS_SECONDS = env.int("SECURE_HSTS_SECONDS", default=0)

# --- Database (Neon in production, local Postgres in development) -------------

DATABASES = {"default": env.db("DATABASE_URL")}
if env.bool("DATABASE_POOL", default=True):
    # Django's built-in psycopg connection pool (requires CONN_MAX_AGE = 0).
    DATABASES["default"]["CONN_MAX_AGE"] = 0
    DATABASES["default"].setdefault("OPTIONS", {})["pool"] = True

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"  # third-party apps only; ours use UUIDv7

# --- Accounts and sign-in ------------------------------------------------------

AUTH_USER_MODEL = "identity.Account"
AUTHENTICATION_BACKENDS = ["allauth.account.auth_backends.AuthenticationBackend"]

# New passwords use Django's default. The others verify passwords carried over
# from the old systems (Django PBKDF2 from JCF and drbaffourjan, bcrypt from
# drbaffourjan); Django re-hashes them with the default at the next sign-in.
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher",
    "django.contrib.auth.hashers.BCryptPasswordHasher",
]

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 8}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# The account table has no username or email column: people and their phone
# numbers and emails live in `person` and `contact_point` (apps/people).
ACCOUNT_USER_MODEL_USERNAME_FIELD = None
ACCOUNT_USER_MODEL_EMAIL_FIELD = None
ACCOUNT_ADAPTER = "apps.identity.adapter.AccountAdapter"
ACCOUNT_SIGNUP_FORM_CLASS = "apps.identity.forms.SignupNamesForm"
ACCOUNT_LOGIN_METHODS = {"phone", "email"}
ACCOUNT_SIGNUP_FIELDS = ["phone*", "email", "password1*"]
# Email is optional at sign-up, so verifying it is optional too. allauth only
# allows codes for mandatory verification, so emails get a link instead.
ACCOUNT_EMAIL_VERIFICATION = "optional"
ACCOUNT_LOGIN_BY_CODE_ENABLED = True
# Codes sent by SMS are 6 digits: easy to type, and phones can auto-fill them.
# allauth limits wrong attempts per code.
_SMS_CODE = {"numeric": True, "length": 6, "dashed": False}
ACCOUNT_PHONE_VERIFICATION_CODE_FORMAT = _SMS_CODE
ACCOUNT_LOGIN_BY_CODE_FORMAT = _SMS_CODE
ACCOUNT_PASSWORD_RESET_BY_CODE_ENABLED = True
ACCOUNT_UNIQUE_EMAIL = True

HEADLESS_ONLY = True
HEADLESS_CLIENTS = ("app", "browser")
HEADLESS_SERVE_SPECIFICATION = DEBUG
FRONTEND_URL = env("FRONTEND_URL", default="http://localhost:3000").rstrip("/")
HEADLESS_FRONTEND_URLS = {
    "account_confirm_email": f"{FRONTEND_URL}/account/verify-email/{{key}}",
    "account_signup": f"{FRONTEND_URL}/account/signup",
}
HEADLESS_TOKEN_STRATEGY = "allauth.headless.tokens.strategies.jwt.JWTTokenStrategy"
HEADLESS_JWT_ACCESS_TOKEN_EXPIRES_IN = 15 * 60
HEADLESS_JWT_REFRESH_TOKEN_EXPIRES_IN = 30 * 24 * 60 * 60
HEADLESS_JWT_ROTATE_REFRESH_TOKEN = True
HEADLESS_JWT_PRIVATE_KEY = env("JWT_PRIVATE_KEY", default="").replace("\\n", "\n")
if not HEADLESS_JWT_PRIVATE_KEY:
    if not env.bool("JWT_EPHEMERAL_KEY", default=DEBUG):
        raise ImproperlyConfigured("Set JWT_PRIVATE_KEY (an RSA private key in PEM format).")
    # Development and tests only: a fresh key on every start, so issued tokens
    # stop working when the server restarts.
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    HEADLESS_JWT_PRIVATE_KEY = (
        rsa.generate_private_key(public_exponent=65537, key_size=2048)
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        .decode()
    )

# SMS for sign-in codes. The console backend only logs; production needs a real one.
SMS_BACKEND = env("SMS_BACKEND", default="apps.identity.sms.ConsoleSMSBackend")
PHONE_DEFAULT_REGION = "GH"

# --- Payments (apps/payments) ------------------------------------------------------
# Paystack takes cedis, Stripe takes dollars. A provider without keys is simply
# not offered; checkout in that currency answers 503.
PAYSTACK_SECRET_KEY = env("PAYSTACK_SECRET_KEY", default="")
PAYSTACK_PUBLIC_KEY = env("PAYSTACK_PUBLIC_KEY", default="")
# Paystack split codes per recipient, e.g. "DR_JAN=SPL_xxx,FOUNDATION=SPL_yyy".
PAYSTACK_SPLIT_CODES = env.dict("PAYSTACK_SPLIT_CODES", default={})
STRIPE_SECRET_KEY = env("STRIPE_SECRET_KEY", default="")
STRIPE_WEBHOOK_SECRET = env("STRIPE_WEBHOOK_SECRET", default="")
PAYMENT_PROVIDER_FOR_CURRENCY = {"GHS": "PAYSTACK", "USD": "STRIPE"}
# Where checkout may send people back to: exact origins (scheme://host[:port]),
# including the mobile app's link, e.g. "https://drbaffourjan.com,jiva://payments".
PAYMENT_RETURN_ORIGINS = env.list("PAYMENT_RETURN_ORIGINS", default=["http://localhost:3000"])
# Donations and offerings: the smallest and largest amount, in minor units.
GIFT_LIMITS_MINOR = {"GHS": (10_00, 100_000_00), "USD": (1_00, 10_000_00)}
# Paystack needs an email; people who signed up with only a phone get an
# address at this domain, which must be one of ours that accepts no mail.
PAYMENT_FALLBACK_EMAIL_DOMAIN = env("PAYMENT_FALLBACK_EMAIL_DOMAIN", default="payments.invalid")

EMAIL_BACKEND = env("EMAIL_BACKEND", default="django.core.mail.backends.console.EmailBackend")
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="JIVA <no-reply@localhost>")

# Rate limits for sign-in codes and logins use the cache, so production needs a
# cache shared by every API instance.
CACHES = {"default": env.cache("CACHE_URL", default="locmemcache://")}

# --- Internationalisation -------------------------------------------------------

LANGUAGE_CODE = "en"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "loggers": {"apps": {"handlers": ["console"], "level": env("LOG_LEVEL", default="INFO")}},
}
