"""Deterministic tests for single-check monitoring execution.

DNS and HTTP transport are mocked. No external website or MongoDB is used.
"""

from __future__ import annotations

import asyncio
import socket
import ssl
import time
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime
from typing import Any, Optional

import httpx
import pytest

from backend.monitoring import _default_transport, execute_monitor_check

PUBLIC_IP = "93.184.216.34"
OTHER_PUBLIC_IP = "8.8.8.8"
SECRET_MARKER = "do-not-leak-this-value"


def make_resolver(
    mapping: dict[str, Any],
    calls: Optional[list[tuple[str, int]]] = None,
) -> Callable[[str, int], Awaitable[Iterable[str]]]:
    async def resolver(hostname: str, port: int) -> Iterable[str]:
        if calls is not None:
            calls.append((hostname, port))
        result = mapping.get(hostname, [PUBLIC_IP])
        if isinstance(result, BaseException):
            raise result
        return result

    return resolver


def monitor(**overrides: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "url": "https://example.com/health",
        "timeout_seconds": 5,
        "success_status_codes": list(range(200, 300)),
        "failure_status_codes": [500, 502, 503, 504],
    }
    value.update(overrides)
    return value


def run_check(
    config: dict[str, Any],
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    resolver: Optional[Callable[[str, int], Awaitable[Iterable[str]]]] = None,
    max_redirects: int = 5,
):
    transport = httpx.MockTransport(handler)
    return asyncio.run(
        execute_monitor_check(
            config,
            resolver=resolver or make_resolver({"example.com": [PUBLIC_IP]}),
            transport=transport,
            max_redirects=max_redirects,
        )
    )


def test_successful_response_uses_pinned_ip_host_and_sni() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        time.sleep(0.02)
        return httpx.Response(200, text="ok", request=request)

    result = run_check(monitor(), handler)

    assert result.success is True
    assert result.outcome == "success"
    assert result.is_failure is False
    assert result.status_code == 200
    assert result.error_code == "none"
    assert result.error_message is None
    assert result.latency_ms is not None and result.latency_ms >= 15
    assert isinstance(result.checked_at, datetime)
    assert len(requests) == 1
    assert requests[0].url.host == PUBLIC_IP
    assert requests[0].url.path == "/health"
    assert requests[0].headers["host"] == "example.com"
    assert requests[0].extensions["sni_hostname"] == "example.com"


def test_custom_success_status_code() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(204, request=request)

    result = run_check(monitor(success_status_codes=[204]), handler)

    assert result.success is True
    assert result.status_code == 204
    assert result.outcome == "success"


def test_response_outside_success_codes_can_be_neutral() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, request=request)

    result = run_check(monitor(), handler)

    assert result.success is False
    assert result.is_failure is False
    assert result.outcome == "neutral"
    assert result.status_code == 404
    assert result.error_code == "none"


def test_configured_failure_status_code_is_failed_check() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, request=request)

    result = run_check(monitor(), handler)

    assert result.success is False
    assert result.is_failure is True
    assert result.outcome == "failure"
    assert result.status_code == 503
    assert result.error_code == "none"
    assert result.error_message == "HTTP response status is configured as a failure."


def test_connection_refused_is_classified_without_leaking_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        error = httpx.ConnectError(f"refused {SECRET_MARKER}", request=request)
        error.__cause__ = OSError(111, "Connection refused")
        raise error

    result = run_check(monitor(), handler)

    assert result.success is False
    assert result.is_failure is True
    assert result.status_code is None
    assert result.latency_ms is None
    assert result.error_code == "connection_refused"
    assert SECRET_MARKER not in repr(result)


def test_generic_connection_error_is_classified_safely() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"failed {SECRET_MARKER}", request=request)

    result = run_check(monitor(), handler)

    assert result.error_code == "connection_error"
    assert SECRET_MARKER not in repr(result)


def test_timeout_is_classified() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(f"timeout {SECRET_MARKER}", request=request)

    result = run_check(monitor(), handler)

    assert result.error_code == "timeout"
    assert result.status_code is None
    assert result.latency_ms is None
    assert SECRET_MARKER not in repr(result)


