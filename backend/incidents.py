"""Authenticated incident listing and detail APIs."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query
from pymongo.errors import PyMongoError

from backend.api_utils import ApiModel, parse_filter_object_id, parse_object_id
from backend.auth import AuthenticatedUser, get_current_user
from backend.database import get_collection
from backend.errors import ApiError

router = APIRouter(tags=["incidents"])


class IncidentResponse(ApiModel):
    id: str
    monitor_id: str
    status: str
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    downtime_seconds: Optional[float] = None
    created_at: Optional[datetime] = None
    resolved_at: Optional[datetime] = None


def _database_unavailable() -> ApiError:
    return ApiError(503, "database_unavailable", "Database is unavailable.")


def _not_found() -> ApiError:
    return ApiError(404, "not_found", "Incident not found.")


def _to_response(document: dict[str, Any]) -> IncidentResponse:
    return IncidentResponse(
        id=str(document["_id"]),
        monitor_id=str(document.get("monitor_id")),
        status=str(document.get("status")),
        start_time=document.get("start_time"),
        end_time=document.get("end_time"),
        downtime_seconds=document.get("downtime_seconds"),
        created_at=document.get("created_at"),
        resolved_at=document.get("resolved_at"),
    )


@router.get("/api/incidents", response_model=list[IncidentResponse])
async def list_incidents(
    status: Optional[str] = Query(default=None),
    monitor_id: Optional[str] = Query(default=None),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> list[IncidentResponse]:
    query: dict[str, Any] = {"user_id": current_user.id}
    if status is not None:
        if status not in {"OPEN", "RESOLVED"}:
            raise ApiError(422, "validation_failed", "Request validation failed.")
        query["status"] = status
    if monitor_id is not None:
        query["monitor_id"] = parse_filter_object_id(monitor_id)

    try:
        documents = (
            await get_collection("incidents")
            .find(query)
            .sort([("start_time", -1), ("_id", -1)])
            .to_list(length=None)
        )
    except PyMongoError:
        raise _database_unavailable() from None
    return [_to_response(document) for document in documents]


@router.get("/api/incidents/{incident_id}", response_model=IncidentResponse)
async def get_incident(
    incident_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> IncidentResponse:
    incident_object_id = parse_object_id(incident_id)
    try:
        document = await get_collection("incidents").find_one(
            {"_id": incident_object_id, "user_id": current_user.id}
        )
    except PyMongoError:
        raise _database_unavailable() from None
    if document is None:
        raise _not_found()
    return _to_response(document)


__all__ = ["IncidentResponse", "router"]
