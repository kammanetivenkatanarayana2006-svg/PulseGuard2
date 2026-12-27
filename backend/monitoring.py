"""Safe execution of one monitor HTTP check.

This module performs runtime SSRF validation immediately before each
request and connects to a validated IP address instead of allowing
the HTTP client to resolve the hostname a second time. For HTTPS, the
original hostname is supplied through httpx's ``sni_hostname``
extension so TLS SNI and certificate hostname verification remain
enabled. Manual redirect handling revalidates every hop.

Prompt 2 additions (all preserving the guarantees above):

- A lifespan-managed **shared** ``httpx.AsyncClient`` may be reused
  across checks, but keepalive is 0 by default: httpcore pools idle
  connections by IP origin only (``can_handle_request`` compares
  origins), *not* by SNI/hostname. Reusing an idle TLS connection
  validated for hostname A for hostname B on the same CDN IP would
  skip B's certificate validation. ``max_connections`` still bounds
  total concurrent connections; each check keeps its own pinned-IP
  request, Host header, SNI, timeout, and redirect validation.
- Monitor checks are bounded by a process-wide ``asyncio.Semaphore``
  (per-event-loop cache; cancellation while waiting consumes no slot).
- Optional response assertions read a **bounded** prefix of the body
  (default 64 KiB, hard stop) via streaming; bodies are never logged
  or persisted.
- Final-response security headers and (when available through the
  transport) the peer certificate are captured for auditing without
  altering availability classification.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Mapping, Optional
from urllib.parse import SplitResult, urlunsplit

import httpx

from backend.auditor import grade_security, inspect_certificate, inspect_security_headers

from backend.url_validation import (
    InvalidMonitorUrl,
    MonitorDnsResolutionError,
    Resolver,
    UnsafeMonitorUrl,
    resolve_validated_ip_addresses,
)

_REDIRECT_STATUS_CODES = {301, 302, 303, 307, 308}
_DEFAULT_SUCCESS_STATUS_CODES = tuple(range(200, 300))
_DEFAULT_FAILURE_STATUS_CODES = (500, 502, 503, 504)
_CONNECTION_REFUSED_ERRNOS = {111, 10061}


@dataclass(frozen=True)
class MonitorCheckResult:
    """Structured result of one executed monitor check."""

    checked_at: datetime
    success: bool
    status_code: Optional[int]
    latency_ms: Optional[float]
    is_failure: bool
    outcome: str
    error_code: Optional[str]
    error_message: Optional[str]
    # Audit captures from the final response (Prompt 2 Task C). None
    # means "not captured" (e.g. no response, non-HTTPS, or a test
    # transport without certificate extensions) — never measured.
    ssl_days_remaining: Optional[float] = None
    certificate_expiry: Optional[datetime] = None
    security_grade: Optional[str] = None
    hsts_present: Optional[bool] = None
    x_frame_options_present: Optional[bool] = None
    csp_present: Optional[bool] = None


@dataclass(frozen=True)
class _CheckConfig:
    url: str
    timeout_seconds: int
    success_status_codes: tuple[int, ...]
    failure_status_codes: tuple[int, ...]
    assertion_type: Optional[str] = None
    expected_keyword: Optional[str] = None
    expected_json_path: Optional[str] = None
    expected_json_value: Optional[str] = None


_JSON_PATH_PATTERN = re.compile(r"^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)*$")
ASSERTION_KEYWORD_MAX_LENGTH = 500
ASSERTION_JSON_VALUE_MAX_LENGTH = 500
ASSERTION_JSON_PATH_MAX_LENGTH = 200
DEFAULT_MAX_BODY_BYTES = 65_536
DEFAULT_CHECK_CONCURRENCY = 50


def _valid_json_path(value: Any) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= ASSERTION_JSON_PATH_MAX_LENGTH
        and _JSON_PATH_PATTERN.match(value) is not None
    )


def _parse_assertion_config(monitor: Mapping[str, Any]) -> Optional[tuple[Optional[str], Optional[str], Optional[str], Optional[str]]]:
    """Sanitize stored assertion fields; None means invalid config."""
    assertion_type = monitor.get("assertion_type")
    expected_keyword = monitor.get("expected_keyword")
    expected_json_path = monitor.get("expected_json_path")
    expected_json_value = monitor.get("expected_json_value")
    if assertion_type is None:
        if any(v is not None for v in (expected_keyword, expected_json_path, expected_json_value)):
            return None
        return (None, None, None, None)
    if assertion_type == "keyword":
        if expected_json_path is not None or expected_json_value is not None:
            return None
        if not isinstance(expected_keyword, str) or not (1 <= len(expected_keyword) <= ASSERTION_KEYWORD_MAX_LENGTH):
            return None
        return ("keyword", expected_keyword, None, None)
    if assertion_type == "json":
        if expected_keyword is not None:
            return None
        if not _valid_json_path(expected_json_path):
            return None
        if not isinstance(expected_json_value, str) or len(expected_json_value) > ASSERTION_JSON_VALUE_MAX_LENGTH:
            return None
        return ("json", None, str(expected_json_path), expected_json_value)
    return None


def _sanitize_status_codes(value: Any, default: tuple[int, ...]) -> Optional[tuple[int, ...]]:
    if value is None:
        return default
    if not isinstance(value, (list, tuple)):
        return None
    if any(type(item) is not int or not (100 <= item <= 599) for item in value):
        return None
    if len(set(value)) != len(value):
        return None
    return tuple(value)


def _parse_config(monitor: Mapping[str, Any]) -> Optional[_CheckConfig]:
    url = monitor.get("url")
    if not isinstance(url, str) or not url:
        return None

    timeout_seconds = monitor.get("timeout_seconds", 5)
    if type(timeout_seconds) is not int or not (1 <= timeout_seconds <= 30):
        return None

    success_status_codes = _sanitize_status_codes(
        monitor.get("success_status_codes"), _DEFAULT_SUCCESS_STATUS_CODES
    )
    failure_status_codes = _sanitize_status_codes(
        monitor.get("failure_status_codes"), _DEFAULT_FAILURE_STATUS_CODES
    )
    if success_status_codes is None or failure_status_codes is None:
        return None

    assertion = _parse_assertion_config(monitor)
    if assertion is None:
        return None

    return _CheckConfig(
        url=url,
        timeout_seconds=timeout_seconds,
        success_status_codes=success_status_codes,
        failure_status_codes=failure_status_codes,
        assertion_type=assertion[0],
        expected_keyword=assertion[1],
        expected_json_path=assertion[2],
        expected_json_value=assertion[3],
    )


def _result(
    *,
    success: bool,
    status_code: Optional[int],
    latency_ms: Optional[float],
    is_failure: bool,
    outcome: str,
    error_code: Optional[str],
    error_message: Optional[str],
    audit: Optional[Mapping[str, Any]] = None,
) -> MonitorCheckResult:
    audit = audit or {}
    return MonitorCheckResult(
        checked_at=datetime.now(timezone.utc),
        success=success,
        status_code=status_code,
        latency_ms=latency_ms,
        is_failure=is_failure,
        outcome=outcome,
        error_code=error_code,
        error_message=error_message,
        ssl_days_remaining=audit.get("ssl_days_remaining"),
        certificate_expiry=audit.get("certificate_expiry"),
        security_grade=audit.get("security_grade"),
        hsts_present=audit.get("hsts_present"),
        x_frame_options_present=audit.get("x_frame_options_present"),
        csp_present=audit.get("csp_present"),
    )


def _failure(
    *,
    status_code: Optional[int] = None,
    latency_ms: Optional[float] = None,
    error_code: str,
    error_message: str,
    audit: Optional[Mapping[str, Any]] = None,
) -> MonitorCheckResult:
    audit = audit or {}
    return MonitorCheckResult(
        checked_at=datetime.now(timezone.utc),
        success=False,
        status_code=status_code,
        latency_ms=latency_ms,
        is_failure=True,
        outcome="failure",
        error_code=error_code,
        error_message=error_message,
        ssl_days_remaining=audit.get("ssl_days_remaining"),
        certificate_expiry=audit.get("certificate_expiry"),
        security_grade=audit.get("security_grade"),
        hsts_present=audit.get("hsts_present"),
        x_frame_options_present=audit.get("x_frame_options_present"),
        csp_present=audit.get("csp_present"),
    )


def _default_transport() -> httpx.AsyncBaseTransport:
    return httpx.AsyncHTTPTransport(verify=True, retries=0)


# ------------------------------------------------------- shared runtime
# Lifespan-managed shared client + runtime limits. Direct/test calls
# without a lifespan fall back to a per-check client (previous
# behaviour) and to the module defaults below.

_shared_client: Optional[httpx.AsyncClient] = None
_runtime_concurrency = DEFAULT_CHECK_CONCURRENCY
_runtime_max_body_bytes = DEFAULT_MAX_BODY_BYTES
_semaphore_loop: Optional[asyncio.AbstractEventLoop] = None
_semaphore_value: Optional[asyncio.Semaphore] = None
_semaphore_limit: Optional[int] = None


def create_shared_http_client(settings: Any = None) -> httpx.AsyncClient:
    """Create the shared client with explicit connection limits.

    ``max_keepalive_connections`` defaults to **0** (see module
    docstring): httpcore pools by IP origin, not hostname/SNI.
    Disabling idle reuse keeps per-connection SNI + certificate
    validation intact for pinned-IP requests to shared IPs.
    """
    max_connections = int(getattr(settings, "http_max_connections", 150) or 150)
    max_keepalive = int(getattr(settings, "http_max_keepalive_connections", 0) or 0)
    limits = httpx.Limits(
        max_connections=max_connections,
        max_keepalive_connections=max_keepalive,
    )
    return httpx.AsyncClient(
        transport=httpx.AsyncHTTPTransport(verify=True, retries=0, limits=limits),
        timeout=httpx.Timeout(30.0),
        follow_redirects=False,
        trust_env=False,
    )


def configure_monitoring_runtime(settings: Any = None) -> httpx.AsyncClient:
    """Create/register the shared client and runtime limits (lifespan)."""
    global _shared_client, _runtime_concurrency, _runtime_max_body_bytes
    client = create_shared_http_client(settings)
    _shared_client = client
    _runtime_concurrency = int(getattr(settings, "monitor_check_concurrency", DEFAULT_CHECK_CONCURRENCY) or DEFAULT_CHECK_CONCURRENCY)
    _runtime_max_body_bytes = int(getattr(settings, "assertion_max_body_bytes", DEFAULT_MAX_BODY_BYTES) or DEFAULT_MAX_BODY_BYTES)
    return client


async def shutdown_monitoring_runtime() -> None:
    """Clear the registry and close the shared client, if any."""
    global _shared_client
    client = _shared_client
    _shared_client = None
    if client is not None and not client.is_closed:
        await client.aclose()


def get_shared_http_client() -> Optional[httpx.AsyncClient]:
    if _shared_client is None or _shared_client.is_closed:
        return None
    return _shared_client


def _get_check_semaphore(limit: Optional[int] = None) -> asyncio.Semaphore:
    global _semaphore_loop, _semaphore_value, _semaphore_limit
    effective = int(limit) if limit is not None else int(_runtime_concurrency)
    loop = asyncio.get_running_loop()
    if (
        _semaphore_value is None
        or _semaphore_loop is not loop
        or (_semaphore_loop is not None and _semaphore_loop.is_closed())
        or _semaphore_limit != effective
    ):
        _semaphore_value = asyncio.Semaphore(effective)
        _semaphore_loop = loop
        _semaphore_limit = effective
    return _semaphore_value


@asynccontextmanager
async def _check_concurrency_slot(limit: Optional[int] = None) -> AsyncIterator[None]:
    semaphore = _get_check_semaphore(limit)
    await semaphore.acquire()
    try:
        yield
    finally:
        semaphore.release()


@asynccontextmanager
async def _client_context(
    *,
    transport: Optional[httpx.AsyncBaseTransport],
    client: Optional[httpx.AsyncClient],
    timeout: httpx.Timeout,
) -> AsyncIterator[httpx.AsyncClient]:
    """Yield an owned per-check client, or reuse the shared client.

    Explicit ``transport`` (test injection / legacy calls) always
    wins and keeps the previous per-check behaviour exactly.
    """
    if transport is not None:
        async with httpx.AsyncClient(
            transport=transport, timeout=timeout, follow_redirects=False
        ) as owned:
            yield owned
        return
    active = client if (client is not None and not client.is_closed) else get_shared_http_client()
    if active is not None:
        yield active
        return
    async with httpx.AsyncClient(
        transport=_default_transport(), timeout=timeout, follow_redirects=False
    ) as owned:
        yield owned


# ------------------------------------------------------------ assertions

async def _read_bounded_body(response: httpx.Response, limit: int) -> tuple[bytes, bool]:
    """Stream-read at most ``limit+1`` bytes; stop immediately past it."""
    chunks: list[bytes] = []
    total = 0
    truncated = False
    async for chunk in response.aiter_bytes():
        if not chunk:
            continue
        room = (limit + 1) - total
        if room <= 0:
            truncated = True
            break
        if len(chunk) > room:
            chunks.append(chunk[:room])
            total += room
            truncated = True
            break
        chunks.append(chunk)
        total += len(chunk)
        if total > limit:
            truncated = True
            break
    return b"".join(chunks), truncated


def _json_value_matches(actual: Any, expected: str) -> bool:
    if isinstance(actual, str):
        return actual == expected
    if isinstance(actual, bool):
        return expected == ("true" if actual else "false")
    if actual is None:
        return expected == "null"
    if isinstance(actual, (int, float)):
        try:
            return float(expected) == float(actual)
        except (TypeError, ValueError):
            return False
    if isinstance(actual, (list, dict)):
        try:
            return json.loads(expected) == actual
        except (TypeError, ValueError):
            return False
    return False


def _evaluate_assertion(config: _CheckConfig, body: bytes, truncated: bool) -> Optional[str]:
    """Return a safe bounded diagnostic on failure, else None. Never logs body."""
    if config.assertion_type == "keyword":
        needle = (config.expected_keyword or "").encode("utf-8")
        if needle and needle in body:
            return None
        message = "Expected keyword not found in response body."
        if truncated:
            message += " Response exceeded inspection limit."
        return message
    if config.assertion_type == "json":
        if truncated:
            return "Response body exceeded inspection limit for JSON assertion."
        try:
            parsed = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return "Response body is not valid JSON."
        current: Any = parsed
        for part in (config.expected_json_path or "").split("."):
            if isinstance(current, dict) and part in current:
                current = current[part]
            elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
                current = current[int(part)]
            else:
                return f"JSON path '{config.expected_json_path}' not found in response body."
        if _json_value_matches(current, config.expected_json_value or ""):
            return None
        return f"JSON value at '{config.expected_json_path}' does not match expected value."
    return None


# ------------------------------------------------------------------ audit

def _inspect_response_certificate(response: httpx.Response, hostname: str):
    """Best-effort leaf-cert inspection via transport extensions.

    httpx/httpcore (pinned versions) do not expose the peer
    certificate through a public API on the response; it is available
    defensively via ``ssl_object``/``network_stream`` extensions.
    Returns None when the transport provides none (e.g. mock
    transports) — callers then record "not captured", never a
    fabricated grade.
    """
    ssl_object = None
    try:
        extensions = response.extensions or {}
        ssl_object = extensions.get("ssl_object")
        if ssl_object is None:
            stream = extensions.get("network_stream")
            if stream is not None and hasattr(stream, "get_extra_info"):
                ssl_object = stream.get_extra_info("ssl_object")
    except Exception:
        return None
    if ssl_object is None or not hasattr(ssl_object, "getpeercert"):
        return None
    try:
        cert = ssl_object.getpeercert()
    except Exception:
        return None
    return inspect_certificate(cert, hostname=hostname)


def _capture_audit(response: httpx.Response, parsed: SplitResult) -> dict[str, Any]:
    headers = inspect_security_headers(response.headers)
    audit: dict[str, Any] = {
        "ssl_days_remaining": None,
        "certificate_expiry": None,
        "security_grade": None,
        "hsts_present": headers.hsts_present,
        "x_frame_options_present": headers.x_frame_options_present,
        "csp_present": headers.csp_present,
    }
    if parsed.scheme.lower() == "https":
        certificate = _inspect_response_certificate(response, parsed.hostname or "")
        if certificate is not None:
            audit["ssl_days_remaining"] = certificate.ssl_days_remaining
            audit["certificate_expiry"] = certificate.certificate_expiry
            audit["security_grade"] = grade_security(
                certificate_status=certificate.status,
                ssl_days=certificate.ssl_days_remaining,
                headers=headers,
            )
    return audit


def _is_ipv6(value: str) -> bool:
    try:
        return isinstance(ipaddress.ip_address(value), ipaddress.IPv6Address)
    except ValueError:
        return False


def _ascii_hostname(hostname: str) -> str:
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        return hostname.encode("idna").decode("ascii")
    return hostname


def _host_header(parsed: SplitResult) -> str:
    hostname = parsed.hostname or ""
    ascii_hostname = _ascii_hostname(hostname)
    display_host = f"[{ascii_hostname}]" if _is_ipv6(ascii_hostname) else ascii_hostname
    default_port = 443 if parsed.scheme.lower() == "https" else 80
    if parsed.port is not None and parsed.port != default_port:
        return f"{display_host}:{parsed.port}"
    return display_host


def _pinned_request_url(parsed: SplitResult, ip_address: str) -> str:
    netloc_host = f"[{ip_address}]" if _is_ipv6(ip_address) else ip_address
    netloc = netloc_host
    if parsed.port is not None:
        netloc = f"{netloc_host}:{parsed.port}"
    return urlunsplit(
        (
            parsed.scheme.lower(),
            netloc,
            parsed.path or "/",
            parsed.query,
            "",
        )
    )


def _build_request(
    *,
    parsed: SplitResult,
    ip_address: str,
    method: str = "GET",
    content: Optional[bytes] = None,
    extra_headers: Optional[Mapping[str, str]] = None,
) -> httpx.Request:
    headers = {
        "Host": _host_header(parsed),
        "User-Agent": "PulseGuard-Monitor/1.0",
        "Accept": "*/*",
    }
    if extra_headers:
        headers.update(extra_headers)
    extensions: dict[str, Any] = {}
    if parsed.scheme.lower() == "https":
        # httpcore uses this value as ssl server_hostname, preserving
        # SNI and certificate hostname verification for the IP dial.
        extensions["sni_hostname"] = _ascii_hostname(parsed.hostname or "")
    return httpx.Request(
        method,
        _pinned_request_url(parsed, ip_address),
        headers=headers,
        content=content,
        extensions=extensions,
    )


def _is_connection_refused(exc: BaseException) -> bool:
    seen: set[int] = set()
    current: Optional[BaseException] = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, OSError) and current.errno in _CONNECTION_REFUSED_ERRNOS:
            return True
        current = current.__cause__ or current.__context__
    return False


async def execute_monitor_check(
    monitor: Mapping[str, Any],
    *,
    resolver: Optional[Resolver] = None,
    transport: Optional[httpx.AsyncBaseTransport] = None,
    max_redirects: int = 5,
    client: Optional[httpx.AsyncClient] = None,
    max_body_bytes: Optional[int] = None,
    concurrency_limit: Optional[int] = None,
) -> MonitorCheckResult:
    """Execute one GET check under the bounded-concurrency semaphore.

    ``transport`` (test injection) keeps legacy per-check behaviour;
    otherwise ``client`` or the lifespan-registered shared client is
    reused when available. Cancellation while waiting for a
    concurrency slot propagates without consuming one.
    """
    async with _check_concurrency_slot(concurrency_limit):
        return await _execute_monitor_check_impl(
            monitor,
            resolver=resolver,
            transport=transport,
            max_redirects=max_redirects,
            client=client,
            max_body_bytes=max_body_bytes,
        )


async def _execute_monitor_check_impl(
    monitor: Mapping[str, Any],
    *,
    resolver: Optional[Resolver] = None,
    transport: Optional[httpx.AsyncBaseTransport] = None,
    max_redirects: int = 5,
    client: Optional[httpx.AsyncClient] = None,
    max_body_bytes: Optional[int] = None,
) -> MonitorCheckResult:
    """Execute one GET check against a monitor configuration mapping.

    The mapping is expected to contain the persisted monitor fields
    ``url``, ``timeout_seconds``, ``success_status_codes``, and
    ``failure_status_codes``. Missing optional fields use PRD defaults.
    This function does not persist results or mutate monitor status.
    """

    if type(max_redirects) is not int or max_redirects < 0:
        raise ValueError("max_redirects must be a non-negative integer")

    config = _parse_config(monitor)
    if config is None:
        return _failure(
            error_code="invalid_url",
            error_message="Monitor configuration is invalid.",
        )

    timeout = httpx.Timeout(timeout=config.timeout_seconds)
    effective_body_limit = (
        int(max_body_bytes) if isinstance(max_body_bytes, int) and max_body_bytes > 0 else int(_runtime_max_body_bytes)
    )
    started = time.perf_counter()
    current_url = config.url
    redirects_followed = 0
    last_status_code: Optional[int] = None
    audit: dict[str, Any] = {}
    assertion_diagnostic: Optional[str] = None

    async def _finalize_response(resp: httpx.Response, parsed_final: Any) -> None:
        nonlocal audit, assertion_diagnostic
        audit = _capture_audit(resp, parsed_final)
        if config.assertion_type is not None and resp.status_code in config.success_status_codes:
            body, truncated = await _read_bounded_body(resp, effective_body_limit)
            assertion_diagnostic = _evaluate_assertion(config, body, truncated)

    try:
        async with _client_context(
            transport=transport, client=client, timeout=timeout
        ) as client:
            while True:
                try:
                    parsed, resolved_ips = await asyncio.wait_for(
                        resolve_validated_ip_addresses(current_url, resolver=resolver),
                        timeout=config.timeout_seconds,
                    )
                except TimeoutError:
                    return _failure(
                        status_code=last_status_code,
                        error_code="timeout",
                        error_message="Request timed out.",
                    )
                request = _build_request(
                    parsed=parsed,
                    ip_address=resolved_ips[0],
                )
                # httpx 0.28 has no per-send timeout kwarg; the
                # per-request timeout travels in request extensions
                # (this is what lets a shared client keep each
                # monitor's own timeout_seconds).
                request.extensions["timeout"] = timeout.as_dict()
                response = await client.send(request, stream=True)
                try:
                    last_status_code = response.status_code

                    if response.status_code not in _REDIRECT_STATUS_CODES:
                        await _finalize_response(response, parsed)
                        break
                    location = response.headers.get("location")
                    if location is None:
                        await _finalize_response(response, parsed)
                        break
                    if redirects_followed >= max_redirects:
                        latency_ms = (time.perf_counter() - started) * 1000
                        return _failure(
                            status_code=last_status_code,
                            latency_ms=latency_ms,
                            error_code="connection_error",
                            error_message="Too many redirects.",
                        )

                    try:
                        current_url = str(httpx.URL(current_url).join(location))
                    except Exception:
                        latency_ms = (time.perf_counter() - started) * 1000
                        return _failure(
                            status_code=last_status_code,
                            latency_ms=latency_ms,
                            error_code="invalid_url",
                            error_message="Enter a valid public HTTP or HTTPS URL.",
                        )
                    redirects_followed += 1
                finally:
                    try:
                        await response.aclose()
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        pass
    except MonitorDnsResolutionError:
        return _failure(
            status_code=last_status_code,
            error_code="dns_resolution_failed",
            error_message="DNS resolution failed.",
        )
    except UnsafeMonitorUrl:
        return _failure(
            status_code=last_status_code,
            error_code="ssrf_violation",
            error_message="Monitor URL is not allowed.",
        )
    except InvalidMonitorUrl:
        return _failure(
            status_code=last_status_code,
            error_code="invalid_url",
            error_message="Enter a valid public HTTP or HTTPS URL.",
        )
    except httpx.TimeoutException:
        return _failure(
            status_code=last_status_code,
            error_code="timeout",
            error_message="Request timed out.",
        )
    except httpx.ConnectError as exc:
        return _failure(
            status_code=last_status_code,
            error_code="connection_refused" if _is_connection_refused(exc) else "connection_error",
            error_message="Connection failed.",
        )
    except httpx.InvalidURL:
        return _failure(
            status_code=last_status_code,
            error_code="invalid_url",
            error_message="Enter a valid public HTTP or HTTPS URL.",
        )
    except httpx.RemoteProtocolError as exc:
        # httpx validates a redirect Location even when follow_redirects=False
        # and converts a malformed Location into this protocol error. Treat
        # only that documented location-header case as an invalid URL; other
        # protocol errors remain generic connection failures.
        if "Invalid URL in location header" in str(exc):
            return _failure(
                status_code=last_status_code,
                error_code="invalid_url",
                error_message="Enter a valid public HTTP or HTTPS URL.",
            )
        return _failure(
            status_code=last_status_code,
            error_code="connection_error",
            error_message="Request failed.",
        )
    except httpx.HTTPError:
        return _failure(
            status_code=last_status_code,
            error_code="connection_error",
            error_message="Request failed.",
        )

    assert last_status_code is not None
    latency_ms = (time.perf_counter() - started) * 1000

    if assertion_diagnostic is not None:
        return _result(
            success=False,
            status_code=last_status_code,
            latency_ms=latency_ms,
            is_failure=True,
            outcome="failure",
            error_code="assertion_failed",
            error_message=assertion_diagnostic,
            audit=audit,
        )
    if last_status_code in config.success_status_codes:
        return _result(
            success=True,
            status_code=last_status_code,
            latency_ms=latency_ms,
            is_failure=False,
            outcome="success",
            error_code="none",
            error_message=None,
            audit=audit,
        )
    if last_status_code in config.failure_status_codes:
        return _result(
            success=False,
            status_code=last_status_code,
            latency_ms=latency_ms,
            is_failure=True,
            outcome="failure",
            error_code="none",
            error_message="HTTP response status is configured as a failure.",
            audit=audit,
        )
    return _result(
        success=False,
        status_code=last_status_code,
        latency_ms=latency_ms,
        is_failure=False,
        outcome="neutral",
        error_code="none",
        error_message=None,
        audit=audit,
    )


async def build_pinned_request(
    url: str,
    *,
    method: str = "GET",
    content: Optional[bytes] = None,
    headers: Optional[Mapping[str, str]] = None,
    resolver: Optional[Resolver] = None,
) -> httpx.Request:
    """Validate a destination and build a request pinned to a public IP."""

    parsed, resolved_ips = await resolve_validated_ip_addresses(url, resolver=resolver)
    return _build_request(
        parsed=parsed,
        ip_address=resolved_ips[0],
        method=method,
        content=content,
        extra_headers=headers,
    )


__all__ = [
    "ASSERTION_JSON_PATH_MAX_LENGTH",
    "ASSERTION_JSON_VALUE_MAX_LENGTH",
    "ASSERTION_KEYWORD_MAX_LENGTH",
    "DEFAULT_CHECK_CONCURRENCY",
    "DEFAULT_MAX_BODY_BYTES",
    "MonitorCheckResult",
    "build_pinned_request",
    "configure_monitoring_runtime",
    "create_shared_http_client",
    "execute_monitor_check",
    "get_shared_http_client",
    "shutdown_monitoring_runtime",
]
