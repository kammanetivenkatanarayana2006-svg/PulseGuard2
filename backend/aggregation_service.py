"""Daily monitor aggregation from ``ping_logs`` (decision D6).

The ``monitor_daily_stats`` record for one UTC calendar day is a pure
function of that day's ping logs (the source of truth), recomputed
wholesale on every run and upserted by the unique
``(monitor_id, date)`` index — so re-aggregation after late-arriving
records is safe and never double-counts. Reads stream through a
cursor (bounded memory); nothing loads a day's logs into a list.

Completeness (``data_quality``), derived from coverage against the
monitor's configured interval and the first/last observed checks:

- ``insufficient``: fewer than half the expected checks were observed.
- ``partial``: coverage is below 90%, or the first/last check is more
  than two intervals inside the day boundaries.
- ``complete``: otherwise.

An empty day writes **no** record (missing data is never rendered as
100% uptime). If a recomputation would produce an empty/insufficient
result while a complete/partial aggregate already exists, the
existing record is kept rather than overwritten with weaker data;
deleting the monitor cascade-deletes its aggregates (and this
service retracts a day's record when the monitor no longer exists).

Downtime estimation: each maximal run of consecutive failed checks
contributes the span from its first failed check to the next
successful/neutral check (clamped to the day). A run still open at
day end contributes until day end and is flagged estimated
(``downtime_is_estimated``), as is any day whose quality is not
``complete`` or that starts mid-run. Spans are disjoint and clamped,
so an incident crossing midnight is counted once per day portion
with no double-counting. Duration before the day's first observed
check is never fabricated. ``uptime_seconds`` is only emitted for
``complete`` days; otherwise it is ``None``.
"""

from __future__ import annotations

import logging
import math
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Optional

from bson import ObjectId
from pymongo.errors import PyMongoError

from backend.database import get_collection

logger = logging.getLogger(__name__)

DAILY_AGGREGATION_JOB_ID = "aggregation:daily"
QUALITY_COMPLETE = "complete"
QUALITY_PARTIAL = "partial"
QUALITY_INSUFFICIENT = "insufficient"
DEFAULT_INTERVAL_SECONDS = 300


def _as_utc(value: Any) -> Optional[datetime]:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _day_bounds(day: Any) -> tuple[datetime, datetime, datetime]:
    """Return (start, end_exclusive, date_value) for a UTC calendar day."""
    if isinstance(day, datetime):
        utc_day = (_as_utc(day) or day).date()
    elif isinstance(day, date):
        utc_day = day
    else:
        raise TypeError("day must be a date or datetime")
    start = datetime.combine(utc_day, time.min, tzinfo=timezone.utc)
    return start, start + timedelta(days=1), start


def _interval_seconds_for(monitor: dict[str, Any]) -> int:
    interval_seconds = monitor.get("interval_seconds")
    if type(interval_seconds) is int and interval_seconds > 0:
        return interval_seconds
    interval_minutes = monitor.get("interval_minutes", 5)
    if type(interval_minutes) is int and interval_minutes > 0:
        return interval_minutes * 60
    return DEFAULT_INTERVAL_SECONDS


def _valid_latency(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) and number >= 0 else None


