"""Daily aggregation tests (Task A) with in-memory fake collections."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from typing import Any

import pytest
from bson import ObjectId

import backend.aggregation_service as agg_module
from backend.aggregation_service import (
    aggregate_all_monitors,
    aggregate_monitor_day,
    register_daily_aggregation_job,
    run_daily_aggregation_job,
)
from fake_db import FakeDatabase

DAY = date(2026, 1, 2)
DAY_START = datetime(2026, 1, 2, tzinfo=timezone.utc)


@pytest.fixture
def agg_db(monkeypatch: pytest.MonkeyPatch) -> FakeDatabase:
    database = FakeDatabase()
    monkeypatch.setattr(agg_module, "get_collection", lambda name: database.get_collection(name))
    return database


def _seed_monitor(db: FakeDatabase, **overrides: Any) -> ObjectId:
    monitor_id = ObjectId()
    doc: dict[str, Any] = {
        "_id": monitor_id,
        "user_id": ObjectId(),
        "interval_minutes": 5,
        "status": "UP",
    }
    doc.update(overrides)
    db.get_collection("monitors").documents.append(doc)
    return monitor_id


def _ping(db: FakeDatabase, monitor_id: ObjectId, ts: datetime, *, failure=False, latency=100.0):
    db.get_collection("ping_logs").documents.append(
        {
            "_id": ObjectId(),
            "monitor_id": monitor_id,
            "checked_at": ts,
            "status_code": 503 if failure else 200,
            "latency_ms": latency,
            "is_failure": failure,
            "error_code": "connection_error" if failure else "none",
        }
    )


def _full_day(db, monitor_id, *, failure_hours=(), latency=100.0):
    """288 pings at 5-minute intervals starting exactly at midnight."""
    for i in range(288):
        ts = DAY_START + timedelta(minutes=5 * i)
        _ping(db, monitor_id, ts, failure=ts.hour in failure_hours, latency=latency)


def _stats(db: FakeDatabase):
    return db.get_collection("monitor_daily_stats").documents


def test_fully_successful_day(agg_db):
    monitor_id = _seed_monitor(agg_db)
    _full_day(agg_db, monitor_id)
    result = asyncio.run(aggregate_monitor_day(monitor_id, DAY))
    assert result is not None
    assert result["total_checks"] == 288
    assert result["successful_checks"] == 288
    assert result["failed_checks"] == 0
    assert result["uptime_percentage"] == 100.0
    assert result["avg_latency_ms"] == 100.0
    assert result["min_latency_ms"] == 100.0
    assert result["max_latency_ms"] == 100.0
    assert result["downtime_seconds"] == 0.0
    assert result["uptime_seconds"] == 86400.0
    assert result["data_quality"] == "complete"
    assert result["date"] == DAY_START


def test_empty_day_writes_nothing(agg_db):
    monitor_id = _seed_monitor(agg_db)
    result = asyncio.run(aggregate_monitor_day(monitor_id, DAY))
    assert result is None
    assert _stats(agg_db) == []


def test_fully_failed_day(agg_db):
    monitor_id = _seed_monitor(agg_db)
    _full_day(agg_db, monitor_id, failure_hours=range(24))
    result = asyncio.run(aggregate_monitor_day(monitor_id, DAY))
    assert result["failed_checks"] == 288
    assert result["uptime_percentage"] == 0.0
    # Open run at day end: midnight to midnight, flagged estimated.
    assert result["downtime_seconds"] == 86400.0
    assert result["downtime_is_estimated"] is True


def test_mixed_day_downtime_span(agg_db):
    monitor_id = _seed_monitor(agg_db)
    _full_day(agg_db, monitor_id, failure_hours={1})
    result = asyncio.run(aggregate_monitor_day(monitor_id, DAY))
    assert result["failed_checks"] == 12
    assert result["successful_checks"] == 276
    assert result["uptime_percentage"] == pytest.approx(276 / 288 * 100)
    # 01:00 first failure -> 02:00 first success.
    assert result["downtime_seconds"] == 3600.0
    assert result["uptime_seconds"] == 82800.0
    assert result["data_quality"] == "complete"
    assert result["downtime_is_estimated"] is False


def test_partial_day_quality_and_no_fabricated_uptime_seconds(agg_db):
    monitor_id = _seed_monitor(agg_db)
    for i in range(6):
        _ping(agg_db, monitor_id, DAY_START + timedelta(hours=12 + i))
    result = asyncio.run(aggregate_monitor_day(monitor_id, DAY))
    assert result["total_checks"] == 6
    assert result["data_quality"] == "insufficient"
    assert result["uptime_seconds"] is None
    # Uptime reflects only observed checks, labelled by quality.
    assert result["uptime_percentage"] == 100.0


def test_missing_latency_aggregates_to_none(agg_db):
    monitor_id = _seed_monitor(agg_db)
    for i in range(288):
        _ping(
            agg_db,
            monitor_id,
            DAY_START + timedelta(minutes=5 * i),
            latency=None,
        )
    result = asyncio.run(aggregate_monitor_day(monitor_id, DAY))
    assert result["avg_latency_ms"] is None
    assert result["min_latency_ms"] is None
    assert result["max_latency_ms"] is None
    assert result["latency_count"] == 0
    assert result["total_checks"] == 288


def test_utc_midnight_boundaries(agg_db):
    monitor_id = _seed_monitor(agg_db)
    _ping(agg_db, monitor_id, DAY_START)  # inclusive start
    _ping(agg_db, monitor_id, DAY_START + timedelta(hours=23, minutes=59, seconds=59))
    _ping(agg_db, monitor_id, DAY_START + timedelta(days=1))  # next day
    _ping(agg_db, monitor_id, DAY_START - timedelta(seconds=1))  # previous day
    result = asyncio.run(aggregate_monitor_day(monitor_id, DAY))
    assert result["total_checks"] == 2


def test_repeated_aggregation_is_idempotent_and_late_records_update(agg_db):
    monitor_id = _seed_monitor(agg_db)
    _full_day(agg_db, monitor_id)
    first = asyncio.run(aggregate_monitor_day(monitor_id, DAY))
    second = asyncio.run(aggregate_monitor_day(monitor_id, DAY))
    assert len(_stats(agg_db)) == 1
    assert second["total_checks"] == first["total_checks"] == 288

    # Late-arriving manual check, then re-aggregate the same day.
    _ping(agg_db, monitor_id, DAY_START + timedelta(hours=6), latency=200.0)
    third = asyncio.run(aggregate_monitor_day(monitor_id, DAY))
    assert len(_stats(agg_db)) == 1
    assert third["total_checks"] == 289
    assert third["avg_latency_ms"] == pytest.approx((288 * 100 + 200) / 289)


def test_concurrent_aggregation_single_record(agg_db):
    monitor_id = _seed_monitor(agg_db)
    _full_day(agg_db, monitor_id)

    async def race():
        return await asyncio.gather(
            *(aggregate_monitor_day(monitor_id, DAY) for _ in range(3))
        )

    results = asyncio.run(race())
    assert all(r["total_checks"] == 288 for r in results)
    assert len(_stats(agg_db)) == 1


def test_reliable_record_not_overwritten_by_empty_recomputation(agg_db):
    monitor_id = _seed_monitor(agg_db)
    _full_day(agg_db, monitor_id)
    asyncio.run(aggregate_monitor_day(monitor_id, DAY))
    agg_db.get_collection("ping_logs").documents.clear()
    result = asyncio.run(aggregate_monitor_day(monitor_id, DAY))
    assert result is not None
    assert result["total_checks"] == 288
    assert len(_stats(agg_db)) == 1


def test_deleted_monitor_retracts_record(agg_db):
    monitor_id = _seed_monitor(agg_db)
    _full_day(agg_db, monitor_id)
    asyncio.run(aggregate_monitor_day(monitor_id, DAY))
    assert len(_stats(agg_db)) == 1
    agg_db.get_collection("monitors").documents.clear()
    result = asyncio.run(aggregate_monitor_day(monitor_id, DAY))
    assert result is None
    assert _stats(agg_db) == []


def test_aggregate_all_monitors_and_job_entrypoint(agg_db):
    monitor_id = _seed_monitor(agg_db)
    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).date()
    start = datetime(yesterday.year, yesterday.month, yesterday.day, tzinfo=timezone.utc)
    for i in range(288):
        _ping(agg_db, monitor_id, start + timedelta(minutes=5 * i))
    summary = asyncio.run(aggregate_all_monitors(yesterday))
    assert summary["aggregated"] == 1
    asyncio.run(run_daily_aggregation_job())  # must not raise


class _FakeJob:
    def __init__(self, job_id: str):
        self.id = job_id


class _FakeScheduler:
    def __init__(self):
        self.jobs: dict[str, Any] = {}
        self.added: list[tuple[Any, dict[str, Any]]] = []

    def get_job(self, job_id: str):
        return self.jobs.get(job_id)

    def add_job(self, func, trigger, **kwargs):
        self.added.append((func, {"trigger": trigger, **kwargs}))
        self.jobs[kwargs["id"]] = _FakeJob(kwargs["id"])


def test_registration_is_idempotent_cron_job():
    scheduler = _FakeScheduler()
    asyncio.run(register_daily_aggregation_job(scheduler, None))
    asyncio.run(register_daily_aggregation_job(scheduler, None))
    assert len(scheduler.added) == 1
    _func, kwargs = scheduler.added[0]
    assert kwargs["id"] == "aggregation:daily"
    assert kwargs["trigger"] == "cron"
    assert kwargs["hour"] == 0 and kwargs["minute"] == 5
    assert kwargs["max_instances"] == 1


def test_registration_skips_missing_scheduler():
    asyncio.run(register_daily_aggregation_job(None, None))
