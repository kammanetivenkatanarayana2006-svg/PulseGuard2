"""Persistence and monitor-state updates for one monitoring check.

This service composes the Task 4.1 execution primitive with the
approved ``ping_logs`` schema and monitor status semantics. The HTTP
request runs outside any database transaction; the authoritative monitor
update and the corresponding incident lifecycle transition then run in
one retrying MongoDB transaction so they commit or abort together. It
does not schedule checks, deliver notifications, or expose an API
endpoint.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

import httpx
from bson import ObjectId
from pymongo import ReturnDocument
from pymongo.errors import PyMongoError

from backend.database import get_collection, run_in_transaction
from backend.errors import ApiError
from backend.incident_service import apply_incident_transition
from backend.monitoring import MonitorCheckResult, execute_monitor_check
from backend.url_validation import Resolver


def _database_unavailable() -> ApiError:
    return ApiError(503, "database_unavailable", "Database is unavailable.")


def _not_found() -> ApiError:
    return ApiError(404, "not_found", "Monitor not found.")


async def _compensate_ping_log(ping_log_id: Any) -> None:
    """Best-effort cleanup for a ping log whose monitor state was not applied.

    If cleanup fails, the ping log remains until its normal TTL and the
    original safe API error is still returned to the caller.
    """

    try:
        await get_collection("ping_logs").delete_one({"_id": ping_log_id})
    except PyMongoError:
        pass


class _MonitorDeleted(Exception):
    """The monitor no longer exists for this owner."""


class _MonitorPaused(Exception):
    """The monitor became PAUSED before this check could be applied."""


def _bson_utc_ms(value: datetime) -> datetime:
    """Round a UTC datetime down to millisecond precision.

    MongoDB/BSON stores datetimes with millisecond precision. The
    authoritative recency tuple uses this normalized value as
    ``last_checked_at_ms`` so comparisons in MongoDB and in Python see
    the same timestamp.
    """

    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    value = value.astimezone(timezone.utc)
    microsecond = (value.microsecond // 1000) * 1000
    return value.replace(microsecond=microsecond)


def _checked_at_microseconds(value: datetime) -> int:
    """Return the microsecond component used as a same-millisecond tie-breaker."""

    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    value = value.astimezone(timezone.utc)
    return value.microsecond


async def execute_and_persist_monitor_check(
    monitor_id: ObjectId,
    *,
    user_id: ObjectId,
    resolver: Optional[Resolver] = None,
    transport: Optional[httpx.AsyncBaseTransport] = None,
    max_redirects: int = 5,
) -> MonitorCheckResult:
    """Execute one check for an owned monitor and persist its outcome.

    The monitor is fetched using both its ID and the owner's ID. A
    paused monitor is not executed. After execution, a document
    matching the approved ``ping_logs`` schema is inserted, then
    monitoring-state fields on the monitor are updated atomically:

    - ``status`` becomes DOWN for a failed result and UP for a
      successful or neutral result;
    - ``consecutive_failed_checks`` is incremented atomically for a
      failed result and reset to zero for a successful or neutral
      result;
    - ``last_checked_at``, ``last_status_code``, and
      ``last_latency_ms`` mirror the completed check; and
    - ``updated_at`` is set to the check completion time.

    Authoritative ordering uses ``(last_checked_at_ms, last_checked_at_us,
    last_check_id)`` where ``last_checked_at_ms`` is the check completion
    time truncated to BSON millisecond precision, ``last_checked_at_us`` is
    the pre-truncation microsecond component used to break same-millisecond
    BSON ties, and ``last_check_id`` is a unique ObjectId final tie-breaker.
    The update applies only when this tuple is strictly newer than the
    monitor's stored tuple. This prevents an older out-of-order result from
    regressing monitor state when distinct Python timestamps collapse to the
    same BSON millisecond. For legacy monitors missing ordering fields, an
    equal-millisecond result is not applied because its position in the
    tuple is ambiguous; a strictly newer BSON millisecond is applied and
    initializes the ordering fields.

    The monitor update is conditional on ownership and ``status !=
    PAUSED``. The authoritative update and the incident lifecycle
    transition run in one retrying MongoDB transaction, so concurrent
    failure/recovery results cannot leave an OPEN incident after the
    monitor has recovered. The ping log is inserted before the
    transaction: if the ping-log insert fails, the monitor is not
    updated; if the transaction fails, the already-inserted ping log
    remains as the durable record of the executed check.
    """

    try:
        document = await get_collection("monitors").find_one(
            {"_id": monitor_id, "user_id": user_id}
        )
    except PyMongoError:
        raise _database_unavailable() from None

    if document is None:
        raise _not_found()
    if document.get("status") == "PAUSED":
        raise ApiError(409, "conflict", "Monitor is paused.")

    result = await execute_monitor_check(
        document,
        resolver=resolver,
        transport=transport,
        max_redirects=max_redirects,
    )

    # Normalize to BSON millisecond precision before persistence/compare.
    raw_checked_at = result.checked_at
    checked_at = _bson_utc_ms(raw_checked_at)
    check_id = ObjectId()
    checked_at_us = _checked_at_microseconds(raw_checked_at)
    result = MonitorCheckResult(
        checked_at=checked_at,
        success=result.success,
        status_code=result.status_code,
        latency_ms=result.latency_ms,
        is_failure=result.is_failure,
        outcome=result.outcome,
        error_code=result.error_code,
        error_message=result.error_message,
        ssl_days_remaining=result.ssl_days_remaining,
        certificate_expiry=result.certificate_expiry,
        security_grade=result.security_grade,
        hsts_present=result.hsts_present,
        x_frame_options_present=result.x_frame_options_present,
        csp_present=result.csp_present,
    )

    ping_document: dict[str, Any] = {
        "monitor_id": monitor_id,
        "checked_at": checked_at,
        "status_code": result.status_code,
        "latency_ms": result.latency_ms,
        "is_failure": result.is_failure,
        # PRD/Architecture schema allows "none" for no error; keep the
        # approved string value for successful/neutral outcomes.
        # Assertion failures use error_code="assertion_failed" (D4)
        # and count toward the consecutive-failure threshold via
        # is_failure, exactly like other failed checks.
        "error_code": result.error_code or "none",
        "ssl_days_remaining": result.ssl_days_remaining,
        "certificate_expiry": result.certificate_expiry,
        "security_grade": result.security_grade,
        "hsts_present": result.hsts_present,
        "x_frame_options_present": result.x_frame_options_present,
        "csp_present": result.csp_present,
    }

    try:
        insert_result = await get_collection("ping_logs").insert_one(ping_document)
    except PyMongoError:
        raise _database_unavailable() from None

    inserted_ping_id = getattr(insert_result, "inserted_id", None)
    if inserted_ping_id is None:
        raise _database_unavailable()

    # Authoritative recency guard: (checked_at_ms, checked_at_us,
    # check_id) must be strictly newer than stored state.
    # checked_at_ms is BSON-normalized (ms precision). checked_at_us is the
    # full microsecond component of the pre-truncation timestamp and breaks
    # ties when distinct Python timestamps collapse to the same BSON
    # millisecond. check_id is a final unique tie-breaker for true
    # same-microsecond races.
    #
    # Legacy monitors may have last_checked_at but no ordering fields.
    # For an equal BSON millisecond we only allow an update when stored
    # ordering fields are present and the incoming tuple is strictly newer;
    # missing/null legacy ordering fields make the equal-ms case ambiguous,
    # so we preserve existing monitor state (the ping log is still kept).
    update_filter: dict[str, Any] = {
        "_id": monitor_id,
        "user_id": user_id,
        "status": {"$ne": "PAUSED"},
        "$or": [
            {"last_checked_at": {"$exists": False}},
            {"last_checked_at": None},
            {"last_checked_at": {"$lt": checked_at}},
            {
                "last_checked_at": checked_at,
                "last_checked_at_us": {"$gte": 0, "$lt": checked_at_us},
            },
            {
                "last_checked_at": checked_at,
                "last_checked_at_us": checked_at_us,
                "last_check_id": {"$exists": True, "$ne": None, "$lt": check_id},
            },
        ],
    }
    status_update: dict[str, Any] = {
        "status": "DOWN" if result.is_failure else "UP",
        "last_checked_at": checked_at,
        "last_checked_at_us": checked_at_us,
        "last_check_id": check_id,
        "last_status_code": result.status_code,
        "last_latency_ms": result.latency_ms,
        "ssl_days_remaining": result.ssl_days_remaining,
        "certificate_expiry": result.certificate_expiry,
        "security_grade": result.security_grade,
        "hsts_present": result.hsts_present,
        "x_frame_options_present": result.x_frame_options_present,
        "csp_present": result.csp_present,
        "updated_at": checked_at,
    }
    if result.is_failure:
        status_update["consecutive_failed_checks"] = {
            "$add": [{"$ifNull": ["$consecutive_failed_checks", 0]}, 1]
        }
        status_update["consecutive_failure_started_at"] = {
            "$cond": [
                {"$eq": [{"$ifNull": ["$consecutive_failed_checks", 0]}, 0]},
                checked_at,
                {"$ifNull": ["$consecutive_failure_started_at", checked_at]},
            ]
        }
    else:
        status_update["consecutive_failed_checks"] = 0
        status_update["consecutive_failure_started_at"] = None
    update_operations: list[dict[str, Any]] = [{"$set": status_update}]

    async def _apply_monitor_transition(session: Any) -> None:
        monitors = get_collection("monitors")
        updated_monitor = await monitors.find_one_and_update(
            update_filter,
            update_operations,
            return_document=ReturnDocument.AFTER,
            session=session,
        )

        if updated_monitor is None:
            current = await monitors.find_one(
                {"_id": monitor_id, "user_id": user_id},
                {"status": 1},
                session=session,
            )
            if current is None:
                raise _MonitorDeleted()
            if current.get("status") == "PAUSED":
                raise _MonitorPaused()
            # A newer completed check is already authoritative. The ping log
            # remains an accurate record of this executed check.
            return

        await apply_incident_transition(
            updated_monitor,
            user_id=user_id,
            session=session,
        )

    try:
        await run_in_transaction(_apply_monitor_transition)
    except _MonitorDeleted:
        await _compensate_ping_log(inserted_ping_id)
        raise _not_found()
    except _MonitorPaused:
        await _compensate_ping_log(inserted_ping_id)
        raise ApiError(409, "conflict", "Monitor is paused.")
    except PyMongoError:
        raise _database_unavailable() from None

    return result


__all__ = ["execute_and_persist_monitor_check"]
