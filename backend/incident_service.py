"""Incident detection and lifecycle transitions for PulseGuard monitors.

Incidents are derived from the authoritative monitor state. An incident is
opened once a failed streak reaches the monitor's configured threshold and is
resolved by the first successful or neutral check after that streak.

Concurrency guarantee: the check service calls
:func:`apply_incident_transition` inside the same MongoDB transaction that
performs the authoritative monitor update, using the monitor document returned
by that update. The monitor write and incident write therefore commit or abort
together. Concurrent checks conflict on the monitor document and are retried by
PyMongo's ``with_transaction`` mechanism against the latest state.

The ``incidents`` collection additionally has a partial unique index on
``monitor_id`` for documents whose ``status`` is ``OPEN``, which prevents
duplicate open incidents as a database-level invariant.

On a real transition this module also creates the pending
notification rows (same transaction, via ``notification_service``);
delivery itself is asynchronous. Incident history read APIs live in
``incidents``.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from bson import ObjectId

from backend.database import get_collection
from backend.notification_service import create_incident_notifications

VALID_MONITOR_STATUSES = frozenset({"UP", "DOWN"})
DEFAULT_FAILURE_THRESHOLD = 3


def _utc_datetime(value: Any) -> Optional[datetime]:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _failure_threshold(document: dict[str, Any]) -> int:
    threshold = document.get("consecutive_failure_threshold", DEFAULT_FAILURE_THRESHOLD)
    if type(threshold) is not int or threshold < 1:
        return DEFAULT_FAILURE_THRESHOLD
    return threshold


def _failure_count(document: dict[str, Any]) -> int:
    count = document.get("consecutive_failed_checks", 0)
    return count if type(count) is int and count > 0 else 0


async def _open_incident_if_needed(
    monitor_id: ObjectId,
    user_id: ObjectId,
    monitor: dict[str, Any],
    session: Any,
) -> None:
    incidents = get_collection("incidents")
    existing = await incidents.find_one(
        {"monitor_id": monitor_id, "user_id": user_id, "status": "OPEN"},
        session=session,
    )
    if existing is not None:
        return

    start_time = (
        _utc_datetime(monitor.get("consecutive_failure_started_at"))
        or _utc_datetime(monitor.get("last_checked_at"))
        or datetime.now(timezone.utc)
    )
    now = datetime.now(timezone.utc)
    document: dict[str, Any] = {
        "monitor_id": monitor_id,
        "user_id": user_id,
        "status": "OPEN",
        "start_time": start_time,
        "end_time": None,
        "downtime_seconds": None,
        "created_at": now,
        "resolved_at": None,
    }

    result = await incidents.update_one(
        {"monitor_id": monitor_id, "user_id": user_id, "status": "OPEN"},
        {"$setOnInsert": document},
        upsert=True,
        session=session,
    )

    incident_id = getattr(result, "upserted_id", None)
    if incident_id is None:
        return
    await create_incident_notifications(
        incident_id=incident_id,
        event="downtime",
        monitor=monitor,
        incident_start_time=start_time,
        session=session,
    )


async def _resolve_open_incident(
    monitor_id: ObjectId,
    user_id: ObjectId,
    monitor: dict[str, Any],
    session: Any,
) -> None:
    incidents = get_collection("incidents")
    incident = await incidents.find_one(
        {"monitor_id": monitor_id, "user_id": user_id, "status": "OPEN"},
        session=session,
    )
    if incident is None:
        return

    end_time = _utc_datetime(monitor.get("last_checked_at")) or datetime.now(timezone.utc)
    start_time = _utc_datetime(incident.get("start_time"))
    downtime_seconds = (
        (end_time - start_time).total_seconds()
        if start_time is not None and end_time >= start_time
        else None
    )

    result = await incidents.update_one(
        {
            "_id": incident.get("_id"),
            "monitor_id": monitor_id,
            "user_id": user_id,
            "status": "OPEN",
        },
        {
            "$set": {
                "status": "RESOLVED",
                "end_time": end_time,
                "downtime_seconds": downtime_seconds,
                "resolved_at": end_time,
            }
        },
        session=session,
    )
    if getattr(result, "matched_count", 0) == 0:
        return
    await create_incident_notifications(
        incident_id=incident["_id"],
        event="recovery",
        monitor=monitor,
        incident_start_time=start_time,
        ended_at=end_time,
        downtime_seconds=downtime_seconds,
        session=session,
    )


async def apply_incident_transition(
    monitor: dict[str, Any],
    *,
    user_id: ObjectId,
    session: Any,
) -> None:
    """Apply incident transitions for an authoritative monitor document.

    ``monitor`` must be the post-update document returned by the monitor
    update in the same transaction. ``session`` must be the transaction
    session used for every read and write here. Ownership is re-verified
    against the document; mismatches are ignored.

    PyMongo exceptions are deliberately not converted here: their error
    labels (for example ``TransientTransactionError``) must reach
    ``AsyncClientSession.with_transaction`` so it can retry the callback.
    The outer service boundary converts an exhausted transaction failure
    into a safe 503 error.
    """

    monitor_id = monitor.get("_id")
    if not isinstance(monitor_id, ObjectId):
        return
    if monitor.get("user_id") != user_id:
        return

    status = monitor.get("status")
    if status not in VALID_MONITOR_STATUSES:
        return

    if status == "DOWN":
        if _failure_count(monitor) >= _failure_threshold(monitor):
            await _open_incident_if_needed(monitor_id, user_id, monitor, session)
        return

    await _resolve_open_incident(monitor_id, user_id, monitor, session)


__all__ = ["apply_incident_transition"]
