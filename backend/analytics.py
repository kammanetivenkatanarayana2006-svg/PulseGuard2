"""Monitor check history, analytics, and latency APIs."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from bson import ObjectId
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from pymongo.errors import PyMongoError

from backend.api_utils import (
    AnalyticsWindow,
    ApiModel,
    as_utc,
    parse_object_id,
    valid_latency_ms,
    window_start,
)
from backend.auth import AuthenticatedUser, get_current_user
from backend.database import get_collection
from backend.errors import ApiError

router = APIRouter(tags=["analytics"])


class CheckHistoryItem(ApiModel):
    id: str
    monitor_id: str
    checked_at: datetime
    status_code: Optional[int] = None
    latency_ms: Optional[float] = None
    is_failure: bool
    error_code: Optional[str] = None
    # Prompt 4: audit fields already persisted per-check by
    # check_service. None means not captured for that check.
    ssl_days_remaining: Optional[float] = None
    certificate_expiry: Optional[datetime] = None
    security_grade: Optional[str] = None
    hsts_present: Optional[bool] = None
    x_frame_options_present: Optional[bool] = None
    csp_present: Optional[bool] = None


class CheckHistoryResponse(ApiModel):
    items: list[CheckHistoryItem]
    limit: int
    offset: int
    total: int
    has_more: bool


class AnalyticsResponse(ApiModel):
    monitor_id: str
    window: str
    total_checks: int
    failed_checks: int
    uptime_percentage: Optional[float]
    average_latency_ms: Optional[float]


class LatencySample(ApiModel):
    checked_at: datetime
    latency_ms: float


class LatencyResponse(ApiModel):
    monitor_id: str
    window: str
    samples: list[LatencySample]


def _database_unavailable() -> ApiError:
    return ApiError(503, "database_unavailable", "Database is unavailable.")


def _not_found() -> ApiError:
    return ApiError(404, "not_found", "Monitor not found.")


async def _owned_monitor(monitor_id: ObjectId, user_id: ObjectId) -> dict[str, Any]:
    try:
        document = await get_collection("monitors").find_one(
            {"_id": monitor_id, "user_id": user_id}
        )
    except PyMongoError:
        raise _database_unavailable() from None
    if document is None:
        raise _not_found()
    return document


@router.get(
    "/api/monitors/{monitor_id}/checks",
    response_model=CheckHistoryResponse,
)
async def list_checks(
    monitor_id: str,
    from_time: Optional[datetime] = Query(default=None, alias="from"),
    to_time: Optional[datetime] = Query(default=None, alias="to"),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> CheckHistoryResponse:
    monitor_object_id = parse_object_id(monitor_id)
    await _owned_monitor(monitor_object_id, current_user.id)

    query: dict[str, Any] = {"monitor_id": monitor_object_id}
    normalized_from = as_utc(from_time)
    normalized_to = as_utc(to_time)
    if normalized_from is not None and normalized_to is not None:
        if normalized_to <= normalized_from:
            raise ApiError(422, "validation_failed", "Request validation failed.")
    retention_cutoff = datetime.now(timezone.utc) - timedelta(days=30)
    lower_bound = normalized_from or retention_cutoff
    if lower_bound < retention_cutoff:
        lower_bound = retention_cutoff
    range_query: dict[str, Any] = {"$gte": lower_bound}
    if normalized_to is not None:
        range_query["$lt"] = normalized_to
    query["checked_at"] = range_query

    pings = get_collection("ping_logs")
    try:
        total = await pings.count_documents(query)
        documents = (
            await pings.find(query)
            .sort([("checked_at", -1), ("_id", -1)])
            .skip(offset)
            .limit(limit)
            .to_list(length=limit)
        )
    except PyMongoError:
        raise _database_unavailable() from None

    return CheckHistoryResponse(
        items=[
            CheckHistoryItem(
                id=str(document["_id"]),
                monitor_id=str(document.get("monitor_id")),
                checked_at=document["checked_at"],
                status_code=document.get("status_code"),
                latency_ms=document.get("latency_ms"),
                is_failure=bool(document.get("is_failure")),
                error_code=document.get("error_code"),
                ssl_days_remaining=(
                    float(document["ssl_days_remaining"])
                    if isinstance(document.get("ssl_days_remaining"), (int, float))
                    and not isinstance(document.get("ssl_days_remaining"), bool)
                    else None
                ),
                certificate_expiry=(
                    document.get("certificate_expiry")
                    if isinstance(document.get("certificate_expiry"), datetime)
                    else None
                ),
                security_grade=(
                    document.get("security_grade")
                    if document.get("security_grade") in {"A+", "A", "B", "C", "D"}
                    else None
                ),
                hsts_present=(
                    document.get("hsts_present")
                    if isinstance(document.get("hsts_present"), bool)
                    else None
                ),
                x_frame_options_present=(
                    document.get("x_frame_options_present")
                    if isinstance(document.get("x_frame_options_present"), bool)
                    else None
                ),
                csp_present=(
                    document.get("csp_present")
                    if isinstance(document.get("csp_present"), bool)
                    else None
                ),
            )
            for document in documents
        ],
        limit=limit,
        offset=offset,
        total=total,
        has_more=offset + len(documents) < total,
    )


@router.get(
    "/api/monitors/{monitor_id}/analytics",
    response_model=AnalyticsResponse,
)
async def monitor_analytics(
    monitor_id: str,
    window: AnalyticsWindow = Query(default="24h"),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> AnalyticsResponse:
    monitor_object_id = parse_object_id(monitor_id)
    await _owned_monitor(monitor_object_id, current_user.id)
    cutoff = window_start(window)

    try:
        cursor = get_collection("ping_logs").find(
            {"monitor_id": monitor_object_id, "checked_at": {"$gte": cutoff}},
            {"is_failure": 1, "latency_ms": 1},
        )
    except PyMongoError:
        raise _database_unavailable() from None

    total = 0
    failed = 0
    latency_sum = 0.0
    latency_count = 0
    try:
        async for document in cursor:
            total += 1
            if document.get("is_failure") is True:
                failed += 1
            latency = valid_latency_ms(document.get("latency_ms"))
            if latency is not None:
                latency_sum += latency
                latency_count += 1
    except PyMongoError:
        raise _database_unavailable() from None

    return AnalyticsResponse(
        monitor_id=str(monitor_object_id),
        window=window,
        total_checks=total,
        failed_checks=failed,
        uptime_percentage=((total - failed) / total * 100) if total else None,
        average_latency_ms=(latency_sum / latency_count) if latency_count else None,
    )


@router.get(
    "/api/monitors/{monitor_id}/latency",
    response_model=LatencyResponse,
)
async def monitor_latency(
    monitor_id: str,
    window: AnalyticsWindow = Query(default="24h"),
    limit: int = Query(default=1000, ge=1, le=5000),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> LatencyResponse:
    monitor_object_id = parse_object_id(monitor_id)
    await _owned_monitor(monitor_object_id, current_user.id)
    cutoff = window_start(window)

    try:
        # Read newest-first with a bounded limit, then reverse for chronological
        # chart ordering. The response never materializes more than ``limit``.
        cursor = (
            get_collection("ping_logs")
            .find(
                {
                    "monitor_id": monitor_object_id,
                    "checked_at": {"$gte": cutoff},
                    "latency_ms": {"$ne": None},
                },
                {"checked_at": 1, "latency_ms": 1},
            )
            .sort([("checked_at", -1), ("_id", -1)])
            .limit(limit)
        )
    except PyMongoError:
        raise _database_unavailable() from None

    samples: list[LatencySample] = []
    try:
        async for document in cursor:
            checked_at = document.get("checked_at")
            latency = valid_latency_ms(document.get("latency_ms"))
            if latency is None or not isinstance(checked_at, datetime):
                continue
            samples.append(LatencySample(checked_at=checked_at, latency_ms=latency))
    except PyMongoError:
        raise _database_unavailable() from None
    samples.reverse()
    return LatencyResponse(
        monitor_id=str(monitor_object_id),
        window=window,
        samples=samples,
    )


__all__ = ["router"]
