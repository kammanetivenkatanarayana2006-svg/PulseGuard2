"""E2E-only transport for dedicated Docker remediation targets.

This module is never imported by production code. The hardened E2E launcher
installs it only when ``PULSEGUARD_E2E_DOCKER_TRANSPORT=1``.

It does NOT create a private-network allowlist. Each entry of ``BINDINGS`` is
one exact monitor identity (immutable ID + exact name + exact public URL)
mapped to exactly one loopback container endpoint. There is no wildcard,
prefix, or caller-supplied target: a monitor that does not match a binding
exactly keeps the production resolver and transport, including production
SSRF rejection of loopback/private targets.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping, Optional

import httpx

from backend.url_validation import (
    MonitorDnsResolutionError,
    Resolver,
)


@dataclass(frozen=True)
class MonitorBinding:
    """One immutable monitor identity and its one fixed container endpoint."""

    monitor_id: str
    name: str
    url: str
    target_host: str
    target_port: int


BINDINGS: tuple[MonitorBinding, ...] = (
    MonitorBinding(
        monitor_id="6b2a7bdccaad2a645f81ea00",
        name="E2E Docker Target",
        url="https://example.edu",
        target_host="127.0.0.1",
        target_port=18080,
    ),
    MonitorBinding(
        monitor_id="6b2a99f3f7ecb1e84020d433",
        name="E2E Incident Target",
        url="https://example.edu",
        target_host="127.0.0.1",
        target_port=18081,
    ),
    MonitorBinding(
        monitor_id="6b2aa3bd248b38b589174ab1",
        name="E2E Dry-Run Target",
        url="https://example.edu",
        target_host="127.0.0.1",
        target_port=18082,
    ),
    MonitorBinding(
        monitor_id="6b2aa757211d83b9596ac481",
        name="E2E Status Target",
        url="https://example.edu",
        target_host="127.0.0.1",
        target_port=18083,
    ),
    MonitorBinding(
        monitor_id="6b2b13640149d4d5ebe487a5",
        name="E2E Stage88 Approval Target",
        url="https://example.edu",
        target_host="127.0.0.1",
        target_port=18084,
    ),
    MonitorBinding(
        monitor_id="6b2b13650149d4d5ebe487a6",
        name="E2E Stage88 Rejection Target",
        url="https://example.edu",
        target_host="127.0.0.1",
        target_port=18085,
    ),
)

# Backwards-compatible names for the original (first) binding.
DEDICATED_MONITOR_ID = BINDINGS[0].monitor_id
DEDICATED_MONITOR_NAME = BINDINGS[0].name
DEDICATED_MONITOR_URL = BINDINGS[0].url
TARGET_HOST = BINDINGS[0].target_host
TARGET_PORT = BINDINGS[0].target_port
_MONITOR_ID_RE = re.compile(r"^[0-9a-f]{24}$")
PINNED_PUBLIC_IP = "93.184.216.34"

_original_execute: Optional[Any] = None
_installed = False


def _normalized_url(value: Any) -> str:
    return str(value or "").strip().rstrip("/")


def _monitor_id(monitor: Mapping[str, Any]) -> Optional[str]:
    """Return the normalized immutable monitor ID, or None.

    The real monitoring path passes a persisted MongoDB monitor document,
    whose immutable identity is ``_id`` (an ObjectId). The value is
    stringified and strictly validated; no mutable fallback is used.
    """

    raw = monitor.get("_id")
    if raw is None:
        return None
    value = str(raw).strip().lower()
    return value if _MONITOR_ID_RE.fullmatch(value) else None


def binding_for(monitor: Mapping[str, Any]) -> Optional[MonitorBinding]:
    """Return the exact binding for this monitor, or None.

    All three identity components must match one binding exactly; a partial
    match (for example the right ID with another name) is rejected.
    """

    monitor_id = _monitor_id(monitor)
    if monitor_id is None:
        return None
    for binding in BINDINGS:
        if (
            monitor_id == binding.monitor_id
            and monitor.get("name") == binding.name
            and _normalized_url(monitor.get("url")) == binding.url
        ):
            return binding
    return None


def is_dedicated_monitor(monitor: Mapping[str, Any]) -> bool:
    return binding_for(monitor) is not None


async def restricted_resolver(hostname: str, port: int) -> list[str]:
    """Resolve only the exact dedicated hostname and HTTPS port."""

    if hostname.rstrip(".").lower() != "example.edu" or int(port) != 443:
        raise MonitorDnsResolutionError("E2E restricted resolver refused hostname")
    return [PINNED_PUBLIC_IP]


class RestrictedContainerTransport(httpx.AsyncBaseTransport):
    """Forward only the exact bound request to that binding's container endpoint."""

    def __init__(
        self,
        target: Optional[MonitorBinding] = None,
        inner: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self._target = target or BINDINGS[0]
        self._inner = inner or httpx.AsyncHTTPTransport()

    @property
    def target(self) -> MonitorBinding:
        return self._target

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host_header = str(request.headers.get("host") or "")
        if (
            request.method != "GET"
            or request.url.scheme != "https"
            or request.url.host != PINNED_PUBLIC_IP
            or request.url.port not in (None, 443)
            or host_header.split(":")[0].lower() != "example.edu"
        ):
            raise httpx.ConnectError("E2E restricted transport refused destination", request=request)

        target = httpx.URL(
            f"http://{self._target.target_host}:{self._target.target_port}{request.url.path or '/'}"
        ).copy_with(query=request.url.query)
        forwarded = httpx.Request(
            method=request.method,
            url=target,
            headers=request.headers,
            content=request.content,
            extensions={
                key: value
                for key, value in request.extensions.items()
                if key != "sni_hostname"
            },
        )
        return await self._inner.handle_async_request(forwarded)

    async def aclose(self) -> None:
        await self._inner.aclose()


def install() -> None:
    """Install the restricted wrapper into the E2E process once."""

    global _original_execute, _installed
    if _installed:
        return
    import backend.check_service as check_service

    _original_execute = check_service.execute_monitor_check

    async def _execute(monitor: Mapping[str, Any], **kwargs: Any) -> Any:
        binding = binding_for(monitor)
        if binding is None:
            return await _original_execute(monitor, **kwargs)
        return await _original_execute(
            monitor,
            resolver=restricted_resolver,
            transport=RestrictedContainerTransport(binding),
            **{key: value for key, value in kwargs.items() if key not in {"resolver", "transport"}},
        )

    check_service.execute_monitor_check = _execute
    _installed = True


def uninstall() -> None:
    """Restore the original function (test helper only)."""

    global _original_execute, _installed
    if _installed and _original_execute is not None:
        import backend.check_service as check_service

        check_service.execute_monitor_check = _original_execute
    _original_execute = None
    _installed = False


__all__ = [
    "BINDINGS",
    "DEDICATED_MONITOR_ID",
    "DEDICATED_MONITOR_NAME",
    "DEDICATED_MONITOR_URL",
    "MonitorBinding",
    "PINNED_PUBLIC_IP",
    "RestrictedContainerTransport",
    "TARGET_HOST",
    "TARGET_PORT",
    "binding_for",
    "install",
    "is_dedicated_monitor",
    "restricted_resolver",
    "uninstall",
]
