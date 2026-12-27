"""Security boundary tests for the E2E-only Docker monitoring transport."""

from __future__ import annotations

import asyncio
from dataclasses import FrozenInstanceError
from typing import Any

import httpx
import pytest
from bson import ObjectId

from backend.url_validation import (
    MonitorDnsResolutionError,
    UnsafeMonitorUrl,
    resolve_validated_ip_addresses,
)
from tests import e2e_docker_transport as transport_module

DEDICATED = {
    "_id": ObjectId(transport_module.DEDICATED_MONITOR_ID),
    "name": transport_module.DEDICATED_MONITOR_NAME,
    "url": transport_module.DEDICATED_MONITOR_URL,
}
SECOND = {
    "_id": ObjectId(transport_module.BINDINGS[1].monitor_id),
    "name": transport_module.BINDINGS[1].name,
    "url": transport_module.BINDINGS[1].url,
}
THIRD = {
    "_id": ObjectId(transport_module.BINDINGS[2].monitor_id),
    "name": transport_module.BINDINGS[2].name,
    "url": transport_module.BINDINGS[2].url,
}
FOURTH = {
    "_id": ObjectId(transport_module.BINDINGS[3].monitor_id),
    "name": transport_module.BINDINGS[3].name,
    "url": transport_module.BINDINGS[3].url,
}
FIFTH = {
    "_id": ObjectId(transport_module.BINDINGS[4].monitor_id),
    "name": transport_module.BINDINGS[4].name,
    "url": transport_module.BINDINGS[4].url,
}
SIXTH = {
    "_id": ObjectId(transport_module.BINDINGS[5].monitor_id),
    "name": transport_module.BINDINGS[5].name,
    "url": transport_module.BINDINGS[5].url,
}


class RecordingTransport(httpx.AsyncBaseTransport):
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(200, text="ok", request=request)


def _request(url: str, host: str = "example.edu") -> httpx.Request:
    return httpx.Request("GET", url, headers={"Host": host})


def test_restricted_resolver_allows_only_exact_host_and_port() -> None:
    assert asyncio.run(transport_module.restricted_resolver("example.edu", 443)) == [
        transport_module.PINNED_PUBLIC_IP
    ]
    with pytest.raises(MonitorDnsResolutionError):
        asyncio.run(transport_module.restricted_resolver("other.example", 443))
    with pytest.raises(MonitorDnsResolutionError):
        asyncio.run(transport_module.restricted_resolver("example.edu", 8443))


def test_transport_rewrites_only_the_exact_dedicated_request() -> None:
    inner = RecordingTransport()
    transport = transport_module.RestrictedContainerTransport(inner=inner)
    response = asyncio.run(
        transport.handle_async_request(
            _request("https://93.184.216.34/health?probe=1")
        )
    )
    assert response.status_code == 200
    assert len(inner.requests) == 1
    forwarded = inner.requests[0]
    assert forwarded.url.scheme == "http"
    assert forwarded.url.host == transport_module.TARGET_HOST
    assert forwarded.url.port == transport_module.TARGET_PORT
    assert forwarded.url.path == "/health"
    assert forwarded.url.query == b"probe=1"


@pytest.mark.parametrize(
    "probe",
    [
        _request("https://127.0.0.2/health"),
        _request("https://93.184.216.34:8443/health"),
        _request("https://93.184.216.34/health", host="other.example"),
        _request("http://93.184.216.34/health"),
        httpx.Request("POST", "https://93.184.216.34/health", headers={"Host": "example.edu"}),
    ],
)
def test_transport_rejects_any_non_dedicated_destination(probe: httpx.Request) -> None:
    inner = RecordingTransport()
    transport = transport_module.RestrictedContainerTransport(inner=inner)
    with pytest.raises(httpx.ConnectError):
        asyncio.run(transport.handle_async_request(probe))
    assert inner.requests == []


def test_production_ssrf_still_blocks_loopback_and_metadata() -> None:
    for url in (
        "http://127.0.0.1:18080/health",
        "http://169.254.169.254/latest/meta-data",
        "http://10.0.0.5/health",
        "http://[::1]/health",
    ):
        with pytest.raises(UnsafeMonitorUrl):
            asyncio.run(resolve_validated_ip_addresses(url))


def test_unrelated_private_resolution_remains_blocked() -> None:
    async def private_resolver(hostname: str, port: int) -> list[str]:
        del hostname, port
        return ["127.0.0.1"]

    with pytest.raises(UnsafeMonitorUrl):
        asyncio.run(
            resolve_validated_ip_addresses(
                "http://unrelated.example/health", resolver=private_resolver
            )
        )


def test_exact_identity_matches() -> None:
    assert transport_module.is_dedicated_monitor(DEDICATED) is True
    assert transport_module.is_dedicated_monitor(SECOND) is True
    assert transport_module.is_dedicated_monitor(THIRD) is True
    assert transport_module.is_dedicated_monitor(FOURTH) is True
    assert transport_module.is_dedicated_monitor(FIFTH) is True
    assert transport_module.is_dedicated_monitor(SIXTH) is True


def test_bindings_are_distinct_immutable_id_endpoint_pairs() -> None:
    bindings = transport_module.BINDINGS
    assert len(bindings) == 6
    assert len({binding.monitor_id for binding in bindings}) == 6
    assert len({(binding.target_host, binding.target_port) for binding in bindings}) == 6
    with pytest.raises(FrozenInstanceError):
        setattr(bindings[0], "target_port", 9999)


