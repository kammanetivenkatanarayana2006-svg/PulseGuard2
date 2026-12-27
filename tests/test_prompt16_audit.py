"""Prompt 16 audit regressions: CORS dev origins, Mongo URI alias, error envelope."""

from __future__ import annotations

from typing import Iterator

import pytest
from fastapi.testclient import TestClient

from backend.config import Settings
from backend.database import get_mongodb_uri
from backend.main import create_app


def _settings(**overrides):
    values = {
        "app_env": "test",
        "mongodb_uri": "mongodb://user:fake-test-secret@127.0.0.1:27017",
        "jwt_secret": "test-jwt-secret-for-foundation-tests-32",
    }
    values.update(overrides)
    return Settings(**values)


@pytest.fixture
def client() -> Iterator[TestClient]:
    async def initialize() -> None:
        return None

    async def shutdown() -> None:
        return None

    async def start_scheduler() -> None:
        return None

    async def stop_scheduler() -> None:
        return None

    async def reconcile(_scheduler: object) -> None:
        return None

    async def register_notifications(_scheduler: object, _settings: object) -> None:
        return None

    app = create_app(
        settings=_settings(),
        database_initializer=initialize,
        database_shutdown=shutdown,
        scheduler_starter=start_scheduler,
        scheduler_shutdown=stop_scheduler,
        monitor_jobs_reconciler=reconcile,
        notification_job_registrar=register_notifications,
    )

    def boom() -> None:
        raise RuntimeError("boom-secret-marker")

    app.get("/__boom")(boom)
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


def test_default_cors_includes_loopback_ip_origin(client: TestClient) -> None:
    # Regression: opening the Vite dev server via http://127.0.0.1:5173
    # previously failed every API call (only the localhost spelling was
    # allowed by default).
    response = client.get("/health", headers={"Origin": "http://127.0.0.1:5173"})
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://127.0.0.1:5173"

    settings = _settings()
    assert "127.0.0.1:5173" in settings.cors_allow_origins
    assert "localhost:5173" in settings.cors_allow_origins


def test_unhandled_error_uses_standard_envelope_without_leaking(client: TestClient) -> None:
    response = client.get("/__boom")
    assert response.status_code == 500
    assert response.json() == {
        "error": {"code": "internal_error", "message": "Internal server error."}
    }
    assert "boom-secret-marker" not in response.text


def test_get_mongodb_uri_accepts_legacy_alias(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MONGODB_URI", raising=False)
    monkeypatch.setenv("MONGO_URI", "mongodb://legacy-alias-host:27017")
    assert get_mongodb_uri() == "mongodb://legacy-alias-host:27017"

    monkeypatch.setenv("MONGODB_URI", "mongodb://primary-host:27017")
    assert get_mongodb_uri() == "mongodb://primary-host:27017"

    monkeypatch.delenv("MONGODB_URI", raising=False)
    monkeypatch.delenv("MONGO_URI", raising=False)
    with pytest.raises(RuntimeError):
        get_mongodb_uri()
