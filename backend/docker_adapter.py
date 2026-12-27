"""Docker Engine remediation adapter (Prompt 7).

The single permitted operation is restarting ONE server-authorized
container via the Docker Engine API over a Unix socket. There is no
CLI/subprocess use, no exec/create/delete/pull, and no way for a
caller (API user, policy payload, or envelope) to choose the target:
the monitor→container mapping comes only from protected server
configuration (``DOCKER_REMEDIATION_TARGETS``), and the inspected
container must carry the PulseGuard management labels binding it to
that exact monitor.

Outcome honesty: a restart request whose response is lost (timeout
or dropped connection *after* the request was sent) raises
:class:`DockerOutcomeUnknown` — the caller must not retry blindly
and must never claim the container was (or was not) restarted.
Inspect-phase failures happen before anything is sent and are
reported as known, not-executed failures.
"""

from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import httpx

from backend.remediation import RemediationAdapter, verify_envelope

DOCKER_API_VERSION_DEFAULT = "v1.43"
MANAGED_LABEL = "com.pulseguard.managed"
MONITOR_LABEL = "com.pulseguard.monitor_id"
_CONTAINER_ID_RE = re.compile(r"^[0-9a-f]{64}$")
_MONITOR_ID_RE = re.compile(r"^[0-9a-fA-F]{24}$")
_API_VERSION_RE = re.compile(r"^v?\d+\.\d+$")


class DockerAdapterError(Exception):
    """Known, not-executed failure with a safe redacted summary."""

    category = "docker_error"

    def __init__(self, summary: str):
        super().__init__(summary)
        self.safe_summary = summary


class DockerUnavailable(DockerAdapterError):
    category = "docker_unavailable"


class DockerOutcomeUnknown(DockerAdapterError):
    category = "docker_outcome_unknown"


@dataclass(frozen=True)
class DockerTarget:
    monitor_id: str
    container_id: str
    enabled: bool = True
    expected_labels: dict[str, str] = field(default_factory=dict)


def parse_targets(raw: Any) -> dict[str, DockerTarget]:
    """Strictly parse the server-side target mapping JSON.

    Raises ValueError with a generic message (never echoing content)
    on any malformed entry. Duplicate monitor bindings are rejected.
    """
    secret = raw.get_secret_value() if hasattr(raw, "get_secret_value") else raw
    if secret is None or (isinstance(secret, str) and not secret.strip()):
        return {}
    try:
        data = json.loads(secret)
    except Exception:
        raise ValueError("Invalid Docker remediation target mapping") from None
    if not isinstance(data, list):
        raise ValueError("Invalid Docker remediation target mapping")
    targets: dict[str, DockerTarget] = {}
    for entry in data:
        if not isinstance(entry, dict) or set(entry) - {"monitor_id", "container_id", "enabled", "expected_labels"}:
            raise ValueError("Invalid Docker remediation target mapping")
        monitor_id = entry.get("monitor_id")
        container_id = entry.get("container_id")
        enabled = entry.get("enabled", True)
        labels = entry.get("expected_labels", {})
        if not isinstance(monitor_id, str) or not _MONITOR_ID_RE.match(monitor_id):
            raise ValueError("Invalid Docker remediation target mapping")
        if not isinstance(container_id, str) or not _CONTAINER_ID_RE.match(container_id.lower()):
            raise ValueError("Invalid Docker remediation target mapping")
        if not isinstance(enabled, bool):
            raise ValueError("Invalid Docker remediation target mapping")
        if not isinstance(labels, dict) or len(labels) > 10 or not all(
            isinstance(k, str) and isinstance(v, str) and k and len(k) <= 128 and len(v) <= 256
            for k, v in labels.items()
        ):
            raise ValueError("Invalid Docker remediation target mapping")
        key = monitor_id.lower()
        if key in targets:
            raise ValueError("Invalid Docker remediation target mapping")
        targets[key] = DockerTarget(
            monitor_id=monitor_id, container_id=container_id.lower(),
            enabled=enabled, expected_labels=dict(labels),
        )
    return targets


def normalize_api_version(raw: Any) -> str:
    value = str(raw or DOCKER_API_VERSION_DEFAULT)
    if not _API_VERSION_RE.match(value):
        raise ValueError("Invalid Docker API version")
    return value if value.startswith("v") else f"v{value}"


