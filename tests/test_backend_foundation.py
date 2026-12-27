"""Focused tests for the Phase 4 backend foundation.

These tests use fake async lifecycle callables. They do not require a
real MongoDB connection.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.config import Settings, load_settings
from backend.main import create_app

FAKE_MONGODB_URI = "mongodb://user:fake-test-secret@127.0.0.1:27017"
FAKE_JWT_SECRET = "test-jwt-secret-for-foundation-tests-32"


async def _noop_reconcile(_scheduler: Any) -> None:
    return None


async def _noop_register(_scheduler: Any, _settings: Any) -> None:
    return None


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "app_env": "test",
        "mongodb_uri": FAKE_MONGODB_URI,
        "jwt_secret": FAKE_JWT_SECRET,
    }
    values.update(overrides)
    return Settings(**values)


class FakeLifecycle:
    def __init__(
        self,
        *,
        fail_initialize: bool = False,
        fail_shutdown: bool = False,
        cancel_shutdown: bool = False,
    ) -> None:
        self.fail_initialize = fail_initialize
        self.fail_shutdown = fail_shutdown
        self.cancel_shutdown = cancel_shutdown
        self.events: list[str] = []

    async def initialize(self) -> None:
        self.events.append("initialize")
        if self.fail_initialize:
            raise RuntimeError("fake startup failure")

    async def shutdown(self) -> None:
        self.events.append("shutdown")
        if self.cancel_shutdown:
            raise asyncio.CancelledError()
        if self.fail_shutdown:
            raise RuntimeError("fake shutdown failure")

    async def start_scheduler(self) -> None:
        self.events.append("start_scheduler")

    async def shutdown_scheduler(self) -> None:
        self.events.append("shutdown_scheduler")


def test_settings_defaults_and_secret_masking() -> None:
    settings = make_settings()

    assert settings.app_name == "PulseGuard"
    assert settings.app_env == "test"
    assert settings.host == "127.0.0.1"
    assert settings.port == 8000
    assert settings.jwt_algorithm == "HS256"
    assert settings.access_token_expire_minutes == 15
    assert FAKE_MONGODB_URI not in repr(settings)
    assert FAKE_JWT_SECRET not in repr(settings)


def test_settings_load_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("APP_NAME", "PulseGuard Test")
    monkeypatch.setenv("MONGODB_URI", FAKE_MONGODB_URI)
    monkeypatch.setenv("JWT_SECRET", FAKE_JWT_SECRET)

    settings = Settings()

    assert settings.app_name == "PulseGuard Test"
    assert settings.mongodb_uri is not None
    assert settings.mongodb_uri.get_secret_value() == FAKE_MONGODB_URI


@pytest.mark.parametrize(
    "values",
    [
        {"app_env": "production", "debug": True},
        {"app_env": "production", "mongodb_uri": None},
        {"app_env": "production", "jwt_secret": None},
    ],
)
def test_production_settings_reject_insecure_configuration(values: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        make_settings(**values)


def test_short_jwt_secret_is_rejected_without_leaking_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    short_secret = "short-secret-marker"
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("MONGODB_URI", FAKE_MONGODB_URI)
    monkeypatch.setenv("JWT_SECRET", short_secret)

    with pytest.raises(ValueError, match="Invalid backend configuration") as exc_info:
        load_settings()

    assert short_secret not in str(exc_info.value)


def test_mongodb_environment_aliases_and_database_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MONGODB_URI", raising=False)
    monkeypatch.delenv("MONGODB_DATABASE", raising=False)
    monkeypatch.setenv("MONGO_URI", FAKE_MONGODB_URI)
    monkeypatch.setenv("DB_NAME", "pulseguard_test")

    settings = Settings()

    assert settings.mongodb_uri is not None
    assert settings.mongodb_uri.get_secret_value() == FAKE_MONGODB_URI
    assert settings.mongodb_database == "pulseguard_test"

    monkeypatch.setenv("MONGODB_DATABASE", "invalid/name")
    with pytest.raises(ValidationError):
        Settings()


def test_application_metadata_and_minimal_routes() -> None:
    lifecycle = FakeLifecycle()
    app = create_app(
        settings=make_settings(),
        database_initializer=lifecycle.initialize,
        database_shutdown=lifecycle.shutdown,
        scheduler_starter=lifecycle.start_scheduler,
        scheduler_shutdown=lifecycle.shutdown_scheduler,
        monitor_jobs_reconciler=_noop_reconcile,
        notification_job_registrar=_noop_register,
    )

    assert app.title == "PulseGuard"
    assert app.version == "0.1.0"
    # Starlette >= 1.0 exposes _IncludedRouter entries without .path.
    paths = {route.path for route in app.routes if getattr(route, "path", None)}
    assert paths <= {
        "/health",
        "/readyz",
        "/openapi.json",
        "/docs",
        "/docs/oauth2-redirect",
        "/redoc",
        "/api/auth/register",
        "/api/auth/login",
        "/api/auth/logout",
        "/api/auth/send-otp",
        "/api/auth/verify-otp",
        "/api/agent/ingest",
        "/api/monitors/{monitor_id}/agent-key",
        "/api/me",
        "/api/me/status-page",
        "/api/me/dashboard",
        "/api/me/notification-settings",
        "/api/notifications",
        "/api/incidents",
        "/api/incidents/{incident_id}",
        "/api/monitors",
        "/api/monitors/{monitor_id}",
        "/api/monitors/{monitor_id}/pause",
        "/api/monitors/{monitor_id}/resume",
        "/api/monitors/{monitor_id}/check-now",
        "/api/monitors/{monitor_id}/checks",
        "/api/monitors/{monitor_id}/analytics",
        "/api/monitors/{monitor_id}/latency",
        # Prompt 4 intelligence read APIs.
        "/api/monitors/{monitor_id}/daily-analytics",
        "/api/monitors/{monitor_id}/sla",
        "/api/monitors/{monitor_id}/prediction",
        "/api/monitors/{monitor_id}/security-history",
        "/api/monitors/{monitor_id}/agent/metrics",
        "/api/monitors/{monitor_id}/agent/latest",
        # Prompt 5 AIOps read APIs.
        "/api/monitors/{monitor_id}/anomalies",
        "/api/monitors/{monitor_id}/anomalies/active",
        "/api/monitors/{monitor_id}/anomalies/{anomaly_id}",
        "/api/monitors/{monitor_id}/baselines",
        "/api/monitors/{monitor_id}/correlations",
        "/api/incidents/{incident_id}/intelligence",
        # Prompt 6 remediation control plane.
        "/api/remediation-catalog",
        "/api/monitors/{monitor_id}/remediation-policy",
        "/api/monitors/{monitor_id}/remediation-policy/disable",
        "/api/monitors/{monitor_id}/remediation-executions",
        "/api/monitors/{monitor_id}/remediation-executions/evaluate",
        "/api/remediation-executions/{execution_id}",
        "/api/remediation-executions/{execution_id}/approve",
        "/api/remediation-executions/{execution_id}/reject",
        "/status/{username}",
    }
    assert "/health" in paths


def test_health_endpoint_and_lifecycle() -> None:
    lifecycle = FakeLifecycle()
    app = create_app(
        settings=make_settings(),
        database_initializer=lifecycle.initialize,
        database_shutdown=lifecycle.shutdown,
        scheduler_starter=lifecycle.start_scheduler,
        scheduler_shutdown=lifecycle.shutdown_scheduler,
        monitor_jobs_reconciler=_noop_reconcile,
        notification_job_registrar=_noop_register,
    )

    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert lifecycle.events == ["initialize", "start_scheduler", "shutdown_scheduler", "shutdown"]


def test_startup_failure_does_not_call_shutdown() -> None:
    lifecycle = FakeLifecycle(fail_initialize=True)
    app = create_app(
        settings=make_settings(),
        database_initializer=lifecycle.initialize,
        database_shutdown=lifecycle.shutdown,
        scheduler_starter=lifecycle.start_scheduler,
        scheduler_shutdown=lifecycle.shutdown_scheduler,
        monitor_jobs_reconciler=_noop_reconcile,
        notification_job_registrar=_noop_register,
    )

    with pytest.raises(RuntimeError, match="fake startup failure"):
        with TestClient(app):
            pass

    assert lifecycle.events == ["initialize"]


def test_shutdown_failure_propagates_on_normal_exit() -> None:
    lifecycle = FakeLifecycle(fail_shutdown=True)
    app = create_app(
        settings=make_settings(),
        database_initializer=lifecycle.initialize,
        database_shutdown=lifecycle.shutdown,
        scheduler_starter=lifecycle.start_scheduler,
        scheduler_shutdown=lifecycle.shutdown_scheduler,
        monitor_jobs_reconciler=_noop_reconcile,
        notification_job_registrar=_noop_register,
    )

    async def exercise() -> None:
        async with app.router.lifespan_context(app):
            pass

    with pytest.raises(RuntimeError, match="fake shutdown failure"):
        asyncio.run(exercise())

    assert lifecycle.events == ["initialize", "start_scheduler", "shutdown_scheduler", "shutdown"]


def test_shutdown_failure_does_not_hide_original_failure() -> None:
    lifecycle = FakeLifecycle(fail_shutdown=True)
    app = create_app(
        settings=make_settings(),
        database_initializer=lifecycle.initialize,
        database_shutdown=lifecycle.shutdown,
        scheduler_starter=lifecycle.start_scheduler,
        scheduler_shutdown=lifecycle.shutdown_scheduler,
        monitor_jobs_reconciler=_noop_reconcile,
        notification_job_registrar=_noop_register,
    )

    async def exercise() -> None:
        async with app.router.lifespan_context(app):
            raise ValueError("original failure")

    with pytest.raises(ValueError, match="original failure"):
        asyncio.run(exercise())

    assert lifecycle.events == ["initialize", "start_scheduler", "shutdown_scheduler", "shutdown"]


def test_cancellation_during_cleanup_is_not_swallowed() -> None:
    lifecycle = FakeLifecycle(cancel_shutdown=True)
    app = create_app(
        settings=make_settings(),
        database_initializer=lifecycle.initialize,
        database_shutdown=lifecycle.shutdown,
        scheduler_starter=lifecycle.start_scheduler,
        scheduler_shutdown=lifecycle.shutdown_scheduler,
        monitor_jobs_reconciler=_noop_reconcile,
        notification_job_registrar=_noop_register,
    )

    async def exercise() -> None:
        async with app.router.lifespan_context(app):
            raise ValueError("original failure")

    with pytest.raises(ValueError, match="original failure"):
        asyncio.run(exercise())

    assert lifecycle.events == ["initialize", "start_scheduler", "shutdown_scheduler", "shutdown"]
