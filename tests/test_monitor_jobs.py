"""Focused tests for per-monitor APScheduler job integration.

MongoDB and the scheduler are faked; no live database or APScheduler job
execution is required.
"""

from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Optional

import pytest
from apscheduler.jobstores.base import JobLookupError
from bson import ObjectId
from pymongo.errors import PyMongoError

import backend.monitor_jobs as monitor_jobs_module
from backend.monitor_jobs import (
    MonitorAlreadyRunning,
    MonitorJobError,
    monitor_execution_guard,
    monitor_interval_seconds,
    monitor_job_id,
    reconcile_monitor_jobs,
    run_monitor_job,
    sync_monitor_job,
)

SECRET_MARKER = "do-not-leak-this-database-detail"


class FakeJob:
    def __init__(
        self,
        job_id: str,
        func,
        *,
        seconds: int,
        args: Optional[list[Any]] = None,
        **options: Any,
    ) -> None:
        self.id = job_id
        self.func = func
        self.args = args or []
        self.trigger = SimpleNamespace(interval=timedelta(seconds=seconds))
        self.options = options


class FakeScheduler:
    def __init__(self) -> None:
        self.running = True
        self.jobs: dict[str, FakeJob] = {}
        self.add_calls: list[dict[str, Any]] = []
        self.reschedule_calls: list[tuple[str, dict[str, Any]]] = []
        self.remove_calls: list[str] = []
        self.fail_add = False
        self.fail_add_ids: set[str] = set()
        self.fail_reschedule = False

    def get_jobs(self) -> list[FakeJob]:
        return list(self.jobs.values())

    def get_job(self, job_id: str) -> Optional[FakeJob]:
        return self.jobs.get(job_id)

    def add_job(self, func, trigger: str, **kwargs: Any) -> FakeJob:
        job_id = kwargs["id"]
        if self.fail_add or job_id in self.fail_add_ids:
            raise RuntimeError("simulated add failure")
        if job_id in self.jobs:
            raise RuntimeError(f"job {job_id} already exists")
        self.add_calls.append({"func": func, "trigger": trigger, **kwargs})
        job = FakeJob(
            job_id,
            func,
            seconds=kwargs["seconds"],
            args=kwargs.get("args"),
            **{key: value for key, value in kwargs.items() if key not in {"id", "seconds", "args"}},
        )
        self.jobs[job_id] = job
        return job

    def reschedule_job(self, job_id: str, trigger, **kwargs: Any) -> FakeJob:
        if self.fail_reschedule:
            raise RuntimeError("simulated reschedule failure")
        job = self.jobs[job_id]
        self.reschedule_calls.append((job_id, {"trigger": trigger, **kwargs}))
        if isinstance(trigger, str):
            job.trigger = SimpleNamespace(interval=timedelta(seconds=kwargs["seconds"]))
        else:
            job.trigger = trigger
        return job

    def remove_job(self, job_id: str) -> None:
        if job_id not in self.jobs:
            raise JobLookupError(job_id)
        self.remove_calls.append(job_id)
        del self.jobs[job_id]


class FakeCursor:
    def __init__(self, documents: list[dict[str, Any]]) -> None:
        self._documents = documents
        self._index = 0

    def __aiter__(self) -> "FakeCursor":
        return self

    async def __anext__(self) -> dict[str, Any]:
        if self._index >= len(self._documents):
            raise StopAsyncIteration
        document = self._documents[self._index]
        self._index += 1
        return dict(document)

    async def to_list(self, length: Optional[int] = None) -> list[dict[str, Any]]:
        del length
        return [dict(document) for document in self._documents]


class FakeCollection:
    def __init__(self, documents: Optional[list[dict[str, Any]]] = None) -> None:
        self.documents = list(documents or [])
        self.fail_find = False
        self.fail_find_one = False

    def find(self, query: dict[str, Any]) -> FakeCursor:
        del query
        if self.fail_find:
            raise PyMongoError(SECRET_MARKER)
        return FakeCursor(self.documents)

    async def find_one(
        self, query: dict[str, Any], projection: Optional[dict[str, Any]] = None
    ) -> Optional[dict[str, Any]]:
        del projection
        if self.fail_find_one:
            raise PyMongoError(SECRET_MARKER)
        for document in self.documents:
            if all(document.get(key) == value for key, value in query.items()):
                return dict(document)
        return None