def test_invalid_response_is_connection_error_without_details() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.DecodingError(f"bad response {SECRET_MARKER}", request=request)

    result = run_check(monitor(), handler)

    assert result.error_code == "connection_error"
    assert SECRET_MARKER not in repr(result)


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/health",
        "https://user:pass@example.com/health",
        "https://exa mple.com/health",
        "not a url",
    ],
)
def test_invalid_or_unsupported_url_does_not_use_transport(url: str) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, request=request)

    result = run_check(monitor(url=url), handler)

    assert result.error_code == "invalid_url"
    assert result.is_failure is True
    assert calls == []


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/health",
        "http://[::1]/health",
        "http://10.0.0.5/health",
        "http://172.16.0.5/health",
        "http://192.168.1.5/health",
        "http://169.254.1.5/health",
        "http://224.0.0.1/health",
        "http://240.0.0.1/health",
        "http://[fe80::1]/health",
        "http://[fd00::1]/health",
    ],
)
def test_private_and_loopback_literals_are_rejected_before_transport(url: str) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, request=request)

    resolver_calls: list[tuple[str, int]] = []
    result = run_check(
        monitor(url=url),
        handler,
        resolver=make_resolver({}, resolver_calls),
    )

    assert result.error_code == "ssrf_violation"
    assert result.is_failure is True
    assert calls == []
    assert resolver_calls == []


def test_dns_mixed_public_and_private_results_are_rejected() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, request=request)

    result = run_check(
        monitor(url="https://mixed.example.com/health"),
        handler,
        resolver=make_resolver({"mixed.example.com": [PUBLIC_IP, "10.0.0.1"]}),
    )

    assert result.error_code == "ssrf_violation"
    assert calls == []


def test_dns_failure_is_classified_without_transport() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, request=request)

    result = run_check(
        monitor(url="https://missing.example.com/health"),
        handler,
        resolver=make_resolver(
            {"missing.example.com": socket.gaierror("simulated DNS failure")}
        ),
    )

    assert result.error_code == "dns_resolution_failed"
    assert calls == []


def test_dns_rebinding_second_resolution_is_not_used_for_connection() -> None:
    resolver_calls: list[tuple[str, int]] = []
    responses = iter([[PUBLIC_IP], ["10.0.0.1"]])

    async def changing_resolver(hostname: str, port: int) -> list[str]:
        resolver_calls.append((hostname, port))
        return next(responses)

    seen_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        return httpx.Response(200, request=request)

    result = run_check(monitor(), handler, resolver=changing_resolver)

    assert result.success is True
    assert resolver_calls == [("example.com", 443)]
    assert seen_requests[0].url.host == PUBLIC_IP


def test_unsafe_redirect_is_rejected_without_second_request() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            302,
            headers={"Location": "https://private.example.com/next"},
            request=request,
        )

    result = run_check(
        monitor(),
        handler,
        resolver=make_resolver(
            {
                "example.com": [PUBLIC_IP],
                "private.example.com": ["192.168.1.10"],
            }
        ),
    )

    assert result.error_code == "ssrf_violation"
    assert result.status_code == 302
    assert result.is_failure is True
    assert len(requests) == 1


def test_safe_redirect_to_different_public_host_is_followed() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.host == PUBLIC_IP:
            return httpx.Response(
                302,
                headers={"Location": "https://other.example.com/final"},
                request=request,
            )
        return httpx.Response(200, request=request)

    result = run_check(
        monitor(),
        handler,
        resolver=make_resolver(
            {
                "example.com": [PUBLIC_IP],
                "other.example.com": [OTHER_PUBLIC_IP],
            }
        ),
    )

    assert result.success is True
    assert result.status_code == 200
    assert [request.url.host for request in requests] == [PUBLIC_IP, OTHER_PUBLIC_IP]
    assert [request.headers["host"] for request in requests] == [
        "example.com",
        "other.example.com",
    ]
    assert all("authorization" not in request.headers for request in requests)
    assert all("cookie" not in request.headers for request in requests)
    assert requests[1].extensions["sni_hostname"] == "other.example.com"


def test_redirect_limit_is_enforced() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            302,
            headers={"Location": "https://example.com/next"},
            request=request,
        )

    result = run_check(monitor(), handler, max_redirects=2)

    assert result.is_failure is True
    assert result.error_code == "connection_error"
    assert result.error_message == "Too many redirects."
    assert result.status_code == 302
    assert len(requests) == 3


