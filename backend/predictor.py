"""Predictive AIOps foundation: pure statistical threshold analysis.

This module deliberately contains no I/O, scheduling, notification, or
auto-healing behaviour. It estimates *when a metric may cross a
configured threshold* by linear extrapolation of recent samples and
flags anomalous values by z-score. Those are two different signals:

- ``anomaly`` — the current value is statistically unusual for the
  observed window (|z| >= threshold).
- ``threshold_approaching`` / ``degrading`` — the recent rate of change,
  if sustained, reaches the configured threshold within a bounded
  horizon, or a consecutive monotonic degradation trend is present.

Neither signal is a guaranteed crash prediction. ``confidence`` is a
documented heuristic reflecting sample count and recent volatility; it
is **not** a calibrated probability.

Population standard deviation (``statistics.pstdev``) is used because
the supplied window is treated as the complete population of interest,
not as a sample from a larger one.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable, List, Mapping, Optional, Sequence, Tuple, Union

Sample = Union[float, int, Tuple[Any, Any], Mapping[str, Any]]

DEFAULT_MIN_SAMPLES = 10
DEFAULT_Z_ANOMALY_THRESHOLD = 3.0
DEFAULT_TREND_MIN_STEPS = 3
DEFAULT_APPROACHING_HORIZON_MINUTES = 60.0

STATUS_INSUFFICIENT_DATA = "insufficient_data"
STATUS_NORMAL = "normal"
STATUS_ANOMALY = "anomaly"
STATUS_DEGRADING = "degrading"
STATUS_THRESHOLD_APPROACHING = "threshold_approaching"
ALL_STATUSES = frozenset(
    {
        STATUS_INSUFFICIENT_DATA,
        STATUS_NORMAL,
        STATUS_ANOMALY,
        STATUS_DEGRADING,
        STATUS_THRESHOLD_APPROACHING,
    }
)


def _finite(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _coerce_samples(
    samples: Sequence[Any],
    *,
    interval_minutes: float = 1.0,
) -> Tuple[List[datetime], List[float]]:
    """Return (timestamps, values); invalid entries are dropped.

    Accepts plain numbers (synthetic evenly spaced timestamps), or
    ``(timestamp, value)`` pairs / mappings with ``timestamp``/``value``
    (or ``checked_at``/named metric) keys. Timestamped samples are
    sorted chronologically; naive timestamps are treated as UTC.
    """
    pairs: List[Tuple[datetime, float]] = []
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    saw_timestamp = False
    for index, item in enumerate(samples or []):
        ts_raw: Any = None
        val_raw: Any = None
        if isinstance(item, Mapping):
            ts_raw = item.get("timestamp", item.get("checked_at", item.get("recorded_at")))
            val_raw = item.get("value")
            if val_raw is None:
                for key in ("latency_ms", "cpu_percent", "ram_percent", "metric_value"):
                    if key in item:
                        val_raw = item[key]
                        break
        elif isinstance(item, (tuple, list)) and len(item) == 2:
            ts_raw, val_raw = item
        else:
            val_raw = item
        value = _finite(val_raw)
        if value is None:
            continue
        if isinstance(ts_raw, datetime):
            saw_timestamp = True
            ts = ts_raw if ts_raw.tzinfo else ts_raw.replace(tzinfo=timezone.utc)
        elif isinstance(ts_raw, (int, float)) and not isinstance(ts_raw, bool):
            saw_timestamp = True
            ts = datetime.fromtimestamp(float(ts_raw), tz=timezone.utc)
        else:
            step = index * max(float(interval_minutes or 1.0), 0.0)
            ts = epoch + _timedelta(minutes=step)
        pairs.append((ts, value))
    if saw_timestamp:
        pairs.sort(key=lambda pair: pair[0])
    return [p[0] for p in pairs], [p[1] for p in pairs]


def _timedelta(*, minutes: float):
    from datetime import timedelta

    return timedelta(minutes=minutes)


def calculate_mean(values: Iterable[Any]) -> Optional[float]:
    """Mean of finite numeric values, or ``None`` when empty."""
    clean = [v for v in (_finite(x) for x in values) if v is not None]
    return statistics.fmean(clean) if clean else None


def calculate_standard_deviation(values: Iterable[Any], mean: Optional[float] = None) -> Optional[float]:
    """Population standard deviation; ``0.0`` for <2 usable values."""
    clean = [v for v in (_finite(x) for x in values) if v is not None]
    if not clean:
        return None
    if len(clean) == 1:
        return 0.0
    return statistics.pstdev(clean, mu=mean)


def calculate_z_score(value: Any, mean: Optional[float], standard_deviation: Optional[float]) -> float:
    """Z-score; ``0.0`` when mean/deviation are unavailable or dev is zero."""
    current = _finite(value)
    if current is None or mean is None or standard_deviation is None or standard_deviation == 0:
        return 0.0
    return (current - float(mean)) / float(standard_deviation)


def calculate_velocity(
    samples: Sequence[Any],
    *,
    interval_minutes: float = 1.0,
) -> Optional[float]:
    """Least-squares-free endpoint velocity: (last-first)/elapsed minutes.

    Endpoint velocity is intentionally simple and auditable for a
    foundation module; richer regression fits belong to a later phase.
    Returns ``None`` with fewer than two usable samples or zero elapsed.
    """
    timestamps, values = _coerce_samples(samples, interval_minutes=interval_minutes)
    if len(values) < 2:
        return None
    elapsed_minutes = (timestamps[-1] - timestamps[0]).total_seconds() / 60.0
    if elapsed_minutes <= 0:
        return None
    return (values[-1] - values[0]) / elapsed_minutes


def estimate_minutes_to_threshold(
    current_value: Any,
    velocity_per_minute: Optional[float],
    threshold: Any,
) -> Optional[float]:
    """Minutes until ``threshold`` at constant velocity, or ``None``.

    ``0.0`` when already at/past the threshold. ``None`` (never a
    negative ETA) when velocity is missing, zero, negative, or the
    current value is already beyond the threshold in the safe direction
    — callers treat a negative velocity as "not approaching".
    """
    current = _finite(current_value)
    limit = _finite(threshold)
    velocity = _finite(velocity_per_minute)
    if current is None or limit is None or velocity is None:
        return None
    if current >= limit:
        return 0.0
    if velocity <= 0:
        return None
    return (limit - current) / velocity


def detect_consecutive_trend(values: Iterable[Any]) -> int:
    """Number of trailing consecutive *increases* (steps, not samples).

    A flat or decreasing tail yields ``0``; a strictly increasing tail
    of length n samples yields ``n-1``. Non-finite values are ignored
    only when they appear in the input sequence filtering step.
    """
    clean = [v for v in (_finite(x) for x in values) if v is not None]
    steps = 0
    for previous, current in zip(reversed(clean[:-1]), reversed(clean[1:])):
        if current > previous:
            steps += 1
        else:
            break
    return steps


@dataclass(frozen=True)
class PredictionResult:
    metric: str
    current_value: Optional[float]
    mean: Optional[float]
    standard_deviation: Optional[float]
    velocity_per_minute: Optional[float]
    estimated_minutes_to_threshold: Optional[float]
    z_score: float
    consecutive_trend: int
    confidence: float
    status: str
    reasons: Tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["reasons"] = list(self.reasons)
        return data


def _heuristic_confidence(sample_count: int, standard_deviation: Optional[float], mean: Optional[float]) -> float:
    """Documented heuristic in [0, 0.9]; NOT a calibrated probability.

    Grows with sample count (population statistics stabilise) and is
    reduced when recent volatility is high relative to the mean.
    """
    if sample_count <= 0:
        return 0.0
    base = min(0.75, 0.15 + 0.05 * sample_count)
    if standard_deviation is not None and mean not in (None, 0) and standard_deviation > 0:
        coefficient = standard_deviation / abs(float(mean))  # type: ignore[arg-type]
        if coefficient > 1.0:
            base *= 0.7
        elif coefficient > 0.5:
            base *= 0.85
    return round(max(0.0, min(0.9, base)), 4)


def analyze_metric(
    metric: str,
    samples: Sequence[Any],
    *,
    threshold: float,
    min_samples: int = DEFAULT_MIN_SAMPLES,
    interval_minutes: float = 1.0,
    z_anomaly_threshold: float = DEFAULT_Z_ANOMALY_THRESHOLD,
    trend_min_steps: int = DEFAULT_TREND_MIN_STEPS,
    approaching_horizon_minutes: float = DEFAULT_APPROACHING_HORIZON_MINUTES,
) -> PredictionResult:
    """Analyse one metric series against a configured threshold.

    Status precedence: ``insufficient_data`` > already-breached
    (``threshold_approaching`` with ETA 0) > ``anomaly`` > ``degrading``
    (velocity toward threshold or monotonic trend) >
    ``threshold_approaching`` (ETA within horizon) > ``normal``.
    """
    timestamps, values = _coerce_samples(samples, interval_minutes=interval_minutes)
    limit = _finite(threshold)
    if limit is None:
        raise ValueError("threshold must be a finite number")
    if len(values) < max(1, int(min_samples)):
        return PredictionResult(
            metric=str(metric),
            current_value=values[-1] if values else None,
            mean=calculate_mean(values),
            standard_deviation=calculate_standard_deviation(values),
            velocity_per_minute=None,
            estimated_minutes_to_threshold=None,
            z_score=0.0,
            consecutive_trend=detect_consecutive_trend(values),
            confidence=0.0,
            status=STATUS_INSUFFICIENT_DATA,
            reasons=(f"insufficient_data: {len(values)} usable samples, need {int(min_samples)}",),
        )

    mean = calculate_mean(values)
    deviation = calculate_standard_deviation(values, mean)
    current = values[-1]
    z_score = calculate_z_score(current, mean, deviation)
    if len(values) >= 2 and timestamps[-1] > timestamps[0]:
        elapsed = (timestamps[-1] - timestamps[0]).total_seconds() / 60.0
        velocity = (values[-1] - values[0]) / elapsed if elapsed > 0 else None
    else:
        velocity = None
    eta = estimate_minutes_to_threshold(current, velocity, limit)
    trend = detect_consecutive_trend(values)
    confidence = _heuristic_confidence(len(values), deviation, mean)
    reasons: List[str] = []

    if current >= limit:
        reasons.append("current value at or above configured threshold")
        status = STATUS_THRESHOLD_APPROACHING
    elif abs(z_score) >= float(z_anomaly_threshold) and deviation:
        reasons.append(f"|z|={abs(z_score):.2f} >= {float(z_anomaly_threshold):.2f}")
        status = STATUS_ANOMALY
    elif velocity is not None and velocity > 0 and eta is not None and eta <= float(approaching_horizon_minutes):
        reasons.append(f"positive velocity reaches threshold in ~{eta:.1f} minutes if sustained")
        status = STATUS_THRESHOLD_APPROACHING
    elif trend >= int(trend_min_steps) and velocity is not None and velocity > 0:
        reasons.append(f"{trend} consecutive increasing samples toward threshold")
        status = STATUS_DEGRADING
    elif trend >= int(trend_min_steps):
        reasons.append(f"{trend} consecutive increasing samples; velocity not positive")
        status = STATUS_DEGRADING
    else:
        reasons.append("no anomaly, sustained degradation, or near-threshold ETA detected")
        status = STATUS_NORMAL

    return PredictionResult(
        metric=str(metric),
        current_value=current,
        mean=mean,
        standard_deviation=deviation,
        velocity_per_minute=velocity,
        estimated_minutes_to_threshold=eta,
        z_score=round(float(z_score), 6),
        consecutive_trend=trend,
        confidence=confidence,
        status=status,
        reasons=tuple(reasons),
    )


def analyze_latency(
    samples: Sequence[Any],
    *,
    threshold_ms: float,
    min_samples: int = DEFAULT_MIN_SAMPLES,
    interval_minutes: float = 1.0,
    **kwargs: Any,
) -> PredictionResult:
    """Latency wrapper: threshold is in milliseconds."""
    return analyze_metric(
        "latency_ms",
        samples,
        threshold=float(threshold_ms),
        min_samples=min_samples,
        interval_minutes=interval_minutes,
        **kwargs,
    )


def analyze_resource(
    metric: str,
    samples: Sequence[Any],
    *,
    threshold_percent: float = 90.0,
    min_samples: int = DEFAULT_MIN_SAMPLES,
    interval_minutes: float = 0.5,
    **kwargs: Any,
) -> PredictionResult:
    """CPU/RAM wrapper: threshold is a percent (default 90%)."""
    if str(metric) not in {"cpu_percent", "ram_percent"}:
        raise ValueError("resource metric must be cpu_percent or ram_percent")
    return analyze_metric(
        str(metric),
        samples,
        threshold=float(threshold_percent),
        min_samples=min_samples,
        interval_minutes=interval_minutes,
        **kwargs,
    )


def analyze_cpu(samples: Sequence[Any], **kwargs: Any) -> PredictionResult:
    return analyze_resource("cpu_percent", samples, **kwargs)


def analyze_ram(samples: Sequence[Any], **kwargs: Any) -> PredictionResult:
    return analyze_resource("ram_percent", samples, **kwargs)


__all__ = [
    "ALL_STATUSES",
    "DEFAULT_APPROACHING_HORIZON_MINUTES",
    "DEFAULT_MIN_SAMPLES",
    "DEFAULT_TREND_MIN_STEPS",
    "DEFAULT_Z_ANOMALY_THRESHOLD",
    "PredictionResult",
    "STATUS_ANOMALY",
    "STATUS_DEGRADING",
    "STATUS_INSUFFICIENT_DATA",
    "STATUS_NORMAL",
    "STATUS_THRESHOLD_APPROACHING",
    "Sample",
    "analyze_cpu",
    "analyze_latency",
    "analyze_metric",
    "analyze_ram",
    "analyze_resource",
    "calculate_mean",
    "calculate_standard_deviation",
    "calculate_velocity",
    "calculate_z_score",
    "detect_consecutive_trend",
    "estimate_minutes_to_threshold",
]
