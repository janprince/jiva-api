"""
Settings for the JIVA API.

Every value that differs between machines comes from the environment (or a local
`.env` file in development). See `.env.example` for the full list.
"""

from pathlib import Path

import environ

# allauth's JWT key loader calls cryptography.hazmat.primitives.serialization
# without importing that submodule. Without this import, a server with a real
# JWT_PRIVATE_KEY (staging, production) fails every sign-in with a 500; only
# the development key below happened to import it.
from cryptography.hazmat.primitives import serialization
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
    "django.contrib.staticfiles",  # the API docs page's scripts and styles
    "corsheaders",
    "ninja",
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "allauth.socialaccount.providers.google",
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
    "apps.music",
    "apps.payments",
    "apps.legacy",
    "apps.messaging",
    "apps.office",
    "apps.service",
    "apps.live",
    "apps.support",
    "apps.certificates",
    "apps.giving",
    "apps.shop",
    "apps.engagement",
    "apps.programmes",
]

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",  # first, so refusals carry the headers too
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",  # serves the API docs page's files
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

# --- Browsers on our websites, and who is calling ---------------------------------

# The websites whose pages may call the public endpoints from the visitor's
# browser (exact origins, e.g. "https://www.jancosmicfoundation.org"). Empty:
# none. No cookies or tokens are involved, and the staff, account and sign-in
# endpoints never answer another site's pages.
CORS_ALLOWED_ORIGINS = env.list("CORS_ALLOWED_ORIGINS", default=[])
CORS_URLS_REGEX = r"^/v1/(?!staff/|auth/|me(/|$))"
CORS_ALLOW_METHODS = ["GET", "POST", "OPTIONS"]
CORS_ALLOW_HEADERS = ["accept", "content-type"]

# The header in which the host's load balancer gives the visitor's address
# ("X-Real-IP" on Railway, which overwrites any copy a visitor sends). Without
# it every visitor appears to come from the load balancer and shares one form
# limit. Set it only behind a proxy that always overwrites the header.
TRUSTED_CLIENT_IP_HEADER = env("TRUSTED_CLIENT_IP_HEADER", default="")
ALLAUTH_TRUSTED_CLIENT_IP_HEADER = TRUSTED_CLIENT_IP_HEADER or None  # allauth's sign-in limits

# --- Database (Neon in production, local Postgres in development) -------------

DATABASES = {"default": env.db("DATABASE_URL")}
if env.bool("DATABASE_POOL", default=True):
    # Django's built-in psycopg connection pool (requires CONN_MAX_AGE = 0).
    DATABASES["default"]["CONN_MAX_AGE"] = 0
    DATABASES["default"].setdefault("OPTIONS", {})["pool"] = True
    # Neon closes connections when it goes to sleep: check each one before use,
    # so the first requests after a quiet spell don't fail.
    DATABASES["default"]["CONN_HEALTH_CHECKS"] = True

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
# Email is the primary identity (as on drbaffourjan.com): sign up with an
# email and a 6-digit emailed code, names required, password optional. A phone
# is opt-in: added and verified later, then usable to sign in.
ACCOUNT_LOGIN_METHODS = {"email", "phone"}
ACCOUNT_SIGNUP_FIELDS = ["email*", "password1"]
ACCOUNT_EMAIL_VERIFICATION = "mandatory"
ACCOUNT_EMAIL_VERIFICATION_BY_CODE_ENABLED = True
ACCOUNT_EMAIL_VERIFICATION_BY_CODE_TIMEOUT = 10 * 60
ACCOUNT_EMAIL_VERIFICATION_BY_CODE_MAX_ATTEMPTS = 5
ACCOUNT_EMAIL_VERIFICATION_SUPPORTS_RESEND = True
ACCOUNT_EMAIL_VERIFICATION_SUPPORTS_CHANGE = True
ACCOUNT_LOGIN_BY_CODE_ENABLED = True
ACCOUNT_LOGIN_BY_CODE_TIMEOUT = 10 * 60
ACCOUNT_LOGIN_BY_CODE_MAX_ATTEMPTS = 5
ACCOUNT_LOGIN_BY_CODE_SUPPORTS_RESEND = True
ACCOUNT_PASSWORD_RESET_BY_CODE_ENABLED = True
ACCOUNT_PASSWORD_RESET_BY_CODE_TIMEOUT = 10 * 60
ACCOUNT_PASSWORD_RESET_BY_CODE_MAX_ATTEMPTS = 5
ACCOUNT_PHONE_VERIFICATION_TIMEOUT = 10 * 60
ACCOUNT_PHONE_VERIFICATION_MAX_ATTEMPTS = 5
ACCOUNT_PHONE_VERIFICATION_SUPPORTS_RESEND = True
# Every code (email, SMS, password reset) is 6 digits: easy to type, and
# phones can auto-fill them.
ALLAUTH_USER_CODE_FORMAT = {"numeric": True, "length": 6, "dashed": False}
# Never tell a caller whether an email has an account: the wrong request sends
# an explanatory email instead.
ACCOUNT_PREVENT_ENUMERATION = True
ACCOUNT_EMAIL_SUBJECT_PREFIX = ""
# Staging only: every code is this value and no code email or text is sent, so
# the apps can be tested without an email provider. Allowed only on Railway
# staging (Railway hosts nothing else) or in development; production runs on
# another server, so anywhere else refuses to start.
AUTH_FIXED_CODE = env("AUTH_FIXED_CODE", default="")
if AUTH_FIXED_CODE:
    if not (len(AUTH_FIXED_CODE) == 6 and AUTH_FIXED_CODE.isdigit()):
        raise ImproperlyConfigured("AUTH_FIXED_CODE must be 6 digits, like every code.")
    if not (DEBUG or env("RAILWAY_ENVIRONMENT_NAME", default="") == "staging"):
        raise ImproperlyConfigured("AUTH_FIXED_CODE is only allowed on Railway staging or in development.")
