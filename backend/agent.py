"""Per-monitor agent authentication and telemetry ingestion (decision D3).

Trust model:

- Each monitor may have **one** active agent key. The plaintext key
  (``pgagent_…``) is returned exactly once, by the create/rotate
  endpoint. Only its SHA-256 hash is stored on the monitor document;
  hashes are never serialised by monitor read APIs.
- Ingestion authenticates with the ``X-Agent-Key`` header, resolves
  the key hash to exactly one monitor, and can only *append telemetry*
  for that monitor. The agent credential grants no read or settings
  access, and authenticated-user endpoints never accept it.
- Rotation replaces the hash (the old key stops working immediately);
  revocation clears the hash. Deleting a monitor removes the document
  and cascades to ``agent_metrics`` (see ``monitors.delete_monitor``).
- ``recorded_at`` is bounded to a documented clock-skew policy: at most
  ``MAX_CLOCK_SKEW_SECONDS`` in the future and at most
  ``MAX_RECORDED_AGE_SECONDS`` (24h) in the past. The shipped agent stamps
  each sample at collection time and sends immediately (a failed sample
  is discarded, never queued), so 24h tolerates severe host clock skew
  and brief outages without letting a key holder fabricate weeks of
  history. Server ``received_at`` is stored separately and remains the
  authoritative receipt record.
- Telemetry persistence is transactional with a fenced monitor update.
  A concurrent account/monitor deletion therefore either wins (this
  request aborts and writes no telemetry) or conflicts with the agent
  transaction (deletion retries and removes the committed sample).
  Ingestion can never append telemetry after its monitor is gone.

Payload-size enforcement relies on FastAPI/Pydantic field bounds plus
the dedicated ``agent_ingest`` rate-limit rule (see ``rate_limit``);
the 30-second agent cadence makes 120/min/IP generous for one agent.
Multi-agent NAT sharing that bucket is a Prompt 2 concern.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from bson import ObjectId
from bson.errors import InvalidId
from fastapi import APIRouter, Depends, Header, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from pymongo.errors import PyMongoError

from backend.api_utils import ApiModel
from backend.auth import AuthenticatedUser, get_current_user
from backend.database import get_collection, run_in_transaction
from backend.errors import ApiError
from backend.rate_limit import AGENT_INGEST_RATE_LIMIT, RateLimitExceeded

router = APIRouter(tags=["agent"])

AGENT_KEY_PREFIX = "pgagent_"
MAX_CLOCK_SKEW_SECONDS = 300
# Past bound of the clock-skew policy (see module docstring): samples
# older than this are rejected rather than rewritten.
MAX_RECORDED_AGE_SECONDS = 24 * 60 * 60


class AgentKeyResponse(ApiModel):
    """Returned only by create/rotate. Never includes the stored hash."""

    monitor_id: str
    agent_key: str
    key_created_at: datetime


class AgentIngestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cpu_percent: float = Field(ge=0, le=100, allow_inf_nan=False)
    ram_percent: float = Field(ge=0, le=100, allow_inf_nan=False)
    disk_percent: float = Field(ge=0, le=100, allow_inf_nan=False)
    net_connections: int = Field(ge=0, le=1_000_000)
    recorded_at: Optional[datetime] = None


class AgentIngestResponse(BaseModel):
    status: str = "accepted"
    monitor_id: str


def generate_agent_key() -> str:
    """Cryptographically secure per-monitor agent key (plaintext)."""
    return AGENT_KEY_PREFIX + secrets.token_urlsafe(32)


def hash_agent_key(key: str) -> str:
    """SHA-256 hex digest of an agent key; only this is persisted."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def agent_key_matches(presented: Any, stored_hash: Any) -> bool:
    """Constant-time check of a presented key against a stored hash."""
    if not isinstance(presented, str) or not presented.startswith(AGENT_KEY_PREFIX):
        return False
    if not isinstance(stored_hash, str) or not stored_hash:
        return False
    return hmac.compare_digest(hash_agent_key(presented), stored_hash)


