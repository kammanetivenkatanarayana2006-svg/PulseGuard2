"""Prompt 9 hardening regression tests: security headers, request IDs,
body limits, readiness, production docs gating, single-instance
attestation, and trusted-host enforcement."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

import backend.main as main_module
from backend.config import Settings
from backend.main import create_app

FAKE_MONGODB_URI = "mongodb://user:fake-test-secret@127.0.0.1:27017"
FAKE_JWT_SECRET = "test-jwt-secret-for-foundation-tests-32"


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "app_env": "test",
        "mongodb_uri": FAKE_MONGODB_URI,
        "jwt_secret": FAKE_JWT_SECRET,
    }
    values.update(overrides)
    return Settings(**values)


async def _noop(_s: Any) -> None:
    return None


async def _noop_register(_s: Any, _st: Any) -> None:
    return None


@pytest.fixture
def client() -> Iterator[TestClient]:
    async def initialize() -> None:
        return None

    async def shutdown() -> None:
        return None

    app = create_app(
        settings=make_settings(),
        database_initializer=initialize,
        database_shutdown=shutdown,
        monitor_jobs_reconciler=_noop,
        notification_job_registrar=_noop_register,
        remediation_job_registrar=_noop_register,
    )
    with TestClient(app) as tc:
        yield tc


def test_security_headers_and_request_id(client: TestClient):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert r.headers.get("x-frame-options") == "DENY"
    assert r.headers.get("referrer-policy") == "no-referrer"
    assert "strict-transport-security" in r.headers
    assert r.headers.get("x-request-id")
    assert r.headers.get("content-security-policy", "").startswith("default-src 'none'")


def test_request_id_echoed_when_supplied(client: TestClient):
    r = client.get("/health", headers={"x-request-id": "trace-123"})
    assert r.headers.get("x-request-id") == "trace-123"


def test_body_too_large_rejected():
    async def initialize() -> None:
        return None

    async def shutdown() -> None:
        return None

    app = create_app(
        settings=make_settings(max_request_body_bytes=1024),
        database_initializer=initialize,
        database_shutdown=shutdown,
        monitor_jobs_reconciler=_noop,
        notification_job_registrar=_noop_register,
        remediation_job_registrar=_noop_register,
    )
    with TestClient(app) as tc:
        r = tc.post("/api/auth/login", json={"identifier": "x" * 5000, "password": "y" * 5000})
        assert r.status_code == 413
        assert r.json()["error"]["code"] == "payload_too_large"


class _FakeDb:
    async def command(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"ok": 1.0}


def test_readyz_ready_and_not_ready(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(main_module, "get_database", lambda: _FakeDb())
    monkeypatch.setattr(main_module, "is_scheduler_running", lambda: True)
    r = client.get("/readyz")
    assert r.status_code == 200 and r.json() == {"status": "ready", "checks": {"database": True, "scheduler": True}}

    monkeypatch.setattr(main_module, "get_database", lambda: (_ for _ in ()).throw(RuntimeError("down")))
    r = client.get("/readyz")
    assert r.status_code == 503 and r.json()["status"] == "not_ready" and r.json()["checks"]["database"] is False


import base64

_ENC = base64.b64encode(b"k" * 32).decode()


def test_production_requires_single_instance_attestation():
    with pytest.raises(ValidationError):
        make_settings(app_env="production", secret_encryption_keys=_ENC)
    settings = make_settings(
        app_env="production",
        secret_encryption_keys=_ENC,
        single_instance_attested=True,
        cors_allow_origins="https://app.example.com",
    )
    assert settings.single_instance_attested is True


def test_production_disables_docs():
    async def initialize() -> None:
        return None

    async def shutdown() -> None:
        return None

    app = create_app(
        settings=make_settings(
            app_env="production",
            single_instance_attested=True,
            secret_encryption_keys=_ENC,
            cors_allow_origins="https://app.example.com",
        ),
        database_initializer=initialize,
        database_shutdown=shutdown,
        monitor_jobs_reconciler=_noop,
        notification_job_registrar=_noop_register,
        remediation_job_registrar=_noop_register,
    )
    with TestClient(app) as tc:
        assert tc.get("/docs").status_code == 404
        assert tc.get("/openapi.json").status_code == 404
        assert tc.get("/health").status_code == 200


def test_trusted_hosts_enforced():
    async def initialize() -> None:
        return None

    async def shutdown() -> None:
        return None

    app = create_app(
        settings=make_settings(trusted_hosts="api.example.com"),
        database_initializer=initialize,
        database_shutdown=shutdown,
        monitor_jobs_reconciler=_noop,
        notification_job_registrar=_noop_register,
        remediation_job_registrar=_noop_register,
    )
    with TestClient(app) as tc:
        assert tc.get("/health", headers={"host": "api.example.com"}).status_code == 200
        assert tc.get("/health", headers={"host": "evil.example.com"}).status_code == 400


def test_requirements_include_dotenv():
    text = Path(__file__).resolve().parent.parent.joinpath("backend", "requirements.txt").read_text(encoding="utf-8")
    assert "python-dotenv==" in text


def _small_limit_app() -> Any:
    async def initialize() -> None:
        return None

    async def shutdown() -> None:
        return None

    return create_app(
        settings=make_settings(max_request_body_bytes=1024),
        database_initializer=initialize,
        database_shutdown=shutdown,
        monitor_jobs_reconciler=_noop,
        notification_job_registrar=_noop_register,
        remediation_job_registrar=_noop_register,
    )


def test_chunked_body_over_limit_rejected_with_envelope_and_headers():
    """Phase 2: actual-bytes enforcement covers chunked/no-length bodies."""
    app = _small_limit_app()

    def chunks():
        yield b"x" * 700
        yield b"x" * 700

    with TestClient(app) as tc:
        r = tc.post("/api/auth/login", content=chunks(), headers={"Content-Type": "application/json"})
        assert r.status_code == 413
        assert r.json()["error"]["code"] == "payload_too_large"
        assert r.headers.get("x-content-type-options") == "nosniff"
        assert r.headers.get("x-request-id")


def test_chunked_body_within_limit_reaches_handler():
    app = _small_limit_app()

    def chunks():
        yield b"{"
        yield b"}"

    with TestClient(app) as tc:
        r = tc.post("/health", content=chunks())
        # 405 (POST not defined on /health) proves the replayed body
        # reached routing instead of being rejected or mangled; either
        # way it must not be a 413.
        assert r.status_code != 413


def test_extremely_long_digit_content_length_rejected_not_500():
    """Phase 2: a >4300-digit Content-Length must not crash int() parsing."""
    import asyncio

    app = _small_limit_app()
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/auth/login",
        "raw_path": b"/api/auth/login",
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"testserver"),
            (b"content-length", b"9" * 5000),
            (b"content-type", b"application/json"),
        ],
        "client": ("testclient", 50000),
        "server": ("testserver", 80),
    }
    sent: list[dict[str, Any]] = []
    delivered = False

    async def receive() -> dict[str, Any]:
        nonlocal delivered
        if not delivered:
            delivered = True
            return {"type": "http.request", "body": b"{}", "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    starts = [m for m in sent if m["type"] == "http.response.start"]
    assert starts and starts[0]["status"] == 413


def test_api_responses_carry_permissions_policy_and_no_store():
    app = _small_limit_app()
    with TestClient(app) as tc:
        r = tc.get("/api/me")
        assert r.status_code == 401
        assert r.headers.get("permissions-policy") == "camera=(), microphone=(), geolocation=()"
        assert r.headers.get("cache-control") == "no-store"
