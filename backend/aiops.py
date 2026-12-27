"""Prompt 5 AIOps read APIs.

Owner-scoped and read-only. Anomalies/baselines/correlations are
computed on demand from bounded windows of already-stored
``ping_logs`` / ``agent_metrics`` via the pure ``baseline_engine``,
``anomaly_detector`` and ``correlation_engine`` modules.

Persistence decision (Phase 8): no anomaly collection is introduced.
Raw logs are TTL-retained for 30 days, detector output over the same
stored rows is deterministic and idempotent (stable anomaly IDs), and
grouping guarantees no duplicate active event per fingerprint within
a recomputation. Persisting events would add concurrency/index risk
for no additional truth. Lifecycle states ACTIVE/RECOVERED are
computed from the series (2 consecutive in-band observations =
recovered); ACKNOWLEDGED would require a write API and is not
offered. Failure-rate series are hourly buckets requiring >= 5
checks per bucket.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from pymongo.errors import PyMongoError

from backend.anomaly_detector import CATEGORIES, evaluate_series
from backend.api_utils import as_utc, parse_object_id
from backend.auth import AuthenticatedUser, get_current_user
from backend.baseline_engine import baseline_window_start, compute_baseline
from backend.correlation_engine import correlate
from backend.database import get_collection
from backend.errors import ApiError

router = APIRouter(tags=["aiops"])

MAX_SERIES_SAMPLES = 1000
MAX_RANGE_DAYS = 30
FAILURE_BUCKET_MIN_CHECKS = 5
SUPPORTED_METRICS = ["latency_ms", "failure_rate", "cpu_percent", "ram_percent", "disk_percent", "net_connections"]
AGENT_METRICS = ["cpu_percent", "ram_percent", "disk_percent", "net_connections"]


def _database_unavailable() -> ApiError:
    return ApiError(503, "database_unavailable", "Database is unavailable.")


def _not_found(msg: str = "Monitor not found.") -> ApiError:
    return ApiError(404, "not_found", msg)


def _validation() -> ApiError:
    return ApiError(422, "validation_failed", "Request validation failed.")


def _num(value: Any) -> Optional[float]:
    import math
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    n = float(value)
    return n if math.isfinite(n) else None


async def _owned_monitor(monitor_id: str, user_id: Any) -> dict[str, Any]:
    oid = parse_object_id(monitor_id)
    try:
        doc = await get_collection("monitors").find_one({"_id": oid, "user_id": user_id})
    except PyMongoError:
        raise _database_unavailable() from None
    if doc is None:
        raise _not_found()
    return doc


def _range(from_t: Optional[datetime], to_t: Optional[datetime]) -> tuple[datetime, datetime]:
    now = datetime.now(timezone.utc)
    end = as_utc(to_t) or now
    start = as_utc(from_t) or (end - timedelta(days=7))
    if end <= start:
        raise _validation()
    if end - start > timedelta(days=MAX_RANGE_DAYS):
        raise _validation()
    retention = now - timedelta(days=MAX_RANGE_DAYS)
    if start < retention:
        start = retention
    return start, end


async def _ping_series(monitor: dict[str, Any], start: datetime, end: datetime) -> list[dict[str, Any]]:
    try:
        cursor = (
            get_collection("ping_logs")
            .find(
                {"monitor_id": monitor["_id"], "checked_at": {"$gte": start, "$lt": end}},
                {"checked_at": 1, "latency_ms": 1, "is_failure": 1},
            )
            .sort([("checked_at", -1), ("_id", -1)])
            .limit(5000)
        )
        rows = [d async for d in cursor]
    except PyMongoError:
        raise _database_unavailable() from None
    rows.reverse()
    return rows


async def _agent_series(monitor: dict[str, Any], start: datetime, end: datetime) -> list[dict[str, Any]]:
    try:
        cursor = (
            get_collection("agent_metrics")
            .find(
                {"monitor_id": monitor["_id"], "recorded_at": {"$gte": start, "$lt": end}},
                {"recorded_at": 1, "cpu_percent": 1, "ram_percent": 1, "disk_percent": 1, "net_connections": 1},
            )
            .sort([("recorded_at", -1), ("_id", -1)])
            .limit(MAX_SERIES_SAMPLES)
        )
        rows = [d async for d in cursor]
    except PyMongoError:
        raise _database_unavailable() from None
    rows.reverse()
    return rows


def _failure_rate_series(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[datetime, list[Any]] = {}
    for row in rows:
        ts = as_utc(row.get("checked_at")) if isinstance(row.get("checked_at"), datetime) else None
        if ts is None:
            continue
        hour = ts.replace(minute=0, second=0, microsecond=0)
        buckets.setdefault(hour, []).append(row.get("is_failure") is True)
    out: list[dict[str, Any]] = []
    for hour in sorted(buckets):
        flags = buckets[hour]
        if len(flags) < FAILURE_BUCKET_MIN_CHECKS:
            continue
        out.append({"timestamp": hour, "failure_rate": sum(flags) / len(flags) * 100.0, "checks": len(flags)})
    return out


async def _series_for(metric: str, monitor: dict[str, Any], start: datetime, end: datetime) -> list[dict[str, Any]]:
    if metric == "latency_ms":
        rows = await _ping_series(monitor, start, end)
        return [
            {"checked_at": r["checked_at"], "latency_ms": r.get("latency_ms")}
            for r in rows[-MAX_SERIES_SAMPLES:]
            if _num(r.get("latency_ms")) is not None and isinstance(r.get("checked_at"), datetime)
        ]
    if metric == "failure_rate":
        rows = await _ping_series(monitor, start, end)
        return _failure_rate_series(rows)
    if metric in AGENT_METRICS:
        rows = await _agent_series(monitor, start, end)
        key = "recorded_at"
        return [
            {key: r.get(key), metric: r.get(metric)}
            for r in rows
            if _num(r.get(metric)) is not None and isinstance(r.get(key), datetime)
        ]
    raise _validation()


async def _anomalies_for(metrics: list[str], monitor: dict[str, Any], start: datetime, end: datetime) -> list[Any]:
    events: list[Any] = []
    for metric in metrics:
        series = await _series_for(metric, monitor, start, end)
        events.extend(evaluate_series(metric, str(monitor["_id"]), series))
    # Correlate (also populates related_anomaly_ids on events).
    correlate(events, window_minutes=15)
    events.sort(key=lambda e: e.first_seen, reverse=True)
    return events


def _resolve_metrics(metric: Optional[str], monitor: dict[str, Any]) -> list[str]:
    if metric is not None:
        if metric not in SUPPORTED_METRICS:
            raise _validation()
        return [metric]
    metrics = ["latency_ms", "failure_rate"]
    if isinstance(monitor.get("agent_key_hash"), str) and monitor.get("agent_key_hash"):
        metrics += AGENT_METRICS
    return metrics


class AnomalyListResponse(BaseModel):
    monitor_id: str
    items: list[dict[str, Any]]
    limit: int
    offset: int
    total: int
    has_more: bool
    basis: str = "computed on demand from stored ping_logs/agent_metrics; deterministic and idempotent, no stored anomaly events"


def _filter_events(events: list[Any], *, severity: Optional[str], status: Optional[str]) -> list[Any]:
    out = events
    if severity:
        out = [e for e in out if e.severity == severity]
    if status:
        out = [e for e in out if e.status == status]
    return out


@router.get("/api/monitors/{monitor_id}/anomalies/active", response_model=AnomalyListResponse)
async def active_anomalies(
    monitor_id: str,
    metric: Optional[str] = Query(default=None),
    severity: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    from_time: Optional[datetime] = Query(default=None, alias="from"),
    to_time: Optional[datetime] = Query(default=None, alias="to"),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> AnomalyListResponse:
    if severity is not None and severity not in {"INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL"}:
        raise _validation()
    monitor = await _owned_monitor(monitor_id, current_user.id)
    start, end = _range(from_time, to_time)
    events = await _anomalies_for(_resolve_metrics(metric, monitor), monitor, start, end)
    events = _filter_events(events, severity=severity, status="ACTIVE")
    total = len(events)
    page = events[offset:offset + limit]
    return AnomalyListResponse(monitor_id=str(monitor["_id"]), items=[e.to_dict() for e in page], limit=limit, offset=offset, total=total, has_more=offset + len(page) < total)


@router.get("/api/monitors/{monitor_id}/anomalies", response_model=AnomalyListResponse)
async def monitor_anomalies(
    monitor_id: str,
    metric: Optional[str] = Query(default=None),
    severity: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    from_time: Optional[datetime] = Query(default=None, alias="from"),
    to_time: Optional[datetime] = Query(default=None, alias="to"),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> AnomalyListResponse:
    if severity is not None and severity not in {"INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL"}:
        raise _validation()
    if status is not None and status not in {"ACTIVE", "RECOVERED"}:
        raise _validation()
    monitor = await _owned_monitor(monitor_id, current_user.id)
    start, end = _range(from_time, to_time)
    events = await _anomalies_for(_resolve_metrics(metric, monitor), monitor, start, end)
    events = _filter_events(events, severity=severity, status=status)
    total = len(events)
    page = events[offset:offset + limit]
    return AnomalyListResponse(monitor_id=str(monitor["_id"]), items=[e.to_dict() for e in page], limit=limit, offset=offset, total=total, has_more=offset + len(page) < total)


@router.get("/api/monitors/{monitor_id}/anomalies/{anomaly_id}", response_model=AnomalyListResponse)
async def anomaly_detail(
    monitor_id: str,
    anomaly_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> AnomalyListResponse:
    monitor = await _owned_monitor(monitor_id, current_user.id)
    start, end = _range(None, None)
    # Detail may refer to an older event still inside retention: widen
    # to the full 30-day retention window.
    start = end - timedelta(days=MAX_RANGE_DAYS)
    events = await _anomalies_for(SUPPORTED_METRICS, monitor, start, end)
    match = next((e for e in events if e.anomaly_id == anomaly_id), None)
    if match is None:
        raise _not_found("Anomaly not found.")
    return AnomalyListResponse(monitor_id=str(monitor["_id"]), items=[match.to_dict()], limit=1, offset=0, total=1, has_more=False)


class BaselineResponse(BaseModel):
    monitor_id: str
    window: str
    baselines: list[dict[str, Any]]


@router.get("/api/monitors/{monitor_id}/baselines", response_model=BaselineResponse)
async def monitor_baselines(
    monitor_id: str,
    window: Literal["24h", "7d"] = Query(default="7d"),
    metric: Optional[str] = Query(default=None),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> BaselineResponse:
    monitor = await _owned_monitor(monitor_id, current_user.id)
    metrics = _resolve_metrics(metric, monitor)
    end = datetime.now(timezone.utc)
    start = baseline_window_start(window, now=end)
    days = 1 if window == "24h" else 7
    interval = monitor.get("interval_minutes") if isinstance(monitor.get("interval_minutes"), int) else 5
    expected_ping = int(days * 24 * 60 / max(interval, 1))
    out: list[dict[str, Any]] = []
    for m in metrics:
        series = await _series_for(m, monitor, start, end)
        expected = expected_ping if m == "latency_ms" else (days * 24 if m == "failure_rate" else None)
        baseline = compute_baseline(m, series, window_label=window, expected_samples=expected, now=end)
        data = baseline.to_dict()
        last_key = "checked_at" if m == "latency_ms" else ("timestamp" if m == "failure_rate" else "recorded_at")
        data["latest_value"] = series[-1].get(m) if series else None
        data["latest_at"] = series[-1].get(last_key).isoformat().replace("+00:00", "Z") if series and isinstance(series[-1].get(last_key), datetime) else None
        out.append(data)
    return BaselineResponse(monitor_id=str(monitor["_id"]), window=window, baselines=out)


class CorrelationsResponse(BaseModel):
    monitor_id: str
    items: list[dict[str, Any]]
    window_minutes: int
    note: str = "Potential correlations only — not confirmed root causes. Cross-monitor correlation is not supported (no relationship metadata)."


@router.get("/api/monitors/{monitor_id}/correlations", response_model=CorrelationsResponse)
async def monitor_correlations(
    monitor_id: str,
    window_minutes: int = Query(default=15, ge=1, le=120),
    metric: Optional[str] = Query(default=None),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> CorrelationsResponse:
    monitor = await _owned_monitor(monitor_id, current_user.id)
    metrics = _resolve_metrics(metric, monitor) if metric else SUPPORTED_METRICS
    start, end = _range(None, None)
    events: list[Any] = []
    for m in metrics:
        series = await _series_for(m, monitor, start, end)
        events.extend(evaluate_series(m, str(monitor["_id"]), series))
    corrs = correlate(events, window_minutes=window_minutes)
    return CorrelationsResponse(
        monitor_id=str(monitor["_id"]),
        items=[c.to_dict() for c in corrs],
        window_minutes=window_minutes,
    )


# ------------------------------------------------------- incident intelligence

class IncidentIntelligenceResponse(BaseModel):
    incident_id: str
    monitor_id: Optional[str]
    related_anomaly_count: int
    highest_severity: Optional[str]
    related_anomalies: list[dict[str, Any]]
    correlations: list[dict[str, Any]]
    recovery_evidence: list[dict[str, Any]]
    timeline: list[dict[str, str]]
    data_quality: str
    explanation: str


@router.get("/api/incidents/{incident_id}/intelligence", response_model=IncidentIntelligenceResponse)
async def incident_intelligence(
    incident_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> IncidentIntelligenceResponse:
    oid = parse_object_id(incident_id)
    try:
        incident = await get_collection("incidents").find_one(
            {"_id": oid, "user_id": current_user.id},
            {"monitor_id": 1, "status": 1, "start_time": 1, "end_time": 1, "resolved_at": 1, "downtime_seconds": 1},
        )
    except PyMongoError:
        raise _database_unavailable() from None
    if incident is None:
        raise _not_found("Incident not found.")

    monitor_id = incident.get("monitor_id")
    if monitor_id is None:
        return IncidentIntelligenceResponse(
            incident_id=str(oid), monitor_id=None, related_anomaly_count=0, highest_severity=None,
            related_anomalies=[], correlations=[], recovery_evidence=[], timeline=[],
            data_quality="insufficient", explanation="Incident has no usable monitor reference; no anomaly context available.",
        )
    from bson import ObjectId as _OID
    if not isinstance(monitor_id, _OID):
        return IncidentIntelligenceResponse(
            incident_id=str(oid), monitor_id=str(monitor_id), related_anomaly_count=0, highest_severity=None,
            related_anomalies=[], correlations=[], recovery_evidence=[], timeline=[],
            data_quality="insufficient", explanation="Incident monitor reference is not usable; no anomaly context available.",
        )
    try:
        monitor = await get_collection("monitors").find_one({"_id": monitor_id, "user_id": current_user.id})
    except PyMongoError:
        raise _database_unavailable() from None
    if monitor is None:
        return IncidentIntelligenceResponse(
            incident_id=str(oid), monitor_id=str(monitor_id), related_anomaly_count=0, highest_severity=None,
            related_anomalies=[], correlations=[], recovery_evidence=[], timeline=[],
            data_quality="insufficient", explanation="Monitor is no longer available to this owner; no anomaly context can be computed.",
        )

    inc_start = as_utc(incident.get("start_time")) if isinstance(incident.get("start_time"), datetime) else None
    inc_end = as_utc(incident.get("end_time") or incident.get("resolved_at")) if isinstance(incident.get("end_time") or incident.get("resolved_at"), datetime) else None
    now = datetime.now(timezone.utc)
    window_end = inc_end or now
    window_start = (inc_start - timedelta(hours=24)) if inc_start else (window_end - timedelta(days=7))
    retention = now - timedelta(days=MAX_RANGE_DAYS)
    if window_start < retention:
        window_start = retention
    if window_start >= window_end:
        window_start = window_end - timedelta(days=1)

    events = await _anomalies_for(["latency_ms", "failure_rate"], monitor, window_start, window_end)

    def _dt(v: Any) -> Optional[datetime]:
        try:
            return datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        except Exception:
            return None

    related = []
    for e in events:
        e_start, e_end = _dt(e.first_seen), _dt(e.last_seen)
        if e_start is None or e_end is None:
            continue
        lo = inc_start or window_start
        hi = inc_end or window_end
        if e_start <= hi and e_end >= lo:
            related.append(e)
    corrs = correlate(related, window_minutes=15)
    order = {"INFO": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}
    highest = max((e.severity for e in related), key=lambda s: order.get(s, 0)) if related else None
    recovery = [e for e in related if e.status == "RECOVERED"]
    timeline = [
        {"at": e.first_seen, "event": f"{e.category} ({e.severity}, {e.kind}) first detected: {e.explanation}"}
        for e in sorted(related, key=lambda x: x.first_seen)
    ]
    if inc_end:
        timeline.append({"at": inc_end.isoformat().replace("+00:00", "Z"), "event": "Incident ended (existing incident lifecycle; anomaly state is separate)."})
    quality = "good" if related else "insufficient"
    return IncidentIntelligenceResponse(
        incident_id=str(oid),
        monitor_id=str(monitor_id),
        related_anomaly_count=len(related),
        highest_severity=highest,
        related_anomalies=[e.to_dict() for e in related],
        correlations=[c.to_dict() for c in corrs],
        recovery_evidence=[e.to_dict() for e in recovery],
        timeline=timeline,
        data_quality=quality,
        explanation=(
            "Statistical anomaly context computed independently of the incident lifecycle; "
            "potential correlation only, never a confirmed root cause. Absence of related anomalies "
            "does not invalidate the incident."
        ),
    )


__all__ = ["router"]