def test_default_transport_keeps_tls_verification_enabled() -> None:
    transport = _default_transport()
    ssl_context = transport._pool._ssl_context  # type: ignore[attr-defined]

    assert ssl_context.check_hostname is True
    assert ssl_context.verify_mode == ssl.CERT_REQUIRED


class TrackingStream(httpx.AsyncByteStream):
    def __init__(
        self,
        chunks: list[bytes],
        *,
        events: Optional[list[tuple[str, str]]] = None,
        label: str = "body",
    ) -> None:
        self._chunks = chunks
        self._events = events
        self._label = label
        self.read_calls = 0
        self.closed = False

    async def __aiter__(self):
        for chunk in self._chunks:
            self.read_calls += 1
            yield chunk

    async def aclose(self) -> None:
        self.closed = True
        if self._events is not None:
            self._events.append(("close", self._label))


def test_dns_resolution_timeout_is_structured_and_skips_transport() -> None:
    transport_calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        transport_calls.append(request)
        return httpx.Response(200, request=request)

    async def hanging_resolver(hostname: str, port: int):
        del hostname, port
        await asyncio.Event().wait()

    started = time.perf_counter()
    result = asyncio.run(
        execute_monitor_check(
            monitor(timeout_seconds=1),
            resolver=hanging_resolver,
            transport=httpx.MockTransport(handler),
        )
    )
    elapsed = time.perf_counter() - started

    assert result.error_code == "timeout"
    assert result.is_failure is True
    assert result.status_code is None
    assert result.latency_ms is None
    assert SECRET_MARKER not in repr(result)
    assert transport_calls == []
    assert elapsed < 3


def test_dns_cancellation_propagates_and_skips_transport() -> None:
    transport_calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        transport_calls.append(request)
        return httpx.Response(200, request=request)

    async def exercise() -> None:
        started = asyncio.Event()

        async def hanging_resolver(hostname: str, port: int):
            del hostname, port
            started.set()
            await asyncio.Event().wait()

        task = asyncio.create_task(
            execute_monitor_check(
                monitor(timeout_seconds=30),
                resolver=hanging_resolver,
                transport=httpx.MockTransport(handler),
            )
        )
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(exercise())
    assert transport_calls == []


def test_large_final_response_body_is_not_consumed_and_is_closed() -> None:
    stream = TrackingStream([b"x" * 8192 for _ in range(100)])

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=stream, request=request)

    result = run_check(monitor(), handler)

    assert result.success is True
    assert result.status_code == 200
    assert stream.read_calls == 0
    assert stream.closed is True


def test_redirect_response_is_closed_before_next_hop() -> None:
    events: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        events.append(("request", request.url.host))
        if request.url.host == PUBLIC_IP:
            stream = TrackingStream([b"redirect"], events=events, label="redirect")
            return httpx.Response(
                302,
                headers={"Location": "https://other.example.com/final"},
                stream=stream,
                request=request,
            )
        stream = TrackingStream([b"final"], events=events, label="final")
        return httpx.Response(200, stream=stream, request=request)

    result = run_check(
        monitor(),
        handler,
        resolver=make_resolver(
            {"example.com": [PUBLIC_IP], "other.example.com": [OTHER_PUBLIC_IP]}
        ),
    )

    assert result.success is True
    assert events == [
        ("request", PUBLIC_IP),
        ("close", "redirect"),
        ("request", OTHER_PUBLIC_IP),
        ("close", "final"),
    ]


def test_redirect_limit_closes_every_response() -> None:
    streams: list[TrackingStream] = []

    def handler(request: httpx.Request) -> httpx.Response:
        stream = TrackingStream([b"redirect"])
        streams.append(stream)
        return httpx.Response(
            302,
            headers={"Location": "https://example.com/next"},
            stream=stream,
            request=request,
        )

    result = run_check(monitor(), handler, max_redirects=2)

    assert result.error_message == "Too many redirects."
    assert len(streams) == 3
    assert all(stream.closed is True for stream in streams)
    assert all(stream.read_calls == 0 for stream in streams)


def test_malformed_redirect_location_returns_safe_invalid_url_failure() -> None:
    stream = TrackingStream([b"redirect"])

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            302,
            headers={"Location": "http://[::1"},
            stream=stream,
            request=request,
        )

    result = run_check(monitor(), handler)

    assert result.error_code == "invalid_url"
    assert result.is_failure is True
    assert result.status_code is None
    assert stream.closed is True
    assert "http://[::1" not in repr(result)
