"""Prompt 4 intelligence read APIs.

Owner-scoped, read-only endpoints reusing the existing Prompt 1/2
foundations — no new aggregation, prediction, or SRE algorithms:

- Daily analytics + monthly SLA/Apdex/MTTR from ``monitor_daily_stats``
  (written by ``aggregation_service``) via ``sre_metrics``.
- Agent telemetry history/latest from ``agent_metrics`` (``agent.py``
  ingestion schema).
- Predictive insights via ``predictor.analyze_metric`` (pure library).
- Historical security audit from audit fields already persisted on
  ``ping_logs`` by ``check_service`` (no extra network requests).

Missing-data semantics are explicit everywhere: absent aggregates are
returned as missing days / ``insufficient_data``, never as 100% uptime,
and estimated downtime is labelled as such.
"""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from pymongo.errors import PyMongoError

from backend.api_utils import ApiModel, as_utc, parse_object_id
from backend.auth import AuthenticatedUser, get_current_user
from backend.database import get_collection
from backend.errors import ApiError
from backend.predictor import DEFAULT_MIN_SAMPLES, analyze_metric
from backend.sre_metrics import (
    apdex_from_check_samples,
    calculate_mttr,
    error_budget_from_daily_stats,
    utc_month_bounds,
)

router = APIRouter(tags=["intelligence"])

# Documented defaults (no per-monitor configuration exists for these):
# SLA target mirrors sre_metrics.calculate_error_budget's default.
DEFAULT_SLA_PERCENT = 99.9
# Apdex "satisfied" threshold when the caller does not supply one.
DEFAULT_APDEX_TARGET_MS = 500.0
# Predictive thresholds: resource metrics mirror predictor.analyze_resource
# (90%); latency has no configured threshold, so 1000 ms is the documented
# default and may be overridden per-request within validated bounds.
DEFAULT_RESOURCE_THRESHOLD_PERCENT = 90.0
DEFAULT_LATENCY_THRESHOLD_MS = 1000.0
PREDICTION_REQUIRED_SAMPLES = DEFAULT_MIN_SAMPLES  # 10
PREDICTION_WINDOW_DAYS = 7
PREDICTION_MAX_SAMPLES = 1000
# Agent cadence is ~30s (agent.py); older than this is reported stale.
AGENT_STALE_SECONDS = 300
AGENT_METRICS_MAX_RANGE_DAYS = 30
SECURITY_HISTORY_RETENTION_DAYS = 30


def _database_unavailable() -> ApiError:
    return ApiError(503, "database_unavailable", "Database is unavailable.")


def _not_found() -> ApiError:
    return ApiError(404, "not_found", "Monitor not found.")


def _validation() -> ApiError:
    return ApiError(422, "validation_failed", "Request validation failed.")


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _int_or_none(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int):
        # Stored counts are ints; tolerate integral floats defensively.
        f = _num(value)
        return int(f) if f is not None and f == int(f) else None
    return value


async def _owned_monitor(monitor_id: str, user_id: Any) -> dict[str, Any]:
    oid = parse_object_id(monitor_id)
    try:
        document = await get_collection("monitors").find_one(
            {"_id": oid, "user_id": user_id}
        )
    except PyMongoError:
        raise _database_unavailable() from None
    if document is None:
        raise _not_found()
    return document


def _day_start(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)


# ---------------------------------------------------------------- daily

DailyQuality = Literal["complete", "partial", "insufficient", "missing"]


class DailyAnalyticsItem(BaseModel):
    date: str
    is_missing: bool
    total_checks: Optional[int] = None
    successful_checks: Optional[int] = None
    failed_checks: Optional[int] = None
    uptime_percentage: Optional[float] = None
    avg_latency_ms: Optional[float] = None
    min_latency_ms: Optional[float] = None
    max_latency_ms: Optional[float] = None
    downtime_seconds: Optional[float] = None
    downtime_is_estimated: bool = False
    uptime_seconds: Optional[float] = None
    data_quality: DailyQuality
    coverage_ratio: Optional[float] = None
    coverage_percentage: Optional[float] = None


