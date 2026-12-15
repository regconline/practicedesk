"""RegC PracticeDesk settings. Everything environment-specific comes from environment variables.

Secrets reach production as environment variables that Azure Container Apps reads from Key Vault.
Nothing secret is stored in this file or the repository.
"""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if value is None:
        raise RuntimeError(f"Missing required environment variable {name}")
    return value


def env_bool(name: str, default: bool = False) -> bool:
    return os.environ.get(name, "1" if default else "0").lower() in {"1", "true", "yes", "on"}


DJANGO_ENV = env("DJANGO_ENV", "local")  # local | test | staging | production
DEBUG = env_bool("DJANGO_DEBUG") and DJANGO_ENV == "local"
SECRET_KEY = env("DJANGO_SECRET_KEY")
IS_DEPLOYED = DJANGO_ENV in {"staging", "production"}

# Staff app host. Booking hosts (RegC subdomains and verified custom domains) come from the database
# and are checked by core.middleware.HostResolutionMiddleware, which rejects unknown hosts.
# Until the custom domain is connected, Container Apps' own address (set by Azure) is the staff host.
_ACA_HOST = (
    f"{os.environ['CONTAINER_APP_NAME']}.{os.environ['CONTAINER_APP_ENV_DNS_SUFFIX']}"
    if os.environ.get("CONTAINER_APP_NAME") and os.environ.get("CONTAINER_APP_ENV_DNS_SUFFIX")
    else ""
)
PRIMARY_HOST = env("DJANGO_PRIMARY_HOST", "") or _ACA_HOST or ("practicedesk.localhost" if not IS_DEPLOYED else "")
BOOKING_BASE_DOMAIN = env("BOOKING_BASE_DOMAIN", "regcdigital.co.za")
PUBLIC_BASE_URL = env("PUBLIC_BASE_URL", f"https://{PRIMARY_HOST}" if IS_DEPLOYED else "http://localhost:8000")
ALLOWED_HOSTS = ["*"]  # validated against the database by HostResolutionMiddleware

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django_htmx",
    "allauth",
    "allauth.account",
    "allauth.mfa",
    "allauth.usersessions",
    "core",
    "accounts",
    "subscriptions",
    "practices",
    "staff",
    "audit",
    "notifications",
    "platform_admin",
    "patients",
    "bookings",
    "operations",
    "clinical",
    "telehealth",
    "billing",
    "portal",
    "reports",
    "privacy",
]

MIDDLEWARE = [
    "core.middleware.HealthCheckMiddleware",
    "core.middleware.HostResolutionMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "core.middleware.SecurityHeadersMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "allauth.account.middleware.AccountMiddleware",
    "allauth.usersessions.middleware.UserSessionsMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "django_htmx.middleware.HtmxMiddleware",
    "core.middleware.SessionPolicyMiddleware",
    "core.middleware.TenantTransactionMiddleware",
    "core.middleware.StaffAccessMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "core.context_processors.app_context",
            ],
        },
    }
]

# ---------- Database ----------
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": env("DB_NAME", "practicedesk"),
        "USER": env("DB_USER", "pd_migrator"),
        "PASSWORD": env("DB_PASSWORD", ""),
        "HOST": env("DB_HOST", "localhost"),
        "PORT": env("DB_PORT", "5432"),
        "CONN_MAX_AGE": 60,
        "CONN_HEALTH_CHECKS": True,
        # Each request runs in one transaction opened by TenantTransactionMiddleware,
        # so the practice context (SET LOCAL) can never leak to the next request.
        "ATOMIC_REQUESTS": False,
        "OPTIONS": {"sslmode": env("DB_SSLMODE", "prefer"), "application_name": "practicedesk"},
        "TEST": {"NAME": "test_practicedesk"},
    }
}
DATABASE_ROUTERS = ["core.routing.TenantDatabaseRouter"]
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
FORMS_URLFIELD_ASSUME_HTTPS = True

# Short-lived cache and rate limits live in PostgreSQL (no Redis at launch, spec Part 2).
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "core_cache",
        "TIMEOUT": 300,
    }
}

# ---------- Accounts and passwords ----------
AUTH_USER_MODEL = "accounts.User"
AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    "allauth.account.auth_backends.AuthenticationBackend",
]
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",  # Argon2id
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 12}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "accounts.validators.BreachedPasswordValidator"},
]
BREACHED_PASSWORD_CHECK = env_bool("BREACHED_PASSWORD_CHECK", default=IS_DEPLOYED)