async def aggregate_monitor_day(
    monitor_id: ObjectId,
    day: Any,
    *,
    now: Optional[datetime] = None,
) -> Optional[dict[str, Any]]:
    """Recompute and upsert one monitor's aggregate for one UTC day.

    Returns the stored record, the pre-existing record when a weaker
    recomputation is refused, or ``None`` for an empty day / deleted
    monitor.
    """
    start, end, date_value = _day_bounds(day)
    generated_at = _as_utc(now) or datetime.now(timezone.utc)
    monitors = get_collection("monitors")
    pings = get_collection("ping_logs")
    stats = get_collection("monitor_daily_stats")

    try:
        monitor = await monitors.find_one({"_id": monitor_id})
    except PyMongoError:
        raise
    if monitor is None:
        # Deletion semantics: a deleted monitor contributes no
        # aggregates; retract any stale record for this day.
        try:
            await stats.delete_one({"monitor_id": monitor_id, "date": date_value})
        except PyMongoError:
            logger.exception("Failed to retract daily stats for deleted monitor %s", monitor_id)
        return None

    interval_seconds = _interval_seconds_for(monitor)
    expected_checks = 86400 / interval_seconds

    total = 0
    failed = 0
    latency_sum = 0.0
    latency_count = 0
    latency_min: Optional[float] = None
    latency_max: Optional[float] = None
    first_ts: Optional[datetime] = None
    last_ts: Optional[datetime] = None
    downtime_seconds = 0.0
    run_start: Optional[datetime] = None
    started_mid_run = False

    cursor = pings.find(
        {
            "monitor_id": monitor_id,
            "checked_at": {"$gte": start, "$lt": end},
        }
    ).sort([("checked_at", 1), ("_id", 1)])
    async for ping in cursor:
        ts = _as_utc(ping.get("checked_at"))
        if ts is None or not (start <= ts < end):
            continue
        total += 1
        if first_ts is None:
            first_ts = ts
            started_mid_run = ping.get("is_failure") is True
        last_ts = ts
        latency = _valid_latency(ping.get("latency_ms"))
        if latency is not None:
            latency_sum += latency
            latency_count += 1
            latency_min = latency if latency_min is None else min(latency_min, latency)
            latency_max = latency if latency_max is None else max(latency_max, latency)
        if ping.get("is_failure") is True:
            failed += 1
            if run_start is None:
                run_start = ts
        elif run_start is not None:
            downtime_seconds += max(0.0, (ts - run_start).total_seconds())
            run_start = None

    open_run = run_start is not None
    if open_run:
        downtime_seconds += max(0.0, (end - run_start).total_seconds())  # type: ignore[operator]

    try:
        existing = await stats.find_one({"monitor_id": monitor_id, "date": date_value})
    except PyMongoError:
        raise

    if total == 0:
        if existing is not None and existing.get("data_quality") in {
            QUALITY_COMPLETE,
            QUALITY_PARTIAL,
        }:
            # Never overwrite a reliable aggregate with emptiness
            # (e.g. source logs expired before a late re-run).
            return existing
        if existing is not None:
            await stats.delete_one({"_id": existing["_id"]})
        return None

    coverage = total / expected_checks if expected_checks else None
    if coverage is not None and coverage < 0.5:
        quality = QUALITY_INSUFFICIENT
    elif (
        (coverage is not None and coverage < 0.9)
        or (first_ts is not None and first_ts > start + timedelta(seconds=2 * interval_seconds))
        or (last_ts is not None and last_ts < end - timedelta(seconds=2 * interval_seconds))
    ):
        quality = QUALITY_PARTIAL
    else:
        quality = QUALITY_COMPLETE

    if (
        existing is not None
        and quality == QUALITY_INSUFFICIENT
        and existing.get("data_quality") in {QUALITY_COMPLETE, QUALITY_PARTIAL}
        and (existing.get("total_checks") or 0) > total
    ):
        return existing

    downtime_is_estimated = bool(open_run or started_mid_run or quality != QUALITY_COMPLETE)
    fields: dict[str, Any] = {
        "total_checks": total,
        "successful_checks": total - failed,
        "failed_checks": failed,
        "uptime_percentage": ((total - failed) / total * 100.0) if total else None,
        "avg_latency_ms": (latency_sum / latency_count) if latency_count else None,
        "min_latency_ms": latency_min,
        "max_latency_ms": latency_max,
        "latency_count": latency_count,
        "downtime_seconds": downtime_seconds,
        "downtime_is_estimated": downtime_is_estimated,
        "uptime_seconds": (86400.0 - downtime_seconds) if quality == QUALITY_COMPLETE else None,
        "data_quality": quality,
        "coverage_ratio": coverage,
        "generated_at": generated_at,
    }
    await stats.update_one(
        {"monitor_id": monitor_id, "date": date_value},
        {"$set": fields, "$setOnInsert": {"monitor_id": monitor_id, "date": date_value}},
        upsert=True,
    )
    stored = await stats.find_one({"monitor_id": monitor_id, "date": date_value})
    return stored


async def aggregate_all_monitors(day: Any) -> dict[str, int]:
    """Aggregate one day for every monitor; per-monitor failures are logged."""
    summary = {"monitors": 0, "aggregated": 0, "skipped": 0, "errors": 0}
    cursor = get_collection("monitors").find({})
    async for monitor in cursor:
        summary["monitors"] += 1
        monitor_id = monitor.get("_id")
        if not isinstance(monitor_id, ObjectId):
            summary["skipped"] += 1
            continue
        try:
            result = await aggregate_monitor_day(monitor_id, day)
        except Exception:
            summary["errors"] += 1
            logger.exception("Daily aggregation failed for monitor %s", monitor_id)
            continue
        if result is None:
            summary["skipped"] += 1
        else:
            summary["aggregated"] += 1
    return summary


async def run_daily_aggregation_job() -> None:
    """Scheduler entry point: aggregate yesterday (UTC). Never raises."""
    try:
        yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).date()
        summary = await aggregate_all_monitors(yesterday)
        logger.info("Daily aggregation complete: %s", summary)
    except Exception:
        logger.exception("Daily aggregation job failed")


async def register_daily_aggregation_job(scheduler: Any, settings: Any = None) -> None:
    """Idempotently register the 00:05 UTC daily aggregation cron job."""
    del settings
    if scheduler is None or not hasattr(scheduler, "add_job"):
        return
    existing = None
    get_job = getattr(scheduler, "get_job", None)
    if callable(get_job):
        try:
            existing = get_job(DAILY_AGGREGATION_JOB_ID)
        except Exception:
            existing = None
    if existing is not None:
        return
    scheduler.add_job(
        run_daily_aggregation_job,
        "cron",
        hour=0,
        minute=5,
        timezone="UTC",
        id=DAILY_AGGREGATION_JOB_ID,
        replace_existing=False,
        max_instances=1,
        coalesce=True,
    )


__all__ = [
    "DAILY_AGGREGATION_JOB_ID",
    "QUALITY_COMPLETE",
    "QUALITY_INSUFFICIENT",
    "QUALITY_PARTIAL",
    "aggregate_all_monitors",
    "aggregate_monitor_day",
    "register_daily_aggregation_job",
    "run_daily_aggregation_job",
]