@pytest.mark.parametrize("index", [0, 1, 2, 3, 4, 5])
def test_transport_for_each_binding_targets_only_its_own_endpoint(index: int) -> None:
    binding = transport_module.BINDINGS[index]
    inner = RecordingTransport()
    transport = transport_module.RestrictedContainerTransport(binding, inner=inner)
    assert transport.target is binding
    asyncio.run(transport.handle_async_request(_request("https://93.184.216.34/health")))
    assert len(inner.requests) == 1
    forwarded = inner.requests[0]
    assert forwarded.url.host == binding.target_host
    assert forwarded.url.port == binding.target_port


@pytest.mark.parametrize(
    "monitor",
    [
        {**DEDICATED, "_id": ObjectId("6b2a7bdccaad2a645f81ea01")},
        {**DEDICATED, "name": "Other Monitor"},
        {**DEDICATED, "url": "https://other.example"},
        {"name": DEDICATED["name"], "url": DEDICATED["url"]},
        {**DEDICATED, "_id": "malformed"},
        {**DEDICATED, "_id": None},
        {"id": DEDICATED["_id"], "name": DEDICATED["name"], "url": DEDICATED["url"]},
        {**SECOND, "_id": ObjectId(transport_module.BINDINGS[0].monitor_id)},
        {**SECOND, "name": transport_module.BINDINGS[0].name},
        {**SECOND, "url": "https://other.example"},
        {**SECOND, "_id": ObjectId("6b2a99f3f7ecb1e84020d434")},
        {**THIRD, "_id": ObjectId(transport_module.BINDINGS[0].monitor_id)},
        {**THIRD, "_id": ObjectId(transport_module.BINDINGS[1].monitor_id)},
        {**FOURTH, "_id": ObjectId(transport_module.BINDINGS[0].monitor_id)},
        {**FOURTH, "_id": ObjectId(transport_module.BINDINGS[2].monitor_id)},
        {**FOURTH, "name": transport_module.BINDINGS[2].name},
        {**THIRD, "name": transport_module.BINDINGS[1].name},
        {**THIRD, "url": "https://other.example"},
        {**FIFTH, "_id": ObjectId(transport_module.BINDINGS[0].monitor_id)},
        {**FIFTH, "_id": ObjectId(transport_module.BINDINGS[5].monitor_id)},
        {**FIFTH, "name": transport_module.BINDINGS[5].name},
        {**FIFTH, "name": "E2E Stage88 Approval Target "},
        {**FIFTH, "url": "https://other.example"},
        {**FIFTH, "_id": ObjectId("6b2b13640149d4d5ebe487a7")},
        {**SIXTH, "_id": ObjectId(transport_module.BINDINGS[4].monitor_id)},
        {**SIXTH, "name": transport_module.BINDINGS[4].name},
        {**SIXTH, "url": "https://other.example"},
        {"name": FIFTH["name"], "url": FIFTH["url"]},
        {"id": FIFTH["_id"], "name": FIFTH["name"], "url": FIFTH["url"]},
        {**SIXTH, "_id": "malformed"},
        {**SIXTH, "_id": None},
    ],
)
def test_identity_requires_exact_immutable_id_name_and_url(
    monitor: dict[str, Any],
) -> None:
    assert transport_module.is_dedicated_monitor(monitor) is False


def test_frontend_payloads_cannot_supply_container_or_endpoint() -> None:
    from backend.monitors import MonitorCreateRequest
    from backend.remediation import PolicyRequest

    forbidden = {"container_id", "docker_target", "endpoint", "target_container_id"}
    assert not forbidden.intersection(PolicyRequest.model_fields)
    assert not forbidden.intersection(MonitorCreateRequest.model_fields)


def test_wrapper_applies_only_to_the_dedicated_monitor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import backend.check_service as check_service

    calls: list[dict[str, Any]] = []

    async def fake_execute(monitor: dict[str, Any], **kwargs: Any) -> str:
        calls.append({**kwargs, "_monitor": monitor.get("_id")})
        return "ok"

    monkeypatch.setattr(check_service, "execute_monitor_check", fake_execute)
    try:
        transport_module.install()
        transport_module.install()  # idempotent
        asyncio.run(check_service.execute_monitor_check(DEDICATED))
        asyncio.run(check_service.execute_monitor_check(SECOND))
        asyncio.run(check_service.execute_monitor_check(THIRD))
        asyncio.run(check_service.execute_monitor_check(FOURTH))
        asyncio.run(check_service.execute_monitor_check(FIFTH))
        asyncio.run(check_service.execute_monitor_check(SIXTH))
        asyncio.run(
            check_service.execute_monitor_check(
                {**DEDICATED, "_id": ObjectId("6b2a7bdccaad2a645f81ea01")}
            )
        )
        asyncio.run(
            check_service.execute_monitor_check(
                {**FIFTH, "_id": ObjectId(transport_module.BINDINGS[5].monitor_id)}
            )
        )
    finally:
        transport_module.uninstall()

    assert len(calls) == 8
    assert calls[0]["resolver"] is transport_module.restricted_resolver
    assert calls[0]["transport"].target is transport_module.BINDINGS[0]
    assert calls[1]["transport"].target is transport_module.BINDINGS[1]
    assert calls[2]["transport"].target is transport_module.BINDINGS[2]
    assert calls[3]["transport"].target is transport_module.BINDINGS[3]
    assert calls[4]["transport"].target is transport_module.BINDINGS[4]
    assert calls[5]["transport"].target is transport_module.BINDINGS[5]
    assert calls[6] == {"_monitor": ObjectId("6b2a7bdccaad2a645f81ea01")}
    assert calls[7] == {"_monitor": ObjectId(transport_module.BINDINGS[5].monitor_id)}
