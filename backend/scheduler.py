"""APScheduler lifecycle for the PulseGuard backend.

This module owns a single process-local ``AsyncIOScheduler`` instance.
It provides idempotent startup/shutdown for FastAPI lifespan integration.
Monitor jobs are registered by ``monitor_jobs`` and the notification
delivery poll by ``notification_service`` on this scheduler; no
distributed coordination exists (single-instance MVP).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler


@dataclass(frozen=True)
class SchedulerConfig:
    """Central scheduler settings.

    Values are intentionally local and non-secret. The MVP runs a single
    in-process scheduler instance.
    """

    timezone: str = "UTC"
    job_defaults: dict[str, Any] | None = None


DEFAULT_SCHEDULER_CONFIG = SchedulerConfig(
    timezone="UTC",
    job_defaults={
        "coalesce": True,
        "max_instances": 1,
        "misfire_grace_time": 60,
    },
)

_scheduler: Optional[AsyncIOScheduler] = None
_scheduler_lock = asyncio.Lock()


def get_scheduler() -> Optional[AsyncIOScheduler]:
    """Return the current process-local scheduler instance, if any."""

    return _scheduler


def is_scheduler_running() -> bool:
    """Return whether the process-local scheduler is running."""

    return _scheduler is not None and _scheduler.running


def _build_scheduler(config: SchedulerConfig) -> AsyncIOScheduler:
    return AsyncIOScheduler(
        timezone=config.timezone,
        job_defaults=dict(config.job_defaults or {}),
    )


def _scheduler_event_loop_is_closed(scheduler: AsyncIOScheduler) -> bool:
    event_loop = getattr(scheduler, "_eventloop", None)
    if event_loop is None:
        return False
    is_closed = getattr(event_loop, "is_closed", None)
    return bool(is_closed()) if callable(is_closed) else False


async def _wait_until_stopped(scheduler: AsyncIOScheduler, timeout: float = 5.0) -> None:
    """Yield until ``AsyncIOScheduler.shutdown`` has run its loop callback.

    APScheduler 3.x schedules ``AsyncIOScheduler.shutdown`` on the event
    loop with ``call_soon_threadsafe``; ``running`` therefore remains true
    for a moment after ``shutdown()`` returns. Waiting here makes shutdown
    deterministic and prevents a second shutdown from being scheduled.
    """

    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while scheduler.running:
        if loop.time() >= deadline:
            raise RuntimeError("Scheduler did not stop within the shutdown timeout.")
        await asyncio.sleep(0)


async def _cleanup_partial_start(scheduler: AsyncIOScheduler) -> None:
    """Best-effort cleanup after ``scheduler.start()`` fails partway.

    APScheduler 3.10.4 behavior:

    - ``BaseScheduler.start()`` starts executors before job stores and only
      marks the scheduler running at the end. If an earlier step fails, the
      scheduler remains stopped and ``shutdown()`` raises
      ``SchedulerNotRunningError`` without releasing started resources.
    - ``AsyncIOScheduler.start()`` can still fail after the state becomes
      running (``wakeup()``). A normal shutdown is then the supported
      cleanup path and is executed by a callback on the scheduler loop.

    This helper never raises: the caller must be able to re-raise the
    original startup exception unchanged. Direct executor/job-store cleanup
    is only performed when no shutdown callback can be pending; the public
    ``remove_executor``/``remove_jobstore`` APIs are used for that fallback.
    """

    if scheduler.running and not _scheduler_event_loop_is_closed(scheduler):
        try:
            scheduler.shutdown(wait=False)
        except BaseException:
            # Cannot prove that no callback was scheduled; leave cleanup to
            # the scheduler rather than racing it.
            return
        try:
            await _wait_until_stopped(scheduler, timeout=1.0)
        except BaseException:
            # The shutdown callback is already queued. Do not run concurrent
            # direct cleanup, especially when this is a cancellation.
            pass
        return

    # The scheduler never reached the running state, or its event loop is
    # closed so no shutdown callback can run.
    for alias in list(getattr(scheduler, "_executors", {})):
        try:
            scheduler.remove_executor(alias, shutdown=True)
        except BaseException:
            pass
    for alias in list(getattr(scheduler, "_jobstores", {})):
        try:
            scheduler.remove_jobstore(alias, shutdown=True)
        except BaseException:
            pass


async def start_scheduler(config: SchedulerConfig = DEFAULT_SCHEDULER_CONFIG) -> AsyncIOScheduler:
    """Initialize and start the process-local scheduler.

    Startup is serialized and idempotent. If a scheduler is already running,
    the existing instance is returned and no duplicate scheduler is created.
    If startup fails, scheduler state is reset so a later call can retry.
    """

    global _scheduler

    async with _scheduler_lock:
        if _scheduler is not None:
            if _scheduler.running and not _scheduler_event_loop_is_closed(_scheduler):
                return _scheduler
            # Stale instance from a closed test/event loop; discard and rebuild.
            _scheduler = None

        scheduler = _build_scheduler(config)
        _scheduler = scheduler

        try:
            scheduler.start()
        except BaseException:
            # Release any partially initialized executor/job-store resources.
            # Cleanup is itself best effort and must never mask the original
            # startup exception.
            try:
                await _cleanup_partial_start(scheduler)
            except BaseException:
                pass
            if _scheduler is scheduler:
                _scheduler = None
            raise

        return scheduler


async def shutdown_scheduler(*, wait: bool = True) -> None:
    """Stop the process-local scheduler gracefully.

    Shutdown is idempotent and serialized: the lock is held until
    APScheduler's loop callback has actually stopped the scheduler, so a
    concurrent or repeated call cannot schedule a duplicate shutdown. On
    successful stop the reference is cleared; on failure/cancellation it
    is retained for retry.
    """

    global _scheduler

    async with _scheduler_lock:
        scheduler = _scheduler
        if scheduler is None:
            return
        if not scheduler.running:
            _scheduler = None
            return

        if _scheduler_event_loop_is_closed(scheduler):
            # Bound loop is already closed (can happen during TestClient
            # teardown). The scheduler cannot be scheduled anymore; treat
            # it as stopped.
            try:
                scheduler.running = False  # type: ignore[attr-defined]
            except Exception:
                pass
            _scheduler = None
            return

        try:
            scheduler.shutdown(wait=wait)
            await _wait_until_stopped(scheduler)
        except BaseException as exc:
            if (
                isinstance(exc, RuntimeError)
                and "Event loop is closed" in str(exc)
            ):
                try:
                    scheduler.running = False  # type: ignore[attr-defined]
                except Exception:
                    pass
                if _scheduler is scheduler:
                    _scheduler = None
                return
            # Preserve the instance for an explicit retry when shutdown
            # fails or is cancelled.
            if _scheduler is None:
                _scheduler = scheduler
            raise

        if _scheduler is scheduler and not scheduler.running:
            _scheduler = None


__all__ = [
    "DEFAULT_SCHEDULER_CONFIG",
    "SchedulerConfig",
    "get_scheduler",
    "is_scheduler_running",
    "shutdown_scheduler",
    "start_scheduler",
]
