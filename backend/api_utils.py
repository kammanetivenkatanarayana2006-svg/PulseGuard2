"""Shared helpers for the read/query API layer."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from math import isfinite
from typing import Any, Literal

from bson import ObjectId
from bson.errors import InvalidId
from pydantic import BaseModel, field_serializer

from backend.errors import ApiError

AnalyticsWindow = Literal["24h", "7d"]

_WINDOW_DURATIONS = {
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
}


def parse_object_id(value: str) -> ObjectId:
    """Parse a path/query id or return the standard not-found response."""

    try:
        return ObjectId(value)
    except (InvalidId, TypeError, ValueError):
        raise ApiError(404, "not_found", "Resource not found.") from None


def parse_filter_object_id(value: str) -> ObjectId:
    """Parse a filter id, treating malformed input as a validation error."""

    try:
        return ObjectId(value)
    except (InvalidId, TypeError, ValueError):
        raise ApiError(422, "validation_failed", "Request validation failed.") from None


def as_utc(value: Any) -> datetime | None:
    """Normalize a datetime to aware UTC without changing naive values' intent."""

    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class ApiModel(BaseModel):
    """Response-model base that serializes every datetime as aware UTC.

    PyMongo returns BSON datetimes as naive UTC values by default, so a
    naive datetime in a response would be serialized without a timezone
    suffix and later misread as local time by browsers. Datetimes are
    stored in UTC throughout PulseGuard; a naive value is therefore
    interpreted as UTC here (the same convention as ``as_utc``) and
    emitted with an explicit timezone. Aware values are normalized to
    UTC, which preserves the instant. Non-datetime fields are unchanged.
    """

    @field_serializer("*", when_used="json")
    def _serialize_datetime_as_utc(self, value: Any) -> Any:
        if isinstance(value, datetime):
            return as_utc(value)
        return value


def window_start(window: AnalyticsWindow, *, now: datetime | None = None) -> datetime:
    """Return the inclusive UTC start of an approved analytics window."""

    current = now or datetime.now(timezone.utc)
    return current - _WINDOW_DURATIONS[window]


def valid_latency_ms(value: Any) -> float | None:
    """Return a finite non-negative latency, rejecting booleans and malformed data."""

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    latency = float(value)
    if not isfinite(latency) or latency < 0:
        return None
    return latency


__all__ = [
    "AnalyticsWindow",
    "ApiModel",
    "as_utc",
    "parse_filter_object_id",
    "parse_object_id",
    "valid_latency_ms",
    "window_start",
]
