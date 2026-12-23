"""
Django settings for the Caller backend.

Values that are secret or differ per environment come from the .env file
(see .env.example). With DJANGO_DEBUG=False the production security settings
below switch on automatically.
"""

import sys
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote

from django.core.exceptions import ImproperlyConfigured

import environ


BASE_DIR = Path(__file__).resolve().parent.parent

env = environ.Env(
    DJANGO_DEBUG=(bool, False),
    DEBUG=(bool, False),
    DJANGO_ALLOWED_HOSTS=(list, []),
    ALLOWED_HOSTS=(list, []),
    CORS_ALLOWED_ORIGINS=(list, []),
    CSRF_TRUSTED_ORIGINS=(list, []),
    JWT_ACCESS_MINUTES=(int, 15),
    JWT_REFRESH_DAYS=(int, 7),
    DEFAULT_PHONE_REGION=(str, "IN"),
    TIME_ZONE=(str, "Asia/Kolkata"),
    SECURE_SSL_REDIRECT=(bool, True),
    DATABASE_URL=(str, ""),
    DATABASE_NAME=(str, ""),
    DATABASE_USER=(str, ""),
    DATABASE_PASSWORD=(str, ""),
    DATABASE_HOST=(str, "db"),
    DATABASE_PORT=(str, "5432"),
    REDIS_URL=(str, ""),
    REDIS_HOST=(str, ""),
    REDIS_PORT=(int, 6379),
    REDIS_PASSWORD=(str, ""),
    REDIS_DB=(int, 0),
)
environ.Env.read_env(BASE_DIR / ".env")

TESTING = len(sys.argv) > 1 and sys.argv[1] == "test"

SECRET_KEY = env("DJANGO_SECRET_KEY", default=None) or env("SECRET_KEY")
DEBUG = env.bool("DJANGO_DEBUG") if "DJANGO_DEBUG" in env.ENVIRON else env.bool("DEBUG")
ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS") or env.list("ALLOWED_HOSTS")
if DEBUG and not ALLOWED_HOSTS:
    ALLOWED_HOSTS = ["localhost", "127.0.0.1", "10.0.2.2"]  # 10.0.2.2 = Android emulator host


# Applications

INSTALLED_APPS = [
    # First, so `runserver` serves ASGI (HTTP + WebSocket).
    "daphne",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # Third party
    "rest_framework",
    "rest_framework_simplejwt.token_blacklist",
    "channels",
    "corsheaders",
    "drf_spectacular",
    # Project apps
    "accounts",
    "leads",
    "calls",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"


# Database: PostgreSQL.
# Accepts DATABASE_URL (e.g. postgres://user:password@db:5432/production_db)
# or individual DATABASE_NAME / DATABASE_USER / DATABASE_PASSWORD /
# DATABASE_HOST / DATABASE_PORT environment variables.

_database_url = env("DATABASE_URL")
if _database_url:
    DATABASES = {"default": env.db("DATABASE_URL")}
elif env("DATABASE_NAME"):
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": env("DATABASE_NAME"),
            "USER": env("DATABASE_USER"),
            "PASSWORD": env("DATABASE_PASSWORD"),
            "HOST": env("DATABASE_HOST"),
            "PORT": env("DATABASE_PORT"),
        }
    }
else:
    raise ImproperlyConfigured(
        "Set DATABASE_URL or DATABASE_NAME / DATABASE_USER / DATABASE_PASSWORD / DATABASE_HOST / DATABASE_PORT."
    )

DATABASES["default"]["CONN_MAX_AGE"] = 60
DATABASES["default"]["CONN_HEALTH_CHECKS"] = True


# Users and passwords

AUTH_USER_MODEL = "accounts.User"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

if TESTING:
    # Fast hashing so the test suite does not spend minutes on PBKDF2.
    PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


# Language and time

LANGUAGE_CODE = "en-us"
TIME_ZONE = env("TIME_ZONE")
USE_I18N = True
USE_TZ = True


# Static and media files

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"


# Phone numbers: region used when a number has no country code.

DEFAULT_PHONE_REGION = env("DEFAULT_PHONE_REGION")


# Django REST Framework

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework_simplejwt.authentication.JWTAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
    ],
    "DEFAULT_PARSER_CLASSES": [
        "rest_framework.parsers.JSONParser",
    ],
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "anon": "50/hour",
        "user": "2000/hour",
        "login": "10/min",
        "lookup": "120/min",
    },
    "EXCEPTION_HANDLER": "core.exceptions.custom_exception_handler",
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
}


