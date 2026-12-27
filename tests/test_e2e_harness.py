"""Regression tests for the real-backend E2E launcher's env parsing.

Uses synthetic temp files only -- never the developer's backend/.env.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from tests.run_e2e_backend import (
    E2E_DATABASE_ENV,
    SMTP_SETTING_KEYS,
    TEST_DATABASE,
    _apply_e2e_environment,
    _assert_smtp_disabled,
    _blocked_delivery,
    _install_no_network_delivery,
    _local_values,
    _present,
    _test_database,
)


def test_parses_plain_env_file(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("MONGO_URI=mongodb://example\n# comment\nDB_NAME=demo\n", encoding="utf-8")
    values = _local_values(env)
    assert values["MONGO_URI"] == "mongodb://example"
    assert values["DB_NAME"] == "demo"
    assert "# comment" not in values


def test_parses_file_with_utf8_bom(tmp_path: Path) -> None:
    # Windows editors commonly save with a BOM; the first key must not be
    # hidden behind \ufeff or the E2E backend cannot find MONGO_URI.
    env = tmp_path / ".env"
    env.write_bytes("\ufeffMONGO_URI=mongodb://example\nJWT_SECRET=abc\n".encode("utf-8"))
    values = _local_values(env)
    assert values["MONGO_URI"] == "mongodb://example"
    assert values["JWT_SECRET"] == "abc"
    assert all(not key.startswith("\ufeff") for key in values)


def test_missing_file_yields_empty_mapping(tmp_path: Path) -> None:
    assert _local_values(tmp_path / "absent.env") == {}


def test_e2e_database_defaults_to_integration_test(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(E2E_DATABASE_ENV, raising=False)
    assert _test_database() == TEST_DATABASE


def test_e2e_database_override_must_look_like_test(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(E2E_DATABASE_ENV, "pulseguard_docker_e2e_test")
    assert _test_database() == "pulseguard_docker_e2e_test"
    monkeypatch.setenv(E2E_DATABASE_ENV, "pulseguard")
    with pytest.raises(SystemExit):
        _test_database()


def test_e2e_environment_forces_empty_smtp_and_safe_flags(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key in SMTP_SETTING_KEYS:
        monkeypatch.setenv(key, "would-be-loaded-from-env")
    monkeypatch.setenv("MONGODB_DATABASE", "shared")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("OTP_CONSOLE_FALLBACK", "false")
    monkeypatch.setenv("DOCKER_REMEDIATION_ENABLED", "true")
    monkeypatch.setenv("REMEDIATION_KILL_SWITCH", "false")

    _apply_e2e_environment()

    assert all(os.environ[key] == "" for key in SMTP_SETTING_KEYS)
    assert os.environ["MONGODB_DATABASE"] == TEST_DATABASE
    assert os.environ["APP_ENV"] == "test"
    assert os.environ["OTP_CONSOLE_FALLBACK"] == "true"
    assert os.environ["DOCKER_REMEDIATION_ENABLED"] == "false"
    assert os.environ["REMEDIATION_KILL_SWITCH"] == "true"


def test_smtp_guard_fails_closed_when_any_credential_is_present() -> None:
    settings = SimpleNamespace(
        system_smtp_host="smtp.example.test",
        system_smtp_username=None,
        system_smtp_password=None,
        system_smtp_from=None,
    )
    with pytest.raises(SystemExit):
        _assert_smtp_disabled(settings)


def test_smtp_guard_accepts_empty_or_blank_values() -> None:
    settings = SimpleNamespace(
        system_smtp_host="",
        system_smtp_username=None,
        system_smtp_password=SecretStr(""),
        system_smtp_from="",
    )
    _assert_smtp_disabled(settings)
    assert _present(SecretStr("")) is False


def test_blocked_delivery_has_no_network_path() -> None:
    from backend.notification_providers import DeliveryError

    async def exercise() -> None:
        with pytest.raises(DeliveryError) as raised:
            await _blocked_delivery()
        assert raised.value.code == "blocked_in_e2e"

    asyncio.run(exercise())


def test_no_network_delivery_is_installed() -> None:
    import backend.notification_service as notification_service

    original = notification_service.deliver_notification
    try:
        _install_no_network_delivery()
        assert notification_service.deliver_notification is _blocked_delivery
    finally:
        notification_service.deliver_notification = original