def docker_availability(settings: Any) -> dict[str, Any]:
    """Safe, non-sensitive availability summary for catalog responses."""
    if not bool(getattr(settings, "docker_remediation_enabled", False)):
        return {"adapter_status": "not_configured", "unavailable_reason": "docker_disabled", "configured": False}
    try:
        targets = parse_targets(getattr(settings, "docker_remediation_targets", None))
    except ValueError:
        return {"adapter_status": "not_configured", "unavailable_reason": "invalid_target_mapping", "configured": False}
    enabled_targets = [t for t in targets.values() if t.enabled]
    if not enabled_targets:
        return {"adapter_status": "not_configured", "unavailable_reason": "no_target_mappings", "configured": False}
    socket_path = str(getattr(settings, "docker_socket_path", "") or "")
    if not socket_path or not os.path.exists(socket_path):
        return {"adapter_status": "not_configured", "unavailable_reason": "socket_unavailable", "configured": False}
    if not (getattr(settings, "remediation_signing_keys", None) or getattr(settings, "remediation_signing_key", None)):
        return {"adapter_status": "not_configured", "unavailable_reason": "signing_not_configured", "configured": False}
    return {"adapter_status": "configured", "unavailable_reason": None, "configured": True}


class DockerRemediationAdapter(RemediationAdapter):
    def __init__(
        self,
        targets: dict[str, DockerTarget],
        *,
        api_version: str = DOCKER_API_VERSION_DEFAULT,
        request_timeout_seconds: float = 10.0,
        restart_timeout_seconds: int = 10,
        socket_path: str = "/var/run/docker.sock",
        transport: Optional[Any] = None,
        signing_keys: Optional[list[bytes]] = None,
        kill_switch_active: bool = False,
    ) -> None:
        self._targets = targets
        self._api_version = normalize_api_version(api_version)
        self._request_timeout = float(request_timeout_seconds)
        self._restart_timeout = int(restart_timeout_seconds)
        self._socket_path = socket_path
        self._transport = transport
        self._signing_keys = signing_keys or []
        self._kill_switch = kill_switch_active

    @classmethod
    def from_settings(cls, settings: Any) -> "DockerRemediationAdapter":
        from backend.remediation import _signing_keys
        return cls(
            parse_targets(getattr(settings, "docker_remediation_targets", None)),
            api_version=getattr(settings, "docker_api_version", DOCKER_API_VERSION_DEFAULT),
            request_timeout_seconds=float(getattr(settings, "docker_request_timeout_seconds", 10)),
            restart_timeout_seconds=int(getattr(settings, "docker_restart_timeout_seconds", 10)),
            socket_path=str(getattr(settings, "docker_socket_path", "/var/run/docker.sock")),
            signing_keys=_signing_keys(settings),
            kill_switch_active=bool(getattr(settings, "remediation_kill_switch", False)),
        )

    def _client(self, timeout: float) -> httpx.AsyncClient:
        transport = self._transport or httpx.AsyncHTTPTransport(uds=self._socket_path)
        return httpx.AsyncClient(
            transport=transport,
            base_url="http://docker",
            timeout=httpx.Timeout(timeout, connect=min(timeout, 5.0)),
            follow_redirects=False,
        )

    async def execute(self, envelope: dict[str, Any], timeout_seconds: Optional[int] = None) -> dict[str, Any]:
        # --- identity / binding validation (before any Docker access)
        if envelope.get("action") != "restart_service":
            raise DockerAdapterError("Docker adapter only supports the restart_service action.")
        if envelope.get("dry_run"):
            raise DockerAdapterError("Docker adapter must never execute for a dry-run envelope.")
        if envelope.get("execution_id") != envelope.get("nonce"):
            raise DockerAdapterError("Execution envelope identity is inconsistent.")
        if self._kill_switch:
            raise DockerAdapterError("Global remediation kill switch is active; Docker operation refused.")
        if self._signing_keys:
            sig = envelope.get("_signature")
            payload = {k: v for k, v in envelope.items() if k != "_signature"}
            if not verify_envelope(payload, sig, self._signing_keys):
                raise DockerAdapterError("Execution envelope signature verification failed; Docker was not contacted.")
        monitor_id = str(envelope.get("monitor_id") or "").lower()
        target = self._targets.get(monitor_id)
        if target is None:
            raise DockerAdapterError("No server-authorized Docker target is configured for this monitor.")
        if not target.enabled:
            raise DockerAdapterError("The Docker target configured for this monitor is disabled.")
        if int(envelope.get("fencing_token") or 0) <= 0:
            raise DockerAdapterError("Execution envelope has no fencing token; refusing to act.")

        cid = target.container_id
        base = f"/{self._api_version}/containers/{cid}"
        exec_timeout = float(timeout_seconds or self._request_timeout)
        exec_timeout = min(max(exec_timeout, 1.0), 300.0)
        inspect_timeout = min(self._request_timeout, exec_timeout)

        # --- inspect + label/state validation (nothing sent yet)
        try:
            async with self._client(inspect_timeout) as client:
                resp = await client.get(f"{base}/json")
        except (httpx.TimeoutException, httpx.ConnectError, OSError) as exc:
            raise DockerUnavailable("Docker Engine inspect did not complete; nothing was restarted.") from None
        except httpx.HTTPError:
            raise DockerUnavailable("Docker Engine could not be reached for inspection; nothing was restarted.") from None
        if resp.status_code == 404:
            raise DockerAdapterError("Configured container was not found by Docker Engine; nothing was restarted.")
        if resp.status_code != 200:
            raise DockerAdapterError(f"Docker Engine rejected the inspect request (HTTP {resp.status_code}); nothing was restarted.")
        try:
            info = resp.json()
        except Exception:
            raise DockerAdapterError("Docker Engine returned an unreadable inspect response; nothing was restarted.") from None
        self._validate_inspect(info, target)

        # --- restart (the one permitted mutating operation)
        # Bounded by the execution timeout so an internal transport
        # timeout (mapped to docker_outcome_unknown) fires first.
        restart_timeout = min(self._request_timeout + self._restart_timeout + 5.0, exec_timeout)
        try:
            async with self._client(restart_timeout) as client:
                resp = await client.post(f"{base}/restart", params={"t": self._restart_timeout})
        except (httpx.TimeoutException, httpx.ConnectError, OSError, httpx.HTTPError):
            raise DockerOutcomeUnknown(
                "Restart request outcome is unknown (connection lost or timed out after sending); "
                "it may or may not have been executed. Not retried."
            ) from None
        if resp.status_code == 204:
            return {
                "docker_restart_accepted": True,
                "container_id_prefix": cid[:12],
                "stop_timeout_seconds": self._restart_timeout,
                "summary": "Docker Engine accepted the restart request for the authorized container.",
            }
        if resp.status_code == 404:
            raise DockerAdapterError("Configured container disappeared before restart (HTTP 404); restart was not accepted.")
        if resp.status_code == 304:
            raise DockerAdapterError("Docker Engine reported the container is not running (HTTP 304); restart was not accepted.")
        raise DockerAdapterError(f"Docker Engine rejected the restart request (HTTP {resp.status_code}); outcome is a known rejection.")

    def _validate_inspect(self, info: Any, target: DockerTarget) -> None:
        if not isinstance(info, dict):
            raise DockerAdapterError("Docker Engine returned an unexpected inspect payload; nothing was restarted.")
        inspected_id = str(info.get("Id") or "").lower()
        if inspected_id != target.container_id:
            raise DockerAdapterError("Inspected container identity does not match the authorized target; nothing was restarted.")
        labels = info.get("Config", {}).get("Labels") if isinstance(info.get("Config"), dict) else None
        if not isinstance(labels, dict):
            labels = {}
        if str(labels.get(MANAGED_LABEL)) != "true":
            raise DockerAdapterError("Container lacks the required PulseGuard managed label; nothing was restarted.")
        if str(labels.get(MONITOR_LABEL) or "").lower() != target.monitor_id.lower():
            raise DockerAdapterError("Container monitor label does not match this monitor; nothing was restarted.")
        for key, expected in target.expected_labels.items():
            if str(labels.get(key) or "") != expected:
                raise DockerAdapterError("Container does not carry an expected configured label; nothing was restarted.")
        state = info.get("State") if isinstance(info.get("State"), dict) else {}
        status = str(state.get("Status") or "").lower()
        if state.get("Running") is not True or status != "running":
            raise DockerAdapterError("Authorized container is not in a running state; nothing was restarted.")


__all__ = [
    "DOCKER_API_VERSION_DEFAULT", "MANAGED_LABEL", "MONITOR_LABEL",
    "DockerAdapterError", "DockerOutcomeUnknown", "DockerRemediationAdapter",
    "DockerTarget", "DockerUnavailable", "docker_availability", "parse_targets",
    "normalize_api_version",
]
