"""Public status page API."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Optional

from bson import ObjectId
from fastapi import APIRouter, Query
from pymongo.errors import PyMongoError

from backend.api_utils import AnalyticsWindow, ApiModel, window_start
from backend.database import get_collection
from backend.errors import ApiError

router = APIRouter(tags=["status"])

_USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_]{3,50}$")


class PublicIncident(ApiModel):
    id: str
    start_time: Optional[datetime] = None


class PublicRecovery(ApiModel):
    incident_id: str
    end_time: Optional[datetime] = None
    downtime_seconds: Optional[float] = None


class PublicMonitor(ApiModel):
    id: str
    name: str
    url: str
    status: str
    uptime_percentage: Optional[float]
    active_incidents: list[PublicIncident]
    latest_recovery: Optional[PublicRecovery]


class PublicStatusResponse(ApiModel):
    username: str
    window: str
    monitors: list[PublicMonitor]


def _database_unavailable() -> ApiError:
    return ApiError(503, "database_unavailable", "Database is unavailable.")


def _not_found() -> ApiError:
    return ApiError(404, "not_found", "User not found.")


@router.get("/status/{username}", response_model=PublicStatusResponse)
async def public_status(
    username: str,
    window: AnalyticsWindow = Query(default="24h"),
) -> PublicStatusResponse:
    if _USERNAME_PATTERN.fullmatch(username) is None:
        raise _not_found()

    try:
        user = await get_collection("users").find_one(
            {"username": username},
            {"_id": 1, "status_page_public": 1},
        )
    except PyMongoError:
        raise _database_unavailable() from None
    if user is None:
        raise _not_found()

    user_id = user["_id"]
    if user.get("status_page_public") is not True:
        return PublicStatusResponse(username=username, window=window, monitors=[])

    try:
        monitor_documents = (
            await get_collection("monitors")
            .find(
                {"user_id": user_id, "status_visible": True},
                {"_id": 1, "name": 1, "url": 1, "status": 1},
            )
            .to_list(length=None)
        )
    except PyMongoError:
        raise _database_unavailable() from None

    cutoff = window_start(window)
    monitor_ids = [
        document["_id"]
        for document in monitor_documents
        if isinstance(document.get("_id"), ObjectId)
    ]
    ping_totals: dict[ObjectId, int] = {monitor_id: 0 for monitor_id in monitor_ids}
    ping_failures: dict[ObjectId, int] = {monitor_id: 0 for monitor_id in monitor_ids}
    open_incidents: dict[ObjectId, list[dict[str, Any]]] = {}
    latest_recoveries: dict[ObjectId, dict[str, Any]] = {}

    if monitor_ids:
        try:
            ping_cursor = get_collection("ping_logs").find(
                {
                    "monitor_id": {"$in": monitor_ids},
                    "checked_at": {"$gte": cutoff},
                },
                {"monitor_id": 1, "is_failure": 1},
            )
            async for ping in ping_cursor:
                monitor_id = ping.get("monitor_id")
                if monitor_id not in ping_totals:
                    continue
                ping_totals[monitor_id] += 1
                if ping.get("is_failure") is True:
                    ping_failures[monitor_id] += 1

            open_documents = (
                await get_collection("incidents")
                .find(
                    {
                        "monitor_id": {"$in": monitor_ids},
                        "user_id": user_id,
                        "status": "OPEN",
                    },
                    {"_id": 1, "monitor_id": 1, "start_time": 1},
                )
                .to_list(length=None)
            )
            for incident in open_documents:
                monitor_id = incident.get("monitor_id")
                if monitor_id in ping_totals:
                    open_incidents.setdefault(monitor_id, []).append(incident)

            recovery_cursor = (
                get_collection("incidents")
                .find(
                    {
                        "monitor_id": {"$in": monitor_ids},
                        "user_id": user_id,
                        "status": "RESOLVED",
                        "resolved_at": {"$ne": None},
                    },
                    {
                        "_id": 1,
                        "monitor_id": 1,
                        "end_time": 1,
                        "downtime_seconds": 1,
                        "resolved_at": 1,
                    },
                )
                .sort([("resolved_at", -1), ("_id", -1)])
            )
            async for incident in recovery_cursor:
                monitor_id = incident.get("monitor_id")
                if monitor_id in ping_totals:
                    latest_recoveries.setdefault(monitor_id, incident)
                # Sorted newest-first: once every visible monitor has
                # its latest recovery, the rest of the cursor is work
                # whose results would be discarded.
                if len(latest_recoveries) >= len(ping_totals):
                    break
        except PyMongoError:
            raise _database_unavailable() from None

    monitors: list[PublicMonitor] = []
    for document in monitor_documents:
        monitor_id = document.get("_id")
        if not isinstance(monitor_id, ObjectId):
            continue
        total = ping_totals.get(monitor_id, 0)
        failed = ping_failures.get(monitor_id, 0)
        active_incidents = open_incidents.get(monitor_id, [])
        recovery = latest_recoveries.get(monitor_id)

        monitors.append(
            PublicMonitor(
                id=str(monitor_id),
                name=str(document.get("name", "")),
                url=str(document.get("url", "")),
                status=str(document.get("status", "UP")),
                uptime_percentage=((total - failed) / total * 100) if total else None,
                active_incidents=[
                    PublicIncident(
                        id=str(incident["_id"]),
                        start_time=incident.get("start_time"),
                    )
                    for incident in active_incidents
                ],
                latest_recovery=(
                    PublicRecovery(
                        incident_id=str(recovery["_id"]),
                        end_time=recovery.get("end_time"),
                        downtime_seconds=recovery.get("downtime_seconds"),
                    )
                    if recovery is not None
                    else None
                ),
            )
        )

    return PublicStatusResponse(username=username, window=window, monitors=monitors)


__all__ = ["PublicStatusResponse", "router"]