@pytest.fixture(autouse=True)
def _reset_running_monitors() -> None:
    monitor_jobs_module._running_monitor_ids.clear()
    yield
    monitor_jobs_module._running_monitor_ids.clear()


@pytest.fixture
def monitors(monkeypatch: pytest.MonkeyPatch) -> FakeCollection:
    collection = FakeCollection()

    def get_collection(name: str) -> FakeCollection:
        assert name == "monitors"
        return collection

    monkeypatch.setattr(monitor_jobs_module, "get_collection", get_collection)
    return collection


def _monitor(user_id: ObjectId, **overrides: Any) -> dict[str, Any]:
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    document: dict[str, Any] = {
        "_id": ObjectId(),
        "user_id": user_id,
        "name": "Primary API",
        "url": "https://example.com/health",
        "interval_minutes": 5,
        "timeout_seconds": 5,
        "status": "UP",
        "created_at": now,
        "updated_at": now,
    }
    document.update(overrides)
    return document


def test_reconcile_adds_jobs_for_active_monitors_with_stable_ids(
    monitors: FakeCollection,
) -> None:
    user_id = ObjectId()
    one_minute = _monitor(user_id, interval_minutes=1)
    five_minutes = _monitor(user_id, interval_minutes=5)
    paused = _monitor(user_id, status="PAUSED")
    monitors.documents = [one_minute, five_minutes, paused]
    scheduler = FakeScheduler()

    count = asyncio.run(reconcile_monitor_jobs(scheduler))

    assert count == 2
    assert set(scheduler.jobs) == {
        monitor_job_id(one_minute["_id"]),
        monitor_job_id(five_minutes["_id"]),
    }
    job = scheduler.jobs[monitor_job_id(one_minute["_id"])]
    assert job.func is run_monitor_job
    assert job.args == [one_minute["_id"]]
    assert job.trigger.interval == timedelta(seconds=60)
    assert job.options["max_instances"] == 1
    assert job.options["coalesce"] is True
    assert job.options["misfire_grace_time"] == 60
    assert scheduler.jobs[monitor_job_id(five_minutes["_id"])].trigger.interval == timedelta(
        seconds=300
    )


def test_reconcile_is_idempotent(monitors: FakeCollection) -> None:
    document = _monitor(ObjectId())
    monitors.documents = [document]
    scheduler = FakeScheduler()

    asyncio.run(reconcile_monitor_jobs(scheduler))
    first_job = scheduler.jobs[monitor_job_id(document["_id"])]
    asyncio.run(reconcile_monitor_jobs(scheduler))

    assert len(scheduler.add_calls) == 1
    assert scheduler.reschedule_calls == []
    assert scheduler.jobs[monitor_job_id(document["_id"])] is first_job


def test_reconcile_reschedules_when_interval_changes(monitors: FakeCollection) -> None:
    document = _monitor(ObjectId(), interval_minutes=5)
    monitors.documents = [document]
    scheduler = FakeScheduler()

    asyncio.run(reconcile_monitor_jobs(scheduler))
    document["interval_minutes"] = 1
    asyncio.run(reconcile_monitor_jobs(scheduler))

    job_id = monitor_job_id(document["_id"])
    assert scheduler.reschedule_calls == [(job_id, {"trigger": "interval", "seconds": 60})]
    assert scheduler.jobs[job_id].trigger.interval == timedelta(seconds=60)
    assert len(scheduler.add_calls) == 1


def test_reconcile_removes_paused_and_deleted_monitors(monitors: FakeCollection) -> None:
    user_id = ObjectId()
    paused = _monitor(user_id)
    deleted = _monitor(user_id)
    monitors.documents = [paused, deleted]
    scheduler = FakeScheduler()

    asyncio.run(reconcile_monitor_jobs(scheduler))
    assert len(scheduler.jobs) == 2

    paused["status"] = "PAUSED"
    monitors.documents = [paused]
    count = asyncio.run(reconcile_monitor_jobs(scheduler))

    assert count == 0
    assert scheduler.jobs == {}
    assert set(scheduler.remove_calls) == {
        monitor_job_id(paused["_id"]),
        monitor_job_id(deleted["_id"]),
    }


