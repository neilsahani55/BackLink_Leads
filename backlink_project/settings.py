"""Django settings for backlink_project."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ.get(
    "DJANGO_SECRET_KEY",
    "django-insecure-change-me-in-production-backlink-lead-app-2024",
)

DEBUG = os.environ.get("DJANGO_DEBUG", "True").lower() in ("true", "1", "yes")

ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "*").split(",")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "leads",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "backlink_project.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "backlink_project.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
        "OPTIONS": {
            "timeout": 30,  # seconds to wait for lock before raising OperationalError
        },
    }
}

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"

MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --- Scraper settings (used by providers/pipeline) ---
SCRAPER_USER_AGENT = os.environ.get(
    "USER_AGENT", "BacklinkLeadApp/1.0 (sushily@mcmbpo.com)"
)
SCRAPER_REQUEST_TIMEOUT = int(os.environ.get("REQUEST_TIMEOUT_SECONDS", "15"))
SCRAPER_MAX_CONCURRENT = int(os.environ.get("MAX_CONCURRENT_REQUESTS", "2"))
SCRAPER_RATE_LIMIT = float(os.environ.get("REQUESTS_PER_SECOND_PER_HOST", "1.0"))
SCRAPER_CACHE_TTL_HOURS = int(os.environ.get("CACHE_TTL_HOURS", "720"))
SCRAPER_COMMON_CRAWL_INDEX = os.environ.get("COMMON_CRAWL_INDEX", "")

# --- NVIDIA AI (for keyword expansion + contact extraction) ---
NVIDIA_API_KEY = os.environ.get(
    "NVIDIA_API_KEY",
    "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",
)
AI_ENABLED = bool(NVIDIA_API_KEY)

# Apollo removed — using pure scraping + web search for all contact data

# --- Authentication ---
LOGIN_URL = "/login/"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/login/"
