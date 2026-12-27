"""Focused tests for scheduler lifecycle foundation.

No live MongoDB or APScheduler job execution is required.
"""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

import backend.scheduler as scheduler_module
from backend.config import Settings
from backend.main import create_app


class FakeExecutor:
    def __init__(self, fail_shutdown: Exception | None = None) -> None:
        self.fail_shutdown = fail_shutdown
        self.shutdown_calls: list[bool] = []

    def shutdown(self, wait: bool = True) -> None:
        self.shutdown_calls.append(wait)
        if self.fail_shutdown is not None:
            raise self.fail_shutdown


class FakeJobStore:
    def __init__(self, fail_shutdown: Exception | None = None) -> None:
        self.fail_shutdown = fail_shutdown
        self.shutdown_calls = 0

    def shutdown(self) -> None:
        self.shutdown_calls += 1
        if self.fail_shutdown is not None:
            raise self.fail_shutdown


class FakeScheduler:
    def __init__(self) -> None:
        self.running = False
        self.start_calls = 0
        self.shutdown_calls: list[bool] = []
        self.removed_executors: list[str] = []
        self.removed_jobstores: list[str] = []
        self.fail_start: Exception | None = None
        self.fail_shutdown: Exception | None = None
        self.partial_start_failure: Exception | None = None
        self.partial_start_running = False
        self.defer_shutdown = False
        self.executor = FakeExecutor()
        self.jobstore = FakeJobStore()

    def start(self) -> None:
        self.start_calls += 1
        if self.partial_start_failure is not None:
            # Model APScheduler 3.10.4: executors start before job stores,
            # and a later failure leaves the scheduler stopped (unless the
            # failure happened after the running state was entered).
            self._executors = {"default": self.executor}
            self._jobstores = {"default": self.jobstore}
            self.running = self.partial_start_running
            raise self.partial_start_failure
        if self.fail_start is not None:
            raise self.fail_start
        self.running = True

    def _finish_shutdown(self) -> None:
        self.running = False

    def shutdown(self, wait: bool = True) -> None:
        self.shutdown_calls.append(wait)
        if self.fail_shutdown is not None:
            raise self.fail_shutdown
        if self.defer_shutdown:
            asyncio.get_running_loop().call_soon(self._finish_shutdown)
        else:
            self._finish_shutdown()

    def remove_executor(self, alias: str, shutdown: bool = True) -> None:
        self.removed_executors.append(alias)
        executor = self._executors.pop(alias)
        if shutdown:
            executor.shutdown(wait=False)

    def remove_jobstore(self, alias: str, shutdown: bool = True) -> None:
        self.removed_jobstores.append(alias)
        jobstore = self._jobstores.pop(alias)
        if shutdown:
            jobstore.shutdown()


@pytest.fixture(autouse=True)
def _reset_scheduler_state(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scheduler_module, "_scheduler", None)


def _settings() -> Settings:
    return Settings(
        app_env="test",
        mongodb_uri="mongodb://user:fake-test-secret@127.0.0.1:27017",
        jwt_secret="test-jwt-secret-for-foundation-tests-32",
    )


async def _noop_reconcile(_scheduler: object) -> None:
    return None


async def _noop_register(_scheduler: object, _settings: object) -> None:
    return None