def test_reconcile_uses_interval_seconds_when_present(monitors: FakeCollection) -> None:
    document = _monitor(ObjectId(), interval_seconds=45, interval_minutes=5)
    monitors.documents = [document]
    scheduler = FakeScheduler()

    asyncio.run(reconcile_monitor_jobs(scheduler))

    assert scheduler.jobs[monitor_job_id(document["_id"])].trigger.interval == timedelta(
        seconds=45
    )
    assert monitor_interval_seconds(document) == 45


def test_reconcile_database_failure_is_safe_and_leaves_jobs_unchanged(
    monitors: FakeCollection,
) -> None:
    document = _monitor(ObjectId())
    monitors.documents = [document]
    scheduler = FakeScheduler()
    asyncio.run(reconcile_monitor_jobs(scheduler))
    before = dict(scheduler.jobs)

    monitors.fail_find = True
    with pytest.raises(MonitorJobError, match="Unable to load monitors") as exc_info:
        asyncio.run(reconcile_monitor_jobs(scheduler))

    assert SECRET_MARKER not in str(exc_info.value)
    assert scheduler.jobs == before
    assert scheduler.reschedule_calls == []
    assert scheduler.remove_calls == []


def test_reconcile_registration_failure_rolls_back_and_raises(
    monitors: FakeCollection,
) -> None:
    document = _monitor(ObjectId())
    monitors.documents = [document]
    scheduler = FakeScheduler()
    scheduler.fail_add = True

    with pytest.raises(MonitorJobError, match="did not complete"):
        asyncio.run(reconcile_monitor_jobs(scheduler))

    assert scheduler.jobs == {}


def test_reconcile_reschedule_failure_keeps_existing_job(
    monitors: FakeCollection,
) -> None:
    document = _monitor(ObjectId(), interval_minutes=5)
    monitors.documents = [document]
    scheduler = FakeScheduler()
    asyncio.run(reconcile_monitor_jobs(scheduler))
    job_id = monitor_job_id(document["_id"])

    document["interval_minutes"] = 1
    scheduler.fail_reschedule = True
    with pytest.raises(MonitorJobError, match="did not complete"):
        asyncio.run(reconcile_monitor_jobs(scheduler))

    assert job_id in scheduler.jobs
    assert scheduler.jobs[job_id].trigger.interval == timedelta(seconds=300)
    assert scheduler.remove_calls == []


def test_reconcile_rolls_back_earlier_additions_when_later_add_fails(
    monitors: FakeCollection,
) -> None:
    first = _monitor(ObjectId())
    second = _monitor(ObjectId())
    monitors.documents = [first, second]
    scheduler = FakeScheduler()
    scheduler.fail_add_ids = {monitor_job_id(second["_id"])}

    with pytest.raises(MonitorJobError, match="did not complete"):
        asyncio.run(reconcile_monitor_jobs(scheduler))

    assert scheduler.jobs == {}
    assert scheduler.remove_calls == [monitor_job_id(first["_id"])]


def test_reconcile_restores_earlier_reschedules_when_later_add_fails(
    monitors: FakeCollection,
) -> None:
    rescheduled = _monitor(ObjectId(), interval_minutes=5)
    new_monitor = _monitor(ObjectId())
    monitors.documents = [rescheduled]
    scheduler = FakeScheduler()
    asyncio.run(reconcile_monitor_jobs(scheduler))
    rescheduled_job_id = monitor_job_id(rescheduled["_id"])
    assert scheduler.jobs[rescheduled_job_id].trigger.interval == timedelta(seconds=300)

    rescheduled["interval_minutes"] = 1
    monitors.documents = [rescheduled, new_monitor]
    scheduler.fail_add_ids = {monitor_job_id(new_monitor["_id"])}
    with pytest.raises(MonitorJobError, match="did not complete"):
        asyncio.run(reconcile_monitor_jobs(scheduler))

    # The earlier reschedule was restored, and the failed new job is absent.
    assert scheduler.jobs[rescheduled_job_id].trigger.interval == timedelta(seconds=300)
    assert monitor_job_id(new_monitor["_id"]) not in scheduler.jobs