# JWT (Simple JWT)

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=env("JWT_ACCESS_MINUTES")),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=env("JWT_REFRESH_DAYS")),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "UPDATE_LAST_LOGIN": True,
    "CHECK_USER_IS_ACTIVE": True,
    "AUTH_HEADER_TYPES": ("Bearer",),
}


# WebSocket (Django Channels): the phone's live connection, `ws/calls/`.
# Pushes go through a channel layer, which must be Redis in production so
# every server process can reach every socket.

ASGI_APPLICATION = "config.asgi.application"

REDIS_URL = env("REDIS_URL")
if not REDIS_URL and env("REDIS_HOST"):
    _redis_password = env("REDIS_PASSWORD")
    _redis_auth = f":{quote(_redis_password, safe='')}@" if _redis_password else ""
    REDIS_URL = f"redis://{_redis_auth}{env('REDIS_HOST')}:{env('REDIS_PORT')}/{env('REDIS_DB')}"

if REDIS_URL:
    CHANNEL_LAYERS = {
        "default": {
            "BACKEND": "channels_redis.core.RedisChannelLayer",
            "CONFIG": {"hosts": [REDIS_URL]},
        }
    }
elif DEBUG or TESTING:
    # Single process only (runserver, tests).
    CHANNEL_LAYERS = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}
else:
    raise ImproperlyConfigured(
        "REDIS_URL (or REDIS_HOST) must be set when DJANGO_DEBUG is False (WebSocket channel layer)."
    )


# CORS and CSRF: needed for browser clients and Django Admin behind a reverse proxy.

CORS_ALLOWED_ORIGINS = env("CORS_ALLOWED_ORIGINS")
CSRF_TRUSTED_ORIGINS = env("CSRF_TRUSTED_ORIGINS")


# API docs (served only when DEBUG is on, see config/urls.py)

SPECTACULAR_SETTINGS = {
    "TITLE": "Caller API",
    "DESCRIPTION": "Incoming call identification and customer history backend.",
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "ENUM_NAME_OVERRIDES": {"CallOutcomeEnum": "calls.models.CallOutcome"},
}


# Email: the MVP sends none. Print to the console during development.

if DEBUG:
    MAILERS = {"default": {"BACKEND": "django.core.mail.backends.console.EmailBackend"}}


# Production security
# Defaults strictly enforce HTTPS. When temporarily deploying on a raw EC2 IP
# over HTTP (before TLS is configured), set SECURE_SSL_REDIRECT=False in .env;
# cookie/HSTS flags follow SECURE_SSL_REDIRECT unless explicitly overridden.

if not DEBUG and not TESTING:
    SECURE_SSL_REDIRECT = env("SECURE_SSL_REDIRECT")
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_HSTS_SECONDS = env.int(
        "SECURE_HSTS_SECONDS",
        default=60 * 60 * 24 * 365 if SECURE_SSL_REDIRECT else 0,
    )
    SECURE_HSTS_INCLUDE_SUBDOMAINS = env.bool(
        "SECURE_HSTS_INCLUDE_SUBDOMAINS",
        default=SECURE_HSTS_SECONDS > 0,
    )
    SECURE_HSTS_PRELOAD = env.bool(
        "SECURE_HSTS_PRELOAD",
        default=SECURE_HSTS_SECONDS > 0,
    )
    SESSION_COOKIE_SECURE = env.bool("SESSION_COOKIE_SECURE", default=SECURE_SSL_REDIRECT)
    CSRF_COOKIE_SECURE = env.bool("CSRF_COOKIE_SECURE", default=SECURE_SSL_REDIRECT)
    SECURE_CONTENT_TYPE_NOSNIFF = True
    X_FRAME_OPTIONS = "DENY"


# Logging: structured console output collected by Docker / host logging.

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "standard": {
            "format": "[{asctime}] {levelname} {name}: {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "standard",
        },
    },
    "root": {"handlers": ["console"], "level": "WARNING" if TESTING else "INFO"},
    "loggers": {
        "django.request": {"handlers": ["console"], "level": "ERROR", "propagate": False},
        "daphne": {"handlers": ["console"], "level": "INFO", "propagate": False},
        "django.channels": {"handlers": ["console"], "level": "INFO", "propagate": False},
    },
}