def test_scheduler_starts_successfully(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeScheduler()
    monkeypatch.setattr(scheduler_module, "_build_scheduler", lambda config: fake)

    result = asyncio.run(scheduler_module.start_scheduler())

    assert result is fake
    assert fake.start_calls == 1
    assert fake.running is True
    assert scheduler_module.get_scheduler() is fake
    assert scheduler_module.is_scheduler_running() is True


def test_repeated_startup_does_not_create_duplicate_instances(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[FakeScheduler] = []

    def build(_config: scheduler_module.SchedulerConfig) -> FakeScheduler:
        scheduler = FakeScheduler()
        created.append(scheduler)
        return scheduler

    monkeypatch.setattr(scheduler_module, "_build_scheduler", build)

    first = asyncio.run(scheduler_module.start_scheduler())
    second = asyncio.run(scheduler_module.start_scheduler())

    assert first is second
    assert len(created) == 1
    assert created[0].start_calls == 1


def test_shutdown_works_and_repeated_shutdown_is_safe(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeScheduler()
    monkeypatch.setattr(scheduler_module, "_build_scheduler", lambda config: fake)

    asyncio.run(scheduler_module.start_scheduler())
    asyncio.run(scheduler_module.shutdown_scheduler())
    asyncio.run(scheduler_module.shutdown_scheduler())

    assert fake.shutdown_calls == [True]
    assert fake.running is False
    assert scheduler_module.get_scheduler() is None
    assert scheduler_module.is_scheduler_running() is False


def test_startup_failure_is_handled_and_state_reset(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeScheduler()
    fake.fail_start = RuntimeError("boom")
    monkeypatch.setattr(scheduler_module, "_build_scheduler", lambda config: fake)

    with pytest.raises(RuntimeError, match="boom"):
        asyncio.run(scheduler_module.start_scheduler())

    assert scheduler_module.get_scheduler() is None
    assert scheduler_module.is_scheduler_running() is False

    # Retry creates a fresh scheduler after failed startup.
    healthy = FakeScheduler()
    monkeypatch.setattr(scheduler_module, "_build_scheduler", lambda config: healthy)
    result = asyncio.run(scheduler_module.start_scheduler())
    assert result is healthy
    assert healthy.running is True


def test_partial_start_failure_cleans_up_resources_and_allows_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeScheduler()
    fake.partial_start_failure = RuntimeError("start failed after executor")
    monkeypatch.setattr(scheduler_module, "_build_scheduler", lambda config: fake)

    with pytest.raises(RuntimeError, match="start failed after executor"):
        asyncio.run(scheduler_module.start_scheduler())

    assert fake.executor.shutdown_calls == [False]
    assert fake.jobstore.shutdown_calls == 1
    assert scheduler_module.get_scheduler() is None

    # A failed partial start must not poison a later retry.
    healthy = FakeScheduler()
    monkeypatch.setattr(scheduler_module, "_build_scheduler", lambda config: healthy)
    assert asyncio.run(scheduler_module.start_scheduler()) is healthy
    assert healthy.running is True


def test_partial_start_cleanup_failure_preserves_original_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeScheduler()
    fake.executor = FakeExecutor(fail_shutdown=RuntimeError("executor cleanup failed"))
    fake.jobstore = FakeJobStore(fail_shutdown=RuntimeError("jobstore cleanup failed"))
    fake.partial_start_failure = RuntimeError("original startup failure")
    monkeypatch.setattr(scheduler_module, "_build_scheduler", lambda config: fake)

    with pytest.raises(RuntimeError, match="original startup failure"):
        asyncio.run(scheduler_module.start_scheduler())

    # Both cleanup attempts were made despite each failing.
    assert fake.executor.shutdown_calls == [False]
    assert fake.jobstore.shutdown_calls == 1
    assert scheduler_module.get_scheduler() is None


def test_real_async_ioscheduler_partial_start_failure_is_cleaned_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from apscheduler.jobstores.memory import MemoryJobStore

    original_start = MemoryJobStore.start

    async def exercise() -> None:
        def failing_start(self, scheduler, alias) -> None:
            del self, scheduler, alias
            raise RuntimeError("jobstore start failed")

        monkeypatch.setattr(MemoryJobStore, "start", failing_start)
        with pytest.raises(RuntimeError, match="jobstore start failed"):
            await scheduler_module.start_scheduler()

        assert scheduler_module.get_scheduler() is None

        monkeypatch.setattr(MemoryJobStore, "start", original_start)
        scheduler = await scheduler_module.start_scheduler()
        assert scheduler.running is True
        await scheduler_module.shutdown_scheduler()

    asyncio.run(exercise())


def test_partial_start_after_running_does_not_duplicate_scheduled_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeScheduler()
    fake.partial_start_failure = RuntimeError("wakeup failed")
    fake.partial_start_running = True
    fake.defer_shutdown = True
    monkeypatch.setattr(scheduler_module, "_build_scheduler", lambda config: fake)

    with pytest.raises(RuntimeError, match="wakeup failed"):
        asyncio.run(scheduler_module.start_scheduler())

    # Shutdown was scheduled exactly once; no direct removal cleanup ran.
    assert fake.shutdown_calls == [False]
    assert fake.removed_executors == []
    assert fake.removed_jobstores == []
    assert fake.executor.shutdown_calls == []
    assert fake.jobstore.shutdown_calls == 0
    assert scheduler_module.get_scheduler() is None


def test_cancelled_wait_after_shutdown_scheduled_skips_direct_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeScheduler()
    fake.running = True
    fake._executors = {"default": fake.executor}
    fake._jobstores = {"default": fake.jobstore}

    async def cancelled_wait(_scheduler, timeout: float = 5.0) -> None:
        del timeout
        raise asyncio.CancelledError()

    monkeypatch.setattr(scheduler_module, "_wait_until_stopped", cancelled_wait)

    async def exercise() -> None:
        await scheduler_module._cleanup_partial_start(fake)

    # Cleanup swallows the cancellation to let the original startup exception
    # propagate, but must not run direct cleanup concurrently with the
    # already-scheduled shutdown callback.
    asyncio.run(exercise())
    assert fake.shutdown_calls == [False]
    assert fake.removed_executors == []
    assert fake.removed_jobstores == []
    assert fake.executor.shutdown_calls == []
    assert fake.jobstore.shutdown_calls == 0


def test_fastapi_lifespan_starts_and_stops_scheduler_in_order() -> None:
    events: list[str] = []

    async def init_db() -> None:
        events.append("init_db")

    async def shutdown_db() -> None:
        events.append("shutdown_db")

    async def start_sched() -> None:
        events.append("start_sched")

    async def stop_sched() -> None:
        events.append("stop_sched")

    app = create_app(
        settings=_settings(),
        database_initializer=init_db,
        database_shutdown=shutdown_db,
        scheduler_starter=start_sched,
        scheduler_shutdown=stop_sched,
        monitor_jobs_reconciler=_noop_reconcile,
        notification_job_registrar=_noop_register,
    )

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200

    assert events == ["init_db", "start_sched", "stop_sched", "shutdown_db"]


def test_startup_runs_database_then_scheduler_then_reconciliation() -> None:
    events: list[object] = []
    started_scheduler = object()

    async def init_db() -> None:
        events.append("init_db")

    async def shutdown_db() -> None:
        events.append("shutdown_db")

    async def start_sched() -> object:
        events.append("start_sched")
        return started_scheduler

    async def stop_sched() -> None:
        events.append("stop_sched")

    async def reconcile(scheduler: object) -> None:
        events.append(("reconcile", scheduler))

    app = create_app(
        settings=_settings(),
        database_initializer=init_db,
        database_shutdown=shutdown_db,
        scheduler_starter=start_sched,
        scheduler_shutdown=stop_sched,
        monitor_jobs_reconciler=reconcile,
        notification_job_registrar=_noop_register,
    )

    async def exercise() -> None:
        async with app.router.lifespan_context(app):
            events.append("ready")

    asyncio.run(exercise())

    assert events == [
        "init_db",
        "start_sched",
        ("reconcile", started_scheduler),
        "ready",
        "stop_sched",
        "shutdown_db",
    ]


def test_database_initialization_failure_does_not_start_scheduler() -> None:
    events: list[str] = []

    async def init_db() -> None:
        events.append("init_db")
        raise RuntimeError("db init failed")

    async def shutdown_db() -> None:
        events.append("shutdown_db")

    async def start_sched() -> None:
        events.append("start_sched")

    async def stop_sched() -> None:
        events.append("stop_sched")

    async def reconcile(_scheduler: object) -> None:
        events.append("reconcile")

    app = create_app(
        settings=_settings(),
        database_initializer=init_db,
        database_shutdown=shutdown_db,
        scheduler_starter=start_sched,
        scheduler_shutdown=stop_sched,
        monitor_jobs_reconciler=reconcile,
        notification_job_registrar=_noop_register,
    )

    async def exercise() -> None:
        async with app.router.lifespan_context(app):
            events.append("ready")

    with pytest.raises(RuntimeError, match="db init failed"):
        asyncio.run(exercise())

    assert events == ["init_db"]


def test_reconciliation_failure_stops_scheduler_then_database() -> None:
    events: list[str] = []

    async def init_db() -> None:
        events.append("init_db")

    async def shutdown_db() -> None:
        events.append("shutdown_db")

    async def start_sched() -> None:
        events.append("start_sched")

    async def stop_sched() -> None:
        events.append("stop_sched")

    async def reconcile(_scheduler: object) -> None:
        events.append("reconcile")
        raise RuntimeError("reconcile failed")

    app = create_app(
        settings=_settings(),
        database_initializer=init_db,
        database_shutdown=shutdown_db,
        scheduler_starter=start_sched,
        scheduler_shutdown=stop_sched,
        monitor_jobs_reconciler=reconcile,
        notification_job_registrar=_noop_register,
    )

    async def exercise() -> None:
        async with app.router.lifespan_context(app):
            events.append("ready")

    with pytest.raises(RuntimeError, match="reconcile failed"):
        asyncio.run(exercise())

    assert events == ["init_db", "start_sched", "reconcile", "stop_sched", "shutdown_db"]


def test_reconciliation_failure_preserves_original_exception_when_cleanup_fails() -> None:
    events: list[str] = []

    async def init_db() -> None:
        events.append("init_db")

    async def shutdown_db() -> None:
        events.append("shutdown_db")
        raise RuntimeError("db cleanup failed")

    async def start_sched() -> None:
        events.append("start_sched")

    async def stop_sched() -> None:
        events.append("stop_sched")
        raise RuntimeError("scheduler cleanup failed")

    async def reconcile(_scheduler: object) -> None:
        events.append("reconcile")
        raise RuntimeError("reconcile failed")

    app = create_app(
        settings=_settings(),
        database_initializer=init_db,
        database_shutdown=shutdown_db,
        scheduler_starter=start_sched,
        scheduler_shutdown=stop_sched,
        monitor_jobs_reconciler=reconcile,
        notification_job_registrar=_noop_register,
    )

    async def exercise() -> None:
        async with app.router.lifespan_context(app):
            events.append("ready")

    with pytest.raises(RuntimeError, match="reconcile failed"):
        asyncio.run(exercise())

    assert events == ["init_db", "start_sched", "reconcile", "stop_sched", "shutdown_db"]


def test_reconciliation_failure_is_not_masked_by_cleanup_cancellation() -> None:
    events: list[str] = []

    async def init_db() -> None:
        events.append("init_db")

    async def shutdown_db() -> None:
        events.append("shutdown_db")

    async def start_sched() -> None:
        events.append("start_sched")

    async def stop_sched() -> None:
        events.append("stop_sched")
        raise asyncio.CancelledError()

    async def reconcile(_scheduler: object) -> None:
        events.append("reconcile")
        raise RuntimeError("reconcile failed")

    app = create_app(
        settings=_settings(),
        database_initializer=init_db,
        database_shutdown=shutdown_db,
        scheduler_starter=start_sched,
        scheduler_shutdown=stop_sched,
        monitor_jobs_reconciler=reconcile,
        notification_job_registrar=_noop_register,
    )

    async def exercise() -> None:
        async with app.router.lifespan_context(app):
            events.append("ready")

    with pytest.raises(RuntimeError, match="reconcile failed"):
        asyncio.run(exercise())

    assert events == ["init_db", "start_sched", "reconcile", "stop_sched", "shutdown_db"]


def test_startup_cancellation_during_scheduler_start_cleans_up_database() -> None:
    events: list[str] = []

    async def init_db() -> None:
        events.append("init_db")

    async def shutdown_db() -> None:
        events.append("shutdown_db")

    async def start_sched() -> None:
        events.append("start_sched")
        raise asyncio.CancelledError()

    async def stop_sched() -> None:
        events.append("stop_sched")

    async def reconcile(_scheduler: object) -> None:
        events.append("reconcile")

    app = create_app(
        settings=_settings(),
        database_initializer=init_db,
        database_shutdown=shutdown_db,
        scheduler_starter=start_sched,
        scheduler_shutdown=stop_sched,
        monitor_jobs_reconciler=reconcile,
        notification_job_registrar=_noop_register,
    )

    async def exercise() -> None:
        async with app.router.lifespan_context(app):
            events.append("ready")

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(exercise())

    assert events == ["init_db", "start_sched", "shutdown_db"]


def test_startup_cancellation_during_reconciliation_cleans_up_and_propagates() -> None:
    events: list[str] = []

    async def init_db() -> None:
        events.append("init_db")

    async def shutdown_db() -> None:
        events.append("shutdown_db")

    async def start_sched() -> None:
        events.append("start_sched")

    async def stop_sched() -> None:
        events.append("stop_sched")

    async def reconcile(_scheduler: object) -> None:
        events.append("reconcile")
        raise asyncio.CancelledError()

    app = create_app(
        settings=_settings(),
        database_initializer=init_db,
        database_shutdown=shutdown_db,
        scheduler_starter=start_sched,
        scheduler_shutdown=stop_sched,
        monitor_jobs_reconciler=reconcile,
        notification_job_registrar=_noop_register,
    )

    async def exercise() -> None:
        async with app.router.lifespan_context(app):
            events.append("ready")

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(exercise())

    assert events == ["init_db", "start_sched", "reconcile", "stop_sched", "shutdown_db"]


def test_startup_retry_after_failed_reconciliation_and_repeated_lifecycle() -> None:
    events: list[str] = []
    should_fail = True

    async def init_db() -> None:
        events.append("init_db")

    async def shutdown_db() -> None:
        events.append("shutdown_db")

    async def start_sched() -> None:
        events.append("start_sched")

    async def stop_sched() -> None:
        events.append("stop_sched")

    async def reconcile(_scheduler: object) -> None:
        events.append("reconcile")
        if should_fail:
            raise RuntimeError("reconcile failed")

    app = create_app(
        settings=_settings(),
        database_initializer=init_db,
        database_shutdown=shutdown_db,
        scheduler_starter=start_sched,
        scheduler_shutdown=stop_sched,
        monitor_jobs_reconciler=reconcile,
        notification_job_registrar=_noop_register,
    )

    async def exercise() -> None:
        async with app.router.lifespan_context(app):
            events.append("ready")

    with pytest.raises(RuntimeError, match="reconcile failed"):
        asyncio.run(exercise())

    should_fail = False
    asyncio.run(exercise())
    asyncio.run(exercise())

    assert events == [
        "init_db",
        "start_sched",
        "reconcile",
        "stop_sched",
        "shutdown_db",
        "init_db",
        "start_sched",
        "reconcile",
        "ready",
        "stop_sched",
        "shutdown_db",
        "init_db",
        "start_sched",
        "reconcile",
        "ready",
        "stop_sched",
        "shutdown_db",
    ]


def test_scheduler_start_failure_shuts_down_db_and_leaves_no_scheduler() -> None:
    events: list[str] = []

    async def init_db() -> None:
        events.append("init_db")

    async def shutdown_db() -> None:
        events.append("shutdown_db")

    async def start_sched() -> None:
        events.append("start_sched")
        raise RuntimeError("sched start failed")

    async def stop_sched() -> None:
        events.append("stop_sched")

    app = create_app(
        settings=_settings(),
        database_initializer=init_db,
        database_shutdown=shutdown_db,
        scheduler_starter=start_sched,
        scheduler_shutdown=stop_sched,
    )

    with pytest.raises(RuntimeError, match="sched start failed"):
        with TestClient(app):
            pass

    assert events == ["init_db", "start_sched", "shutdown_db"]


def test_scheduler_start_cancellation_resets_state_for_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cancelled = FakeScheduler()
    cancelled.fail_start = asyncio.CancelledError()
    monkeypatch.setattr(scheduler_module, "_build_scheduler", lambda config: cancelled)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(scheduler_module.start_scheduler())

    assert scheduler_module.get_scheduler() is None
    assert scheduler_module.is_scheduler_running() is False

    healthy = FakeScheduler()
    monkeypatch.setattr(scheduler_module, "_build_scheduler", lambda config: healthy)
    assert asyncio.run(scheduler_module.start_scheduler()) is healthy
    assert healthy.running is True


def test_scheduler_shutdown_cancellation_preserves_instance_for_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeScheduler()
    monkeypatch.setattr(scheduler_module, "_build_scheduler", lambda config: fake)

    asyncio.run(scheduler_module.start_scheduler())

    fake.fail_shutdown = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(scheduler_module.shutdown_scheduler())

    # Cancellation does not silently drop the scheduler; a retry can stop it.
    assert scheduler_module.get_scheduler() is fake
    fake.fail_shutdown = None
    asyncio.run(scheduler_module.shutdown_scheduler())
    assert fake.running is False
    assert scheduler_module.get_scheduler() is None
    assert fake.shutdown_calls == [True, True]


def test_lifespan_scheduler_shutdown_cancellation_propagates_after_db_cleanup() -> None:
    events: list[str] = []

    async def init_db() -> None:
        events.append("init_db")

    async def shutdown_db() -> None:
        events.append("shutdown_db")

    async def start_sched() -> None:
        events.append("start_sched")

    async def stop_sched() -> None:
        events.append("stop_sched")
        raise asyncio.CancelledError()

    app = create_app(
        settings=_settings(),
        database_initializer=init_db,
        database_shutdown=shutdown_db,
        scheduler_starter=start_sched,
        scheduler_shutdown=stop_sched,
        monitor_jobs_reconciler=_noop_reconcile,
        notification_job_registrar=_noop_register,
    )

    async def exercise() -> None:
        async with app.router.lifespan_context(app):
            pass

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(exercise())

    # Cancellation propagates, but database cleanup is still attempted.
    assert events == ["init_db", "start_sched", "stop_sched", "shutdown_db"]


def test_lifespan_body_exception_preserved_when_scheduler_shutdown_cancelled() -> None:
    events: list[str] = []

    async def init_db() -> None:
        events.append("init_db")

    async def shutdown_db() -> None:
        events.append("shutdown_db")

    async def start_sched() -> None:
        events.append("start_sched")

    async def stop_sched() -> None:
        events.append("stop_sched")
        raise asyncio.CancelledError()

    app = create_app(
        settings=_settings(),
        database_initializer=init_db,
        database_shutdown=shutdown_db,
        scheduler_starter=start_sched,
        scheduler_shutdown=stop_sched,
        monitor_jobs_reconciler=_noop_reconcile,
        notification_job_registrar=_noop_register,
    )

    async def exercise() -> None:
        async with app.router.lifespan_context(app):
            raise ValueError("primary application failure")

    with pytest.raises(ValueError, match="primary application failure"):
        asyncio.run(exercise())

    # The primary exception wins, but both cleanup steps still ran in order.
    assert events == ["init_db", "start_sched", "stop_sched", "shutdown_db"]


def test_lifespan_primary_cancellation_is_not_masked_by_cleanup_cancellation() -> None:
    events: list[str] = []

    class PrimaryCancellation(asyncio.CancelledError):
        pass

    async def init_db() -> None:
        events.append("init_db")

    async def shutdown_db() -> None:
        events.append("shutdown_db")

    async def start_sched() -> None:
        events.append("start_sched")

    async def stop_sched() -> None:
        events.append("stop_sched")
        raise asyncio.CancelledError()

    app = create_app(
        settings=_settings(),
        database_initializer=init_db,
        database_shutdown=shutdown_db,
        scheduler_starter=start_sched,
        scheduler_shutdown=stop_sched,
        monitor_jobs_reconciler=_noop_reconcile,
        notification_job_registrar=_noop_register,
    )

    async def exercise() -> None:
        async with app.router.lifespan_context(app):
            raise PrimaryCancellation()

    with pytest.raises(PrimaryCancellation):
        asyncio.run(exercise())

    # The primary cancellation wins, and DB cleanup still runs exactly once.
    assert events == ["init_db", "start_sched", "stop_sched", "shutdown_db"]


def test_lifespan_body_exception_preserved_when_scheduler_shutdown_fails() -> None:
    events: list[str] = []

    async def init_db() -> None:
        events.append("init_db")

    async def shutdown_db() -> None:
        events.append("shutdown_db")

    async def start_sched() -> None:
        events.append("start_sched")

    async def stop_sched() -> None:
        events.append("stop_sched")
        raise RuntimeError("scheduler cleanup failed")

    app = create_app(
        settings=_settings(),
        database_initializer=init_db,
        database_shutdown=shutdown_db,
        scheduler_starter=start_sched,
        scheduler_shutdown=stop_sched,
        monitor_jobs_reconciler=_noop_reconcile,
        notification_job_registrar=_noop_register,
    )

    async def exercise() -> None:
        async with app.router.lifespan_context(app):
            raise ValueError("primary application failure")

    with pytest.raises(ValueError, match="primary application failure"):
        asyncio.run(exercise())

    # Cleanup still runs in scheduler-first, database-second order.
    assert events == ["init_db", "start_sched", "stop_sched", "shutdown_db"]


def test_real_async_ioscheduler_starts_once_and_stops_idempotently() -> None:
    async def exercise() -> None:
        first = await scheduler_module.start_scheduler()
        second = await scheduler_module.start_scheduler()

        assert first is second
        assert first.running is True

        await scheduler_module.shutdown_scheduler()
        await scheduler_module.shutdown_scheduler()

        assert first.running is False
        assert scheduler_module.get_scheduler() is None

    asyncio.run(exercise())


def test_scheduler_shutdown_failure_still_attempts_db_shutdown() -> None:
    events: list[str] = []

    async def init_db() -> None:
        events.append("init_db")

    async def shutdown_db() -> None:
        events.append("shutdown_db")

    async def start_sched() -> None:
        events.append("start_sched")

    async def stop_sched() -> None:
        events.append("stop_sched")
        raise RuntimeError("sched stop failed")

    app = create_app(
        settings=_settings(),
        database_initializer=init_db,
        database_shutdown=shutdown_db,
        scheduler_starter=start_sched,
        scheduler_shutdown=stop_sched,
        monitor_jobs_reconciler=_noop_reconcile,
        notification_job_registrar=_noop_register,
    )

    with pytest.raises(RuntimeError, match="sched stop failed"):
        with TestClient(app):
            pass

    # Scheduler stop attempted before DB shutdown; DB still cleaned up.
    assert events == ["init_db", "start_sched", "stop_sched", "shutdown_db"]
