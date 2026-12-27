"""SRE metric calculations: Apdex, error budget, and MTTR.

Pure functions over caller-supplied data. This module never reads the
database and never fabricates history: when measurements are absent it
returns ``None``/``insufficient_data`` rather than inventing uptime.

Retention note (decision D6): raw ``ping_logs`` and ``agent_metrics``
are retained for 30 days (TTL). Monthly SLA and 90-day reporting must
therefore be computed from ``monitor_daily_stats`` daily aggregates
(written by a later phase's aggregation job), not from raw logs that
may already have expired. Helpers below accept daily aggregates
explicitly and label their measurement basis.
"""

from __future__ import annotations

import calendar
import math
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, List, Mapping, Optional, Sequence


def _utc(value: Any) -> Optional[datetime]:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _finite(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


# ---------------------------------------------------------------- Apdex

@dataclass(frozen=True)
class ApdexResult:
    target_ms: float
    total: int
    satisfied: int
    tolerating: int
    frustrated: int
    score: Optional[float]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def calculate_apdex(latencies_ms: Iterable[Any], *, target_ms: float) -> ApdexResult:
    """Apdex score for a latency series.

    Buckets (standard Apdex): satisfied ``<= T``, tolerating
    ``T < x <= 4T``, frustrated ``x > 4T``. Non-finite/missing entries
    are excluded from ``total``. Score ``(S + 0.5*Tolerating)/total``;
    ``None`` for an empty usable series.
    """
    target = _finite(target_ms)
    if target is None or target <= 0:
        raise ValueError("target_ms must be a positive finite number")
    satisfied = tolerating = frustrated = 0
    for raw in latencies_ms or []:
        value = _finite(raw)
        if value is None:
            continue
        if value <= target:
            satisfied += 1
        elif value <= 4 * target:
            tolerating += 1
        else:
            frustrated += 1
    total = satisfied + tolerating + frustrated
    score = ((satisfied + 0.5 * tolerating) / total) if total else None
    return ApdexResult(
        target_ms=target,
        total=total,
        satisfied=satisfied,
        tolerating=tolerating,
        frustrated=frustrated,
        score=round(score, 6) if score is not None else None,
    )


def apdex_from_check_samples(
    samples: Iterable[Any],
    *,
    target_ms: float,
) -> ApdexResult:
    """Apdex from check samples (mappings or ``(latency, is_failure)``).

    A failed check, or a check with no measurable latency, counts as
    frustrated — it was not a satisfied user experience. This keeps
    Apdex honest when timeouts produce no latency value.
    """
    latencies: List[float] = []
    frustrated_extra = 0
    for item in samples or []:
        latency: Any = None
        failed = False
        if isinstance(item, Mapping):
            latency = item.get("latency_ms")
            failed = item.get("is_failure") is True
        elif isinstance(item, (tuple, list)) and len(item) == 2:
            latency, failed_raw = item
            failed = failed_raw is True
        else:
            latency = item
        if failed or _finite(latency) is None:
            frustrated_extra += 1
            # Encode as an unambiguously frustrated bucket.
            latencies.append(float("inf") if False else _frustrated_value(target_ms))
        else:
            latencies.append(float(latency))
    result = calculate_apdex(latencies, target_ms=target_ms)
    # calculate_apdex filtered nothing above (all entries usable), so
    # counts already include the frustrated placeholders.
    _ = frustrated_extra
    return result


def _frustrated_value(target_ms: float) -> float:
    target = _finite(target_ms) or 1.0
    return 4 * target + 1.0


# ----------------------------------------------------------- Error budget

@dataclass(frozen=True)
class ErrorBudgetResult:
    sla_percent: float
    period_start: datetime
    period_end: datetime
    period_seconds: float
    allowed_downtime_seconds: float
    measured_downtime_seconds: Optional[float]
    remaining_seconds: Optional[float]
    remaining_percent_of_budget: Optional[float]
    status: str  # insufficient_data | within_budget | exhausted | exceeded
    downtime_basis: str  # measured | daily_aggregates | estimated | none

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["period_start"] = self.period_start.isoformat().replace("+00:00", "Z")
        data["period_end"] = self.period_end.isoformat().replace("+00:00", "Z")
        return data


def utc_month_bounds(year: int, month: int) -> tuple[datetime, datetime]:
    """Explicit [start, end) UTC calendar-month boundaries."""
    if not 1 <= int(month) <= 12:
        raise ValueError("month must be 1-12")
    start = datetime(int(year), int(month), 1, tzinfo=timezone.utc)
    days = calendar.monthrange(int(year), int(month))[1]
    return start, start + timedelta(days=days)


def calculate_error_budget(
    *,
    sla_percent: float = 99.9,
    measured_downtime_seconds: Optional[float] = None,
    period_start: Optional[datetime] = None,
    period_end: Optional[datetime] = None,
    year: Optional[int] = None,
    month: Optional[int] = None,
    now: Optional[datetime] = None,
    downtime_basis: str = "measured",
) -> ErrorBudgetResult:
    """Remaining error budget for a UTC calendar month (default SLA 99.9%).

    Allowed downtime = period_seconds * (1 - SLA/100). Passing
    ``year``/``month`` (or ``now``) selects that UTC calendar month;
    explicit ``period_start``/``period_end`` override and must be a
    positive interval. ``measured_downtime_seconds=None`` means "no
    measurement supplied" and yields ``insufficient_data`` — the
    function never assumes zero downtime from absent data.
    """
    sla = _finite(sla_percent)
    if sla is None or not (0 < sla < 100):
        raise ValueError("sla_percent must be between 0 and 100 exclusive")
    start = _utc(period_start)
    end = _utc(period_end)
    if start is None or end is None:
        reference = _utc(now) or datetime.now(timezone.utc)
        y = int(year) if year is not None else reference.year
        m = int(month) if month is not None else reference.month
        start, end = utc_month_bounds(y, m)
    if end <= start:  # type: ignore[operator]
        raise ValueError("period_end must be after period_start")
    period_seconds = (end - start).total_seconds()  # type: ignore[operator]
    allowed = period_seconds * (1.0 - sla / 100.0)

    measured = _finite(measured_downtime_seconds)
    if measured_downtime_seconds is not None and (measured is None or measured < 0):
        raise ValueError("measured_downtime_seconds must be a finite non-negative number")
    if measured is None:
        return ErrorBudgetResult(
            sla_percent=sla,
            period_start=start,  # type: ignore[arg-type]
            period_end=end,  # type: ignore[arg-type]
            period_seconds=period_seconds,
            allowed_downtime_seconds=allowed,
            measured_downtime_seconds=None,
            remaining_seconds=None,
            remaining_percent_of_budget=None,
            status="insufficient_data",
            downtime_basis="none",
        )
    remaining = allowed - measured
    status = "within_budget" if remaining > 0 else ("exhausted" if remaining == 0 else "exceeded")
    return ErrorBudgetResult(
        sla_percent=sla,
        period_start=start,  # type: ignore[arg-type]
        period_end=end,  # type: ignore[arg-type]
        period_seconds=period_seconds,
        allowed_downtime_seconds=allowed,
        measured_downtime_seconds=measured,
        remaining_seconds=remaining,
        remaining_percent_of_budget=round((remaining / allowed * 100.0), 6) if allowed else None,
        status=status,
        downtime_basis=downtime_basis,
    )


def downtime_from_daily_stats(
    daily_stats: Iterable[Mapping[str, Any]],
    *,
    period_start: datetime,
    period_end: datetime,
) -> Optional[float]:
    """Sum ``downtime_seconds`` over in-period daily aggregates.

    Returns ``None`` when no in-period aggregate rows are supplied, so
    callers can distinguish "measured zero" from "no data". Rows are
    expected to carry a ``date`` (datetime) and ``downtime_seconds`` —
    the ``monitor_daily_stats`` schema defined in Prompt 1.
    """
    start = _utc(period_start)
    end = _utc(period_end)
    if start is None or end is None or end <= start:
        raise ValueError("period_end must be after period_start")
    total: Optional[float] = None
    for row in daily_stats or []:
        if not isinstance(row, Mapping):
            continue
        day = _utc(row.get("date"))
        downtime = _finite(row.get("downtime_seconds"))
        if day is None or downtime is None or downtime < 0:
            continue
        if start <= day < end:
            total = downtime if total is None else total + downtime
    return total


def error_budget_from_daily_stats(
    daily_stats: Iterable[Mapping[str, Any]],
    *,
    sla_percent: float = 99.9,
    period_start: Optional[datetime] = None,
    period_end: Optional[datetime] = None,
    year: Optional[int] = None,
    month: Optional[int] = None,
    now: Optional[datetime] = None,
) -> ErrorBudgetResult:
    """Error budget whose downtime comes from daily aggregates (D6)."""
    start = _utc(period_start)
    end = _utc(period_end)
    if start is None or end is None:
        reference = _utc(now) or datetime.now(timezone.utc)
        y = int(year) if year is not None else reference.year
        m = int(month) if month is not None else reference.month
        start, end = utc_month_bounds(y, m)
    rows = list(daily_stats or [])
    measured = downtime_from_daily_stats(rows, period_start=start, period_end=end)  # type: ignore[arg-type]
    return calculate_error_budget(
        sla_percent=sla_percent,
        measured_downtime_seconds=measured,
        period_start=start,
        period_end=end,
        downtime_basis="daily_aggregates" if measured is not None else "none",
    )


# ------------------------------------------------------------------- MTTR

@dataclass(frozen=True)
class MttrResult:
    count: int
    mean_seconds: Optional[float]
    window_start: Optional[datetime]
    window_end: Optional[datetime]

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["window_start"] = self.window_start.isoformat().replace("+00:00", "Z") if self.window_start else None
        data["window_end"] = self.window_end.isoformat().replace("+00:00", "Z") if self.window_end else None
        return data


def calculate_mttr(
    incidents: Iterable[Any],
    *,
    window_start: Optional[datetime] = None,
    window_end: Optional[datetime] = None,
) -> MttrResult:
    """Mean time to recovery over resolved incidents in a window.

    Uses each incident's persisted ``downtime_seconds`` (failure-streak
    start to recovery check — this includes threshold-crossing time;
    see ``docs/ARCHITECTURE.md``). Open/unresolved incidents and rows
    without a usable duration are excluded. ``window_start``/
    ``window_end`` filter on ``resolved_at`` when present. Empty input
    yields ``count=0, mean_seconds=None`` — never a fabricated zero.
    Plain numeric inputs are treated as downtime values directly.
    """
    start = _utc(window_start)
    end = _utc(window_end)
    durations: List[float] = []
    for item in incidents or []:
        duration: Any = None
        resolved_at: Any = None
        if isinstance(item, Mapping):
            if str(item.get("status", "RESOLVED")).upper() != "RESOLVED" and item.get("resolved_at") is None and item.get("downtime_seconds") is None:
                continue
            if item.get("status") not in (None, "RESOLVED"):
                continue
            duration = item.get("downtime_seconds")
            resolved_at = _utc(item.get("resolved_at") or item.get("end_time"))
        elif isinstance(item, (int, float)) and not isinstance(item, bool):
            duration = item
        else:
            duration = getattr(item, "downtime_seconds", None)
            resolved_at = _utc(getattr(item, "resolved_at", None) or getattr(item, "end_time", None))
        value = _finite(duration)
        if value is None or value < 0:
            continue
        if resolved_at is not None:
            if start is not None and resolved_at < start:
                continue
            if end is not None and resolved_at >= end:
                continue
        durations.append(value)
    mean = (sum(durations) / len(durations)) if durations else None
    return MttrResult(
        count=len(durations),
        mean_seconds=round(mean, 6) if mean is not None else None,
        window_start=start,
        window_end=end,
    )


__all__ = [
    "ApdexResult",
    "ErrorBudgetResult",
    "MttrResult",
    "apdex_from_check_samples",
    "calculate_apdex",
    "calculate_error_budget",
    "calculate_mttr",
    "downtime_from_daily_stats",
    "error_budget_from_daily_stats",
    "utc_month_bounds",
]
