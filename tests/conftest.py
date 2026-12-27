"""Test environment setup for backend foundation tests.

The tests use fake database lifecycle callables and do not connect to
MongoDB. They still import and exercise the real installed PyMongo
async modules required by ``backend/database.py``. This module must
not install stub or fake ``pymongo`` modules into ``sys.modules``:
if the pinned dependency is unavailable, collection fails with an
explicit setup error instead of silently masking the problem.
"""

from __future__ import annotations

import os


os.environ["APP_ENV"] = "test"
os.environ["MONGODB_URI"] = "mongodb://user:fake-test-secret@127.0.0.1:27017"
os.environ["JWT_SECRET"] = "test-jwt-secret-for-foundation-tests-32"

# Isolate tests from a developer-local backend/.env: Settings sources
# include os.environ, and load_settings() pulls backend/.env into the
# process with override=False, so values already present here win.
# Without these pins, a local .env that enables the OTP console
# fallback, sets the remediation kill switch, or provides encryption
# keys (all legitimate local settings) leaks into unrelated tests.
os.environ["OTP_CONSOLE_FALLBACK"] = "false"
os.environ["APP_BASE_URL"] = ""
os.environ["REMEDIATION_KILL_SWITCH"] = "false"
os.environ["DOCKER_REMEDIATION_ENABLED"] = "false"
os.environ["SECRET_ENCRYPTION_KEYS"] = ""
os.environ["SYSTEM_SMTP_HOST"] = ""
os.environ["SYSTEM_SMTP_USERNAME"] = ""
os.environ["SYSTEM_SMTP_PASSWORD"] = ""
os.environ["SYSTEM_SMTP_FROM"] = ""
# Isolate tests from a developer-local backend/.env for CORS too: the
# shipped Settings default allows the 5174 loopback dev origin (and
# both 3000 spellings), while backend/.env overrides with a reduced
# list. Pin the shipped default so default-allowlist tests see it.
os.environ["CORS_ALLOW_ORIGINS"] = (
    "http://localhost:5173,http://127.0.0.1:5173,"
    "http://127.0.0.1:5174,http://localhost:3000,http://127.0.0.1:3000"
)

# Prompt 10: bumped with the cryptography/PyJWT/Starlette security
# upgrade (pip-audit advisories against pymongo 4.10.1). Keep this in
# sync with backend/requirements.txt.
_PINNED_PYMongo_VERSION = "4.20.3"


def _require_pinned_pymongo_async() -> None:
    """Require the pinned PyMongo version and its real async modules."""

    try:
        import pymongo
    except ImportError:
        raise RuntimeError(
            "PyMongo is not installed. Install the pinned test environment "
            "from backend/requirements.txt (pymongo==4.20.3)."
        ) from None

    if pymongo.__version__ != _PINNED_PYMongo_VERSION:
        raise RuntimeError(
            "Incorrect PyMongo version for tests: "
            f"expected {_PINNED_PYMongo_VERSION}, found {pymongo.__version__}. "
            "Install the pinned test environment from backend/requirements.txt."
        )

    try:
        import pymongo.asynchronous.collection  # noqa: F401
        import pymongo.asynchronous.database  # noqa: F401
        import pymongo.asynchronous.mongo_client  # noqa: F401
    except ImportError:
        raise RuntimeError(
            "PyMongo async modules are unavailable. Install the pinned test "
            "environment from backend/requirements.txt (pymongo==4.10.1)."
        ) from None


_require_pinned_pymongo_async()