def _database_unavailable() -> ApiError:
    return ApiError(503, "database_unavailable", "Database is unavailable.")


def _not_found() -> ApiError:
    return ApiError(404, "not_found", "Monitor not found.")


def _invalid_agent_key() -> ApiError:
    # One generic error for missing/malformed/wrong/revoked keys so
    # failures do not reveal whether a monitor or key exists.
    return ApiError(401, "invalid_agent_key", "Invalid agent key.")


def _parse_monitor_id(value: str) -> ObjectId:
    try:
        return ObjectId(value)
    except (InvalidId, TypeError, ValueError):
        raise _not_found() from None


async def _find_owned_monitor(monitor_object_id: ObjectId, user_id: ObjectId) -> dict[str, Any]:
    try:
        document = await get_collection("monitors").find_one(
            {"_id": monitor_object_id, "user_id": user_id}
        )
    except PyMongoError:
        raise _database_unavailable() from None
    if document is None:
        raise _not_found()
    return document


@router.post(
    "/api/monitors/{monitor_id}/agent-key",
    response_model=AgentKeyResponse,
    status_code=201,
)
async def create_or_rotate_agent_key(
    monitor_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> AgentKeyResponse:
    """Create a monitor's agent key, or rotate the existing one.

    The plaintext is returned once here and nowhere else. Rotation
    replaces the stored hash atomically via a single owner-scoped
    update; the previous key is invalid from this point.
    """
    monitor_object_id = _parse_monitor_id(monitor_id)
    await _find_owned_monitor(monitor_object_id, current_user.id)
    plaintext = generate_agent_key()
    now = datetime.now(timezone.utc)
    try:
        result = await get_collection("monitors").update_one(
            {"_id": monitor_object_id, "user_id": current_user.id},
            {
                "$set": {
                    "agent_key_hash": hash_agent_key(plaintext),
                    "agent_key_created_at": now,
                    "agent_key_revoked_at": None,
                    "updated_at": now,
                }
            },
        )
    except PyMongoError:
        raise _database_unavailable() from None
    if getattr(result, "matched_count", 0) == 0:
        raise _not_found()
    return AgentKeyResponse(
        monitor_id=str(monitor_object_id),
        agent_key=plaintext,
        key_created_at=now,
    )


@router.delete("/api/monitors/{monitor_id}/agent-key", status_code=204)
async def revoke_agent_key(
    monitor_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> Response:
    """Revoke a monitor's agent key (ingestion then rejects it)."""
    monitor_object_id = _parse_monitor_id(monitor_id)
    await _find_owned_monitor(monitor_object_id, current_user.id)
    now = datetime.now(timezone.utc)
    try:
        result = await get_collection("monitors").update_one(
            {"_id": monitor_object_id, "user_id": current_user.id},
            {
                "$set": {
                    "agent_key_hash": None,
                    "agent_key_revoked_at": now,
                    "updated_at": now,
                }
            },
        )
    except PyMongoError:
        raise _database_unavailable() from None
    if getattr(result, "matched_count", 0) == 0:
        raise _not_found()
    return Response(status_code=204)


@router.post("/api/agent/ingest", response_model=AgentIngestResponse, status_code=201)
async def ingest_agent_metrics(
    payload: AgentIngestRequest,
    request: Request,
    x_agent_key: Optional[str] = Header(default=None, alias="X-Agent-Key"),
) -> AgentIngestResponse:
    """Append one telemetry sample for the key's owning monitor only.

    The monitor update and telemetry insert share one MongoDB transaction.
    Deletion (which removes the monitor) and key rotation/revocation both
    write the same monitor document, so they serialize with this request:
    a request that loses the race writes nothing.
    """
    if not x_agent_key or not x_agent_key.startswith(AGENT_KEY_PREFIX):
        raise _invalid_agent_key()
    digest = hash_agent_key(x_agent_key)

    now = datetime.now(timezone.utc)
    recorded_at = payload.recorded_at
    if recorded_at is not None:
        if recorded_at.tzinfo is None:
            recorded_at = recorded_at.replace(tzinfo=timezone.utc)
        recorded_at = recorded_at.astimezone(timezone.utc)
        if recorded_at > now + timedelta(seconds=MAX_CLOCK_SKEW_SECONDS):
            raise ApiError(422, "validation_failed", "Request validation failed.")
        if recorded_at < now - timedelta(seconds=MAX_RECORDED_AGE_SECONDS):
            raise ApiError(422, "validation_failed", "Request validation failed.")
    else:
        recorded_at = now

    # Per-monitor ingestion budget (Phase 2), in addition to the
    # per-IP flood bucket in middleware: the IP bucket alone is shared
    # by every agent behind one NAT and bypassed by source-IP rotation
    # for a single key. The bucket is keyed by the resolved monitor id
    # and only consulted after the presented key verifies against that
    # monitor, so unauthenticated callers cannot select or exhaust
    # another monitor's budget, and unknown keys create no state.
    rate_limiter = getattr(request.app.state, "rate_limiter", None)
    if rate_limiter is not None:
        try:
            resolved = await get_collection("monitors").find_one(
                {"agent_key_hash": digest}, {"_id": 1, "agent_key_hash": 1}
            )
        except PyMongoError:
            raise _database_unavailable() from None
        if resolved is not None and agent_key_matches(x_agent_key, resolved.get("agent_key_hash")):
            try:
                await rate_limiter.check(
                    f"agent_monitor:{resolved['_id']}", AGENT_INGEST_RATE_LIMIT
                )
            except RateLimitExceeded as exc:
                raise ApiError(
                    429,
                    "rate_limit_exceeded",
                    "Too many requests.",
                    headers={"Retry-After": str(exc.retry_after)},
                ) from None

    document: dict[str, Any] = {
        "recorded_at": recorded_at,
        "cpu_percent": float(payload.cpu_percent),
        "ram_percent": float(payload.ram_percent),
        "disk_percent": float(payload.disk_percent),
        "net_connections": int(payload.net_connections),
        "received_at": now,
    }

    async def _persist(session: Any) -> ObjectId:
        monitors = get_collection("monitors")
        try:
            monitor = await monitors.find_one({"agent_key_hash": digest}, session=session)
        except PyMongoError:
            raise _database_unavailable() from None
        if monitor is None or not agent_key_matches(
            x_agent_key, monitor.get("agent_key_hash")
        ):
            raise _invalid_agent_key()
        if monitor.get("status") == "PAUSED":
            # A paused monitor does not collect telemetry; the key itself
            # remains valid for when the monitor is resumed.
            raise ApiError(409, "conflict", "Monitor is paused.")

        # This write is the deletion/rotation fence. If the monitor was
        # deleted or its key changed, the update matches nothing and the
        # telemetry insert below is never reached.
        try:
            fenced = await monitors.update_one(
                {
                    "_id": monitor["_id"],
                    "agent_key_hash": digest,
                    "status": {"$ne": "PAUSED"},
                },
                {"$set": {"agent_last_ingest_at": now}},
                session=session,
            )
        except PyMongoError:
            raise _database_unavailable() from None
        if getattr(fenced, "matched_count", 0) == 0:
            raise _invalid_agent_key()

        sample = {**document, "monitor_id": monitor["_id"]}
        try:
            result = await get_collection("agent_metrics").insert_one(
                sample, session=session
            )
        except PyMongoError:
            raise _database_unavailable() from None
        if getattr(result, "inserted_id", None) is None:
            raise _database_unavailable()
        return monitor["_id"]

    try:
        monitor_id = await run_in_transaction(_persist)
    except PyMongoError:
        raise _database_unavailable() from None
    return AgentIngestResponse(monitor_id=str(monitor_id))


__all__ = [
    "AGENT_KEY_PREFIX",
    "AgentIngestRequest",
    "AgentIngestResponse",
    "AgentKeyResponse",
    "agent_key_matches",
    "generate_agent_key",
    "hash_agent_key",
    "router",
]
