"""Statistical anomaly detection (Prompt 5, Phase 2).

Pure and I/O-free. A chronological series is scanned with a rolling
robust baseline: each observation is compared with the preceding
window (max 200 samples, winsorized via ``baseline_engine``) using a
median/MAD robust z-score (with the classic mean/SD z-score reported
for reference). Only upward deviations are flagged — every supported
metric (latency, failure rate, CPU/RAM/disk/network) is "higher is
worse". Candidates require robust |z| >= 3 against a baseline with
at least ``MIN_SAMPLES`` points.

Severity (documented, deterministic; consecutive = trailing run of
candidates ending at the peak observation):

- INFO:     robust z in [3, 4), single observation
- LOW:      robust z >= 4 single, or >= 3 with 2 consecutive
- MEDIUM:   robust z >= 3 with >= 3 consecutive, or >= 6 single
- HIGH:     robust z >= 6 with >= 2 consecutive, or >= 8 single
- CRITICAL: robust z >= 8 with >= 3 consecutive, or >= 12 single,
            or a sudden spike (single obs z >= 6 after an in-band
            observation) with z >= 10

Grouping/deduplication (Phase 7, anomaly-level only — entirely
separate from notification delivery): candidates for the same
monitor+metric+category merge into one event while gaps between
anomalous observations stay <= ``GROUP_GAP`` (30 min) and fewer than
2 consecutive in-band observations intervene. Two consecutive
in-band observations close the event as RECOVERED with
``recovered_at`` = first in-band timestamp. Severity escalation
updates the event's peak severity instead of being hidden. Event
IDs are deterministic (hash of monitor, metric, category, first-seen
timestamp), so recomputation over the same stored data is idempotent
and duplicate active events for one fingerprint cannot occur within
a recomputation. Evidence quality is a label derived from baseline
sample count — never a calibrated probability.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, List, Mapping, Optional, Sequence, Tuple

from backend.baseline_engine import MIN_SAMPLES, compute_baseline, robust_mad
from backend.predictor import calculate_velocity, detect_consecutive_trend

GROUP_GAP = timedelta(minutes=30)
ROLLING_WINDOW = 200
CANDIDATE_Z = 3.0
RECOVERY_BAND_Z = 2.0

SEVERITIES = ["INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL"]
_SEV_RANK = {name: i for i, name in enumerate(SEVERITIES)}

CATEGORIES = {
    "latency_ms": "latency_anomaly",
    "failure_rate": "failure_rate_anomaly",
    "cpu_percent": "cpu_anomaly",
    "ram_percent": "memory_anomaly",
    "disk_percent": "disk_anomaly",
    "net_connections": "network_anomaly",
}


def _finite(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _coerce(samples: Sequence[Any]) -> List[Tuple[datetime, float]]:
    pairs: List[Tuple[datetime, float]] = []
    for item in samples or []:
        ts: Any = None
        val: Any = None
        if isinstance(item, Mapping):
            ts = item.get("timestamp", item.get("checked_at", item.get("recorded_at")))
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
        if number is None or not isinstance(ts, datetime):
            continue
        when = ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
        pairs.append((when.astimezone(timezone.utc), number))
    pairs.sort(key=lambda p: p[0])
    return pairs


@dataclass
class Anomaly:
    anomaly_id: str
    monitor_id: str
    metric: str
    category: str
    kind: str  # spike | sustained | gradual | deviation
    severity: str
    status: str  # ACTIVE | RECOVERED
    observed_value: float  # peak observed
    baseline_value: float  # median at first detection
    deviation: float  # peak - baseline at peak
    robust_z: float
    classic_z: float
    detection_method: str
    first_seen: str
    last_seen: str
    recovered_at: Optional[str]
    consecutive_observations: int
    observation_count: int
    baseline_sample_count: int
    evidence_quality: str  # moderate | high
    data_sufficiency: str = "sufficient"
    explanation: str = ""
    related_anomaly_ids: List[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def fingerprint(self) -> str:
        return _fingerprint(self.monitor_id, self.metric, self.category)


def _fingerprint(monitor_id: str, metric: str, category: str) -> str:
    raw = f"{monitor_id}|{metric}|{category}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _anomaly_id(monitor_id: str, metric: str, category: str, first_seen: datetime) -> str:
    raw = f"{_fingerprint(monitor_id, metric, category)}|{first_seen.isoformat()}".encode("utf-8")
    return "an_" + hashlib.sha256(raw).hexdigest()[:24]


def severity_for(robust_z: float, consecutive: int, sudden: bool) -> str:
    z = abs(robust_z)
    if (z >= 8 and consecutive >= 3) or z >= 12 or (sudden and z >= 10):
        return "CRITICAL"
    if (z >= 6 and consecutive >= 2) or z >= 8:
        return "HIGH"
    if (z >= 3 and consecutive >= 3) or z >= 6:
        return "MEDIUM"
    if z >= 4 or consecutive >= 2:
        return "LOW"
    return "INFO"


def _robust_z(value: float, median: float, mad: float, sd: Optional[float], mean: Optional[float]) -> Tuple[float, float]:
    # Scale fallback chain: robust MAD scale, then classic SD, then a
    # documented floor of 5% of max(1, |median|) so a zero-variance
    # baseline (e.g. historical failure rate of exactly 0%) can still
    # flag a genuine jump without dividing by zero.
    if mad > 0:
        scale = 1.4826 * mad
    elif sd:
        scale = sd
    else:
        scale = 0.05 * max(1.0, abs(median))
    rz = (value - median) / scale if scale else 0.0
    cz = ((value - mean) / sd) if (sd and mean is not None) else 0.0
    return float(rz), float(cz)


def evaluate_series(metric: str, monitor_id: str, samples: Sequence[Any]) -> List[Anomaly]:
    """Scan one chronological series; return grouped anomaly events."""
    if metric not in CATEGORIES:
        raise ValueError(f"unsupported metric: {metric}")
    series = _coerce(samples)
    if len(series) < MIN_SAMPLES + 1:
        return []
    category = CATEGORIES[metric]

    # First pass: candidate flags with rolling baselines.
    flags: List[Optional[dict[str, Any]]] = [None] * len(series)
    for i in range(len(series)):
        window = series[max(0, i - ROLLING_WINDOW):i]
        if len(window) < MIN_SAMPLES:
            continue
        baseline = compute_baseline(metric, window)
        if baseline.median is None or baseline.status == "insufficient_data":
            continue
        value = series[i][1]
        rz, cz = _robust_z(value, baseline.median, baseline.mad or 0.0, baseline.standard_deviation, baseline.mean)
        if rz >= CANDIDATE_Z:
            flags[i] = {
                "z": rz, "cz": cz, "median": baseline.median,
                "baseline_n": baseline.sample_count,
                "evidence": "high" if baseline.sample_count >= 30 else "moderate",
            }

    # Consecutive-run lengths ending at each candidate.
    run = 0
    runs: List[int] = []
    for flag in flags:
        run = run + 1 if flag else 0
        runs.append(run)

    events: List[Anomaly] = []
    current: Optional[Anomaly] = None
    normal_streak = 0
    prev_ts: Optional[datetime] = None
    for i, (ts, value) in enumerate(series):
        flag = flags[i]
        in_band = flag is None
        if current is not None:
            gap = (ts - prev_ts) if prev_ts else timedelta(0)
            if gap > GROUP_GAP and not in_band:
                # Long silence between anomalous observations: close as
                # recovered at last anomalous sighting, start fresh below.
                current.status = "RECOVERED"
                current.recovered_at = current.last_seen
                events.append(current)
                current = None
            elif in_band:
                normal_streak += 1
                if normal_streak >= 2:
                    current.status = "RECOVERED"
                    current.recovered_at = (series[i - 1][0]).isoformat().replace("+00:00", "Z")
                    events.append(current)
                    current = None
                    normal_streak = 0
            else:
                normal_streak = 0
        if flag is not None and current is None:
            sudden = i > 0 and flags[i - 1] is None
            consecutive = runs[i]
            trend = detect_consecutive_trend([v for _, v in series[max(0, i - 9):i + 1]])
            if sudden and consecutive == 1:
                kind = "spike"
            elif consecutive >= 3:
                kind = "sustained"
            elif trend >= 3:
                kind = "gradual"
            else:
                kind = "deviation"
            if metric == "latency_ms" and kind in ("sustained", "gradual"):
                cat = category
            else:
                cat = category
            severity = severity_for(flag["z"], consecutive, sudden and consecutive == 1)
            current = Anomaly(
                anomaly_id=_anomaly_id(monitor_id, metric, cat, ts),
                monitor_id=str(monitor_id), metric=metric, category=cat, kind=kind,
                severity=severity, status="ACTIVE",
                observed_value=value, baseline_value=flag["median"],
                deviation=round(value - flag["median"], 6),
                robust_z=round(flag["z"], 4), classic_z=round(flag["cz"], 4),
                detection_method="rolling_median_mad_zscore+consecutive",
                first_seen=ts.isoformat().replace("+00:00", "Z"),
                last_seen=ts.isoformat().replace("+00:00", "Z"),
                recovered_at=None, consecutive_observations=consecutive,
                observation_count=1, baseline_sample_count=flag["baseline_n"],
                evidence_quality=flag["evidence"],
                explanation="",
            )
            _explain(current, flag)
            normal_streak = 0
        elif flag is not None and current is not None:
            consecutive = runs[i]
            severity = severity_for(flag["z"], consecutive, False)
            current.observation_count += 1
            current.last_seen = ts.isoformat().replace("+00:00", "Z")
            if _SEV_RANK[severity] > _SEV_RANK[current.severity]:
                current.severity = severity
            if value > current.observed_value:
                current.observed_value = value
                current.deviation = round(value - flag["median"], 6)
                current.robust_z = round(flag["z"], 4)
                current.classic_z = round(flag["cz"], 4)
                current.baseline_value = flag["median"]
            current.consecutive_observations = max(current.consecutive_observations, consecutive)
            if consecutive >= 3 and current.kind in ("deviation", "spike"):
                current.kind = "sustained"
            _explain(current, flag)
        prev_ts = ts
    if current is not None:
        events.append(current)
    return events


def _explain(anomaly: Anomaly, flag: dict[str, Any]) -> None:
    direction = "above" if anomaly.observed_value >= anomaly.baseline_value else "below"
    anomaly.explanation = (
        f"{anomaly.metric} reached {anomaly.observed_value} ({direction} the rolling baseline median "
        f"{anomaly.baseline_value} by {anomaly.deviation}); robust z-score {anomaly.robust_z} over "
        f"{anomaly.baseline_sample_count} baseline samples with {anomaly.consecutive_observations} consecutive "
        f"abnormal observation(s) gives severity {anomaly.severity}. Evidence quality: {anomaly.evidence_quality} "
        f"(based on {anomaly.baseline_sample_count} baseline samples; not a probability)."
    )


__all__ = [
    "CATEGORIES", "GROUP_GAP", "SEVERITIES", "Anomaly", "evaluate_series", "severity_for",
]