# One code per minute per address, as in production.
ACCOUNT_RATE_LIMITS = {"request_login_code": "20/m/ip,1/m/key", "confirm_email": "1/m/key"}
ACCOUNT_UNIQUE_EMAIL = True

# --- Sign in with Google (and other providers later) ---------------------------
# Apps and websites get a Google ID token themselves and send it to
# /_allauth/{app,browser}/v1/auth/provider/token. A Google sign-in finds the
# account by Google id, or else by verified email (production links the same
# way). A provider is offered only when its client id is set; add Apple as
# another block.
SOCIALACCOUNT_ADAPTER = "apps.identity.adapter.SocialAccountAdapter"
SOCIALACCOUNT_EMAIL_AUTHENTICATION = True
SOCIALACCOUNT_EMAIL_AUTHENTICATION_AUTO_CONNECT = True
SOCIALACCOUNT_EMAIL_REQUIRED = True
SOCIALACCOUNT_QUERY_EMAIL = True
SOCIALACCOUNT_STORE_TOKENS = False


def _google_apps() -> list[dict]:
    apps = []
    if web := env("GOOGLE_WEB_CLIENT_ID", default=""):
        apps.append({"client_id": web, "secret": env("GOOGLE_WEB_CLIENT_SECRET", default="")})
    # Native apps' client ids: accepted for ID tokens, hidden from the redirect flow.
    for name in ("GOOGLE_IOS_CLIENT_ID", "GOOGLE_ANDROID_CLIENT_ID"):
        if client_id := env(name, default=""):
            apps.append({"client_id": client_id, "secret": "", "settings": {"hidden": True}})
    return apps


SOCIALACCOUNT_PROVIDERS = {
    "google": {
        "SCOPE": ["openid", "email", "profile"],
        "AUTH_PARAMS": {"prompt": "select_account"},
        "OAUTH_PKCE_ENABLED": True,
        "APPS": _google_apps(),
    },
}