ACCOUNT_ADAPTER = "accounts.adapters.AccountAdapter"
ACCOUNT_LOGIN_METHODS = {"email"}
ACCOUNT_SIGNUP_FIELDS = ["email*", "password1*", "password2*"]
ACCOUNT_USER_MODEL_USERNAME_FIELD = None
ACCOUNT_UNIQUE_EMAIL = True
ACCOUNT_EMAIL_VERIFICATION = "mandatory"
ACCOUNT_PREVENT_ENUMERATION = True
ACCOUNT_LOGIN_ON_PASSWORD_RESET = False
ACCOUNT_SESSION_REMEMBER = False
ACCOUNT_REAUTHENTICATION_TIMEOUT = 300
ACCOUNT_LOGOUT_ON_PASSWORD_CHANGE = True
ACCOUNT_EMAIL_SUBJECT_PREFIX = "PracticeDesk: "
ACCOUNT_RATE_LIMITS = {
    "login": "20/m/ip,100/h/ip",
    "login_failed": "5/5m/key,20/h/ip",
    "signup": "10/h/ip",
    "reset_password": "5/h/ip,3/h/key",  # nosec B105
    "reset_password_from_key": "20/h/ip",  # nosec B105
    "reauthenticate": "10/5m/user",
    "confirm_email": "5/h/key",
}
LOGIN_REDIRECT_URL = "/desk/"
LOGIN_URL = "/accounts/login/"

MFA_ADAPTER = "accounts.adapters.MFAAdapter"
MFA_SUPPORTED_TYPES = ["totp", "recovery_codes", "webauthn"]
MFA_PASSKEY_LOGIN_ENABLED = True
MFA_WEBAUTHN_ALLOW_INSECURE_ORIGIN = DJANGO_ENV in {"local", "test"}
MFA_RECOVERY_CODE_COUNT = 10
MFA_RECOVERY_CODE_DIGITS = 10
MFA_TOTP_ISSUER = "RegC PracticeDesk"
MFA_TOTP_TOLERANCE = 1

USERSESSIONS_TRACK_ACTIVITY = True

# ---------- Sessions and cookies ----------
SESSION_ENGINE = "django.contrib.sessions.backends.db"
SESSION_COOKIE_AGE = 12 * 60 * 60  # hard limit; SessionPolicyMiddleware also enforces an absolute 12 h
SESSION_COOKIE_NAME = "pd_session"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_DOMAIN = None  # host-only: one subdomain can never read another's session
CSRF_COOKIE_DOMAIN = None
CSRF_COOKIE_HTTPONLY = True
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
DEFAULT_IDLE_LOCK_MINUTES = 10
MAX_SESSION_HOURS = 12

if IS_DEPLOYED:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = True
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SESSION_COOKIE_NAME = "__Host-pd_session"
    CSRF_COOKIE_NAME = "__Host-pd_csrf"
    SECURE_HSTS_SECONDS = 63072000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = False  # booking subdomains and custom domains are managed separately
    SECURE_HSTS_PRELOAD = False
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
SECURE_CROSS_ORIGIN_OPENER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"
CSRF_FAILURE_VIEW = "core.views.csrf_failure"

# ---------- Encryption ----------
# KEY_PROVIDER=azure wraps practice data keys with the Key Vault key "practice-kek".
# KEY_PROVIDER=local uses LOCAL_KEK (base64, 32 bytes) and is refused in staging and production.
KEY_PROVIDER = env("KEY_PROVIDER", "azure" if IS_DEPLOYED else "local")
AZURE_KEY_VAULT_URL = env("AZURE_KEY_VAULT_URL", "")
KEY_VAULT_KEK_NAME = env("KEY_VAULT_KEK_NAME", "practice-kek")
LOCAL_KEK = env("LOCAL_KEK", "")
FIELD_BLIND_INDEX_KEY = env("FIELD_BLIND_INDEX_KEY", "" if IS_DEPLOYED else "local-dev-blind-index-key-not-secret")
DATA_KEY_CACHE_SECONDS = 600

# ---------- Storage ----------
AZURE_STORAGE_ACCOUNT = env("AZURE_STORAGE_ACCOUNT", "")
LOCAL_STORAGE_DIR = Path(env("LOCAL_STORAGE_DIR", str(BASE_DIR.parent / ".local-storage")))

# ---------- Messages (email) ----------
# EMAIL_PROVIDER=acs uses Azure Communication Services; "console" and "memory" are local adapters.
EMAIL_PROVIDER = env("EMAIL_PROVIDER", "console" if not IS_DEPLOYED else "")
ACS_EMAIL_ENDPOINT = env("ACS_EMAIL_ENDPOINT", "")
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", "PracticeDesk <no-reply@regcdigital.co.za>")
EMAIL_BACKEND = "notifications.email_backend.OutboxEmailBackend"

# ---------- Locale ----------
LANGUAGE_CODE = "en-za"
TIME_ZONE = "Africa/Johannesburg"
USE_I18N = True
USE_TZ = True

# ---------- Static files ----------
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR.parent / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}
if DJANGO_ENV in {"local", "test"}:
    STORAGES["staticfiles"] = {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}

# RegC admin console path (not linked anywhere; still needs MFA and is_regc_admin).
ADMIN_PATH = env("ADMIN_PATH", "regc-console/")

# ---------- Logging: never log patient details ----------
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"redact": {"()": "core.logging.RedactFilter"}},
    "formatters": {"plain": {"format": "%(asctime)s %(levelname)s %(name)s %(message)s"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "filters": ["redact"], "formatter": "plain"}},
    "root": {"handlers": ["console"], "level": "INFO"},
    "loggers": {"django.security.DisallowedHost": {"handlers": ["console"], "level": "WARNING", "propagate": False}},
}
AZURE_REGION = env("AZURE_REGION", "southafricanorth")
