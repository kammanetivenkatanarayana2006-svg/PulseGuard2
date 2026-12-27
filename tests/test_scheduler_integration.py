"""Integration test against a real APScheduler AsyncIOScheduler instance."""

from __future__ import annotations

import asyncio

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from bson import ObjectId

from backend.monitor_jobs import monitor_job_id, sync_monitor_job
from backend.notification_service import (
    NOTIFICATION_JOB_ID,
    register_notification_delivery_job,
)


def test_real_scheduler_registers_reconciles_and_removes_jobs() -> None:
    async def exercise() -> None:
        scheduler = AsyncIOScheduler(timezone="UTC")
        scheduler.start()
        try:
            monitor = {
                "_id": ObjectId(),
                "status": "UP",
                "interval_minutes": 5,
            }
            job_id = monitor_job_id(monitor["_id"])

            assert await sync_monitor_job(monitor, scheduler=scheduler) is True
            job = scheduler.get_job(job_id)
            assert job is not None
            assert job.trigger.interval.total_seconds() == 300
            assert job.max_instances == 1

            await sync_monitor_job(monitor, scheduler=scheduler)
            assert len([j for j in scheduler.get_jobs() if j.id == job_id]) == 1

            monitor["interval_minutes"] = 1
            await sync_monitor_job(monitor, scheduler=scheduler)
            assert scheduler.get_job(job_id).trigger.interval.total_seconds() == 60

            monitor["status"] = "PAUSED"
            await sync_monitor_job(monitor, scheduler=scheduler)
            assert scheduler.get_job(job_id) is None

            monitor["status"] = "UP"
            await sync_monitor_job(monitor, scheduler=scheduler)
            assert scheduler.get_job(job_id) is not None

            await register_notification_delivery_job(scheduler, object())
            await register_notification_delivery_job(scheduler, object())
            delivery_jobs = [
                j for j in scheduler.get_jobs() if j.id == NOTIFICATION_JOB_ID
            ]
            assert len(delivery_jobs) == 1
            assert delivery_jobs[0].trigger.interval.total_seconds() == 10
            assert delivery_jobs[0].max_instances == 1
            assert delivery_jobs[0].coalesce is True
        finally:
            scheduler.shutdown(wait=False)
            await asyncio.sleep(0)

    asyncio.run(exercise())
