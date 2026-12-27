"""Adaptive baseline engine (Prompt 5, Phase 1).

Pure, I/O-free statistics over caller-supplied historical samples.
Reuses the predictor's population statistics where appropriate and
adds robust (median/MAD) estimators so a single extreme observation
cannot immediately distort the learned "normal" behaviour:

- Samples are filtered to finite numbers (bools excluded).
- Mean/SD are computed on *winsorized* values: observations beyond
  ``median ± 5 * 1.4826 * MAD`` are clipped to that bound before the
  mean/SD calculation, and counted in ``outliers_clipped``. The
  median itself is inherently outlier-resistant.
- Percentiles use linear interpolation; p90 requires >= 10 samples
  and p95 >= 20 samples, otherwise they are ``None`` (never invented
  from a handful of points).

Baseline status (documented, deterministic):
- ``insufficient_data``: fewer than ``MIN_SAMPLES`` (10) usable samples.
- ``learning``: 10–29 samples, or coverage unknown/below ready bar.
- ``ready``: >= 30 samples and (coverage unknown or >= 0.5).
- ``degraded``: >= 10 samples but coverage < 0.5, or the coefficient
  of variation of the winsorized series exceeds 2.0 (the "normal"
  band is too wide to be trustworthy).

Adaptation is by construction: callers recompute over a bounded
recent window, so new valid observations continuously enter the
baseline while winsorization prevents single spikes from dragging it.
No seasonal/weekly pattern is claimed.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, List, Mapping, Optional, Sequence, Tuple

from backend.predictor import calculate_mean, calculate_standard_deviation

MIN_SAMPLES = 10
READY_SAMPLES = 30
WINSORIZE_MAD_MULTIPLE = 5.0
DEGRADED_COVERAGE_RATIO = 0.5
DEGRADED_CV = 2.0

STATUS_INSUFFICIENT = "insufficient_data"
STATUS_LEARNING = "learning"
STATUS_READY = "ready"
STATUS_DEGRADED = "degraded"


def _finite(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _coerce(samples: Sequence[Any]) -> List[Tuple[Optional[datetime], float]]:
    pairs: List[Tuple[Optional[datetime], float]] = []
    for item in samples or []:
        ts: Any = None
        val: Any = None
        if isinstance(item, Mapping):
            ts = item.get("timestamp", item.get("checked_at", item.get("recorded_at", item.get("date"))))
            val = item.get("value")
            if val is None:
                for key in ("latency_ms", "cpu_percent", "ram_percent", "disk_percent", "net_connections", "failure_rate", "metric_value"):
                    if key in item:
                        val = item[key]
                        break
        elif isinstance(item, (tuple, list)) and len(item) == 2:
            ts, val = item
        else:
            val = item
        number = _finite(val)
        if number is None:
            continue
        when: Optional[datetime] = None
        if isinstance(ts, datetime):
            when = ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
        elif isinstance(ts, (int, float)) and not isinstance(ts, bool):
            when = datetime.fromtimestamp(float(ts), tz=timezone.utc)
        pairs.append((when, number))
    if any(p[0] is not None for p in pairs):
        pairs.sort(key=lambda p: (p[0] is None, p[0] or datetime.min.replace(tzinfo=timezone.utc)))
    return pairs


def _percentile(sorted_values: Sequence[float], pct: float) -> Optional[float]:
    if not sorted_values:
        return None
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = (pct / 100.0) * (len(sorted_values) - 1)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return sorted_values[int(rank)]
    frac = rank - lo
    return sorted_values[lo] * (1 - frac) + sorted_values[hi] * frac


def robust_mad(values: Sequence[float], median: float) -> float:
    if not values:
        return 0.0
    return statistics.median([abs(v - median) for v in values])


@dataclass(frozen=True)
class Baseline:
    metric: str
    status: str
    sample_count: int
    mean: Optional[float]
    median: Optional[float]
    standard_deviation: Optional[float]
    mad: Optional[float]
    minimum: Optional[float]
    maximum: Optional[float]
    p50: Optional[float]
    p90: Optional[float]
    p95: Optional[float]
    coefficient_of_variation: Optional[float]
    outliers_clipped: int
    window_start: Optional[str]
    window_end: Optional[str]
    window_label: str
    coverage_ratio: Optional[float]
    expected_samples: Optional[int]
    baseline_age_seconds: Optional[float]
    data_quality: str  # good | limited | degraded | insufficient
    explanation: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def compute_baseline(
    metric: str,
    samples: Sequence[Any],
    *,
    window_label: str = "7d",
    expected_samples: Optional[int] = None,
    now: Optional[datetime] = None,
) -> Baseline:
    """Compute a winsorized baseline from bounded historical samples."""
    pairs = _coerce(samples)
    values = [v for _, v in pairs]
    n = len(values)
    timestamps = [ts for ts, _ in pairs if ts is not None]
    w_start = timestamps[0].isoformat().replace("+00:00", "Z") if timestamps else None
    w_end = timestamps[-1].isoformat().replace("+00:00", "Z") if timestamps else None
    coverage = (n / expected_samples) if expected_samples else None
    current = now or (timestamps[-1] if timestamps else None)
    age = None
    if current is not None and timestamps:
        age = max(0.0, ((current.astimezone(timezone.utc) if current.tzinfo else current.replace(tzinfo=timezone.utc)) - timestamps[-1]).total_seconds())

    if n == 0:
        return Baseline(
            metric=str(metric), status=STATUS_INSUFFICIENT, sample_count=0,
            mean=None, median=None, standard_deviation=None, mad=None,
            minimum=None, maximum=None, p50=None, p90=None, p95=None,
            coefficient_of_variation=None, outliers_clipped=0,
            window_start=w_start, window_end=w_end, window_label=window_label,
            coverage_ratio=coverage, expected_samples=expected_samples,
            baseline_age_seconds=age, data_quality="insufficient",
            explanation="no usable samples in window",
        )

    ordered = sorted(values)
    median = statistics.median(values)
    mad = robust_mad(values, median)
    clipped = 0
    winsorized: List[float] = []
    if mad > 0:
        sigma = 1.4826 * mad
        lo = median - WINSORIZE_MAD_MULTIPLE * sigma
        hi = median + WINSORIZE_MAD_MULTIPLE * sigma
    else:
        # MAD == 0 (majority of values identical): fall back to the IQR
        # scale; if that is also 0, anything != median is an outlier by
        # definition and is clipped to the median.
        q1 = _percentile(ordered, 25) or median
        q3 = _percentile(ordered, 75) or median
        sigma = (q3 - q1) / 1.349 if q3 > q1 else 0.0
        lo = median - WINSORIZE_MAD_MULTIPLE * sigma
        hi = median + WINSORIZE_MAD_MULTIPLE * sigma
    for v in values:
        if v < lo or v > hi:
            clipped += 1
            winsorized.append(min(max(v, lo), hi))
        else:
            winsorized.append(v)
    mean = calculate_mean(winsorized)
    sd = calculate_standard_deviation(winsorized, mean)
    cv = (sd / abs(mean)) if (sd is not None and mean not in (None, 0)) else None
    p90 = _percentile(ordered, 90) if n >= 10 else None
    p95 = _percentile(ordered, 95) if n >= 20 else None

    if n < MIN_SAMPLES:
        status, quality = STATUS_INSUFFICIENT, "insufficient"
        explanation = f"only {n} usable samples; at least {MIN_SAMPLES} required before a baseline can be trusted"
    elif coverage is not None and coverage < DEGRADED_COVERAGE_RATIO:
        status, quality = STATUS_DEGRADED, "degraded"
        explanation = f"coverage {coverage:.0%} of expected samples is below the {DEGRADED_COVERAGE_RATIO:.0%} trust bar"
    elif cv is not None and cv > DEGRADED_CV:
        status, quality = STATUS_DEGRADED, "degraded"
        explanation = f"coefficient of variation {cv:.2f} exceeds {DEGRADED_CV}; normal band is too wide to be trustworthy"
    elif n >= READY_SAMPLES:
        status, quality = STATUS_READY, "good"
        explanation = f"{n} usable samples; baseline is ready (winsorized mean/SD, median/MAD robust centre)"
    else:
        status, quality = STATUS_LEARNING, "limited"
        explanation = f"{n} usable samples; baseline still learning (ready at {READY_SAMPLES})"

    return Baseline(
        metric=str(metric), status=status, sample_count=n,
        mean=round(mean, 6) if mean is not None else None,
        median=round(median, 6), standard_deviation=round(sd, 6) if sd is not None else None,
        mad=round(mad, 6), minimum=min(values), maximum=max(values),
        p50=round(ordered[len(ordered) // 2], 6) if n % 2 else round((ordered[n // 2 - 1] + ordered[n // 2]) / 2, 6),
        p90=round(p90, 6) if p90 is not None else None,
        p95=round(p95, 6) if p95 is not None else None,
        coefficient_of_variation=round(cv, 6) if cv is not None else None,
        outliers_clipped=clipped,
        window_start=w_start, window_end=w_end, window_label=window_label,
        coverage_ratio=coverage, expected_samples=expected_samples,
        baseline_age_seconds=age, data_quality=quality, explanation=explanation,
    )


def baseline_window_start(window: str, *, now: Optional[datetime] = None) -> datetime:
    """Start of a bounded baseline window (``24h`` or ``7d``)."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    days = {"24h": 1, "7d": 7}.get(window)
    if days is None:
        raise ValueError("window must be 24h or 7d")
    return current - timedelta(days=days)


__all__ = [
    "DEGRADED_COVERAGE_RATIO", "DEGRADED_CV", "MIN_SAMPLES", "READY_SAMPLES",
    "STATUS_DEGRADED", "STATUS_INSUFFICIENT", "STATUS_LEARNING", "STATUS_READY",
    "Baseline", "baseline_window_start", "compute_baseline", "robust_mad",
    "WINSORIZE_MAD_MULTIPLE",
]
