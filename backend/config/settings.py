import os
from pathlib import Path
from urllib.parse import unquote, urlsplit

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent
DEV = os.getenv("TW_DEV") == "1"


def secret(name, default=""):
    if path := os.getenv(name + "_FILE"):
        return Path(path).read_text().rstrip("\r\n")
    return os.getenv(name, default)


SECRET_KEY = secret("DJANGO_SECRET_KEY")
ENCRYPTION_KEY = secret("TORRENTWATCH_ENCRYPTION_KEY")
if DEV:
    SECRET_KEY = SECRET_KEY or "development-mode-local-only-0ba6a8fc9822"
    ENCRYPTION_KEY = ENCRYPTION_KEY or "BrMJrIYVr785og0VYuOdBAbtuI2ig9LgTIgxiIlKaqQ="
elif len(SECRET_KEY) < 50 or not ENCRYPTION_KEY:
    raise ImproperlyConfigured("Set DJANGO_SECRET_KEY and TORRENTWATCH_ENCRYPTION_KEY.")

DEBUG = False
ALLOWED_HOSTS = os.getenv("ALLOWED_HOSTS", "localhost,127.0.0.1,[::1]").split(",")
CSRF_TRUSTED_ORIGINS = (
    os.getenv("CSRF_TRUSTED_ORIGINS", "").split(",") if os.getenv("CSRF_TRUSTED_ORIGINS") else []
)
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = os.getenv("TW_SECURE_COOKIES", "0" if DEV else "1") == "1"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = CSRF_COOKIE_SAMESITE = "Lax"
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
USE_TZ = True
TIME_ZONE = "UTC"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.staticfiles",
    "rest_framework",
    "drf_spectacular",
    "monitor",
]
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "static"
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.template.context_processors.csrf",
            ],
        },
    }
]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 12}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
database_url = secret("DATABASE_URL")
if database_url:
    database = urlsplit(database_url)
    if database.scheme not in {"postgres", "postgresql"}:
        raise ImproperlyConfigured("DATABASE_URL must use postgresql.")
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": unquote(database.path[1:]),
            "USER": unquote(database.username or ""),
            "PASSWORD": unquote(database.password or ""),
            "HOST": database.hostname,
            "PORT": database.port or 5432,
            "OPTIONS": {"connect_timeout": 5},
        }
    }
elif DEV:
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "dev.sqlite3"}}
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.getenv("POSTGRES_DB", "torrentwatch"),
            "USER": os.getenv("POSTGRES_USER", "torrentwatch"),
            "PASSWORD": secret("POSTGRES_PASSWORD"),
            "HOST": os.getenv("POSTGRES_HOST", "db"),
            "PORT": 5432,
            "OPTIONS": {"connect_timeout": 5},
        }
    }

REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")
CELERY_BROKER_URL = REDIS_URL
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
CELERY_TASK_IGNORE_RESULT = True
CELERY_TASK_SOFT_TIME_LIMIT = 1000
CELERY_TASK_TIME_LIMIT = 1030
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_BEAT_SCHEDULE = {
    "dispatch-due-work": {
        "task": "monitor.dispatch",
        "schedule": 10.0,
        "options": {"expires": 20},
    },
    "sync-client-states": {
        "task": "monitor.sync_states",
        "schedule": 30.0,
        "options": {"expires": 25},
    },
    "sync-tracker-topics": {
        "task": "monitor.sync_tracker",
        "schedule": 60.0,
        "options": {"expires": 55},
    },
    # Hourly pass; each icon is re-downloaded at most once a day (missing ones hourly).
    "sync-tracker-icons": {
        "task": "monitor.sync_icons",
        "schedule": 3600.0,
        "options": {"expires": 3500},
    },
}
CACHES = {
    "default": (
        {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}
        if DEV and not os.getenv("REDIS_URL")
        else {"BACKEND": "django.core.cache.backends.redis.RedisCache", "LOCATION": REDIS_URL}
    )
}
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["rest_framework.authentication.SessionAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_THROTTLE_RATES": {"login": "12/min", "operator": "60/minute"},
    "EXCEPTION_HANDLER": "monitor.api.error_response",
}
SPECTACULAR_SETTINGS = {"TITLE": "TorrentWatcher API", "VERSION": "1.0.0", "SERVE_INCLUDE_SCHEMA": False}
DATA_UPLOAD_MAX_MEMORY_SIZE = 524288
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler", "stream": "ext://sys.stdout"}},
    "loggers": {
        "httpx": {"level": "WARNING"},
        "httpcore": {"level": "WARNING"},
        "torrentwatcher": {
            "handlers": ["console"],
            "level": "DEBUG" if os.getenv("TW_DEBUG") == "1" else "INFO",
            "propagate": False,
        },
    },
}