class DailyAnalyticsResponse(BaseModel):
    monitor_id: str
    days: int
    start_date: str
    end_date: str
    items: list[DailyAnalyticsItem]
    days_with_data: int
    days_total: int
    data_completeness_ratio: float
    total_checks: Optional[int]
    failed_checks: Optional[int]
    overall_uptime_percentage: Optional[float]
    downtime_seconds_total: Optional[float]
    downtime_is_estimated: bool
    basis: str = "monitor_daily_stats aggregates; missing days are explicit and never treated as 100% uptime"


@router.get(
    "/api/monitors/{monitor_id}/daily-analytics",
    response_model=DailyAnalyticsResponse,
)
async def monitor_daily_analytics(
    monitor_id: str,
    days: int = Query(default=30, ge=1, le=90),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> DailyAnalyticsResponse:
    if days not in (7, 30, 90):
        raise _validation()
    monitor = await _owned_monitor(monitor_id, current_user.id)
    today = datetime.now(timezone.utc).date()
    start_d = today - timedelta(days=days - 1)
    start_dt = _day_start(start_d)
    try:
        rows = (
            await get_collection("monitor_daily_stats")
            .find(
                {
                    "monitor_id": monitor["_id"],
                    "date": {"$gte": start_dt, "$lt": start_dt + timedelta(days=days)},
                }
            )
            .sort([("date", 1)])
            .to_list(length=days)
        )
    except PyMongoError:
        raise _database_unavailable() from None

    by_date: dict[date, dict[str, Any]] = {}
    for row in rows or []:
        d = as_utc(row.get("date"))
        if d is not None:
            by_date[d.date()] = row

    items: list[DailyAnalyticsItem] = []
    total_checks = 0
    failed_checks = 0
    downtime_total: Optional[float] = None
    any_estimated = False
    for offset in range(days):
        d = start_d + timedelta(days=offset)
        row = by_date.get(d)
        if row is None:
            items.append(DailyAnalyticsItem(date=d.isoformat(), is_missing=True, data_quality="missing"))
            continue
        quality_raw = row.get("data_quality")
        quality: DailyQuality = quality_raw if quality_raw in ("complete", "partial", "insufficient") else "partial"  # type: ignore[assignment]
        coverage = _num(row.get("coverage_ratio"))
        tc = _int_or_none(row.get("total_checks"))
        fc = _int_or_none(row.get("failed_checks"))
        downtime = _num(row.get("downtime_seconds"))
        estimated = row.get("downtime_is_estimated") is True or quality != "complete"
        any_estimated = any_estimated or estimated
        if tc is not None:
            total_checks += tc
        if fc is not None:
            failed_checks += fc
        if downtime is not None:
            downtime_total = downtime if downtime_total is None else downtime_total + downtime
        items.append(
            DailyAnalyticsItem(
                date=d.isoformat(),
                is_missing=False,
                total_checks=tc,
                successful_checks=_int_or_none(row.get("successful_checks")),
                failed_checks=fc,
                uptime_percentage=_num(row.get("uptime_percentage")),
                avg_latency_ms=_num(row.get("avg_latency_ms")),
                min_latency_ms=_num(row.get("min_latency_ms")),
                max_latency_ms=_num(row.get("max_latency_ms")),
                downtime_seconds=downtime,
                downtime_is_estimated=estimated,
                uptime_seconds=_num(row.get("uptime_seconds")),
                data_quality=quality,
                coverage_ratio=coverage,
                coverage_percentage=(coverage * 100.0) if coverage is not None else None,
            )
        )

    days_with_data = len(by_date)
    overall = ((total_checks - failed_checks) / total_checks * 100.0) if total_checks else None
    return DailyAnalyticsResponse(
        monitor_id=str(monitor["_id"]),
        days=days,
        start_date=start_d.isoformat(),
        end_date=today.isoformat(),
        items=items,
        days_with_data=days_with_data,
        days_total=days,
        data_completeness_ratio=(days_with_data / days) if days else 0.0,
        total_checks=total_checks if days_with_data else None,
        failed_checks=failed_checks if days_with_data else None,
        overall_uptime_percentage=overall,
        downtime_seconds_total=downtime_total,
        downtime_is_estimated=any_estimated,
    )


# ------------------------------------------------------------------- SLA

class ApdexInfo(BaseModel):
    target_ms: float
    total: int
    satisfied: int
    tolerating: int
    frustrated: int
    score: Optional[float]
    basis: str


class MttrInfo(BaseModel):
    count: int
    mean_seconds: Optional[float]


class SlaResponse(BaseModel):
    monitor_id: str
    year: int
    month: int
    period_start: str
    period_end: str
    sla_target_percent: float
    sla_target_source: str
    status: str  # insufficient_data | within_budget | exhausted | exceeded
    observed_uptime_percentage: Optional[float]
    observed_total_checks: Optional[int]
    observed_failed_checks: Optional[int]
    days_in_period: int
    days_with_data: int
    data_completeness_ratio: float
    downtime_seconds_estimate: Optional[float]
    downtime_is_estimated: bool
    downtime_basis: str
    error_budget_allowed_seconds: float
    error_budget_consumed_seconds: Optional[float]
    error_budget_remaining_seconds: Optional[float]
    error_budget_remaining_percent: Optional[float]
    error_budget_status: str
    apdex: ApdexInfo
    mttr: MttrInfo
    basis: str


@router.get("/api/monitors/{monitor_id}/sla", response_model=SlaResponse)
async def monitor_sla(
    monitor_id: str,
    year: Optional[int] = Query(default=None, ge=2000, le=2100),
    month: Optional[int] = Query(default=None, ge=1, le=12),
    apdex_target_ms: float = Query(default=DEFAULT_APDEX_TARGET_MS, gt=0, le=60_000),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> SlaResponse:
    if (year is None) != (month is None):
        raise _validation()
    monitor = await _owned_monitor(monitor_id, current_user.id)
    now = datetime.now(timezone.utc)
    y = year if year is not None else now.year
    m = month if month is not None else now.month
    start, end = utc_month_bounds(y, m)
    days_in_period = (end - start).days

    try:
        rows = (
            await get_collection("monitor_daily_stats")
            .find({"monitor_id": monitor["_id"], "date": {"$gte": start, "$lt": end}})
            .sort([("date", 1)])
            .to_list(length=31)
        )
    except PyMongoError:
        raise _database_unavailable() from None
    rows = rows or []
    budget = error_budget_from_daily_stats(rows, sla_percent=DEFAULT_SLA_PERCENT, period_start=start, period_end=end)

    total = 0
    failed = 0
    any_estimated = False
    for row in rows:
        tc = _int_or_none(row.get("total_checks"))
        fc = _int_or_none(row.get("failed_checks"))
        if tc is not None:
            total += tc
        if fc is not None:
            failed += fc
        if row.get("downtime_is_estimated") is True or row.get("data_quality") != "complete":
            any_estimated = True
    days_with_data = len(rows)
    observed = ((total - failed) / total * 100.0) if total else None

    # Apdex from raw ping_logs in-period (bounded; TTL may make older
    # months unavailable — reported honestly as total=0/score=None).
    try:
        cursor = get_collection("ping_logs").find(
            {"monitor_id": monitor["_id"], "checked_at": {"$gte": start, "$lt": end}},
            {"latency_ms": 1, "is_failure": 1},
        ).sort([("checked_at", -1), ("_id", -1)]).limit(5000)
        samples = [d async for d in cursor]
    except PyMongoError:
        raise _database_unavailable() from None
    apdex = apdex_from_check_samples(samples, target_ms=float(apdex_target_ms))

    # MTTR from resolved incidents in-period only.
    try:
        incident_rows = (
            await get_collection("incidents")
            .find(
                {
                    "monitor_id": monitor["_id"],
                    "user_id": current_user.id,
                    "status": "RESOLVED",
                    "resolved_at": {"$gte": start, "$lt": end},
                },
                {"status": 1, "downtime_seconds": 1, "resolved_at": 1, "end_time": 1},
            )
            .to_list(length=1000)
        )
    except PyMongoError:
        raise _database_unavailable() from None
    mttr = calculate_mttr(incident_rows or [], window_start=start, window_end=end)

    insufficient = days_with_data == 0
    return SlaResponse(
        monitor_id=str(monitor["_id"]),
        year=y,
        month=m,
        period_start=start.date().isoformat(),
        period_end=end.date().isoformat(),
        sla_target_percent=DEFAULT_SLA_PERCENT,
        sla_target_source="documented default 99.9% (sre_metrics default; no per-monitor SLA target is configured)",
        status="insufficient_data" if insufficient else budget.status,
        observed_uptime_percentage=observed,
        observed_total_checks=total if days_with_data else None,
        observed_failed_checks=failed if days_with_data else None,
        days_in_period=days_in_period,
        days_with_data=days_with_data,
        data_completeness_ratio=(days_with_data / days_in_period) if days_in_period else 0.0,
        downtime_seconds_estimate=budget.measured_downtime_seconds,
        downtime_is_estimated=any_estimated,
        downtime_basis=budget.downtime_basis,
        error_budget_allowed_seconds=budget.allowed_downtime_seconds,
        error_budget_consumed_seconds=budget.measured_downtime_seconds,
        error_budget_remaining_seconds=budget.remaining_seconds,
        error_budget_remaining_percent=budget.remaining_percent_of_budget,
        error_budget_status=budget.status,
        apdex=ApdexInfo(
            **apdex.to_dict(),
            basis=f"ping_logs in period (newest 5000 sampled); raw logs expire after 30 days, older months may be unavailable; threshold {apdex_target_ms} ms documented default",
        ),
        mttr=MttrInfo(count=mttr.count, mean_seconds=mttr.mean_seconds),
        basis="observed uptime weighted from daily aggregates; downtime is an estimate from daily aggregates, not exact measured downtime; missing days are never treated as uptime",
    )


# ------------------------------------------------------------- prediction

PredictionMetric = Literal["latency_ms", "cpu_percent", "ram_percent", "disk_percent"]


class PredictionResponse(BaseModel):
    monitor_id: str
    metric: str
    threshold: float
    threshold_unit: str
    threshold_source: str
    status: str
    trend_direction: str  # increasing | decreasing | stable | insufficient_data
    current_value: Optional[float]
    mean: Optional[float]
    standard_deviation: Optional[float]
    z_score: float
    velocity_per_minute: Optional[float]
    consecutive_trend: int
    estimated_minutes_to_threshold: Optional[float]
    eta_status: str  # available | unavailable
    eta_reason: str
    confidence: float
    confidence_type: str = "heuristic_not_calibrated_probability"
    sample_count: int
    required_samples: int
    data_sufficiency: str  # sufficient | insufficient_data
    window_start: Optional[str]
    window_end: Optional[str]
    explanation: list[str]
    disclaimer: str = "Predictive monitoring estimate only — not a guaranteed failure prediction. Confidence is a heuristic, not a calibrated probability."


@router.get("/api/monitors/{monitor_id}/prediction", response_model=PredictionResponse)
async def monitor_prediction(
    monitor_id: str,
    metric: PredictionMetric = Query(default="latency_ms"),
    threshold: Optional[float] = Query(default=None),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> PredictionResponse:
    monitor = await _owned_monitor(monitor_id, current_user.id)
    if threshold is not None:
        if not math.isfinite(threshold):
            raise _validation()
        if metric == "latency_ms":
            if not (0 < threshold <= 600_000):
                raise _validation()
        elif not (0 < threshold <= 100):
            raise _validation()
    if metric == "latency_ms":
        thr = float(threshold) if threshold is not None else DEFAULT_LATENCY_THRESHOLD_MS
        thr_source = "request-supplied" if threshold is not None else "documented default 1000 ms (no threshold is configured in the system)"
        unit = "ms"
    else:
        thr = float(threshold) if threshold is not None else DEFAULT_RESOURCE_THRESHOLD_PERCENT
        thr_source = (
            "request-supplied"
            if threshold is not None
            else "documented default 90% (predictor.analyze_resource default)"
        )
        unit = "percent"

    end = datetime.now(timezone.utc)
    start = end - timedelta(days=PREDICTION_WINDOW_DAYS)
    samples: list[dict[str, Any]] = []
    try:
        if metric == "latency_ms":
            cursor = (
                get_collection("ping_logs")
                .find(
                    {
                        "monitor_id": monitor["_id"],
                        "checked_at": {"$gte": start, "$lt": end},
                        "latency_ms": {"$ne": None},
                    },
                    {"checked_at": 1, "latency_ms": 1},
                )
                .sort([("checked_at", -1), ("_id", -1)])
                .limit(PREDICTION_MAX_SAMPLES)
            )
            fetched = [d async for d in cursor]
            fetched.reverse()
            samples = [
                {"checked_at": d.get("checked_at"), "latency_ms": d.get("latency_ms")}
                for d in fetched
                if _num(d.get("latency_ms")) is not None and isinstance(d.get("checked_at"), datetime)
            ]
        else:
            cursor = (
                get_collection("agent_metrics")
                .find(
                    {"monitor_id": monitor["_id"], "recorded_at": {"$gte": start, "$lt": end}},
                    {"recorded_at": 1, metric: 1},
                )
                .sort([("recorded_at", -1), ("_id", -1)])
                .limit(PREDICTION_MAX_SAMPLES)
            )
            fetched = [d async for d in cursor]
            fetched.reverse()
            samples = [
                {"recorded_at": d.get("recorded_at"), metric: d.get(metric)}
                for d in fetched
                if _num(d.get(metric)) is not None and isinstance(d.get("recorded_at"), datetime)
            ]
    except PyMongoError:
        raise _database_unavailable() from None

    result = analyze_metric(metric, samples, threshold=thr, min_samples=PREDICTION_REQUIRED_SAMPLES)
    count = len(samples)
    if result.status == "insufficient_data":
        trend = "insufficient_data"
        eta_status, eta_reason = "unavailable", "insufficient_data: fewer than 10 usable samples"
    else:
        vel = result.velocity_per_minute
        if vel is None:
            trend = "stable"
        elif vel > 0:
            trend = "increasing"
        elif vel < 0:
            trend = "decreasing"
        else:
            trend = "stable"
        if result.estimated_minutes_to_threshold is not None:
            eta_status, eta_reason = "available", "linear extrapolation at current endpoint velocity, if sustained"
        elif (result.current_value or 0) >= thr:
            eta_status, eta_reason = "available", "current value already at or above threshold"
        elif vel is None or vel == 0:
            eta_status, eta_reason = "unavailable", "zero or unavailable velocity: metric is not currently moving toward the threshold"
        elif vel < 0:
            eta_status, eta_reason = "unavailable", "negative velocity: metric is moving away from the threshold"
        else:
            eta_status, eta_reason = "unavailable", "threshold cannot be reached at current velocity"

    w_start = samples[0].get("checked_at") or samples[0].get("recorded_at") if samples else None
    w_end = samples[-1].get("checked_at") or samples[-1].get("recorded_at") if samples else None
    def _iso(v: Any) -> Optional[str]:
        v = as_utc(v) if isinstance(v, datetime) else None
        return v.isoformat().replace("+00:00", "Z") if v else None

    return PredictionResponse(
        monitor_id=str(monitor["_id"]),
        metric=metric,
        threshold=thr,
        threshold_unit=unit,
        threshold_source=thr_source,
        status=result.status,
        trend_direction=trend,
        current_value=result.current_value,
        mean=result.mean,
        standard_deviation=result.standard_deviation,
        z_score=result.z_score,
        velocity_per_minute=result.velocity_per_minute,
        consecutive_trend=result.consecutive_trend,
        estimated_minutes_to_threshold=result.estimated_minutes_to_threshold,
        eta_status=eta_status,
        eta_reason=eta_reason,
        confidence=result.confidence,
        sample_count=count,
        required_samples=PREDICTION_REQUIRED_SAMPLES,
        data_sufficiency="sufficient" if result.status != "insufficient_data" else "insufficient_data",
        window_start=_iso(w_start),
        window_end=_iso(w_end),
        explanation=list(result.reasons),
    )


# --------------------------------------------------------- security history

def _header_status(value: Any) -> str:
    if value is True:
        return "present"
    if value is False:
        return "not_present"
    return "not_captured"


class SecurityHistoryItem(ApiModel):
    checked_at: datetime
    ssl_days_remaining: Optional[float] = None
    certificate_expiry: Optional[datetime] = None
    certificate_status: str  # captured | not_captured | not_applicable
    security_grade: Optional[str] = None
    hsts_status: str
    csp_status: str
    x_frame_options_status: str
    audit_status: str  # captured | not_captured


class SecurityHistoryResponse(ApiModel):
    monitor_id: str
    items: list[SecurityHistoryItem]
    limit: int
    offset: int
    total: int
    has_more: bool
    ordering: str = "checked_at ascending (chronological)"


@router.get(
    "/api/monitors/{monitor_id}/security-history",
    response_model=SecurityHistoryResponse,
)
async def monitor_security_history(
    monitor_id: str,
    from_time: Optional[datetime] = Query(default=None, alias="from"),
    to_time: Optional[datetime] = Query(default=None, alias="to"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    # AUD-008: explicit ordering contract. Default remains ascending for
    # backward compatibility with existing pagination clients; consumers
    # that need the newest records in a bounded window (the Security
    # History UI) request sort=desc, and the limit then applies to the
    # newest matching records because sorting happens in the database
    # query before skip/limit. `ordering` in the response always
    # describes the direction actually used.
    sort: Literal["asc", "desc"] = Query(default="asc"),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> SecurityHistoryResponse:
    monitor = await _owned_monitor(monitor_id, current_user.id)
    norm_from = as_utc(from_time)
    norm_to = as_utc(to_time)
    if norm_from is not None and norm_to is not None and norm_to <= norm_from:
        raise _validation()
    retention_cutoff = datetime.now(timezone.utc) - timedelta(days=SECURITY_HISTORY_RETENTION_DAYS)
    lower = norm_from or retention_cutoff
    if lower < retention_cutoff:
        lower = retention_cutoff
    range_q: dict[str, Any] = {"$gte": lower}
    if norm_to is not None:
        range_q["$lt"] = norm_to
    query = {"monitor_id": monitor["_id"], "checked_at": range_q}
    projection = {
        "checked_at": 1,
        "ssl_days_remaining": 1,
        "certificate_expiry": 1,
        "security_grade": 1,
        "hsts_present": 1,
        "x_frame_options_present": 1,
        "csp_present": 1,
    }
    pings = get_collection("ping_logs")
    # Deterministic secondary key (_id, same direction) so equal
    # checked_at timestamps have a stable order across pages.
    direction = -1 if sort == "desc" else 1
    try:
        total = await pings.count_documents(query)
        documents = (
            await pings.find(query, projection)
            .sort([("checked_at", direction), ("_id", direction)])
            .skip(offset)
            .limit(limit)
            .to_list(length=limit)
        )
    except PyMongoError:
        raise _database_unavailable() from None

    is_https = str(monitor.get("url", "")).lower().startswith("https://")
    items: list[SecurityHistoryItem] = []
    for doc in documents or []:
        days = _num(doc.get("ssl_days_remaining"))
        expiry = doc.get("certificate_expiry") if isinstance(doc.get("certificate_expiry"), datetime) else None
        grade = doc.get("security_grade") if doc.get("security_grade") in {"A+", "A", "B", "C", "D"} else None
        captured_any = (
            days is not None or expiry is not None or grade is not None
            or isinstance(doc.get("hsts_present"), bool)
            or isinstance(doc.get("csp_present"), bool)
            or isinstance(doc.get("x_frame_options_present"), bool)
        )
        if days is not None or expiry is not None:
            cert_status = "captured"
        elif not is_https:
            cert_status = "not_applicable"
        else:
            cert_status = "not_captured"
        items.append(
            SecurityHistoryItem(
                checked_at=doc["checked_at"],
                ssl_days_remaining=days,
                certificate_expiry=expiry,
                certificate_status=cert_status,
                security_grade=grade,
                hsts_status=_header_status(doc.get("hsts_present")),
                csp_status=_header_status(doc.get("csp_present")),
                x_frame_options_status=_header_status(doc.get("x_frame_options_present")),
                audit_status="captured" if captured_any else "not_captured",
            )
        )
    return SecurityHistoryResponse(
        monitor_id=str(monitor["_id"]),
        items=items,
        limit=limit,
        offset=offset,
        total=total,
        has_more=offset + len(items) < total,
        ordering=(
            "checked_at descending (newest first)"
            if sort == "desc"
            else "checked_at ascending (chronological)"
        ),
    )


# --------------------------------------------------------- agent telemetry

class AgentMetricsItem(ApiModel):
    recorded_at: datetime
    cpu_percent: Optional[float] = None
    ram_percent: Optional[float] = None
    disk_percent: Optional[float] = None
    net_connections: Optional[int] = None


class AgentMetricsResponse(ApiModel):
    monitor_id: str
    items: list[AgentMetricsItem]
    limit: int
    offset: int
    total: int
    has_more: bool
    ordering: str = "recorded_at descending (newest first)"


def _agent_item(doc: dict[str, Any]) -> AgentMetricsItem:
    return AgentMetricsItem(
        recorded_at=doc["recorded_at"],
        cpu_percent=_num(doc.get("cpu_percent")),
        ram_percent=_num(doc.get("ram_percent")),
        disk_percent=_num(doc.get("disk_percent")),
        net_connections=_int_or_none(doc.get("net_connections")),
    )


@router.get("/api/monitors/{monitor_id}/agent/metrics", response_model=AgentMetricsResponse)
async def monitor_agent_metrics(
    monitor_id: str,
    from_time: Optional[datetime] = Query(default=None, alias="from"),
    to_time: Optional[datetime] = Query(default=None, alias="to"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> AgentMetricsResponse:
    monitor = await _owned_monitor(monitor_id, current_user.id)
    now = datetime.now(timezone.utc)
    norm_to = as_utc(to_time) or now
    norm_from = as_utc(from_time) or (norm_to - timedelta(hours=24))
    if norm_to <= norm_from:
        raise _validation()
    if norm_to - norm_from > timedelta(days=AGENT_METRICS_MAX_RANGE_DAYS):
        raise _validation()
    if norm_from < now - timedelta(days=AGENT_METRICS_MAX_RANGE_DAYS):
        norm_from = now - timedelta(days=AGENT_METRICS_MAX_RANGE_DAYS)
    query = {
        "monitor_id": monitor["_id"],
        "recorded_at": {"$gte": norm_from, "$lt": norm_to},
    }
    projection = {
        "recorded_at": 1,
        "cpu_percent": 1,
        "ram_percent": 1,
        "disk_percent": 1,
        "net_connections": 1,
    }
    coll = get_collection("agent_metrics")
    try:
        total = await coll.count_documents(query)
        documents = (
            await coll.find(query, projection)
            .sort([("recorded_at", -1), ("_id", -1)])
            .skip(offset)
            .limit(limit)
            .to_list(length=limit)
        )
    except PyMongoError:
        raise _database_unavailable() from None
    items = [_agent_item(d) for d in (documents or []) if isinstance(d.get("recorded_at"), datetime)]
    return AgentMetricsResponse(
        monitor_id=str(monitor["_id"]),
        items=items,
        limit=limit,
        offset=offset,
        total=total,
        has_more=offset + len(items) < total,
    )


class AgentLatestResponse(ApiModel):
    monitor_id: str
    agent_configured: bool
    agent_revoked: bool
    status: str  # ok | stale | no_data | not_configured | revoked
    latest: Optional[AgentMetricsItem] = None
    sample_age_seconds: Optional[float] = None
    stale_after_seconds: int = AGENT_STALE_SECONDS


@router.get("/api/monitors/{monitor_id}/agent/latest", response_model=AgentLatestResponse)
async def monitor_agent_latest(
    monitor_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> AgentLatestResponse:
    monitor = await _owned_monitor(monitor_id, current_user.id)
    configured = isinstance(monitor.get("agent_key_hash"), str) and bool(monitor.get("agent_key_hash"))
    revoked = (not configured) and monitor.get("agent_key_revoked_at") is not None
    if not configured:
        return AgentLatestResponse(
            monitor_id=str(monitor["_id"]),
            agent_configured=False,
            agent_revoked=bool(revoked),
            status="revoked" if revoked else "not_configured",
        )
    try:
        documents = (
            await get_collection("agent_metrics")
            .find(
                {"monitor_id": monitor["_id"]},
                {"recorded_at": 1, "cpu_percent": 1, "ram_percent": 1, "disk_percent": 1, "net_connections": 1},
            )
            .sort([("recorded_at", -1), ("_id", -1)])
            .limit(1)
            .to_list(length=1)
        )
    except PyMongoError:
        raise _database_unavailable() from None
    if not documents:
        return AgentLatestResponse(
            monitor_id=str(monitor["_id"]), agent_configured=True, agent_revoked=False, status="no_data"
        )
    doc = documents[0]
    if not isinstance(doc.get("recorded_at"), datetime):
        return AgentLatestResponse(
            monitor_id=str(monitor["_id"]), agent_configured=True, agent_revoked=False, status="no_data"
        )
    recorded = as_utc(doc["recorded_at"]) or doc["recorded_at"]
    age = max(0.0, (datetime.now(timezone.utc) - recorded).total_seconds())
    return AgentLatestResponse(
        monitor_id=str(monitor["_id"]),
        agent_configured=True,
        agent_revoked=False,
        status="stale" if age > AGENT_STALE_SECONDS else "ok",
        latest=_agent_item(doc),
        sample_age_seconds=age,
    )


__all__ = ["router"]
