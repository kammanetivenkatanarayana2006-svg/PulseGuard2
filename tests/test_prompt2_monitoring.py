"""Prompt 2: assertions, SSL/header capture, shared client, concurrency."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import httpx
import pytest

import backend.check_service as check_service_module
import backend.incident_service as incident_service_module
import backend.monitoring as monitoring_module
import backend.notification_service as notification_service_module
from backend.config import Settings
from backend.main import create_app
from backend.monitoring import (
    configure_monitoring_runtime,
    create_shared_http_client,
    execute_monitor_check,
    get_shared_http_client,
    shutdown_monitoring_runtime,
)
from test_check_service import FakeDatabase, _run, _seed_monitor

PUBLIC_IP = "93.184.216.34"
SECRET_MARKER = "do-not-leak-this-value"


async def _resolver(hostname: str, port: int):
    del hostname, port
    return [PUBLIC_IP]


def _monitor(**overrides: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "url": "https://example.com/health",
        "timeout_seconds": 5,
        "success_status_codes": list(range(200, 300)),
        "failure_status_codes": [500, 502, 503, 504],
    }
    value.update(overrides)
    return value


def _run_check(config: dict[str, Any], handler, **kwargs):
    return asyncio.run(
        execute_monitor_check(
            config,
            resolver=_resolver,
            transport=httpx.MockTransport(handler),
            **kwargs,
        )
    )


# ------------------------------------------------------------- assertions

def test_keyword_found_passes():
    result = _run_check(
        _monitor(assertion_type="keyword", expected_keyword="healthy"),
        lambda req: httpx.Response(200, text="service healthy ok", request=req),
    )
    assert result.success is True
    assert result.is_failure is False
    assert result.error_code == "none"


def test_keyword_missing_fails_assertion_without_leaking_body():
    body = f"degraded {SECRET_MARKER}"
    result = _run_check(
        _monitor(assertion_type="keyword", expected_keyword="healthy"),
        lambda req: httpx.Response(200, text=body, request=req),
    )
    assert result.success is False
    assert result.is_failure is True
    assert result.outcome == "failure"
    assert result.error_code == "assertion_failed"
    assert "keyword" in (result.error_message or "")
    assert SECRET_MARKER not in (result.error_message or "")


def test_json_value_match_and_nested_path():
    config = _monitor(
        assertion_type="json",
        expected_json_path="data.ready",
        expected_json_value="true",
    )
    result = _run_check(
        config,
        lambda req: httpx.Response(200, json={"data": {"ready": True, "n": 3}}, request=req),
    )
    assert result.success is True


def test_json_key_missing_and_value_mismatch_fail():
    missing = _run_check(
        _monitor(assertion_type="json", expected_json_path="data.ready", expected_json_value="true"),
        lambda req: httpx.Response(200, json={"data": {}}, request=req),
    )
    assert missing.error_code == "assertion_failed"
    assert "not found" in (missing.error_message or "")

    mismatch = _run_check(
        _monitor(assertion_type="json", expected_json_path="status", expected_json_value="ok"),
        lambda req: httpx.Response(200, json={"status": "degraded"}, request=req),
    )
    assert mismatch.error_code == "assertion_failed"
    assert "does not match" in (mismatch.error_message or "")


def test_json_numeric_and_list_index():
    result = _run_check(
        _monitor(assertion_type="json", expected_json_path="items.1", expected_json_value="2"),
        lambda req: httpx.Response(200, json={"items": [1, 2, 3]}, request=req),
    )
    assert result.success is True


def test_invalid_json_and_empty_body_fail_assertion():
    invalid = _run_check(
        _monitor(assertion_type="json", expected_json_path="status", expected_json_value="ok"),
        lambda req: httpx.Response(200, text="not json", request=req),
    )
    assert invalid.error_code == "assertion_failed"
    assert "not valid JSON" in (invalid.error_message or "")

    empty = _run_check(
        _monitor(assertion_type="keyword", expected_keyword="x"),
        lambda req: httpx.Response(200, text="", request=req),
    )
    assert empty.error_code == "assertion_failed"


def test_oversized_body_keyword_within_limit_passes_beyond_fails():
    within = _run_check(
        _monitor(assertion_type="keyword", expected_keyword="needle"),
        lambda req: httpx.Response(200, text="needle" + "x" * 5000, request=req),
        max_body_bytes=1024,
    )
    assert within.success is True

    beyond = _run_check(
        _monitor(assertion_type="keyword", expected_keyword="needle"),
        lambda req: httpx.Response(200, text="x" * 5000 + "needle", request=req),
        max_body_bytes=1024,
    )
    assert beyond.error_code == "assertion_failed"
    assert "inspection limit" in (beyond.error_message or "")


def test_non_success_status_is_not_an_assertion_failure():
    result = _run_check(
        _monitor(assertion_type="keyword", expected_keyword="healthy"),
        lambda req: httpx.Response(503, text="healthy", request=req),
    )
    assert result.is_failure is True
    assert result.error_code == "none"
    assert result.outcome == "failure"


def test_no_assertion_body_is_not_consumed():
    class TrackingStream(httpx.AsyncByteStream):
        def __init__(self):
            self.chunks_read = 0

        async def __aiter__(self):
            for _ in range(10):
                self.chunks_read += 1
                yield b"x" * 100

        async def aclose(self):
            pass

    stream = TrackingStream()
    result = _run_check(
        _monitor(),
        lambda req: httpx.Response(200, stream=stream, request=req),
    )
    assert result.success is True
    assert stream.chunks_read == 0


def test_assertion_failure_counts_toward_threshold_and_recovers(monkeypatch):
    database = FakeDatabase()

    def fake_get_collection(name: str):
        return database.get_collection(name)

    monkeypatch.setattr(check_service_module, "get_collection", fake_get_collection)
    monkeypatch.setattr(incident_service_module, "get_collection", fake_get_collection)
    monkeypatch.setattr(notification_service_module, "get_collection", fake_get_collection)

    async def run_callback(callback):
        from test_check_service import _run_callback_inline

        return await _run_callback_inline(callback)

    monkeypatch.setattr(check_service_module, "run_in_transaction", run_callback)

    user_id, document = _seed_monitor(
        database,
        consecutive_failure_threshold=2,
        assertion_type="keyword",
        expected_keyword="healthy",
    )

    def degraded(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="degraded", request=request)

    def healthy(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="healthy", request=request)

    _run(database, document["_id"], user_id, degraded)
    stored = database.get_collection("monitors").documents[0]
    assert stored["status"] == "DOWN"
    assert stored["consecutive_failed_checks"] == 1
    assert database.get_collection("incidents").documents == []

    _run(database, document["_id"], user_id, degraded)
    stored = database.get_collection("monitors").documents[0]
    assert stored["consecutive_failed_checks"] == 2
    incidents = database.get_collection("incidents").documents
    assert len(incidents) == 1
    assert incidents[0]["status"] == "OPEN"
    pings = database.get_collection("ping_logs").documents
    assert all(p["error_code"] == "assertion_failed" for p in pings)

    _run(database, document["_id"], user_id, healthy)
    stored = database.get_collection("monitors").documents[0]
    assert stored["status"] == "UP"
    assert stored["consecutive_failed_checks"] == 0
    assert database.get_collection("incidents").documents[0]["status"] == "RESOLVED"


# ------------------------------------------------------- SSL/header audit

class _FakeSslObject:
    def __init__(self, cert: dict):
        self._cert = cert

    def getpeercert(self) -> dict:
        return self._cert


def _cert_for(days: int) -> dict:
    expiry = datetime.now(timezone.utc) + timedelta(days=days)
    return {"notAfter": expiry.strftime("%b %d %H:%M:%S %Y GMT")}


def _audit_handler(cert_days: Optional[int], headers: dict[str, str]):
    def handler(req: httpx.Request) -> httpx.Response:
        extensions = {}
        if cert_days is not None:
            extensions["ssl_object"] = _FakeSslObject(_cert_for(cert_days))
        return httpx.Response(200, text="ok", headers=headers, request=req, extensions=extensions)

    return handler


ALL_HEADERS = {
    "Strict-Transport-Security": "max-age=31536000",
    "Content-Security-Policy": "default-src 'self'",
    "X-Frame-Options": "DENY",
}


def test_valid_certificate_and_all_headers_grade_a_plus():
    result = _run_check(_monitor(), _audit_handler(90, ALL_HEADERS))
    assert result.success is True
    assert result.ssl_days_remaining is not None and result.ssl_days_remaining >= 89
    assert result.certificate_expiry is not None
    assert result.hsts_present is True
    assert result.csp_present is True
    assert result.x_frame_options_present is True
    assert result.security_grade == "A+"


def test_expired_certificate_grades_d_but_availability_unchanged():
    result = _run_check(_monitor(), _audit_handler(-3, ALL_HEADERS))
    assert result.success is True
    assert result.ssl_days_remaining is not None and result.ssl_days_remaining < 0
    assert result.security_grade == "D"


def test_missing_headers_captured():
    result = _run_check(_monitor(), _audit_handler(90, {}))
    assert result.hsts_present is False
    assert result.csp_present is False
    assert result.x_frame_options_present is False
    assert result.security_grade == "D"


def test_csp_frame_ancestors_counts_as_frame_protection():
    headers = {"Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'"}
    result = _run_check(_monitor(), _audit_handler(90, headers))
    assert result.x_frame_options_present is True
    assert result.csp_present is True


def test_non_https_has_no_certificate_fields():
    result = _run_check(
        _monitor(url="http://example.com/health"),
        lambda req: httpx.Response(200, text="ok", headers=ALL_HEADERS, request=req),
    )
    assert result.success is True
    assert result.ssl_days_remaining is None
    assert result.certificate_expiry is None
    assert result.security_grade is None


def test_uncaptured_certificate_is_none_not_fabricated():
    result = _run_check(
        _monitor(),
        lambda req: httpx.Response(200, text="ok", headers=ALL_HEADERS, request=req),
    )
    assert result.ssl_days_remaining is None
    assert result.security_grade is None
    assert result.hsts_present is True


# ------------------------------------------------------ shared HTTP client

def _settings(**overrides):
    values: dict[str, Any] = {
        "app_env": "test",
        "mongodb_uri": "mongodb://user:fake@127.0.0.1:27017",
        "jwt_secret": "test-jwt-secret-for-foundation-tests-32",
    }
    values.update(overrides)
    return Settings(**values)


def test_shared_client_limits_and_keepalive_safety_default():
    client = create_shared_http_client(_settings())
    try:
        pool = client._transport._pool  # httpx internals (precedent: tests access privates)
        assert pool._max_connections == 150
        # Deliberately 0: httpcore pools by IP origin, not SNI.
        assert pool._max_keepalive_connections == 0
        assert client.is_closed is False
    finally:
        asyncio.run(client.aclose())
    assert client.is_closed is True


def test_shared_client_lifecycle_via_lifespan():
    async def initialize() -> None:
        return None

    async def shutdown() -> None:
        return None

    async def noop_reconcile(_s) -> None:
        return None

    async def noop_register(_s, _settings) -> None:
        return None

    from fastapi.testclient import TestClient

    app = create_app(
        settings=_settings(),
        database_initializer=initialize,
        database_shutdown=shutdown,
        monitor_jobs_reconciler=noop_reconcile,
        notification_job_registrar=noop_register,
        aggregation_job_registrar=noop_register,
    )
    with TestClient(app) as client:
        assert app.state.http_client is not None
        assert get_shared_http_client() is app.state.http_client
        assert client.get("/health").status_code == 200
    assert app.state.http_client is None
    assert get_shared_http_client() is None


def test_explicit_client_is_reused_and_not_closed_by_check():
    async def exercise():
        mock_client = httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(200, text="ok", request=req)
            )
        )
        try:
            result = await execute_monitor_check(
                _monitor(), resolver=_resolver, client=mock_client
            )
            assert result.success is True
            assert mock_client.is_closed is False
        finally:
            await mock_client.aclose()

    asyncio.run(exercise())


def test_runtime_configure_and_shutdown_registry():
    async def exercise():
        client = configure_monitoring_runtime(_settings(monitor_check_concurrency=7))
        try:
            assert get_shared_http_client() is client
            assert monitoring_module._runtime_concurrency == 7
        finally:
            await shutdown_monitoring_runtime()
        assert get_shared_http_client() is None
        assert client.is_closed is True

    asyncio.run(exercise())


class _CountingTransport(httpx.AsyncBaseTransport):
    def __init__(self):
        self.current = 0
        self.maximum = 0
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.current += 1
        self.maximum = max(self.maximum, self.current)
        self.started.set()
        try:
            await self.release.wait()
            return httpx.Response(200, text="ok", request=request)
        finally:
            self.current -= 1


def test_concurrency_never_exceeds_limit():
    transport = _CountingTransport()

    async def exercise():
        tasks = [
            asyncio.create_task(
                execute_monitor_check(
                    _monitor(), resolver=_resolver, transport=transport, concurrency_limit=2
                )
            )
            for _ in range(6)
        ]
        await transport.started.wait()
        await asyncio.sleep(0.05)
        transport.release.set()
        results = await asyncio.gather(*tasks)
        assert all(r.success for r in results)

    asyncio.run(exercise())
    assert transport.maximum <= 2


def test_cancellation_while_waiting_for_slot_consumes_nothing():
    transport = _CountingTransport()

    async def exercise():
        first = asyncio.create_task(
            execute_monitor_check(
                _monitor(), resolver=_resolver, transport=transport, concurrency_limit=1
            )
        )
        await transport.started.wait()
        second = asyncio.create_task(
            execute_monitor_check(
                _monitor(), resolver=_resolver, transport=transport, concurrency_limit=1
            )
        )
        await asyncio.sleep(0.05)
        second.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second
        transport.release.set()
        result = await first
        assert result.success is True

    asyncio.run(exercise())
    assert transport.maximum == 1
