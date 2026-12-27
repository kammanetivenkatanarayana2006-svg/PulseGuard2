"""Focused tests for centralized rate limiting."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Iterator, Optional

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

import backend.auth as auth_module
import backend.main as main_module
import backend.status as status_module
from backend.config import Settings
from backend.main import create_app
from backend.rate_limit import (
    AUTHENTICATED_API_RATE_LIMIT,
    AUTH_RATE_LIMIT,
    CHECK_NOW_RATE_LIMIT,
    PUBLIC_STATUS_RATE_LIMIT,
    RateLimitExceeded,
    RateLimitRule,
    RateLimiter,
    client_identity,
    parse_trusted_proxy_cidrs,
    rule_for_path,
)


class FakeCollection:
    async def find_one(self, *args: Any, **kwargs: Any) -> Optional[dict[str, Any]]:
        del args, kwargs
        return None


class FakeDatabase:
    def get_collection(self, name: str) -> FakeCollection:
        del name
        return FakeCollection()


def make_settings(**overrides: Any) -> Settings:
    values = {
        "app_env": "test",
        "mongodb_uri": "mongodb://user:fake-test-secret@127.0.0.1:27017",
        "jwt_secret": "test-jwt-secret-for-foundation-tests-32",
    }
    values.update(overrides)
    return Settings(**values)


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    database = FakeDatabase()

    def get_collection(name: str) -> FakeCollection:
        return database.get_collection(name)

    monkeypatch.setattr(auth_module, "get_collection", get_collection)
    monkeypatch.setattr(status_module, "get_collection", get_collection)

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
        settings=make_settings(),
        database_initializer=initialize,
        database_shutdown=shutdown,
        scheduler_starter=start_scheduler,
        scheduler_shutdown=stop_scheduler,
        monitor_jobs_reconciler=reconcile,
        notification_job_registrar=register_notifications,
    )
    with TestClient(app) as test_client:
        yield test_client


def test_rate_limiter_enforces_limit_and_recovers() -> None:
    now = [0.0]
    limiter = RateLimiter(clock=lambda: now[0])
    rule = RateLimitRule(limit=2, window_seconds=10)

    async def exercise() -> None:
        await limiter.check("key", rule)
        await limiter.check("key", rule)
        with pytest.raises(RateLimitExceeded) as exc_info:
            await limiter.check("key", rule)
        assert exc_info.value.retry_after == 10
        now[0] = 10.1
        await limiter.check("key", rule)

    asyncio.run(exercise())


def test_rule_coverage() -> None:
    assert rule_for_path("/api/auth/register") == ("auth", AUTH_RATE_LIMIT)
    assert rule_for_path("/api/auth/login") == ("auth", AUTH_RATE_LIMIT)
    assert rule_for_path("/status/alice") == ("public_status", PUBLIC_STATUS_RATE_LIMIT)
    assert rule_for_path("/api/monitors/abc/check-now") == ("check_now", CHECK_NOW_RATE_LIMIT)
    assert rule_for_path("/api/monitors") == ("api", AUTHENTICATED_API_RATE_LIMIT)
    assert rule_for_path("/health") is None


def _request(peer: str, forwarded: Optional[str] = None) -> Request:
    headers = [(b"x-forwarded-for", forwarded.encode())] if forwarded is not None else []
    return Request(
        {
            "type": "http",
            "headers": headers,
            "client": (peer, 1234),
        }
    )


def test_proxy_headers_are_trusted_only_from_configured_proxies() -> None:
    trusted = parse_trusted_proxy_cidrs("10.0.0.0/8, 192.168.0.0/16")

    # Direct client: spoofed header is ignored.
    assert client_identity(_request("9.9.9.9", "1.2.3.4"), trusted_proxy_cidrs=trusted) == "9.9.9.9"

    # Trusted immediate peer: walk from the right past trusted proxies.
    assert client_identity(_request("10.1.1.1", "1.2.3.4"), trusted_proxy_cidrs=trusted) == "1.2.3.4"
    assert (
        client_identity(
            _request("10.1.1.1", "203.0.113.9, 192.168.1.5"),
            trusted_proxy_cidrs=trusted,
        )
        == "203.0.113.9"
    )

    # All forwarded hops are trusted: fall back to the immediate peer.
    assert (
        client_identity(
            _request("10.1.1.1", "10.2.2.2, 10.3.3.3"),
            trusted_proxy_cidrs=trusted,
        )
        == "10.1.1.1"
    )

    # Malformed forwarded chains are ignored.
    assert client_identity(_request("10.1.1.1", "not-an-ip"), trusted_proxy_cidrs=trusted) == "10.1.1.1"
    assert client_identity(_request("10.1.1.1", "1.2.3.4,,5.6.7.8"), trusted_proxy_cidrs=trusted) == "10.1.1.1"

    # No trusted proxies configured: always use the direct peer.
    assert client_identity(_request("10.1.1.1", "1.2.3.4")) == "10.1.1.1"


def test_rate_limiter_reclaims_stale_identities() -> None:
    now = [0.0]
    limiter = RateLimiter(clock=lambda: now[0])
    rule = RateLimitRule(limit=5, window_seconds=60)

    async def exercise() -> None:
        for index in range(500):
            await limiter.check(f"client-{index}", rule)
        assert limiter.tracked_keys == 500

        now[0] = 61.0
        await limiter.check("fresh-client", rule)

        assert limiter.tracked_keys == 1

    asyncio.run(exercise())


def test_invalid_trusted_proxy_configuration_is_rejected() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        make_settings(trusted_proxy_cidrs="not-a-cidr")
    # Catch-all trust would make every immediate peer "trusted" and allow
    # arbitrary X-Forwarded-For spoofing.
    for catch_all in ("0.0.0.0/0", "::/0", "10.0.0.0/8, 0.0.0.0/0"):
        with pytest.raises(ValueError):
            parse_trusted_proxy_cidrs(catch_all)
        with pytest.raises(ValidationError):
            make_settings(trusted_proxy_cidrs=catch_all)


def test_auth_and_public_status_limits_return_safe_429(client: TestClient) -> None:
    allowed_origin = "http://localhost:5173"
    for _ in range(AUTH_RATE_LIMIT.limit):
        assert (
            client.post(
                "/api/auth/login",
                json={},
                headers={"Origin": allowed_origin},
            ).status_code
            == 422
        )

    limited = client.post(
        "/api/auth/login",
        json={},
        headers={"Origin": allowed_origin},
    )
    assert limited.status_code == 429
    assert limited.json() == {
        "error": {"code": "rate_limit_exceeded", "message": "Too many requests."}
    }
    assert int(limited.headers["Retry-After"]) >= 1
    # CORS wraps the limiter so browsers can read the 429 response.
    assert limited.headers["access-control-allow-origin"] == allowed_origin

    for _ in range(PUBLIC_STATUS_RATE_LIMIT.limit):
        assert client.get("/status/nobody").status_code == 404
    public_limited = client.get("/status/nobody")
    assert public_limited.status_code == 429
    assert "Retry-After" in public_limited.headers

    # OPTIONS preflight is handled by CORS and is never rate-limited.
    for _ in range(PUBLIC_STATUS_RATE_LIMIT.limit + 10):
        preflight = client.options(
            "/api/auth/login",
            headers={
                "Origin": allowed_origin,
                "Access-Control-Request-Method": "POST",
            },
        )
        assert preflight.status_code == 200

    # Non-limited infrastructure endpoints remain usable.
    assert client.get("/health").status_code == 200


# ------------------------------------------------------------------- AUD-005

_EXPECTED_SECURITY_HEADERS = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
    "strict-transport-security": "max-age=31536000; includeSubDomains",
}
_EXPECTED_CSP = "default-src 'none'; frame-ancestors 'none'"


def _assert_response_metadata(response: Any) -> str:
    request_id = response.headers.get("x-request-id") or ""
    assert request_id and 0 < len(request_id) <= 128
    assert len(response.headers.get_list("x-request-id")) == 1
    for name, expected in _EXPECTED_SECURITY_HEADERS.items():
        assert response.headers.get(name) == expected, name
        assert len(response.headers.get_list(name)) == 1, name
    assert response.headers.get("content-security-policy") == _EXPECTED_CSP
    assert len(response.headers.get_list("content-security-policy")) == 1
    return request_id


def _build_client(monkeypatch: pytest.MonkeyPatch, **overrides: Any) -> TestClient:
    database = FakeDatabase()

    def get_collection(name: str) -> FakeCollection:
        return database.get_collection(name)

    monkeypatch.setattr(auth_module, "get_collection", get_collection)
    monkeypatch.setattr(status_module, "get_collection", get_collection)

    async def noop(*_args: Any, **_kwargs: Any) -> None:
        return None

    app = create_app(
        settings=make_settings(**overrides),
        database_initializer=noop,
        database_shutdown=noop,
        scheduler_starter=noop,
        scheduler_shutdown=noop,
        monitor_jobs_reconciler=noop,
        notification_job_registrar=noop,
    )
    return TestClient(app)


def test_aud005_normal_response_request_id_and_security_headers(client: TestClient) -> None:
    ok = client.get("/health")
    assert ok.status_code == 200
    generated = _assert_response_metadata(ok)
    assert len(generated) == 32

    echoed = client.get("/health", headers={"x-request-id": "trace-123"})
    assert echoed.status_code == 200
    assert _assert_response_metadata(echoed) == "trace-123"

    too_long = "r" * 129
    replaced = client.get("/health", headers={"x-request-id": too_long})
    assert replaced.status_code == 200
    replacement_id = _assert_response_metadata(replaced)
    assert replacement_id != too_long and len(replacement_id) == 32


def test_aud005_rate_limit_429_metadata_body_and_cors(client: TestClient) -> None:
    allowed_origin = "http://localhost:5173"
    headers = {"Origin": allowed_origin}
    observed_ids: list[str] = []

    for _ in range(AUTH_RATE_LIMIT.limit):
        resp = client.post("/api/auth/login", json={}, headers=headers)
        assert resp.status_code == 422
        assert resp.json()["error"]["code"] == "validation_failed"
        observed_ids.append(_assert_response_metadata(resp))
        assert resp.headers["access-control-allow-origin"] == allowed_origin

    limited = client.post("/api/auth/login", json={}, headers=headers)
    assert limited.status_code == 429
    assert limited.json() == {
        "error": {"code": "rate_limit_exceeded", "message": "Too many requests."}
    }
    assert int(limited.headers["Retry-After"]) >= 1
    assert limited.headers["access-control-allow-origin"] == allowed_origin
    observed_ids.append(_assert_response_metadata(limited))
    assert len(set(observed_ids)) == AUTH_RATE_LIMIT.limit + 1
    assert all(len(value) == 32 for value in observed_ids)


def test_aud005_repeated_429_requests_distinct_and_incoming_id_handling(
    client: TestClient,
) -> None:
    for _ in range(AUTH_RATE_LIMIT.limit):
        assert client.post("/api/auth/login", json={}).status_code == 422

    ids: list[str] = []
    for _ in range(3):
        ids.append(_assert_response_metadata(client.post("/api/auth/login", json={})))
    assert len(set(ids)) == 3
    assert all(len(value) == 32 for value in ids)

    echoed = client.post(
        "/api/auth/login", json={}, headers={"x-request-id": "audit-trace-42"}
    )
    assert echoed.status_code == 429
    assert _assert_response_metadata(echoed) == "audit-trace-42"

    too_long = "q" * 129
    replaced = client.post(
        "/api/auth/login", json={}, headers={"x-request-id": too_long}
    )
    assert replaced.status_code == 429
    replacement_id = _assert_response_metadata(replaced)
    assert replacement_id != too_long and len(replacement_id) == 32


def test_aud005_auth_failure_and_validation_error_metadata(client: TestClient) -> None:
    unauthorized = client.post(
        "/api/auth/login",
        json={"identifier": "nobody@example.com", "password": "irrelevant-password"},
    )
    assert unauthorized.status_code == 401
    assert unauthorized.json()["error"]["code"] == "invalid_credentials"
    _assert_response_metadata(unauthorized)

    invalid = client.post("/api/auth/login", json={})
    assert invalid.status_code == 422
    assert invalid.json()["error"]["code"] == "validation_failed"
    _assert_response_metadata(invalid)


def test_aud005_early_middleware_responses_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _build_client(
        monkeypatch,
        max_request_body_bytes=1024,
        trusted_hosts="api.example.com",
    ) as client:
        base = "http://api.example.com"
        oversized = client.post(
            f"{base}/api/auth/login",
            content=b"x" * 2000,
            headers={"Content-Type": "application/json"},
        )
        assert oversized.status_code == 413
        assert oversized.json()["error"]["code"] == "payload_too_large"
        _assert_response_metadata(oversized)

        bad_host = client.get("http://evil.example/health")
        assert bad_host.status_code == 400
        _assert_response_metadata(bad_host)

        preflight = client.options(
            f"{base}/health",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert preflight.status_code == 200
        assert preflight.headers["access-control-allow-origin"] == "http://localhost:5173"
        _assert_response_metadata(preflight)

        bad_origin = client.get(
            f"{base}/health", headers={"Origin": "http://evil.example"}
        )
        assert bad_origin.status_code == 200
        assert "access-control-allow-origin" not in bad_origin.headers
        _assert_response_metadata(bad_origin)

        missing = client.get(f"{base}/does-not-exist")
        assert missing.status_code == 404
        _assert_response_metadata(missing)


def test_aud005_exception_response_metadata(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken_collection(_name: str) -> Any:
        raise RuntimeError("internal failure secret-marker")

    with _build_client(monkeypatch) as client:
        monkeypatch.setattr(auth_module, "get_collection", broken_collection)
        with caplog.at_level(logging.INFO):
            response = client.post(
                "/api/auth/login",
                json={"identifier": "nobody@example.com", "password": "irrelevant-password"},
            )
        assert response.status_code == 500
        assert response.json()["error"]["code"] == "internal_error"
        assert "internal failure secret-marker" not in response.text
        _assert_response_metadata(response)


def test_aud005_request_id_logging_context_matches_response(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.handler.addFilter(main_module._RequestIdFilter())
    for _ in range(AUTH_RATE_LIMIT.limit):
        assert client.post("/api/auth/login", json={}).status_code == 422
    caplog.clear()

    with caplog.at_level(logging.INFO, logger="pulseguard"):
        limited = client.post("/api/auth/login", json={})
    assert limited.status_code == 429
    request_id = _assert_response_metadata(limited)
    access_logs = [
        record
        for record in caplog.records
        if "http method=" in record.getMessage() and record.name == "pulseguard"
    ]
    assert access_logs
    assert access_logs[-1].request_id == request_id


def test_aud005_rate_limit_policy_and_cors_preflight_unchanged(client: TestClient) -> None:
    origin = "http://localhost:5173"
    for _ in range(PUBLIC_STATUS_RATE_LIMIT.limit + 5):
        preflight = client.options(
            "/api/auth/login",
            headers={"Origin": origin, "Access-Control-Request-Method": "POST"},
        )
        assert preflight.status_code == 200
        _assert_response_metadata(preflight)

    for _ in range(PUBLIC_STATUS_RATE_LIMIT.limit):
        assert client.get("/status/nobody").status_code == 404
    public_limited = client.get("/status/nobody")
    assert public_limited.status_code == 429
    assert "Retry-After" in public_limited.headers
    _assert_response_metadata(public_limited)

    health = client.get("/health")
    assert health.status_code == 200
    _assert_response_metadata(health)


def test_limiter_peek_record_and_reset_semantics() -> None:
    """Phase 2 primitives behind the account-aware budgets."""
    now = [100.0]
    limiter = RateLimiter(clock=lambda: now[0])
    rule = RateLimitRule(limit=2, window_seconds=60)

    async def exercise() -> None:
        assert await limiter.is_exceeded("k", rule) is False
        # Peek must not consume budget.
        assert await limiter.is_exceeded("k", rule) is False
        assert await limiter.record("k", rule) is True
        assert await limiter.record("k", rule) is True
        assert await limiter.record("k", rule) is False
        assert await limiter.is_exceeded("k", rule) is True
        assert await limiter.retry_after("k", rule) == 60
        await limiter.reset("k")
        assert await limiter.is_exceeded("k", rule) is False
        assert await limiter.record("k", rule) is True
        # Window expiry also recovers without an explicit reset.
        now[0] += 61
        assert await limiter.is_exceeded("k", rule) is False

    asyncio.run(exercise())


def test_probe_rule_and_cors_exposed_retry_after(client: TestClient) -> None:
    from backend.rate_limit import PROBE_RATE_LIMIT

    assert rule_for_path("/readyz") == ("probe", PROBE_RATE_LIMIT)
    origin = "http://localhost:5173"
    response = client.get("/status/nobody", headers={"Origin": origin})
    assert response.status_code == 404
    assert response.headers.get("access-control-expose-headers", "").find("Retry-After") >= 0
