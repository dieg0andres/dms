"""Private scanner-only development process. Never used by the normal DMS server."""
import os

from .settings import *  # noqa: F403

if not DEBUG or not (BASE_DIR / ".git").exists():
    raise RuntimeError("The phone preview requires a development checkout.")

DEBUG = False
ROOT_URLCONF = "config.phone_urls"
ALLOWED_HOSTS = [os.environ["DMS_PHONE_HOST"]]
PHONE_LOGIN = os.environ["DMS_PHONE_LOGIN"]
MIDDLEWARE = ["config.phone_urls.serve_identity", *MIDDLEWARE]
# A review opened against a task must not submit to master at the same URL.
CSRF_COOKIE_NAME = "dms_scan_main_csrf" if (BASE_DIR / ".git").is_dir() else "dms_scan_csrf"
CSRF_COOKIE_SECURE = True
SESSION_COOKIE_NAME = "dms_scan_session"
SESSION_COOKIE_SECURE = True
DATA_UPLOAD_MAX_NUMBER_FILES = 1
