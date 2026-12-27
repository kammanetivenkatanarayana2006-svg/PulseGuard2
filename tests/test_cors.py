"""Focused tests for configurable CORS behavior."""

from __future__ import annotations

from typing import Iterator

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.config import Settings
from backend.main import create_app

ALLOWED_ORIGIN = "https://app.example.com"
DEV_ORIGIN_5174 = "http://127.0.0.1:5174"


def make_settings(**overrides):
    values = {
        "app_env": "test",
        "mongodb_uri": "mongodb://user:fake-test-secret@127.0.0.1:27017",
        "jwt_secret": "test-jwt-secret-for-foundation-tests-32",
        "cors_allow_origins": ALLOWED_ORIGIN,
        "cors_allow_credentials": True,
    }
    values.update(overrides)
    return Settings(**values)


def _make_app(settings: Settings):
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

    return create_app(
        settings=settings,
        database_initializer=initialize,
        database_shutdown=shutdown,
        scheduler_starter=start_scheduler,
        scheduler_shutdown=stop_scheduler,
        monitor_jobs_reconciler=reconcile,
        notification_job_registrar=register_notifications,
    )


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(_make_app(make_settings())) as test_client:
        yield test_client


@pytest.fixture
def default_client() -> Iterator[TestClient]:
    # No CORS override: exercise the shipped development defaults.
    settings = Settings(
        app_env="test",
        mongodb_uri="mongodb://user:fake-test-secret@127.0.0.1:27017",
        jwt_secret="test-jwt-secret-for-foundation-tests-32",
    )
    with TestClient(_make_app(settings)) as test_client:
        yield test_client


def test_allowed_origin_receives_cors_headers(client: TestClient) -> None:
    response = client.get("/health", headers={"Origin": ALLOWED_ORIGIN})

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == ALLOWED_ORIGIN
    assert response.headers["access-control-allow-credentials"] == "true"


def test_preflight_allows_authorization_and_content_type(client: TestClient) -> None:
    response = client.options(
        "/api/monitors",
        headers={
            "Origin": ALLOWED_ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == ALLOWED_ORIGIN
    assert "POST" in response.headers["access-control-allow-methods"]
    allowed_headers = response.headers["access-control-allow-headers"].lower()
    assert "authorization" in allowed_headers
    assert "content-type" in allowed_headers


def test_default_dev_origin_5174_login_preflight_allowed(default_client: TestClient) -> None:
    response = default_client.options(
        "/api/auth/login",
        headers={
            "Origin": DEV_ORIGIN_5174,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == DEV_ORIGIN_5174
    assert "POST" in response.headers["access-control-allow-methods"]
    assert "content-type" in response.headers["access-control-allow-headers"].lower()


def test_default_dev_origin_5175_remains_rejected(default_client: TestClient) -> None:
    response = default_client.options(
        "/api/auth/login",
        headers={
            "Origin": "http://127.0.0.1:5175",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )

    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers


def test_default_allowlist_preserves_existing_development_origins() -> None:
    settings = Settings(
        app_env="test",
        mongodb_uri="mongodb://user:fake-test-secret@127.0.0.1:27017",
        jwt_secret="test-jwt-secret-for-foundation-tests-32",
    )
    origins = [origin.strip() for origin in settings.cors_allow_origins.split(",")]
    assert DEV_ORIGIN_5174 in origins
    for existing in (
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ):
        assert existing in origins


def test_rejected_origin_gets_no_cors_permission(client: TestClient) -> None:
    response = client.get("/health", headers={"Origin": "https://evil.example.com"})
    assert "access-control-allow-origin" not in response.headers

    preflight = client.options(
        "/api/monitors",
        headers={
            "Origin": "https://evil.example.com",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert preflight.status_code == 400
    assert "access-control-allow-origin" not in preflight.headers


def test_wildcard_origin_is_rejected_by_configuration() -> None:
    with pytest.raises(ValidationError):
        make_settings(cors_allow_origins="*")


def test_production_requires_exact_https_public_cors_origins() -> None:
    import base64

    production = {
        "app_env": "production",
        "mongodb_uri": "mongodb://user:fake-test-secret@127.0.0.1:27017",
        "jwt_secret": "test-jwt-secret-for-foundation-tests-32",
        "single_instance_attested": True,
        "secret_encryption_keys": base64.b64encode(b"k" * 32).decode("ascii"),
    }
    for unsafe in (
        "http://app.example.com",
        "https://localhost",
        "https://127.0.0.1",
        "https://10.0.0.5",
        "https://app.example.com/",
        "https://app.example.com/path",
        "https://user:pass@app.example.com",
        "https://app.example.com?next=1",
        "https://app.example.com#frag",
        "https://app.example.com:notaport",
        "https://app.example.com,http://localhost:5173",
    ):
        with pytest.raises(ValidationError):
            Settings(**production, cors_allow_origins=unsafe)
    settings = Settings(
        **production,
        cors_allow_origins="https://app.example.com,https://app.example.com:8443",
    )
    assert settings.cors_allow_origins == "https://app.example.com,https://app.example.com:8443"


def test_env_example_cors_matches_shipped_development_defaults() -> None:
    from pathlib import Path

    env_example = (
        Path(__file__).resolve().parent.parent / "backend" / ".env.example"
    ).read_text(encoding="utf-8")
    entries = [
        line.split("=", 1)[1].strip()
        for line in env_example.splitlines()
        if line.startswith("CORS_ALLOW_ORIGINS=")
    ]
    assert len(entries) == 1
    settings = Settings(
        app_env="test",
        mongodb_uri="mongodb://user:fake-test-secret@127.0.0.1:27017",
        jwt_secret="test-jwt-secret-for-foundation-tests-32",
    )
    assert entries[0].split(",") == settings.cors_allow_origins.split(",")
