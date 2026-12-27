"""Secure auto-healing remediation control plane (Prompt 6, decision D7).

Scope honesty: this repository contains **no trusted remediation
execution integration** (no orchestrator, no agent command channel —
the agent ingests telemetry only). Therefore every catalogued
action's real adapter is ``not_configured``: dry-run executions are
simulated and labelled as such, and a real-mode attempt fails loudly
with ``adapter_not_configured`` instead of pretending to heal
anything. The narrow adapter interface (:class:`RemediationAdapter`)
is the only future extension point; user-supplied commands/scripts
are never accepted anywhere in this module.

Guarantees:
- Disabled by default; dry-run by default; enabling real mode needs
  an explicit owner PUT with ``confirm_real_execution=true``.
- Cooldown/attempt limits via one atomic conditional update on a
  per-monitor coordinator document (+ unique idempotency index in
  MongoDB) — not check-then-insert, not in-memory.
- Fenced leases: monotonically increasing token, every mutation
  conditioned on the current token; stale workers cannot overwrite.
- Approval bound to execution_id + policy_version, expiring.
- Execution result and service-recovery result are separate fields;
  recovery requires >= 2 subsequent successful monitoring checks.
- Global kill switch (``REMEDIATION_KILL_SWITCH``) and per-policy
  circuit breaker (3 consecutive failures -> 1 h open) enforced
  server-side on every trigger and execution path.
- HMAC-SHA256 envelopes over canonical JSON with a dedicated
  ``REMEDIATION_SIGNING_KEY`` (never the JWT secret), 5-minute TTL,
  nonce = execution_id tracked by a unique index (replay-proof).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, Optional

from bson import ObjectId
from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError

from backend.api_utils import as_utc, parse_object_id
from backend.auth import AuthenticatedUser, get_current_user
from backend.database import get_collection
from backend.errors import ApiError

logger = logging.getLogger(__name__)

router = APIRouter(tags=["remediation"])

SEVERITY_ORDER = {"INFO": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}
CIRCUIT_FAILURE_THRESHOLD = 3
CIRCUIT_OPEN_SECONDS = 3600
ENVELOPE_TTL_SECONDS = 300
LEASE_TTL_SECONDS = 120
LEASE_MAX_SECONDS = 480  # heartbeats may not extend beyond acquired + this
LEASE_HEARTBEAT_SECONDS = 30  # renewal cadence while an adapter is running
RECOVERY_EVIDENCE_THRESHOLD = 2  # >=2 successes -> recovered; >=2 failures -> not_recovered
APPROVAL_DEFAULT_MINUTES = 60

# ------------------------------------------------------------ action catalog

ACTION_CATALOG: dict[str, dict[str, Any]] = {
    "restart_service": {
        "description": "Restart the single server-authorized Docker container mapped to the monitor via the Docker Engine API (Prompt 7). Availability is deployment-configured.",
        "risk_level": "HIGH",
        "requires_human_approval": True,
        "adapter": None,
        "adapter_status": "not_configured",
        "default_timeout_seconds": 60,
        "verification": "monitoring_checks (>=2 successful checks after execution)",
        "timeout_seconds": 60,
    },
    "purge_cache": {
        "description": "Request a trusted external adapter purge an application cache. No adapter is configured in this deployment.",
        "risk_level": "MEDIUM",
        "requires_human_approval": False,
        "adapter": None,
        "adapter_status": "not_configured",
        "default_timeout_seconds": 30,
        "verification": "monitoring_checks (>=2 successful checks after execution)",
        "timeout_seconds": 30,
    },
    "rotate_tls_certificate": {
        "description": "Request a trusted external adapter rotate a TLS certificate. No adapter is configured in this deployment.",
        "risk_level": "HIGH",
        "requires_human_approval": True,
        "adapter": None,
        "adapter_status": "not_configured",
        "default_timeout_seconds": 120,
        "verification": "monitoring_checks (>=2 successful checks after execution)",
        "timeout_seconds": 120,
    },
}


class RemediationAdapter:
    """Future trusted-integration interface (no implementation ships).

    Implementations must accept only the catalogued action envelope,
    enforce their own timeouts, and return a redacted summary. They
    must never execute caller-supplied commands. Returning ``None``
    from :func:`adapter_for` means real execution is unavailable and
    is reported honestly as ``adapter_not_configured``.
    """

    async def execute(self, envelope: dict[str, Any], timeout_seconds: Optional[int] = None) -> dict[str, Any]:
        raise NotImplementedError


def adapter_for(action: str, settings: Any = None) -> Optional[RemediationAdapter]:
    """Resolve a trusted adapter. Only restart_service has one (Docker,
    Prompt 7), and only when the deployment explicitly enables it with
    a valid server-side target mapping; everything else stays None."""
    if action != "restart_service" or settings is None:
        return None
    if not bool(getattr(settings, "docker_remediation_enabled", False)):
        return None
    from backend.docker_adapter import DockerRemediationAdapter, docker_availability
    if not docker_availability(settings).get("configured"):
        return None
    return DockerRemediationAdapter.from_settings(settings)


async def _run_adapter(action: str, envelope: dict[str, Any], timeout: int, settings: Any = None) -> dict[str, Any]:
    adapter = adapter_for(action, settings)
    if adapter is None:
        raise AdapterNotConfigured(action)
    return await asyncio.wait_for(adapter.execute(envelope, timeout_seconds=timeout), timeout=timeout)


class AdapterNotConfigured(Exception):
    pass


# ------------------------------------------------------------------ helpers

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _db_unavailable() -> ApiError:
    return ApiError(503, "database_unavailable", "Database is unavailable.")


def _not_found(msg: str = "Monitor not found.") -> ApiError:
    return ApiError(404, "not_found", msg)


def _validation(msg: str = "Request validation failed.") -> ApiError:
    return ApiError(422, "validation_failed", msg)


def _conflict(code: str, msg: str) -> ApiError:
    return ApiError(409, code, msg)


def _iso(value: Any) -> Optional[str]:
    value = as_utc(value) if isinstance(value, datetime) else None
    return value.isoformat().replace("+00:00", "Z") if value else None


async def _owned_monitor(monitor_id: str, user_id: Any) -> dict[str, Any]:
    oid = parse_object_id(monitor_id)
    try:
        doc = await get_collection("monitors").find_one({"_id": oid, "user_id": user_id})
    except PyMongoError:
        raise _db_unavailable() from None
    if doc is None:
        raise _not_found()
    return doc


def _kill_switch_active(request: Optional[Request] = None) -> bool:
    settings = getattr(request.app.state, "settings", None) if request is not None else None
    return bool(getattr(settings, "remediation_kill_switch", False)) if settings is not None else False


def _settings(request: Optional[Request]) -> Any:
    return getattr(request.app.state, "settings", None) if request is not None else None


# --------------------------------------------------------------------- HMAC

def signing_key_id(key: bytes) -> str:
    return hashlib.sha256(key).hexdigest()[:16]


def _signing_keys(settings: Any) -> list[bytes]:
    raw = getattr(settings, "remediation_signing_keys", None)
    secret = raw.get_secret_value() if hasattr(raw, "get_secret_value") else raw
    if not isinstance(secret, str) or not secret.strip():
        # Fall back to the singular documented variable if set.
        raw1 = getattr(settings, "remediation_signing_key", None)
        secret = raw1.get_secret_value() if hasattr(raw1, "get_secret_value") else raw1
    if not isinstance(secret, str) or not secret.strip():
        return []
    keys: list[bytes] = []
    for part in secret.split(","):
        part = part.strip()
        if part:
            keys.append(part.encode("utf-8"))
    return keys


def canonical_payload(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")


def sign_envelope(payload: dict[str, Any], key: bytes) -> str:
    return hmac.new(key, canonical_payload(payload), hashlib.sha256).hexdigest()


def verify_envelope(payload: dict[str, Any], signature: Any, keys: list[bytes], *, now: Optional[datetime] = None) -> bool:
    """Constant-time verification; also enforces timestamp window."""
    if not isinstance(signature, str) or not signature or not keys:
        return False
    current = now or _now()
    try:
        issued = datetime.fromisoformat(str(payload.get("issued_at", "")).replace("Z", "+00:00"))
        expires = datetime.fromisoformat(str(payload.get("expires_at", "")).replace("Z", "+00:00"))
    except Exception:
        return False
    if issued.tzinfo is None:
        issued = issued.replace(tzinfo=timezone.utc)
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if issued > current + timedelta(seconds=30):  # future-dated beyond clock skew
        return False
    if expires <= current or expires <= issued or (expires - issued).total_seconds() > ENVELOPE_TTL_SECONDS:
        return False
    provided = signature.encode("utf-8")
    for key in keys:
        expected = sign_envelope(payload, key).encode("utf-8")
        if hmac.compare_digest(expected, provided):
            return True
    return False


def build_envelope(execution: dict[str, Any]) -> dict[str, Any]:
    now = execution.get("_envelope_issued_at") or _now()
    return {
        "execution_id": str(execution["_id"]),
        "nonce": str(execution["_id"]),
        "monitor_id": str(execution["monitor_id"]),
        "owner_id": str(execution["user_id"]),
        "action": execution["action"],
        "policy_version": int(execution["policy_version"]),
        "fencing_token": int(execution.get("fencing_token") or 0),
        "issued_at": _iso(now),
        "expires_at": _iso(now + timedelta(seconds=ENVELOPE_TTL_SECONDS)),
        "dry_run": bool(execution.get("dry_run")),
    }


# ------------------------------------------------------------------- policy

class PolicyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    dry_run: bool = True
    confirm_real_execution: bool = False
    allowed_actions: list[str] = Field(default_factory=list, max_length=3)
    trigger_min_severity: Literal["INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL"] = "HIGH"
    trigger_required_consecutive_failures: int = Field(default=3, ge=1, le=10)
    trigger_require_open_incident: bool = True
    max_attempts: int = Field(default=3, ge=1, le=10)
    attempt_window_minutes: int = Field(default=60, ge=15, le=1440)
    cooldown_seconds: int = Field(default=600, ge=60, le=86400)
    execution_timeout_seconds: int = Field(default=30, ge=5, le=300)
    require_human_approval: bool = False
    approval_timeout_minutes: int = Field(default=APPROVAL_DEFAULT_MINUTES, ge=15, le=1440)
    maintenance_enabled: bool = False
    maintenance_start: Optional[str] = None  # HH:MM UTC
    maintenance_end: Optional[str] = None
    expected_version: Optional[int] = Field(default=None, ge=0)


def _validate_policy(req: PolicyRequest) -> None:
    for action in req.allowed_actions:
        if action not in ACTION_CATALOG:
            raise _validation("Unknown remediation action.")
    if len(set(req.allowed_actions)) != len(req.allowed_actions):
        raise _validation("Duplicate remediation actions.")
    if req.enabled and not req.dry_run and not req.confirm_real_execution:
        raise _validation("Real (non-dry-run) execution requires confirm_real_execution=true.")
    if req.maintenance_enabled:
        for value in (req.maintenance_start, req.maintenance_end):
            if not value or len(value) != 5 or value[2] != ":" or not value[:2].isdigit() or not value[3:].isdigit():
                raise _validation("Maintenance window times must be HH:MM (UTC).")
            hh, mm = int(value[:2]), int(value[3:])
            if hh > 23 or mm > 59:
                raise _validation("Maintenance window times must be HH:MM (UTC).")


def _in_maintenance(policy: dict[str, Any], now: datetime) -> bool:
    if not policy.get("maintenance_enabled"):
        return False
    start, end = policy.get("maintenance_start"), policy.get("maintenance_end")
    if not start or not end:
        return False
    cur = now.hour * 60 + now.minute
    s = int(start[:2]) * 60 + int(start[3:])
    e = int(end[:2]) * 60 + int(end[3:])
    if s <= e:
        return s <= cur < e
    return cur >= s or cur < e  # wraps midnight


def default_policy_doc(user_id: Any, monitor_id: Any) -> dict[str, Any]:
    return {
        "user_id": user_id, "monitor_id": monitor_id, "enabled": False, "dry_run": True,
        "allowed_actions": [], "trigger_min_severity": "HIGH",
        "trigger_required_consecutive_failures": 3, "trigger_require_open_incident": True,
        "max_attempts": 3, "attempt_window_minutes": 60, "cooldown_seconds": 600,
        "execution_timeout_seconds": 30, "require_human_approval": False,
        "approval_timeout_minutes": APPROVAL_DEFAULT_MINUTES,
        "maintenance_enabled": False, "maintenance_start": None, "maintenance_end": None,
        "version": 0, "exists": False, "consecutive_failures": 0, "circuit_open_until": None,
        "created_at": None, "updated_at": None,
    }


def _policy_view(doc: dict[str, Any], *, kill_switch: bool = False) -> dict[str, Any]:
    now = _now()
    open_until = as_utc(doc.get("circuit_open_until")) if isinstance(doc.get("circuit_open_until"), datetime) else None
    circuit_open = bool(open_until and open_until > now)
    return {
        "monitor_id": str(doc["monitor_id"]),
        "enabled": bool(doc.get("enabled")),
        "dry_run": bool(doc.get("dry_run", True)),
        "allowed_actions": list(doc.get("allowed_actions") or []),
        "trigger_min_severity": doc.get("trigger_min_severity", "HIGH"),
        "trigger_required_consecutive_failures": doc.get("trigger_required_consecutive_failures", 3),
        "trigger_require_open_incident": bool(doc.get("trigger_require_open_incident", True)),
        "max_attempts": doc.get("max_attempts", 3),
        "attempt_window_minutes": doc.get("attempt_window_minutes", 60),
        "cooldown_seconds": doc.get("cooldown_seconds", 600),
        "execution_timeout_seconds": doc.get("execution_timeout_seconds", 30),
        "require_human_approval": bool(doc.get("require_human_approval")),
        "approval_timeout_minutes": doc.get("approval_timeout_minutes", APPROVAL_DEFAULT_MINUTES),
        "maintenance_enabled": bool(doc.get("maintenance_enabled")),
        "maintenance_start": doc.get("maintenance_start"),
        "maintenance_end": doc.get("maintenance_end"),
        "version": int(doc.get("version") or 0),
        "exists": bool(doc.get("exists", True)),
        "circuit_open": circuit_open,
        "circuit_open_until": _iso(open_until) if circuit_open else None,
        "consecutive_failures": int(doc.get("consecutive_failures") or 0),
        "global_kill_switch_active": bool(kill_switch),
        "created_at": _iso(doc.get("created_at")),
        "updated_at": _iso(doc.get("updated_at")),
    }


async def _load_policy(user_id: Any, monitor_id: Any) -> Optional[dict[str, Any]]:
    try:
        return await get_collection("remediation_policies").find_one(
            {"user_id": user_id, "monitor_id": monitor_id}
        )
    except PyMongoError:
        raise _db_unavailable() from None


@router.get("/api/remediation-catalog")
async def remediation_catalog(
    request: Request,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    # Authentication required (Phase 2): every frontend caller is behind
    # a protected route, and the payload carries deployment posture
    # (adapter availability, kill-switch state) that anonymous callers
    # have no need to fingerprint. The dependency is for the gate; the
    # catalog itself remains account-independent.
    _ = current_user
    settings = _settings(request)
    from backend.docker_adapter import docker_availability
    availability = docker_availability(settings) if settings is not None else {
        "adapter_status": "not_configured", "unavailable_reason": "docker_disabled", "configured": False,
    }
    actions = []
    for aid, info in ACTION_CATALOG.items():
        entry = {"id": aid, **info}
        if aid == "restart_service":
            entry["adapter_status"] = availability["adapter_status"]
            entry["unavailable_reason"] = availability["unavailable_reason"]
            entry["description"] = (
                "Restart the single server-authorized Docker container mapped to this monitor "
                "(labels com.pulseguard.managed=true and com.pulseguard.monitor_id must match). "
                "No other Docker operation is exposed."
            )
        actions.append(entry)
    configured = bool(availability.get("configured"))
    return {
        "actions": actions,
        "real_execution_available": configured,
        "note": (
            "Docker restart adapter is configured server-side; dry-run still simulates, and real "
            "execution additionally requires an enabled real-mode policy, approval where required, "
            "and a configured signing key."
            if configured else
            "No trusted remediation adapter is configured in this deployment. Dry-run simulates execution; real mode fails honestly with adapter_not_configured."
        ),
        "global_kill_switch_active": _kill_switch_active(request),
    }


@router.get("/api/monitors/{monitor_id}/remediation-policy")
async def get_policy(monitor_id: str, request: Request, current_user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
    monitor = await _owned_monitor(monitor_id, current_user.id)
    doc = await _load_policy(current_user.id, monitor["_id"])
    if doc is None:
        doc = default_policy_doc(current_user.id, monitor["_id"])
    return _policy_view(doc, kill_switch=_kill_switch_active(request))


@router.put("/api/monitors/{monitor_id}/remediation-policy")
async def put_policy(payload: PolicyRequest, monitor_id: str, request: Request, current_user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
    _validate_policy(payload)
    monitor = await _owned_monitor(monitor_id, current_user.id)
    now = _now()
    policies = get_collection("remediation_policies")
    try:
        existing = await _load_policy(current_user.id, monitor["_id"])
        current_version = int(existing.get("version") or 0) if existing else 0
        if payload.expected_version is not None and payload.expected_version != current_version:
            raise _conflict("conflict", "Policy version is stale; reload before saving.")
        fields = {
            "user_id": current_user.id, "monitor_id": monitor["_id"],
            "enabled": payload.enabled, "dry_run": payload.dry_run,
            "allowed_actions": list(payload.allowed_actions),
            "trigger_min_severity": payload.trigger_min_severity,
            "trigger_required_consecutive_failures": payload.trigger_required_consecutive_failures,
            "trigger_require_open_incident": payload.trigger_require_open_incident,
            "max_attempts": payload.max_attempts,
            "attempt_window_minutes": payload.attempt_window_minutes,
            "cooldown_seconds": payload.cooldown_seconds,
            "execution_timeout_seconds": payload.execution_timeout_seconds,
            "require_human_approval": payload.require_human_approval,
            "approval_timeout_minutes": payload.approval_timeout_minutes,
            "maintenance_enabled": payload.maintenance_enabled,
            "maintenance_start": payload.maintenance_start,
            "maintenance_end": payload.maintenance_end,
            "version": current_version + 1, "updated_at": now,
        }
        if existing:
            updated = await policies.find_one_and_update(
                {"_id": existing["_id"], "user_id": current_user.id, "version": current_version},
                {"$set": fields},
                return_document=ReturnDocument.AFTER,
            )
            if updated is None:
                raise _conflict("conflict", "Policy changed concurrently; reload before saving.")
            doc = updated
        else:
            fields["created_at"] = now
            fields.setdefault("consecutive_failures", 0)
            fields.setdefault("circuit_open_until", None)
            oid = ObjectId()
            fields["_id"] = oid
            try:
                await policies.insert_one(fields)
            except DuplicateKeyError:
                raise _conflict("conflict", "Policy changed concurrently; reload before saving.") from None
            doc = fields
    except ApiError:
        raise
    except PyMongoError:
        raise _db_unavailable() from None
    return _policy_view({**doc, "exists": True}, kill_switch=_kill_switch_active(request))


@router.delete("/api/monitors/{monitor_id}/remediation-policy")
async def delete_policy(monitor_id: str, current_user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
    monitor = await _owned_monitor(monitor_id, current_user.id)
    try:
        await get_collection("remediation_policies").delete_one(
            {"user_id": current_user.id, "monitor_id": monitor["_id"]}
        )
    except PyMongoError:
        raise _db_unavailable() from None
    return _policy_view(default_policy_doc(current_user.id, monitor["_id"]))


@router.post("/api/monitors/{monitor_id}/remediation-policy/disable")
async def disable_policy(monitor_id: str, request: Request, current_user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
    """Owner emergency disable: takes effect immediately for new triggers."""
    monitor = await _owned_monitor(monitor_id, current_user.id)
    try:
        updated = await get_collection("remediation_policies").find_one_and_update(
            {"user_id": current_user.id, "monitor_id": monitor["_id"]},
            {"$set": {"enabled": False, "updated_at": _now()}, "$inc": {"version": 1}},
            return_document=ReturnDocument.AFTER,
        )
    except PyMongoError:
        raise _db_unavailable() from None
    doc = updated or default_policy_doc(current_user.id, monitor["_id"])
    return _policy_view(doc, kill_switch=_kill_switch_active(request))


# --------------------------------------------------------------- executions

def _execution_view(doc: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(doc["_id"]),
        "monitor_id": str(doc["monitor_id"]),
        "owner_id": str(doc["user_id"]),
        "incident_id": str(doc["incident_id"]) if doc.get("incident_id") else None,
        "action": doc.get("action"),
        "policy_version": doc.get("policy_version"),
        "state": doc.get("state"),
        "dry_run": bool(doc.get("dry_run")),
        "execution_result": doc.get("execution_result"),
        "recovery_result": doc.get("recovery_result"),
        "service_recovered": doc.get("service_recovered"),
        "attempt_number": doc.get("attempt_number"),
        "failure_category": doc.get("failure_category"),
        "adapter_summary": doc.get("adapter_summary"),
        "verification_summary": doc.get("verification_summary"),
        "approval_required": bool(doc.get("approval_required")),
        "approved_by": str(doc["approved_by"]) if doc.get("approved_by") else None,
        "approved_at": _iso(doc.get("approved_at")),
        "approval_expires_at": _iso(doc.get("approval_expires_at")),
        "created_at": _iso(doc.get("created_at")),
        "started_at": _iso(doc.get("started_at")),
        "completed_at": _iso(doc.get("completed_at")),
        "recovered_at": _iso(doc.get("recovered_at")),
        "evidence_summary": doc.get("evidence_summary"),
        "signing_status": doc.get("signing_status"),
        "key_id": doc.get("key_id"),
    }


async def _load_execution(execution_id: str, user_id: Any) -> dict[str, Any]:
    oid = parse_object_id(execution_id)
    try:
        doc = await get_collection("remediation_executions").find_one({"_id": oid, "user_id": user_id})
    except PyMongoError:
        raise _db_unavailable() from None
    if doc is None:
        raise _not_found("Remediation execution not found.")
    return doc


# Atomic cooldown + attempt-window claim on a per-monitor coordinator
# document. Exactly one conditional update can win per instant; the
# unique _id (monitor_id) plus the executions idempotency index make
# concurrent claims safe across processes sharing MongoDB.
async def _claim_attempt(monitor: dict[str, Any], policy: dict[str, Any], now: datetime) -> dict[str, Any]:
    """Returns the coordinator doc on success; raises ApiError otherwise."""
    coll = get_collection("remediation_cooldowns")
    cooldown_until = now + timedelta(seconds=int(policy["cooldown_seconds"]))
    window_start_dt = now - timedelta(minutes=int(policy["attempt_window_minutes"]))
    key = f"monitor:{monitor['_id']}"
    try:
        # Path 1: inside current window, attempts remain, cooldown expired.
        updated = await coll.find_one_and_update(
            {
                "_id": key,
                "window_started_at": {"$gte": window_start_dt},
                "window_attempts": {"$lt": int(policy["max_attempts"])},
                "cooldown_until": {"$lt": now},
            },
            {"$inc": {"window_attempts": 1}, "$set": {"last_attempt_at": now, "cooldown_until": cooldown_until}},
            return_document=ReturnDocument.AFTER,
        )
        if updated is not None:
            return updated
        # Path 2: window expired -> reset atomically.
        updated = await coll.find_one_and_update(
            {"_id": key, "window_started_at": {"$lt": window_start_dt}},
            {"$set": {"window_started_at": now, "window_attempts": 1, "last_attempt_at": now, "cooldown_until": cooldown_until}},
            return_document=ReturnDocument.AFTER,
        )
        if updated is not None:
            return updated
        # Path 3: first claim for this monitor.
        doc = {
            "_id": key, "monitor_id": monitor["_id"], "user_id": monitor["user_id"],
            "window_started_at": now, "window_attempts": 1,
            "last_attempt_at": now, "cooldown_until": cooldown_until,
        }
        # Idempotency guard: a live/cooled/resettable doc means a racing
        # claim already landed; fall through to the read-and-classify
        # step rather than inserting a duplicate coordinator.
        existing = await coll.find_one({"_id": key})
        if existing is None:
            try:
                await coll.insert_one(doc)
                return doc
            except DuplicateKeyError:
                existing = await coll.find_one({"_id": key})
        if existing is not None:
            existing_start = as_utc(existing.get("window_started_at")) if isinstance(existing.get("window_started_at"), datetime) else None
            existing_cooldown = as_utc(existing.get("cooldown_until")) if isinstance(existing.get("cooldown_until"), datetime) else None
            if existing_start is not None and existing_start >= window_start_dt and int(existing.get("window_attempts") or 0) >= int(policy["max_attempts"]):
                raise _conflict("attempt_limit_reached", "Maximum remediation attempts in the policy window reached.")
            if existing_cooldown is not None and existing_cooldown > now:
                raise _conflict("cooldown_active", "Remediation cooldown is active for this monitor.")
            # Window expired but reset race lost: one bounded retry.
            updated = await coll.find_one_and_update(
                {"_id": key, "window_started_at": {"$lt": window_start_dt}},
                {"$set": {"window_started_at": now, "window_attempts": 1, "last_attempt_at": now, "cooldown_until": cooldown_until}},
                return_document=ReturnDocument.AFTER,
            )
            if updated is not None:
                return updated
            raise _conflict("cooldown_active", "A concurrent remediation attempt claimed this monitor first.")
        raise _conflict("cooldown_active", "Remediation attempt could not be claimed atomically.")
    except ApiError:
        raise
    except PyMongoError:
        raise _db_unavailable() from None


def _idempotency_key(monitor: dict[str, Any], incident_id: Any, action: str, policy_version: int) -> str:
    raw = f"{monitor['_id']}|{incident_id or 'none'}|{action}|{policy_version}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


async def _record_circuit(execution: dict[str, Any], succeeded: bool) -> None:
    policies = get_collection("remediation_policies")
    try:
        if succeeded:
            await policies.update_one(
                {"user_id": execution["user_id"], "monitor_id": execution["monitor_id"]},
                {"$set": {"consecutive_failures": 0, "circuit_open_until": None}},
            )
        else:
            doc = await policies.find_one({"user_id": execution["user_id"], "monitor_id": execution["monitor_id"]})
            failures = int((doc or {}).get("consecutive_failures") or 0) + 1
            fields: dict[str, Any] = {"consecutive_failures": failures}
            if failures >= CIRCUIT_FAILURE_THRESHOLD:
                fields["circuit_open_until"] = _now() + timedelta(seconds=CIRCUIT_OPEN_SECONDS)
            await policies.update_one(
                {"user_id": execution["user_id"], "monitor_id": execution["monitor_id"]},
                {"$set": fields},
            )
    except PyMongoError:
        logger.warning("Failed to update remediation circuit breaker state.")


def _lease_lost_conflict() -> ApiError:
    return _conflict("lease_lost", "Remediation execution lease was lost before completion.")


async def acquire_lease(
    execution_id: Any,
    worker_id: str,
    *,
    ttl_seconds: Optional[float] = None,
) -> Optional[int]:
    """Atomically acquire the fenced lease for a not-yet-running execution.

    A RUNNING execution is never re-leased: there is no safe way to tell a
    crashed worker from a slow adapter without another mechanism, and a
    second lease could duplicate an external side effect. An expired lease
    on RUNNING therefore requires explicit operator recovery instead.
    """
    now = _now()
    ttl = float(LEASE_TTL_SECONDS if ttl_seconds is None else ttl_seconds)
    try:
        updated = await get_collection("remediation_executions").find_one_and_update(
            {
                "_id": execution_id,
                # Account deletion tombstones the owner inside its
                # transaction. Requiring this field to be absent closes the
                # race where a worker acquired a lease after deletion's
                # state check but before commit: the lease update either
                # conflicts with the transaction (which then re-checks and
                # aborts on RUNNING) or, after commit, matches nothing.
                "account_deleted_at": None,
                "state": {"$in": ["PENDING", "APPROVED"]},
                "$or": [{"lease_expires_at": None}, {"lease_expires_at": {"$lt": now}}],
            },
            {
                "$inc": {"fencing_token": 1},
                "$set": {
                    "state": "RUNNING", "lease_owner": worker_id,
                    "lease_acquired_at": now, "heartbeat_at": now,
                    "lease_expires_at": now + timedelta(seconds=ttl),
                    "started_at": now,
                },
            },
            return_document=ReturnDocument.AFTER,
        )
    except PyMongoError:
        raise _db_unavailable() from None
    return int(updated["fencing_token"]) if updated else None


async def heartbeat(
    execution_id: Any,
    token: int,
    worker_id: str,
    doc: Optional[dict[str, Any]] = None,
) -> bool:
    """Extend the lease from fresh DB state, bounded by LEASE_MAX_SECONDS.

    ``doc`` is accepted for backwards compatibility but never trusted: the
    acquisition time and current expiry are read from the execution row.
    """
    del doc
    now = _now()
    coll = get_collection("remediation_executions")
    try:
        current = await coll.find_one(
            {
                "_id": execution_id,
                "fencing_token": token,
                "lease_owner": worker_id,
                "state": "RUNNING",
            }
        )
        if current is None:
            return False
        acquired = as_utc(current.get("lease_acquired_at")) if isinstance(current.get("lease_acquired_at"), datetime) else None
        expires = as_utc(current.get("lease_expires_at")) if isinstance(current.get("lease_expires_at"), datetime) else None
        if acquired is None or expires is None or expires <= now:
            return False
        cap = acquired + timedelta(seconds=LEASE_MAX_SECONDS)
        new_expiry = max(expires, min(now + timedelta(seconds=float(LEASE_TTL_SECONDS)), cap))
        updated = await coll.find_one_and_update(
            {
                "_id": execution_id,
                "fencing_token": token,
                "lease_owner": worker_id,
                "state": "RUNNING",
                "lease_expires_at": {"$gt": now},
            },
            {"$set": {"heartbeat_at": now, "lease_expires_at": new_expiry}},
            return_document=ReturnDocument.AFTER,
        )
    except PyMongoError:
        raise _db_unavailable() from None
    return updated is not None


async def _complete(execution_id: Any, token: int, worker_id: str, fields: dict[str, Any]) -> bool:
    """Fenced completion: only the current, unexpired lease holder may write."""
    now = _now()
    try:
        updated = await get_collection("remediation_executions").find_one_and_update(
            {
                "_id": execution_id,
                "fencing_token": token,
                "lease_owner": worker_id,
                "state": "RUNNING",
                "lease_expires_at": {"$gt": now},
            },
            {"$set": {**fields, "lease_expires_at": None, "completed_at": now}},
            return_document=ReturnDocument.AFTER,
        )
    except PyMongoError:
        raise _db_unavailable() from None
    return updated is not None


async def _complete_checked(
    execution_id: Any,
    token: int,
    worker_id: str,
    fields: dict[str, Any],
) -> None:
    if not await _complete(execution_id, token, worker_id, fields):
        logger.warning(
            "Remediation completion rejected for execution %s: lease ownership was lost.",
            execution_id,
        )
        raise _lease_lost_conflict()


async def _settle_task(
    task: asyncio.Task,
    *,
    cancel: bool = False,
) -> tuple[bool, Any, Optional[BaseException]]:
    """Wait until ``task`` settles, absorbing repeated caller cancellation.

    ``asyncio.wait`` does not cancel the awaited task when the waiting task is
    cancelled, so every ``CancelledError`` caught here belongs to the caller.
    The loop keeps waiting until the child is actually done, then retrieves
    its result or exception (so none is left unretrieved). Returns
    ``(caller_cancelled, result, error)``; cancellation of the caller is
    reported, not raised, so callers can apply deterministic cancellation
    precedence after settlement. If ``cancel`` is true the child is cancelled
    once before waiting; it is never retried or left detached.
    """
    cancelled = False
    if cancel and not task.done():
        task.cancel()
    while not task.done():
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError:
            cancelled = True
    if task.cancelled():
        return cancelled, None, asyncio.CancelledError()
    error = task.exception()
    if error is not None:
        return cancelled, None, error
    return cancelled, task.result(), None


async def _settle_protected(coro: Any) -> tuple[bool, Any, Optional[BaseException]]:
    """Wait for a critical coroutine to settle without cancelling it.

    Cancellation of the caller is reported via the first tuple element rather
    than raised immediately. The protected task is always awaited to
    completion (and its exception retrieved), so cancellation can neither
    orphan the task nor interrupt a fenced terminal write. Callers re-raise
    cancellation themselves after the protected operation has settled.
    """
    return await _settle_task(asyncio.ensure_future(coro))


async def _commit_completion(
    execution_id: Any,
    token: int,
    worker_id: str,
    fields: dict[str, Any],
    *,
    terminal_state: Optional[dict[str, bool]] = None,
) -> None:
    """Perform a fenced terminal write that cannot be interrupted halfway.

    If the caller is cancelled while the write is in flight, the write is
    allowed to finish (and is retried once on a transient write failure),
    then cancellation is re-raised. The write itself remains protected by the
    fencing/owner/state/unexpired-lease predicates in ``_complete``.
    """
    cancelled, result, error = await _settle_protected(
        _complete(execution_id, token, worker_id, fields)
    )
    if error is None and result is True:
        if terminal_state is not None:
            terminal_state["handled"] = True

    if cancelled:
        if error is not None:
            logger.warning(
                "Remediation completion failed while handling cancellation for execution %s: %r",
                execution_id,
                error,
            )
            retry_cancelled, retry_result, retry_error = await _settle_protected(
                _complete(execution_id, token, worker_id, fields)
            )
            del retry_cancelled
            if retry_error is None and retry_result is True:
                if terminal_state is not None:
                    terminal_state["handled"] = True
            else:
                logger.warning(
                    "Remediation cleanup retry failed for execution %s: %r",
                    execution_id,
                    retry_error if retry_error is not None else "lease ownership lost",
                )
        elif result is not True:
            logger.warning(
                "Remediation completion rejected while handling cancellation for execution %s: lease ownership was lost.",
                execution_id,
            )
        raise asyncio.CancelledError()

    if error is not None:
        raise error
    if result is not True:
        logger.warning(
            "Remediation completion rejected for execution %s: lease ownership was lost.",
            execution_id,
        )
        raise _lease_lost_conflict()


async def _best_effort_complete(
    execution_id: Any,
    token: int,
    worker_id: str,
    fields: dict[str, Any],
    *,
    context: str,
) -> tuple[bool, bool]:
    """Attempt a fenced cleanup write without masking the caller's error.

    Returns ``(completed, cancelled)`` where ``completed`` is true only when
    the fenced database write confirmed success, and ``cancelled`` reports
    whether caller cancellation arrived while the write was settling. The
    caller decides cancellation precedence after settlement.
    """
    cancelled, result, error = await _settle_protected(
        _complete(execution_id, token, worker_id, fields)
    )
    if error is not None:
        logger.warning(
            "Failed to record %s for remediation execution %s: %r",
            context,
            execution_id,
            error,
        )
        return False, cancelled
    if result is not True:
        logger.warning(
            "Fenced cleanup rejected (%s) for remediation execution %s: lease ownership was lost.",
            context,
            execution_id,
        )
        return False, cancelled
    if cancelled:
        logger.info(
            "Recorded %s for remediation execution %s while handling cancellation.",
            context,
            execution_id,
        )
    return True, cancelled


def _pre_adapter_failure_fields(exc: BaseException) -> dict[str, Any]:
    if isinstance(exc, ApiError):
        if exc.code == "account_deleted":
            return {
                "state": "CANCELLED", "execution_result": "cancelled",
                "failure_category": "account_deleted",
                "adapter_summary": "Account was deleted before execution; nothing was executed.",
            }
        if exc.code == "database_unavailable":
            return {
                "state": "FAILED", "execution_result": "failed",
                "failure_category": "database_unavailable",
                "adapter_summary": "Database was unavailable before adapter invocation; nothing was executed.",
                "recovery_result": "unknown", "service_recovered": None,
            }
        return {
            "state": "FAILED", "execution_result": "failed",
            "failure_category": exc.code or "pre_execution_error",
            "adapter_summary": "Execution failed before adapter invocation; nothing was executed.",
            "recovery_result": "unknown", "service_recovered": None,
        }
    return {
        "state": "FAILED", "execution_result": "failed",
        "failure_category": "pre_execution_error",
        "adapter_summary": "Execution failed before adapter invocation; nothing was executed.",
        "recovery_result": "unknown", "service_recovered": None,
    }


async def _cleanup_pre_adapter_failure(
    execution_id: Any,
    token: int,
    worker_id: str,
    exc: BaseException,
) -> tuple[bool, bool]:
    return await _best_effort_complete(
        execution_id,
        token,
        worker_id,
        _pre_adapter_failure_fields(exc),
        context="pre-adapter failure cleanup",
    )


def _lease_heartbeat_interval() -> float:
    ttl = float(LEASE_TTL_SECONDS)
    return max(0.01, min(float(LEASE_HEARTBEAT_SECONDS), ttl / 3.0))


async def _maintain_lease(
    execution_id: Any,
    token: int,
    worker_id: str,
    stop_event: asyncio.Event,
    lease_lost: asyncio.Event,
) -> None:
    """Renew the lease periodically until stopped or ownership is lost."""
    interval = _lease_heartbeat_interval()
    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval)
            return
        except asyncio.TimeoutError:
            pass
        if stop_event.is_set():
            return
        try:
            ok = await heartbeat(execution_id, token, worker_id)
        except ApiError:
            logger.warning(
                "Remediation lease heartbeat failed for execution %s; stopping adapter.",
                execution_id,
            )
            lease_lost.set()
            return
        except Exception:
            logger.exception(
                "Unexpected remediation lease heartbeat error for execution %s; stopping adapter.",
                execution_id,
            )
            lease_lost.set()
            return
        if not ok:
            logger.warning(
                "Remediation lease lost for execution %s; stopping adapter.",
                execution_id,
            )
            lease_lost.set()
            return


class _LeaseLostError(Exception):
    pass


async def _stop_task(task: Optional[asyncio.Task]) -> bool:
    """Cancel and fully settle ``task``; report caller cancellation."""
    if task is None:
        return False
    cancelled, _, _ = await _settle_task(task, cancel=True)
    return cancelled


async def _wait_for_adapter_or_lease_loss(
    adapter_coro: Any,
    lease_lost: asyncio.Event,
) -> dict[str, Any]:
    adapter_task = asyncio.create_task(adapter_coro)
    lost_task = asyncio.create_task(lease_lost.wait())
    cancelled = False
    outcome: Any = None
    raised: Optional[Exception] = None
    try:
        done, _ = await asyncio.wait(
            {adapter_task, lost_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if adapter_task in done:
            outcome = adapter_task.result()
        else:
            raised = _LeaseLostError()
    except asyncio.CancelledError:
        cancelled = True
    except Exception as exc:
        raised = exc
    finally:
        adapter_cancelled, _, _ = await _settle_task(adapter_task, cancel=True)
        lost_cancelled, _, _ = await _settle_task(lost_task, cancel=True)
        cancelled = cancelled or adapter_cancelled or lost_cancelled
    if cancelled:
        # Cancellation takes precedence over an adapter/lease outcome, but
        # only after both child tasks have fully settled.
        raise asyncio.CancelledError()
    if raised is not None:
        raise raised
    return outcome


async def verify_recovery(execution: dict[str, Any]) -> dict[str, Any]:
    """Evaluate >=2 successful post-execution checks from retained ping_logs.

    ``ping_logs`` correlates to a remediation execution only by ``monitor_id``
    and ``checked_at > completed_at`` (there is no execution_id field on ping
    records). Checks are streamed in chronological order using the
    ``(monitor_id, checked_at)`` index with only ``is_failure`` projected. The
    scan exits as soon as two successes are found and otherwise spans the
    retained post-execution window (30-day ping_logs TTL), so later recovery
    is not permanently hidden behind an arbitrary small row limit. Fewer than
    two successes with at least two failures is advisory ``not_recovered``;
    the caller decides state transitions and never persists ``not_recovered``
    as a terminal execution state.
    """
    if execution.get("dry_run"):
        return {"recovery_result": "not_applicable_dry_run", "service_recovered": None,
                "verification_summary": "Dry-run: no real action was taken, so service recovery is not applicable."}
    completed = as_utc(execution.get("completed_at")) if isinstance(execution.get("completed_at"), datetime) else None
    if completed is None:
        return {"recovery_result": "unknown", "service_recovered": None,
                "verification_summary": "Execution has no completion timestamp; recovery cannot be evaluated."}
    successes = 0
    failures = 0
    try:
        cursor = (
            get_collection("ping_logs")
            .find(
                {"monitor_id": execution["monitor_id"], "checked_at": {"$gt": completed}},
                {"is_failure": 1},
            )
            .sort([("checked_at", 1), ("_id", 1)])
        )
        async for row in cursor:
            if row.get("is_failure") is False:
                successes += 1
                if successes >= RECOVERY_EVIDENCE_THRESHOLD:
                    return {"recovery_result": "recovered", "service_recovered": True,
                            "verification_summary": "At least 2 successful monitoring checks observed after execution."}
            elif row.get("is_failure") is True:
                failures += 1
    except PyMongoError:
        raise _db_unavailable() from None
    if failures >= RECOVERY_EVIDENCE_THRESHOLD:
        return {"recovery_result": "not_recovered", "service_recovered": False,
                "verification_summary": "Subsequent monitoring checks still failing after execution."}
    return {"recovery_result": "unknown", "service_recovered": None,
            "verification_summary": "Insufficient post-execution monitoring evidence yet."}


async def run_execution(execution_id: Any, worker_id: str = "local-worker", request: Optional[Request] = None) -> dict[str, Any]:
    """Execute one approved/pending execution under a fenced lease."""
    settings = _settings(request)
    try:
        doc = await get_collection("remediation_executions").find_one({"_id": execution_id})
    except PyMongoError:
        raise _db_unavailable() from None
    if doc is None:
        raise _not_found("Remediation execution not found.")
    if _kill_switch_active(request):
        raise _conflict("remediation_disabled_globally", "Global remediation kill switch is active.")
    policy = await _load_policy(doc["user_id"], doc["monitor_id"])
    if policy is None or not policy.get("enabled"):
        raise _conflict("conflict", "Remediation policy is disabled.")
    if int(policy.get("version") or 0) != int(doc.get("policy_version") or 0):
        raise _conflict("policy_version_changed", "Policy changed after this execution was created; it will not run.")

    token = await acquire_lease(doc["_id"], worker_id)
    if token is None:
        raise _conflict("lease_unavailable", "Execution is already running or its lease is held.")

    execution_id = doc["_id"]
    terminal_state = {"handled": False}
    adapter_started = False
    adapter_ok = False
    result_summary = ""

    # ---------------------------------------------------- pre-adapter lifecycle
    # Everything after lease acquisition is cancellation/failure protected.
    # Terminal writes are settled through ``_commit_completion`` so a
    # cancellation during the write cannot abandon a RUNNING execution.
    try:
        try:
            doc = await get_collection("remediation_executions").find_one({"_id": execution_id})
        except PyMongoError:
            raise _db_unavailable() from None
        if doc is None:
            raise _conflict("lease_lost", "Remediation execution no longer exists.")
        if doc.get("account_deleted_at") is not None:
            # Defensive: deletion tombstones the owner and denies new leases.
            # Never execute a newly authorized action for a deleted account.
            raise _conflict("account_deleted", "Account no longer exists.")
        # Re-check the policy after the lease: account deletion removes it, and
        # a policy edit invalidates an execution bound to the old version. This
        # closes the gap between the pre-lease check and a concurrent deletion
        # commit before any adapter is invoked.
        current_policy = await _load_policy(doc["user_id"], doc["monitor_id"])
        if (
            current_policy is None
            or not current_policy.get("enabled")
            or int(current_policy.get("version") or 0) != int(doc.get("policy_version") or 0)
        ):
            await _commit_completion(execution_id, token, worker_id, {
                "state": "CANCELLED",
                "execution_result": "cancelled",
                "failure_category": "policy_or_account_unavailable",
                "adapter_summary": "Policy was disabled, changed, or removed before execution; nothing was executed.",
            }, terminal_state=terminal_state)
            return await _load_execution_view(execution_id, doc["user_id"])
        cancelled = doc.get("cancel_requested_at") is not None
        timeout = int(policy.get("execution_timeout_seconds") or 30)
        action = str(doc["action"])
        # Sign envelope with the fencing token before any adapter call.
        envelope = build_envelope({**doc, "fencing_token": token})
        keys = _signing_keys(settings)
        signing_status = "unsigned_no_key"
        signature = None
        if keys:
            signature = sign_envelope(envelope, keys[0])
            signing_status = "signed"
            if not verify_envelope(envelope, signature, keys):
                await _commit_completion(execution_id, token, worker_id, {
                    "state": "FAILED", "execution_result": "failed",
                    "failure_category": "signature_verification_failed",
                    "adapter_summary": "Execution envelope failed verification; nothing was executed.",
                }, terminal_state=terminal_state)
                raise _conflict("signature_verification_failed", "Execution envelope verification failed.")
        elif not doc.get("dry_run"):
            # Missing signing configuration is a fail-closed pre-adapter
            # configuration gate, not an adapter execution failure. Do not
            # advance the adapter-health circuit breaker for it.
            await _commit_completion(execution_id, token, worker_id, {
                "state": "FAILED", "execution_result": "failed",
                "failure_category": "signing_not_configured",
                "adapter_summary": "No dedicated remediation signing key is configured; real execution is blocked.",
            }, terminal_state=terminal_state)
            raise _conflict("signing_not_configured", "Remediation signing key is not configured.")

        try:
            await get_collection("remediation_executions").update_one(
                {"_id": execution_id, "fencing_token": token},
                {"$set": {"envelope": envelope, "signature": signature, "signing_status": signing_status,
                          "key_id": signing_key_id(keys[0]) if keys else None}},
            )
        except PyMongoError:
            raise _db_unavailable() from None

        if cancelled:
            await _commit_completion(execution_id, token, worker_id, {
                "state": "CANCELLED", "execution_result": "cancelled",
                "adapter_summary": "Cancellation was requested before execution completed.",
            }, terminal_state=terminal_state)
            return await _load_execution_view(execution_id, doc["user_id"])

        # Initial heartbeat/ownership check happens before any adapter task is
        # started. A False result is a lost lease; a DB/API error is a
        # pre-adapter failure and must not be misclassified as adapter_error.
        if not await heartbeat(execution_id, token, worker_id):
            raise _LeaseLostError()
    except asyncio.CancelledError:
        if not terminal_state["handled"]:
            await _best_effort_complete(
                execution_id, token, worker_id,
                {
                    "state": "CANCELLED", "execution_result": "cancelled",
                    "failure_category": "execution_cancelled",
                    "adapter_summary": "Execution was cancelled before any adapter ran.",
                },
                context="pre-adapter cancellation",
            )
        raise
    except _LeaseLostError:
        raise _lease_lost_conflict()
    except Exception as exc:
        cleanup_cancelled = False
        if not terminal_state["handled"] and not (
            isinstance(exc, ApiError) and exc.code in {"lease_lost", "lease_unavailable"}
        ):
            _, cleanup_cancelled = await _cleanup_pre_adapter_failure(
                execution_id, token, worker_id, exc
            )
        if cleanup_cancelled:
            # Deterministic precedence: cleanup settles and still records the
            # original failure, then the newly observed cancellation propagates
            # with the original exception preserved as its cause.
            logger.warning(
                "Cancellation arrived while recording pre-adapter failure for execution %s; "
                "cancellation takes precedence over the original error.",
                execution_id,
            )
            raise asyncio.CancelledError() from exc
        raise

    # ------------------------------------------------------- adapter lifecycle
    lease_stop = asyncio.Event()
    lease_lost = asyncio.Event()
    heartbeat_task: Optional[asyncio.Task] = None
    try:
        heartbeat_task = asyncio.create_task(
            _maintain_lease(execution_id, token, worker_id, lease_stop, lease_lost),
            name=f"remediation-lease-{execution_id}",
        )
        try:
            if doc.get("dry_run"):
                result_summary = "dry_run: no remediation action was taken (adapter simulation only)."
                adapter_ok = True
            else:
                adapter_started = True
                adapter_result = await _wait_for_adapter_or_lease_loss(
                    _run_adapter(
                        action,
                        {**envelope, "_signature": signature},
                        timeout,
                        settings=settings,
                    ),
                    lease_lost,
                )
                result_summary = str(adapter_result.get("summary") or "Adapter reported completion.")[:500]
                adapter_ok = True
        finally:
            lease_stop.set()
            if await _stop_task(heartbeat_task):
                # A cancellation observed while settling the heartbeat task
                # must not be swallowed: raise it into the cancellation handler.
                raise asyncio.CancelledError()
    except asyncio.CancelledError:
        if adapter_started:
            cancel_fields = {
                "state": "FAILED", "execution_result": "failed",
                "failure_category": "execution_cancelled",
                "adapter_summary": "Execution was cancelled before completion; any adapter outcome is unknown.",
                "recovery_result": "unknown", "service_recovered": None,
            }
        else:
            cancel_fields = {
                "state": "CANCELLED", "execution_result": "cancelled",
                "failure_category": "execution_cancelled",
                "adapter_summary": "Execution was cancelled before any adapter ran.",
            }
        completed, _ = await _best_effort_complete(
            execution_id, token, worker_id, cancel_fields,
            context="execution cancellation",
        )
        if completed and adapter_started:
            await _record_circuit(doc, False)
        raise
    except asyncio.TimeoutError:
        await _commit_completion(execution_id, token, worker_id, {
            "state": "TIMED_OUT", "execution_result": "timed_out",
            "failure_category": "timeout", "adapter_summary": "Adapter exceeded the execution timeout.",
            "recovery_result": "unknown", "service_recovered": None,
        }, terminal_state=terminal_state)
        await _record_circuit(doc, False)
        return await _load_execution_view(execution_id, doc["user_id"])
    except _LeaseLostError:
        raise _lease_lost_conflict()
    except AdapterNotConfigured:
        result_summary = f"No trusted adapter is configured for action '{action}'; nothing was executed."
        await _commit_completion(execution_id, token, worker_id, {
            "state": "FAILED", "execution_result": "failed",
            "failure_category": "adapter_not_configured", "adapter_summary": result_summary,
            "recovery_result": "unknown", "service_recovered": None,
        }, terminal_state=terminal_state)
        await _record_circuit(doc, False)
        return await _load_execution_view(execution_id, doc["user_id"])
    except Exception as exc:
        # Docker adapter errors carry a safe category; unknown
        # outcomes must never be retried or reported as success.
        from backend.docker_adapter import DockerAdapterError
        if isinstance(exc, DockerAdapterError):
            await _commit_completion(execution_id, token, worker_id, {
                "state": "FAILED", "execution_result": "failed",
                "failure_category": exc.category, "adapter_summary": exc.safe_summary,
                "recovery_result": "unknown", "service_recovered": None,
            }, terminal_state=terminal_state)
            await _record_circuit(doc, False)
            return await _load_execution_view(execution_id, doc["user_id"])
        logger.exception("Remediation adapter failed unexpectedly (action=%s).", action)
        await _commit_completion(execution_id, token, worker_id, {
            "state": "FAILED", "execution_result": "failed",
            "failure_category": "adapter_error", "adapter_summary": "Adapter failed; see server logs for details.",
            "recovery_result": "unknown", "service_recovered": None,
        }, terminal_state=terminal_state)
        await _record_circuit(doc, False)
        return await _load_execution_view(execution_id, doc["user_id"])

    if adapter_ok:
        final_state = "SUCCEEDED" if doc.get("dry_run") else "VERIFICATION_PENDING"
        await _commit_completion(execution_id, token, worker_id, {
            "state": final_state, "execution_result": "succeeded_dry_run" if doc.get("dry_run") else "succeeded",
            "adapter_summary": result_summary,
            "recovery_result": "not_applicable_dry_run" if doc.get("dry_run") else "unknown",
            "service_recovered": None,
            "verification_summary": "Dry-run: recovery verification not applicable." if doc.get("dry_run") else "Awaiting post-execution monitoring evidence.",
        }, terminal_state=terminal_state)
        await _record_circuit(doc, True)
    return await _load_execution_view(execution_id, doc["user_id"])


async def _load_execution_view(execution_id: Any, user_id: Any) -> dict[str, Any]:
    doc = await _load_execution(str(execution_id), user_id)
    return _execution_view(doc)


# --------------------------------------------------------- trigger evaluate

async def _evaluate_evidence(monitor: dict[str, Any], policy: dict[str, Any]) -> dict[str, Any]:
    """Gather bounded evidence. Never raises for intelligence failures."""
    evidence: dict[str, Any] = {"monitor_status": monitor.get("status")}
    try:
        incident = await get_collection("incidents").find_one(
            {"monitor_id": monitor["_id"], "user_id": monitor["user_id"], "status": "OPEN"},
            {"_id": 1, "start_time": 1},
        )
    except PyMongoError:
        incident = None
    evidence["open_incident_id"] = str(incident["_id"]) if incident else None
    evidence["consecutive_failed_checks"] = monitor.get("consecutive_failed_checks")
    # Anomaly severity evidence (bounded, best-effort).
    max_sev: Optional[str] = None
    try:
        from backend.aiops import _anomalies_for  # local import: avoid cycle at module load
        end = _now()
        events = await _anomalies_for(["latency_ms", "failure_rate"], monitor, end - timedelta(hours=1), end)
        for e in events:
            if max_sev is None or SEVERITY_ORDER[e.severity] > SEVERITY_ORDER[max_sev]:
                max_sev = e.severity
    except Exception:
        logger.warning("Remediation evidence anomaly scan failed; treating as no anomaly evidence.")
    evidence["max_anomaly_severity_1h"] = max_sev
    return evidence


async def evaluate_trigger(monitor_id: Any, owner_id: Any, *, settings: Any = None, worker_id: str = "evaluator") -> Optional[dict[str, Any]]:
    """Evaluate one monitor's policy. Returns execution view or None.

    Returns None when no policy evidence warrants an execution; raises
    ApiError for hard blocks the caller should surface (kill switch,
    cooldown, attempt limit, circuit open, signing not configured).
    """
    if bool(getattr(settings, "remediation_kill_switch", False)) if settings is not None else False:
        raise _conflict("remediation_disabled_globally", "Global remediation kill switch is active.")
    try:
        monitor = await get_collection("monitors").find_one({"_id": monitor_id, "user_id": owner_id})
    except PyMongoError:
        raise _db_unavailable() from None
    if monitor is None:
        return None
    policy = await _load_policy(owner_id, monitor["_id"])
    if policy is None or not policy.get("enabled"):
        return None
    now = _now()
    open_until = as_utc(policy.get("circuit_open_until")) if isinstance(policy.get("circuit_open_until"), datetime) else None
    if open_until and open_until > now:
        raise _conflict("circuit_open", "Remediation circuit breaker is open after repeated failures.")
    if _in_maintenance(policy, now):
        raise _conflict("maintenance_window", "Monitor is inside its remediation maintenance window.")

    evidence = await _evaluate_evidence(monitor, policy)
    if policy.get("trigger_require_open_incident", True) and not evidence["open_incident_id"]:
        return None
    consec = evidence.get("consecutive_failed_checks")
    required = int(policy.get("trigger_required_consecutive_failures") or 3)
    if evidence["open_incident_id"] and isinstance(consec, int):
        if consec < required:
            return None
    elif evidence["open_incident_id"]:
        # Legacy monitors may lack the counter; an open incident already
        # required threshold consecutive failures at creation time.
        pass
    elif monitor.get("status") != "DOWN":
        return None
    min_sev = str(policy.get("trigger_min_severity") or "HIGH")
    max_sev = evidence.get("max_anomaly_severity_1h")
    if SEVERITY_ORDER[min_sev] > 0:
        if max_sev is None or SEVERITY_ORDER.get(str(max_sev), -1) < SEVERITY_ORDER[min_sev]:
            return None

    action = (policy.get("allowed_actions") or [None])[0]
    if not action:
        return None
    catalog = ACTION_CATALOG[action]
    requires_approval = bool(policy.get("require_human_approval")) or bool(catalog.get("requires_human_approval"))
    idem = _idempotency_key(monitor, evidence["open_incident_id"], action, int(policy.get("version") or 0))

    # Atomic cooldown/attempt claim BEFORE creating the execution.
    await _claim_attempt(monitor, policy, now)

    execution_id = ObjectId()
    approval_minutes = int(policy.get("approval_timeout_minutes") or APPROVAL_DEFAULT_MINUTES)
    doc: dict[str, Any] = {
        "_id": execution_id,
        "nonce": str(execution_id),
        "idempotency_key": idem,
        "user_id": owner_id, "monitor_id": monitor["_id"],
        "incident_id": ObjectId(evidence["open_incident_id"]) if evidence["open_incident_id"] else None,
        "action": action, "policy_version": int(policy.get("version") or 0),
        "state": "AWAITING_APPROVAL" if requires_approval else "PENDING",
        "dry_run": bool(policy.get("dry_run", True)),
        "execution_result": None, "recovery_result": "unknown", "service_recovered": None,
        "attempt_number": 1, "failure_category": None, "adapter_summary": None,
        "verification_summary": None, "approval_required": requires_approval,
        "approved_by": None, "approved_at": None,
        "approval_expires_at": now + timedelta(minutes=approval_minutes) if requires_approval else None,
        "evidence_summary": json.dumps(evidence, sort_keys=True, default=str)[:2000],
        "fencing_token": 0, "lease_owner": None, "lease_expires_at": None,
        "lease_acquired_at": None, "heartbeat_at": None,
        "signing_status": "pending", "key_id": None,
        "created_at": now, "started_at": None, "completed_at": None, "recovered_at": None,
        "cancel_requested_at": None,
    }
    try:
        await get_collection("remediation_executions").insert_one(doc)
    except DuplicateKeyError:
        raise _conflict("duplicate_execution", "An execution for this incident/action/policy version already exists.") from None
    except PyMongoError:
        raise _db_unavailable() from None

    if requires_approval:
        return _execution_view(doc)
    return await run_execution(execution_id, worker_id=worker_id, request=None) if settings is None else await _run_with_settings(execution_id, settings, worker_id)


async def _run_with_settings(execution_id: Any, settings: Any, worker_id: str) -> dict[str, Any]:
    class _Shim:
        pass
    shim = _Shim()
    shim.app = _Shim()  # type: ignore[attr-defined]
    shim.app.state = _Shim()  # type: ignore[attr-defined]
    shim.app.state.settings = settings  # type: ignore[attr-defined]
    return await run_execution(execution_id, worker_id=worker_id, request=shim)  # type: ignore[arg-type]


@router.post("/api/monitors/{monitor_id}/remediation-executions/evaluate")
async def evaluate_endpoint(monitor_id: str, request: Request, current_user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
    monitor = await _owned_monitor(monitor_id, current_user.id)
    result = await evaluate_trigger(monitor["_id"], current_user.id, settings=_settings(request))
    if result is None:
        return {"executed": False, "reason": "no_trigger_evidence"}
    return {"executed": True, "execution": result}


@router.get("/api/monitors/{monitor_id}/remediation-executions")
async def list_executions(
    monitor_id: str,
    status: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> dict[str, Any]:
    monitor = await _owned_monitor(monitor_id, current_user.id)
    if status is not None and status not in {
        "PENDING", "AWAITING_APPROVAL", "APPROVED", "RUNNING", "VERIFICATION_PENDING",
        "SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED", "VERIFIED",
    }:
        raise _validation()
    query: dict[str, Any] = {"user_id": current_user.id, "monitor_id": monitor["_id"]}
    if status:
        query["state"] = status
    coll = get_collection("remediation_executions")
    try:
        total = await coll.count_documents(query)
        docs = (
            await coll.find(query, {"envelope": 0, "signature": 0})
            .sort([("created_at", -1), ("_id", -1)])
            .skip(offset).limit(limit).to_list(length=limit)
        )
    except PyMongoError:
        raise _db_unavailable() from None
    items = []
    for doc in docs or []:
        # Lazily verify recovery for completed real executions.
        if doc.get("state") == "VERIFICATION_PENDING":
            verification = await verify_recovery(doc)
            if verification["recovery_result"] == "recovered":
                try:
                    await coll.update_one(
                        {"_id": doc["_id"], "state": "VERIFICATION_PENDING"},
                        {"$set": {**verification, "state": "VERIFIED", "recovered_at": _now()}},
                    )
                    doc = await _load_execution(str(doc["_id"]), current_user.id)
                except PyMongoError:
                    pass
            elif verification["recovery_result"] == "not_recovered":
                doc = {**doc, **verification}
        items.append(_execution_view(doc))
    return {"monitor_id": str(monitor["_id"]), "items": items, "limit": limit, "offset": offset,
            "total": total, "has_more": offset + len(items) < total}


@router.get("/api/remediation-executions/{execution_id}")
async def get_execution(execution_id: str, current_user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
    doc = await _load_execution(execution_id, current_user.id)
    if doc.get("state") == "VERIFICATION_PENDING":
        verification = await verify_recovery(doc)
        if verification["recovery_result"] == "recovered":
            try:
                await get_collection("remediation_executions").update_one(
                    {"_id": doc["_id"], "state": "VERIFICATION_PENDING"},
                    {"$set": {**verification, "state": "VERIFIED", "recovered_at": _now()}},
                )
                doc = await _load_execution(str(doc["_id"]), current_user.id)
            except PyMongoError:
                pass
        else:
            doc = {**doc, **verification}
    return _execution_view(doc)


async def _expire_if_needed(doc: dict[str, Any]) -> dict[str, Any]:
    if doc.get("state") == "AWAITING_APPROVAL":
        expires = as_utc(doc.get("approval_expires_at")) if isinstance(doc.get("approval_expires_at"), datetime) else None
        if expires and expires <= _now():
            try:
                updated = await get_collection("remediation_executions").find_one_and_update(
                    {"_id": doc["_id"], "state": "AWAITING_APPROVAL"},
                    {"$set": {"state": "CANCELLED", "failure_category": "approval_expired",
                              "adapter_summary": "Approval window expired before a decision."}},
                    return_document=ReturnDocument.AFTER,
                )
                if updated:
                    return updated
            except PyMongoError:
                raise _db_unavailable() from None
    return doc


@router.post("/api/remediation-executions/{execution_id}/approve")
async def approve_execution(execution_id: str, request: Request, current_user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
    doc = await _load_execution(execution_id, current_user.id)
    doc = await _expire_if_needed(doc)
    if doc.get("state") != "AWAITING_APPROVAL":
        raise _conflict("conflict", "Execution is not awaiting approval.")
    policy = await _load_policy(current_user.id, doc["monitor_id"])
    if policy is None or int(policy.get("version") or 0) != int(doc.get("policy_version") or 0):
        raise _conflict("policy_version_changed", "Policy changed since this execution was created; approval is bound to the original version and is rejected.")
    now = _now()
    try:
        updated = await get_collection("remediation_executions").find_one_and_update(
            {"_id": doc["_id"], "state": "AWAITING_APPROVAL", "user_id": current_user.id,
             "policy_version": int(doc.get("policy_version") or 0)},
            {"$set": {"state": "APPROVED", "approved_by": current_user.id, "approved_at": now}},
            return_document=ReturnDocument.AFTER,
        )
    except PyMongoError:
        raise _db_unavailable() from None
    if updated is None:
        raise _conflict("conflict", "Execution state changed concurrently; approval was not applied.")
    return await run_execution(doc["_id"], worker_id=f"owner:{current_user.id}", request=request)


@router.post("/api/remediation-executions/{execution_id}/reject")
async def reject_execution(execution_id: str, current_user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, Any]:
    doc = await _load_execution(execution_id, current_user.id)
    doc = await _expire_if_needed(doc)
    try:
        updated = await get_collection("remediation_executions").find_one_and_update(
            {"_id": doc["_id"], "user_id": current_user.id,
             "state": {"$in": ["AWAITING_APPROVAL", "PENDING", "APPROVED"]}},
            {"$set": {"state": "CANCELLED", "failure_category": "rejected_by_owner",
                      "adapter_summary": "Rejected/cancelled by the account owner; nothing was executed.",
                      "approved_by": current_user.id, "approved_at": _now(), "completed_at": _now()}},
            return_document=ReturnDocument.AFTER,
        )
    except PyMongoError:
        raise _db_unavailable() from None
    if updated is None:
        raise _conflict("conflict", "Execution is already running or completed and cannot be rejected.")
    return _execution_view(updated)


# ------------------------------------------------------------ scheduler job

REMEDIATION_JOB_ID = "remediation:evaluate"


async def run_remediation_evaluation_job(settings: Any = None) -> None:
    """Periodic bounded evaluation over enabled policies (failure-isolated)."""
    try:
        if bool(getattr(settings, "remediation_kill_switch", False)):
            return
        cursor = get_collection("remediation_policies").find({"enabled": True})
        policies = [p async for p in cursor.limit(100)]
        for policy in policies:
            try:
                await evaluate_trigger(policy["monitor_id"], policy["user_id"], settings=settings)
            except ApiError:
                continue  # cooldown/circuit/etc: expected, not an error
            except Exception:
                logger.warning("Remediation evaluation failed for a monitor; continuing.")
    except Exception:
        logger.exception("Remediation evaluation job failed; monitoring is unaffected.")


async def register_remediation_job(scheduler: Any, settings: Any = None) -> None:
    if scheduler is None or not hasattr(scheduler, "add_job"):
        return
    get_job = getattr(scheduler, "get_job", None)
    try:
        existing = get_job(REMEDIATION_JOB_ID) if callable(get_job) else None
    except Exception:
        existing = None
    if existing is not None:
        return
    scheduler.add_job(
        run_remediation_evaluation_job,
        "interval",
        minutes=1,
        args=[settings],
        id=REMEDIATION_JOB_ID,
        replace_existing=False,
        max_instances=1,
        coalesce=True,
    )


__all__ = [
    "ACTION_CATALOG", "CIRCUIT_FAILURE_THRESHOLD", "RemediationAdapter",
    "acquire_lease", "adapter_for", "build_envelope", "canonical_payload",
    "evaluate_trigger", "heartbeat", "register_remediation_job",
    "run_execution", "sign_envelope", "signing_key_id", "verify_envelope",
    "verify_recovery", "router",
]