HEADLESS_ONLY = True
HEADLESS_CLIENTS = ("app", "browser")
HEADLESS_SERVE_SPECIFICATION = DEBUG
FRONTEND_URL = env("FRONTEND_URL", default="http://localhost:3000").rstrip("/")
HEADLESS_FRONTEND_URLS = {
    # Linked from the "no account uses this email" message.
    "account_signup": f"{FRONTEND_URL}/account/signup",
    # Where the (secondary) browser redirect flow lands after a provider error.
    "socialaccount_login_error": f"{FRONTEND_URL}/account/provider/callback",
}
HEADLESS_TOKEN_STRATEGY = "allauth.headless.tokens.strategies.jwt.JWTTokenStrategy"
HEADLESS_JWT_ACCESS_TOKEN_EXPIRES_IN = 15 * 60
HEADLESS_JWT_REFRESH_TOKEN_EXPIRES_IN = 30 * 24 * 60 * 60
HEADLESS_JWT_ROTATE_REFRESH_TOKEN = True
# Check the session behind every access token, so signing someone out
# everywhere, deactivating them or changing their password takes effect at once
# instead of when the 15-minute token expires.
HEADLESS_JWT_STATEFUL_VALIDATION_ENABLED = True
HEADLESS_JWT_PRIVATE_KEY = env("JWT_PRIVATE_KEY", default="").replace("\\n", "\n")
if not HEADLESS_JWT_PRIVATE_KEY:
    if not env.bool("JWT_EPHEMERAL_KEY", default=DEBUG):
        raise ImproperlyConfigured("Set JWT_PRIVATE_KEY (an RSA private key in PEM format).")
    # Development and tests only: a fresh key on every start, so issued tokens
    # stop working when the server restarts.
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

# Text messages (codes, staff texts, bulk SMS) go through Arkesel, which delivers
# only in Ghana. The console backend only logs; production sets
# SMS_BACKEND=apps.messaging.sms.ArkeselBackend.
SMS_BACKEND = env("SMS_BACKEND", default="apps.messaging.sms.ConsoleSMSBackend")
ARKESEL_API_KEY = env("ARKESEL_API_KEY", default="")
ARKESEL_SENDER_ID = env("ARKESEL_SENDER_ID", default="JCF")  # at most 11 characters
ARKESEL_URL = env("ARKESEL_URL", default="https://sms.arkesel.com")

# The number members are told to call about a consultation when no centre phone applies.
CONSULTATION_OFFICE_PHONE = env("CONSULTATION_OFFICE_PHONE", default="")
PHONE_DEFAULT_REGION = "GH"

# Private files (staff-only documents) on Cloudflare R2. Links are signed by the
# API for a few minutes; the bucket must not be public.
R2_ENDPOINT = env("R2_ENDPOINT", default="")  # https://<account id>.r2.cloudflarestorage.com
R2_ACCESS_KEY_ID = env("R2_ACCESS_KEY_ID", default="")
R2_SECRET_ACCESS_KEY = env("R2_SECRET_ACCESS_KEY", default="")
R2_PRIVATE_BUCKET = env("R2_PRIVATE_BUCKET", default="")
# Website and app images: uploaded by staff through signed links, served publicly.
R2_PUBLIC_BUCKET = env("R2_PUBLIC_BUCKET", default="")
R2_PUBLIC_URL = env("R2_PUBLIC_URL", default="")  # e.g. https://images.example.org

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
# The smallest and largest gift, in minor units: each website's own limits
# (donations: jancosmicfoundation.org; offerings to Dr. Jan: drbaffourjan.com).
GIFT_LIMITS_MINOR = {
    "DONATION": {"GHS": (1_00, 50_000_00), "USD": (1_00, 10_000_00)},
    "OFFERING": {"GHS": (10_00, 100_000_00), "USD": (1_00, 10_000_00)},
}
# Paystack needs an email; people who signed up with only a phone get an
# address at this domain, which must be one of ours that accepts no mail.
PAYMENT_FALLBACK_EMAIL_DOMAIN = env("PAYMENT_FALLBACK_EMAIL_DOMAIN", default="payments.invalid")