def test_reconcile_skips_missing_and_invalid_monitor_statuses(
    monitors: FakeCollection,
) -> None:
    user_id = ObjectId()
    up = _monitor(user_id, status="UP")
    down = _monitor(user_id, status="DOWN")
    paused = _monitor(user_id, status="PAUSED")
    invalid = _monitor(user_id, status="UNKNOWN")
    missing = _monitor(user_id)
    missing.pop("status")
    monitors.documents = [up, down, paused, invalid, missing]
    scheduler = FakeScheduler()

    count = asyncio.run(reconcile_monitor_jobs(scheduler))

    assert count == 2
    assert set(scheduler.jobs) == {
        monitor_job_id(up["_id"]),
        monitor_job_id(down["_id"]),
    }


def test_run_monitor_job_delegates_to_check_service(
    monitors: FakeCollection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document = _monitor(ObjectId())
    monitors.documents = [document]
    calls: list[tuple[ObjectId, ObjectId]] = []

    async def fake_check(monitor_id: ObjectId, *, user_id: ObjectId, **kwargs: Any) -> None:
        del kwargs
        calls.append((monitor_id, user_id))

    monkeypatch.setattr(monitor_jobs_module, "execute_and_persist_monitor_check", fake_check)

    asyncio.run(run_monitor_job(document["_id"]))

    assert calls == [(document["_id"], document["user_id"])]


def test_run_monitor_job_skips_paused_and_deleted_monitors(
    monitors: FakeCollection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paused = _monitor(ObjectId(), status="PAUSED")
    monitors.documents = [paused]
    calls: list[ObjectId] = []

    async def fake_check(monitor_id: ObjectId, *, user_id: ObjectId, **kwargs: Any) -> None:
        del user_id, kwargs
        calls.append(monitor_id)

    monkeypatch.setattr(monitor_jobs_module, "execute_and_persist_monitor_check", fake_check)

    asyncio.run(run_monitor_job(paused["_id"]))
    asyncio.run(run_monitor_job(ObjectId()))

    assert calls == []


def test_run_monitor_job_prevents_overlapping_executions(
    monitors: FakeCollection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document = _monitor(ObjectId())
    monitors.documents = [document]
    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def blocking_check(monitor_id: ObjectId, *, user_id: ObjectId, **kwargs: Any) -> None:
        nonlocal calls
        del monitor_id, user_id, kwargs
        calls += 1
        started.set()
        await release.wait()

    monkeypatch.setattr(monitor_jobs_module, "execute_and_persist_monitor_check", blocking_check)

    async def exercise() -> None:
        first = asyncio.create_task(run_monitor_job(document["_id"]))
        await started.wait()
        await run_monitor_job(document["_id"])
        release.set()
        await first

    asyncio.run(exercise())

    assert calls == 1
    assert monitor_jobs_module._running_monitor_ids == set()


def test_run_monitor_job_overlap_key_normalizes_object_id_strings(
    monitors: FakeCollection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document = _monitor(ObjectId())
    monitors.documents = [document]
    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def blocking_check(monitor_id: ObjectId, *, user_id: ObjectId, **kwargs: Any) -> None:
        nonlocal calls
        del monitor_id, user_id, kwargs
        calls += 1
        started.set()
        await release.wait()

    monkeypatch.setattr(monitor_jobs_module, "execute_and_persist_monitor_check", blocking_check)

    async def exercise() -> None:
        first = asyncio.create_task(run_monitor_job(document["_id"]))
        await started.wait()
        # An equivalent string form of the same ObjectId must not bypass the guard.
        await run_monitor_job(str(document["_id"]))
        release.set()
        await first

    asyncio.run(exercise())

    assert calls == 1


def test_sync_monitor_job_adds_updates_and_removes() -> None:
    scheduler = FakeScheduler()
    monitor = _monitor(ObjectId(), interval_minutes=5)

    async def exercise() -> None:
        assert await sync_monitor_job(monitor, scheduler=scheduler) is True
        job_id = monitor_job_id(monitor["_id"])
        assert job_id in scheduler.jobs
        assert scheduler.jobs[job_id].trigger.interval == timedelta(seconds=300)

        await sync_monitor_job(monitor, scheduler=scheduler)
        assert len(scheduler.add_calls) == 1

        monitor["interval_minutes"] = 1
        await sync_monitor_job(monitor, scheduler=scheduler)
        assert scheduler.jobs[job_id].trigger.interval == timedelta(seconds=60)
        assert scheduler.reschedule_calls

        monitor["status"] = "PAUSED"
        await sync_monitor_job(monitor, scheduler=scheduler)
        assert job_id not in scheduler.jobs

        monitor["status"] = "UP"
        await sync_monitor_job(monitor, scheduler=scheduler)
        assert job_id in scheduler.jobs
        await sync_monitor_job(None, monitor_id=monitor["_id"], scheduler=scheduler)
        assert job_id not in scheduler.jobs

    asyncio.run(exercise())


def test_sync_monitor_job_handles_unavailable_and_failing_scheduler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monitor = _monitor(ObjectId())

    async def exercise() -> None:
        monkeypatch.setattr(monitor_jobs_module, "get_scheduler", lambda: None)
        assert await sync_monitor_job(monitor) is False

        stopped = FakeScheduler()
        stopped.running = False
        assert await sync_monitor_job(monitor, scheduler=stopped) is False

        scheduler = FakeScheduler()
        scheduler.fail_add = True
        with pytest.raises(RuntimeError):
            await sync_monitor_job(monitor, scheduler=scheduler)

    asyncio.run(exercise())


def test_shared_execution_guard_is_per_monitor_and_releases_on_error() -> None:
    first_id = ObjectId()
    second_id = ObjectId()

    async def exercise() -> None:
        async with monitor_execution_guard(first_id):
            with pytest.raises(MonitorAlreadyRunning):
                async with monitor_execution_guard(first_id):
                    pass
            async with monitor_execution_guard(second_id):
                pass
            with pytest.raises(RuntimeError):
                async with monitor_execution_guard(second_id):
                    raise RuntimeError("boom")
            with pytest.raises(asyncio.CancelledError):
                async with monitor_execution_guard(second_id):
                    raise asyncio.CancelledError()
        async with monitor_execution_guard(first_id):
            pass

    asyncio.run(exercise())
    assert monitor_jobs_module._running_monitor_ids == set()


def test_shared_execution_guard_is_thread_safe() -> None:
    monitor_id = ObjectId()
    started = threading.Event()
    release = threading.Event()
    outcomes: list[str] = []

    def worker(hold: bool) -> None:
        async def run() -> None:
            try:
                async with monitor_execution_guard(monitor_id):
                    outcomes.append("acquired")
                    if hold:
                        started.set()
                        await asyncio.to_thread(release.wait)
            except MonitorAlreadyRunning:
                outcomes.append("rejected")

        asyncio.run(run())

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(worker, True)
        assert started.wait(timeout=5)
        second = pool.submit(worker, False)
        second.result(timeout=5)
        release.set()
        first.result(timeout=5)

    assert outcomes.count("acquired") == 1
    assert outcomes.count("rejected") == 1
    assert monitor_jobs_module._running_monitor_ids == set()


def test_run_monitor_job_contains_service_failures(
    monitors: FakeCollection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document = _monitor(ObjectId())
    monitors.documents = [document]

    async def failing_check(monitor_id: ObjectId, *, user_id: ObjectId, **kwargs: Any) -> None:
        del monitor_id, user_id, kwargs
        raise RuntimeError("simulated check failure")

    monkeypatch.setattr(monitor_jobs_module, "execute_and_persist_monitor_check", failing_check)

    asyncio.run(run_monitor_job(document["_id"]))

    assert monitor_jobs_module._running_monitor_ids == set()
