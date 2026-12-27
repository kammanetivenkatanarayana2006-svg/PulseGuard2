"""APScheduler integration for periodic monitor checks.

This module registers one recurring job per eligible monitor on the
process-local scheduler. Job execution delegates entirely to the approved
check service (``execute_and_persist_monitor_check``); it does not duplicate
HTTP execution, persistence, or status-transition logic. Incident
transitions and notification creation happen inside that check
service's transaction. No distributed coordination is implemented here.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, AsyncIterator, Mapping, Optional

from apscheduler.jobstores.base import JobLookupError
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from bson import ObjectId
from bson.errors import InvalidId
from pymongo.errors import PyMongoError

from backend.check_service import execute_and_persist_monitor_check
from backend.database import get_collection
from backend.errors import ApiError
from backend.scheduler import get_scheduler

logger = logging.getLogger(__name__)

MONITOR_JOB_PREFIX = "monitor:"
DEFAULT_INTERVAL_MINUTES = 5
MONITOR_JOB_MISFIRE_GRACE_SECONDS = 60
VALID_ACTIVE_STATUSES = frozenset({"UP", "DOWN"})

# Monitors with an in-flight check in this process. APScheduler's
# ``max_instances=1`` is the primary guard; this set also protects against
# overlapping runs from separate invocations of the job function.
_running_monitor_ids: set[str] = set()
_running_monitor_ids_lock = threading.Lock()


class MonitorJobError(RuntimeError):
    """Safe, non-secret error for monitor-job registration failures."""


class MonitorAlreadyRunning(Exception):
    """A check for this monitor already holds the process-local guard."""


def monitor_job_id(monitor_id: ObjectId | str) -> str:
    """Return the stable, deterministic scheduler job ID for a monitor."""

    return f"{MONITOR_JOB_PREFIX}{monitor_id}"


def monitor_interval_seconds(document: Mapping[str, Any]) -> Optional[int]:
    """Return the check interval in seconds for a monitor document.

    ``interval_seconds`` is honored when present (positive integer).
    Otherwise the persisted ``interval_minutes`` field (1, 5, or 15 per the
    PRD) is converted to seconds. Invalid values return ``None``.
    """

    interval_seconds = document.get("interval_seconds")
    if type(interval_seconds) is int and interval_seconds > 0:
        return interval_seconds

    interval_minutes = document.get("interval_minutes", DEFAULT_INTERVAL_MINUTES)
    if type(interval_minutes) is not int or interval_minutes <= 0:
        return None
    return interval_minutes * 60


def _parse_monitor_id(value: Any) -> Optional[ObjectId]:
    if isinstance(value, ObjectId):
        return value
    if isinstance(value, str):
        try:
            return ObjectId(value)
        except (InvalidId, TypeError, ValueError):
            return None
    return None


def _is_eligible(document: Mapping[str, Any]) -> bool:
    """Return whether a monitor may be checked.

    Only the explicitly valid active statuses are eligible. Paused,
    missing, and unknown statuses are skipped.
    """

    return document.get("status") in VALID_ACTIVE_STATUSES


@dataclass(frozen=True)
class _JobChange:
    """A scheduler change that can be rolled back with public APIs."""

    job_id: str
    created: bool
    previous_trigger: Any = None


def _upsert_monitor_job(
    scheduler: AsyncIOScheduler,
    monitor_id: ObjectId,
    interval_seconds: int,
) -> Optional[_JobChange]:
    job_id = monitor_job_id(monitor_id)
    job = scheduler.get_job(job_id)

    if job is None:
        scheduler.add_job(
            run_monitor_job,
            "interval",
            seconds=interval_seconds,
            id=job_id,
            args=[monitor_id],
            replace_existing=False,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=MONITOR_JOB_MISFIRE_GRACE_SECONDS,
        )
        return _JobChange(job_id=job_id, created=True)

    trigger = getattr(job, "trigger", None)
    current_interval = getattr(trigger, "interval", None)
    current_seconds = (
        current_interval.total_seconds() if hasattr(current_interval, "total_seconds") else None
    )
    if current_seconds != interval_seconds:
        scheduler.reschedule_job(job_id, trigger="interval", seconds=interval_seconds)
        return _JobChange(job_id=job_id, created=False, previous_trigger=trigger)
    return None


def _rollback_changes(scheduler: AsyncIOScheduler, changes: list[_JobChange]) -> None:
    """Best-effort rollback using only APScheduler public APIs."""

    for change in reversed(changes):
        try:
            if change.created:
                scheduler.remove_job(change.job_id)
            elif change.previous_trigger is not None:
                scheduler.reschedule_job(change.job_id, trigger=change.previous_trigger)
            else:
                logger.error(
                    "Cannot restore previous schedule for monitor job %s.", change.job_id
                )
        except JobLookupError:
            pass
        except Exception:
            logger.exception("Failed to roll back monitor job %s.", change.job_id)


async def sync_monitor_job(
    monitor: Optional[Mapping[str, Any]],
    *,
    monitor_id: Optional[ObjectId] = None,
    scheduler: Optional[AsyncIOScheduler] = None,
) -> bool:
    """Synchronize one monitor's job with scheduler state.

    Returns ``False`` when no running scheduler is available (startup
    reconciliation remains the recovery mechanism). Scheduler operation
    failures propagate to the caller. Passing ``monitor=None`` removes the job.
    """

    active_scheduler = scheduler if scheduler is not None else get_scheduler()
    if active_scheduler is None or not active_scheduler.running:
        return False

    resolved_id = monitor.get("_id") if monitor is not None else monitor_id
    if not isinstance(resolved_id, ObjectId):
        return False

    job_id = monitor_job_id(resolved_id)
    interval_seconds = monitor_interval_seconds(monitor) if monitor is not None else None
    if (
        monitor is None
        or monitor.get("status") not in {"UP", "DOWN"}
        or interval_seconds is None
    ):
        try:
            active_scheduler.remove_job(job_id)
        except JobLookupError:
            pass
        return True

    _upsert_monitor_job(active_scheduler, resolved_id, interval_seconds)
    return True


async def reconcile_monitor_jobs(
    scheduler: Optional[AsyncIOScheduler] = None,
) -> int:
    """Make scheduler jobs match the persisted monitor records.

    Adds jobs for active monitors, reschedules jobs whose interval changed,
    and removes jobs for paused/deleted monitors. Returns the number of
    desired monitor jobs.

    The monitor snapshot and existing jobs are captured before any change.
    If an add or reschedule fails, all changes from this reconciliation are
    rolled back as far as public APScheduler APIs allow. Stale jobs are only
    removed after every desired registration succeeds.
    """

    active_scheduler = scheduler if scheduler is not None else get_scheduler()
    if active_scheduler is None:
        raise MonitorJobError("Scheduler is not available.")

    desired: dict[str, tuple[ObjectId, int]] = {}
    try:
        cursor = get_collection("monitors").find({})
        async for document in cursor:
            if not _is_eligible(document):
                continue
            monitor_id = document.get("_id")
            if not isinstance(monitor_id, ObjectId):
                continue
            interval_seconds = monitor_interval_seconds(document)
            if interval_seconds is None:
                logger.warning(
                    "Skipping monitor %s: invalid interval configuration.", monitor_id
                )
                continue
            desired[monitor_job_id(monitor_id)] = (monitor_id, interval_seconds)
    except PyMongoError:
        raise MonitorJobError("Unable to load monitors for scheduling.") from None

    try:
        existing_jobs = list(active_scheduler.get_jobs())
    except Exception:
        raise MonitorJobError("Unable to inspect scheduled monitor jobs.") from None
    existing_monitor_job_ids = {
        job.id
        for job in existing_jobs
        if isinstance(getattr(job, "id", None), str)
        and job.id.startswith(MONITOR_JOB_PREFIX)
    }

    changes: list[_JobChange] = []
    for job_id, (monitor_id, interval_seconds) in desired.items():
        try:
            change = _upsert_monitor_job(active_scheduler, monitor_id, interval_seconds)
        except Exception:
            logger.exception("Failed to register monitor job %s.", job_id)
            _rollback_changes(active_scheduler, changes)
            raise MonitorJobError("Monitor job reconciliation did not complete.") from None
        if change is not None:
            changes.append(change)

    stale_failed = False
    for job_id in existing_monitor_job_ids:
        if job_id in desired:
            continue
        try:
            active_scheduler.remove_job(job_id)
        except JobLookupError:
            pass
        except Exception:
            logger.exception("Failed to remove monitor job %s.", job_id)
            stale_failed = True

    if stale_failed:
        raise MonitorJobError("Monitor job reconciliation did not complete.")
    return len(desired)


async def _load_monitor(monitor_id: ObjectId) -> Optional[dict[str, Any]]:
    try:
        return await get_collection("monitors").find_one({"_id": monitor_id})
    except PyMongoError:
        raise MonitorJobError("Unable to load monitor for check.") from None


async def run_monitor_job(monitor_id: ObjectId | str) -> None:
    """Execute one scheduled check for a monitor.

    The monitor is re-loaded and re-validated immediately before execution so
    a paused or deleted monitor is never checked. Failures are logged and
    contained so they cannot crash the scheduler or other monitor jobs.
    """

    parsed_id = _parse_monitor_id(monitor_id)
    if parsed_id is None:
        logger.warning("Skipping monitor job with an invalid monitor id.")
        return
    key = str(parsed_id)

    try:
        async with monitor_execution_guard(parsed_id):
            document = await _load_monitor(parsed_id)
            if document is None or not _is_eligible(document):
                return
            user_id = document.get("user_id")
            if not isinstance(user_id, ObjectId):
                logger.error("Monitor %s has no valid owner; skipping check.", key)
                return
            await execute_and_persist_monitor_check(parsed_id, user_id=user_id)
    except MonitorAlreadyRunning:
        logger.warning("Skipping overlapping check for monitor %s.", key)
    except asyncio.CancelledError:
        raise
    except ApiError as exc:
        # Expected when the monitor was deleted/paused after the pre-check,
        # or when the database became unavailable.
        logger.info("Monitor check for %s did not persist: %s.", key, exc.code)
    except Exception:
        logger.exception("Monitor check for %s failed.", key)


@asynccontextmanager
async def monitor_execution_guard(monitor_id: ObjectId | str) -> AsyncIterator[None]:
    """Process-local per-monitor guard shared by scheduled and manual checks.

    This is not a distributed lock; the MVP runs a single backend instance.
    """

    parsed_id = _parse_monitor_id(monitor_id)
    if parsed_id is None:
        raise ValueError("Invalid monitor id.")
    key = str(parsed_id)
    with _running_monitor_ids_lock:
        if key in _running_monitor_ids:
            raise MonitorAlreadyRunning()
        _running_monitor_ids.add(key)
    try:
        yield
    finally:
        with _running_monitor_ids_lock:
            _running_monitor_ids.discard(key)


__all__ = [
    "MONITOR_JOB_PREFIX",
    "MonitorAlreadyRunning",
    "MonitorJobError",
    "monitor_execution_guard",
    "monitor_interval_seconds",
    "monitor_job_id",
    "reconcile_monitor_jobs",
    "run_monitor_job",
    "sync_monitor_job",
]