# Email: sign-in and verification codes, welcome and enrolment emails.
# Production sends through Resend (EMAIL_BACKEND=apps.core.resend.ResendBackend and
# RESEND_API_KEY); Django's SMTP backend works too where the host allows SMTP.
EMAIL_BACKEND = env("EMAIL_BACKEND", default="django.core.mail.backends.console.EmailBackend")
RESEND_API_KEY = env("RESEND_API_KEY", default="")
EMAIL_HOST = env("EMAIL_HOST", default="localhost")
EMAIL_PORT = env.int("EMAIL_PORT", default=587)
EMAIL_HOST_USER = env("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", default="")
EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=True)
EMAIL_TIMEOUT = env.int("EMAIL_TIMEOUT", default=10)
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="Jan Cosmic Foundation <no-reply@localhost>")
# Signs every email.
SITE_NAME = env("SITE_NAME", default="Jan Cosmic Foundation")
# The website page that spends a one-time sign-in link; the token is appended.
# drbaffourjan.com: its letters' sender and links. UNSUBSCRIBE_URL is a
# website page that posts the `token` it is given to /v1/subscriptions/unsubscribe.
DR_JAN_SITE_URL = env("DR_JAN_SITE_URL", default="https://drbaffourjan.com").rstrip("/")
DR_JAN_FROM_EMAIL = env("DR_JAN_FROM_EMAIL", default="")
UNSUBSCRIBE_URL = env("UNSUBSCRIBE_URL", default="https://drbaffourjan.com/unsubscribe?token=")
# The website page a shared inspiration links to; its slug is appended. Which
# website shows inspirations is still open (JCFMobile docs/OPEN_DECISIONS.md D-342).
INSPIRATION_URL = env("INSPIRATION_URL", default="https://www.jancosmicfoundation.org/inspirations/")
# The website page a shared live stream links to; its slug is appended (never the
# stream itself). Which website shows streams is open (JCFMobile docs/OPEN_DECISIONS.md D-424).
LIVE_URL = env("LIVE_URL", default="https://www.jancosmicfoundation.org/live/")
# A track's page on the website, for sharing (MUSIC_URL/<slug>).
MUSIC_URL = env("MUSIC_URL", default="https://www.jancosmicfoundation.org/music/")
# Who is told when someone sends a message from each website's contact form.
INBOX_NOTIFY = {
    "FOUNDATION": env("INBOX_NOTIFY_FOUNDATION", default=""),
    "DR_JAN": env("INBOX_NOTIFY_DR_JAN", default=""),
}
SIGN_IN_LINK_URL = env("SIGN_IN_LINK_URL", default="http://localhost:3000/auth/link?token=")
# The public page a certificate's QR and PDF point to; its code is appended.
CERTIFICATE_VERIFY_URL = env("CERTIFICATE_VERIFY_URL", default="https://www.jancosmicfoundation.org/verify/")

# The mobile app's start-up check (GET /v1/app/bootstrap). Set with a deploy,
# not from the console: a bad value must not be one click away, and
# maintenance must work while the database is the problem.
APP_MINIMUM_VERSION = env("APP_MINIMUM_VERSION", default="1.0.0")
APP_LATEST_VERSION = env("APP_LATEST_VERSION", default="1.0.0")
APP_STORE_URLS = {
    "ios": env("APP_STORE_URL_IOS", default=""),
    "android": env("APP_STORE_URL_ANDROID", default="https://play.google.com/store/apps/details?id=com.jcf.mobile"),
}
APP_MAINTENANCE = env.bool("APP_MAINTENANCE", default=False)
APP_MAINTENANCE_TITLE = env("APP_MAINTENANCE_TITLE", default="")
APP_MAINTENANCE_MESSAGE = env("APP_MAINTENANCE_MESSAGE", default="")
APP_MAINTENANCE_ALLOW_OFFLINE = env.bool("APP_MAINTENANCE_ALLOW_OFFLINE", default=True)
APP_MAINTENANCE_UNTIL = env("APP_MAINTENANCE_UNTIL", default="")  # ISO 8601: "expected back by"

# Rate limits for sign-in codes and logins use the cache, so production needs a
# cache shared by every API instance.
CACHES = {"default": env.cache("CACHE_URL", default="locmemcache://")}

# --- Internationalisation -------------------------------------------------------

LANGUAGE_CODE = "en"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
# Django serves static files only in development. The docs page's files are the
# only ones we have, so take them straight from their package: no collectstatic.
WHITENOISE_USE_FINDERS = True

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "loggers": {
        "apps": {"handlers": ["console"], "level": env("LOG_LEVEL", default="INFO")},
        # Django logs nothing to the console when DEBUG is off; without this a
        # 500 in production leaves no trace of its cause.
        "django": {"handlers": ["console"], "level": "INFO" if DEBUG else "WARNING"},
        # Bots asking for pages that do not exist, or by the wrong host name.
        "django.request": {"level": "WARNING" if DEBUG else "ERROR"},
        "django.security.DisallowedHost": {"level": "CRITICAL"},
    },
}

# Optional, for staff video metadata and YouTube runtimes.
YOUTUBE_API_KEY = env("YOUTUBE_API_KEY", default="")
