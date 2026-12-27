"""Dashboard summary API."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from bson import ObjectId
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from pymongo.errors import PyMongoError

from backend.api_utils import ApiModel, as_utc, valid_latency_ms
from backend.auth import AuthenticatedUser, get_current_user
from backend.database import get_collection
from backend.errors import ApiError

router = APIRouter(tags=["dashboard"])


class DashboardMonitor(ApiModel):
    id: str
    name: str
    url: str
    status: str
    last_checked_at: Optional[datetime] = None
    last_status_code: Optional[int] = None
    last_latency_ms: Optional[float] = None


class RecentIncident(ApiModel):
    id: str
    monitor_id: str
    status: str
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    downtime_seconds: Optional[float] = None
    created_at: Optional[datetime] = None
    resolved_at: Optional[datetime] = None


class LatencyBucket(ApiModel):
    bucket: datetime
    avg_latency_ms: Optional[float] = None
    min_latency_ms: Optional[float] = None
    max_latency_ms: Optional[float] = None
    p95_latency_ms: Optional[float] = None


class DashboardResponse(ApiModel):
    total_monitors: int
    operational_monitors: int
    down_monitors: int
    paused_monitors: int
    average_response_latency_ms: Optional[float]
    overall_uptime_percentage: Optional[float]
    recent_incidents: list[RecentIncident]
    monitors: list[DashboardMonitor]
    latency_chart: list[LatencyBucket]


def _database_unavailable() -> ApiError:
    return ApiError(503, "database_unavailable", "Database is unavailable.")


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    index = max(0, math.ceil(fraction * len(ordered)) - 1)
    return ordered[index]


def _render_buckets(
    grouped: dict[datetime, list[float]], start: datetime, end: datetime
) -> list[LatencyBucket]:
    buckets: list[LatencyBucket] = []
    current = start
    while current <= end:
        values = grouped.get(current, [])
        if values:
            buckets.append(
                LatencyBucket(
                    bucket=current,
                    avg_latency_ms=sum(values) / len(values),
                    min_latency_ms=min(values),
                    max_latency_ms=max(values),
                    p95_latency_ms=_percentile(values, 0.95),
                )
            )
        else:
            buckets.append(LatencyBucket(bucket=current))
        current += timedelta(hours=1)
    return buckets


async def _latency_buckets(
    cursor: Any,
    start: datetime,
    end: datetime,
) -> list[LatencyBucket]:
    """Stream a bounded ping window into 24 hourly buckets."""

    grouped: dict[datetime, list[float]] = {}
    async for sample in cursor:
        checked_at = as_utc(sample.get("checked_at"))
        latency = valid_latency_ms(sample.get("latency_ms"))
        if checked_at is None or latency is None:
            continue
        bucket = checked_at.replace(minute=0, second=0, microsecond=0)
        grouped.setdefault(bucket, []).append(latency)
    return _render_buckets(grouped, start, end)


@router.get("/api/me/dashboard", response_model=DashboardResponse)
async def get_dashboard(
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> DashboardResponse:
    monitors_collection = get_collection("monitors")
    pings = get_collection("ping_logs")

    try:
        monitor_documents = await monitors_collection.find(
            {"user_id": current_user.id}
        ).to_list(length=None)
    except PyMongoError:
        raise _database_unavailable() from None

    monitor_ids = [
        document["_id"]
        for document in monitor_documents
        if isinstance(document.get("_id"), ObjectId)
    ]

    now = datetime.now(timezone.utc)
    chart_end = now.replace(minute=0, second=0, microsecond=0)
    chart_start = chart_end - timedelta(hours=23)

    average_latency: Optional[float] = None
    uptime_percentage: Optional[float] = None
    latency_chart = _render_buckets({}, chart_start, chart_end)

    if monitor_ids:
        try:
            recent_latencies = (
                await pings.find(
                    {
                        "monitor_id": {"$in": monitor_ids},
                        "latency_ms": {"$ne": None},
                    },
                    {"latency_ms": 1, "checked_at": 1},
                )
                .sort([("checked_at", -1)])
                .limit(100)
                .to_list(length=100)
            )
            if recent_latencies:
                values = [
                    latency
                    for document in recent_latencies
                    if (latency := valid_latency_ms(document.get("latency_ms"))) is not None
                ]
                if values:
                    average_latency = sum(values) / len(values)

            cutoff = now - timedelta(hours=24)
            total_checks = await pings.count_documents(
                {
                    "monitor_id": {"$in": monitor_ids},
                    "checked_at": {"$gte": cutoff},
                }
            )
            failed_checks = await pings.count_documents(
                {
                    "monitor_id": {"$in": monitor_ids},
                    "checked_at": {"$gte": cutoff},
                    "is_failure": True,
                }
            )
            if total_checks:
                uptime_percentage = (total_checks - failed_checks) / total_checks * 100

            chart_samples = pings.find(
                {
                    "monitor_id": {"$in": monitor_ids},
                    "checked_at": {"$gte": chart_start, "$lte": now},
                    "latency_ms": {"$ne": None},
                },
                {"checked_at": 1, "latency_ms": 1},
            )
            latency_chart = await _latency_buckets(chart_samples, chart_start, chart_end)

            incident_documents = (
                await get_collection("incidents")
                .find({"user_id": current_user.id})
                .sort([("created_at", -1), ("_id", -1)])
                .limit(10)
                .to_list(length=10)
            )
        except PyMongoError:
            raise _database_unavailable() from None
    else:
        try:
            incident_documents = (
                await get_collection("incidents")
                .find({"user_id": current_user.id})
                .sort([("created_at", -1), ("_id", -1)])
                .limit(10)
                .to_list(length=10)
            )
        except PyMongoError:
            raise _database_unavailable() from None

    statuses = [str(document.get("status", "UP")) for document in monitor_documents]
    return DashboardResponse(
        total_monitors=len(monitor_documents),
        operational_monitors=statuses.count("UP"),
        down_monitors=statuses.count("DOWN"),
        paused_monitors=statuses.count("PAUSED"),
        average_response_latency_ms=average_latency,
        overall_uptime_percentage=uptime_percentage,
        recent_incidents=[
            RecentIncident(
                id=str(document["_id"]),
                monitor_id=str(document.get("monitor_id")),
                status=str(document.get("status")),
                start_time=document.get("start_time"),
                end_time=document.get("end_time"),
                downtime_seconds=document.get("downtime_seconds"),
                created_at=document.get("created_at"),
                resolved_at=document.get("resolved_at"),
            )
            for document in incident_documents
        ],
        monitors=[
            DashboardMonitor(
                id=str(document["_id"]),
                name=str(document.get("name", "")),
                url=str(document.get("url", "")),
                status=str(document.get("status", "UP")),
                last_checked_at=document.get("last_checked_at"),
                last_status_code=document.get("last_status_code"),
                last_latency_ms=document.get("last_latency_ms"),
            )
            for document in monitor_documents
        ],
        latency_chart=latency_chart,
    )


__all__ = ["DashboardResponse", "router"]
