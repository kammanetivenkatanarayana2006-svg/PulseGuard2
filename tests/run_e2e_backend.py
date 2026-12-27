"""Run the real PulseGuard backend for Playwright E2E tests.

Reads local MongoDB settings from backend/.env without printing them and
always selects the dedicated Atlas test database.
"""

from __future__ import annotations

import base64
import os
import secrets
import sys
from pathlib import Path

import uvicorn

REPO_ROOT = Path(__file__).resolve().parents[1]
TEST_DATABASE = "pulseguard_integration_test"
E2E_DATABASE_ENV = "PULSEGUARD_E2E_DATABASE"
SMTP_SETTING_KEYS = (
    "SYSTEM_SMTP_HOST",
    "SYSTEM_SMTP_USERNAME",
    "SYSTEM_SMTP_PASSWORD",
    "SYSTEM_SMTP_FROM",
)


def _test_database() -> str:
    """Return the dedicated E2E database, optionally overridden by env.

    A Linux/WSL2 E2E backend must not share a database with the running
    Windows backend (two schedulers would duplicate checks). The override
    is still required to look like a test database.
    """

    name = os.environ.get(E2E_DATABASE_ENV, TEST_DATABASE).strip()
    if "test" not in name or not name.replace("_", "").replace("-", "").isalnum():
        raise SystemExit("Refusing to run E2E against a non-test database.")
    return name


def _apply_e2e_environment(database_name: str = TEST_DATABASE) -> None:
    """Force the isolated E2E process environment.

    Keys are assigned even when empty: assigning an empty value to a
    PowerShell environment variable removes it, after which python-dotenv
    (override=False) would refill it from backend/.env. Creating the keys
    here in Python keeps them present and empty.
    """

    os.environ["MONGODB_DATABASE"] = database_name
    os.environ["APP_ENV"] = "test"
    for key in SMTP_SETTING_KEYS:
        os.environ[key] = ""
    os.environ["OTP_CONSOLE_FALLBACK"] = "true"
    os.environ["DOCKER_REMEDIATION_ENABLED"] = "false"
    os.environ["REMEDIATION_KILL_SWITCH"] = "true"


def _present(value: object) -> bool:
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    return bool(value)


def _assert_smtp_disabled(settings: object) -> None:
    """Fail closed instead of starting an E2E backend with real SMTP."""

    configured = any(
        _present(getattr(settings, field, None))
        for field in (
            "system_smtp_host",
            "system_smtp_username",
            "system_smtp_password",
            "system_smtp_from",
        )
    )
    if configured:
        raise SystemExit(
            "Refusing to start E2E backend: external SMTP delivery is configured."
        )


async def _blocked_delivery(*_args: object, **_kwargs: object) -> None:
    """E2E-only delivery stub: records a failure without any network access."""

    from backend.notification_providers import DeliveryError

    raise DeliveryError("blocked_in_e2e")


def _install_no_network_delivery() -> None:
    import backend.notification_service as notification_service

    notification_service.deliver_notification = _blocked_delivery


def _local_values(env_path: Path | None = None) -> dict[str, str]:
    values: dict[str, str] = {}
    env_path = env_path or REPO_ROOT / "backend" / ".env"
    if env_path.exists():
        # utf-8-sig: a leading BOM (common in files saved by Windows editors)
        # would otherwise prefix the first key and hide it from this parser.
        for line in env_path.read_text(encoding="utf-8-sig").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip()
    return values


def main() -> None:
    local = _local_values()
    uri = os.environ.get("MONGODB_URI") or local.get("MONGO_URI") or local.get("MONGODB_URI")
    if not uri:
        raise SystemExit("MongoDB URI is not configured.")
    database_name = _test_database()

    os.environ["MONGODB_URI"] = uri
    _apply_e2e_environment(database_name)
    os.environ.setdefault(
        "JWT_SECRET",
        local.get("JWT_SECRET") or secrets.token_urlsafe(48),
    )
    os.environ.setdefault(
        "SECRET_ENCRYPTION_KEYS",
        base64.b64encode(secrets.token_bytes(32)).decode("ascii"),
    )
    os.environ.setdefault(
        "CORS_ALLOW_ORIGINS",
        "http://127.0.0.1:5173,http://localhost:5173",
    )
    os.chdir(REPO_ROOT)
    sys.path.insert(0, str(REPO_ROOT))

    from backend.main import app

    _assert_smtp_disabled(app.state.settings)
    _install_no_network_delivery()
    if os.environ.get("PULSEGUARD_E2E_DOCKER_TRANSPORT") == "1":
        from tests.e2e_docker_transport import install

        install()
    uvicorn.run(app, host="127.0.0.1", port=8001, log_level="warning")


if __name__ == "__main__":
    main()
