"""Multi-metric correlation over anomaly events (Prompt 5, Phase 5).

Pure function over detector output. Correlations are *potential*
associations between anomalies in the same monitor whose active
windows overlap within a configurable window — never root-cause
claims. Cross-monitor correlation is deliberately unsupported:
without relationship metadata between monitors, pairing their
anomalies would be speculation, so pairs with different
``monitor_id`` values are always ignored.

Scoring model (documented, deterministic, not a probability):
``score = min(0.9, 0.35 + 0.10 * mean_severity_weight + 0.10 if either
event is sustained)`` where severity weights are INFO=0, LOW=1,
MEDIUM=2, HIGH=3, CRITICAL=4. The score summarises evidence
strength only.
"""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any, List

_SEV_W = {"INFO": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}

# (metric_a, metric_b) -> (rule_id, explanation template)
_RULES = [
    (("latency_ms", "cpu_percent"), "latency_cpu", "High latency together with abnormal CPU suggests resource-related performance degradation. Potential correlation detected."),
    (("latency_ms", "failure_rate"), "latency_failures", "High latency together with an increased failure rate suggests service degradation. Potential correlation detected."),
    (("latency_ms", "ram_percent"), "latency_memory", "High latency together with abnormal memory usage suggests resource pressure. Potential correlation detected."),
    (("ram_percent", "cpu_percent"), "memory_cpu", "Abnormal memory and CPU together suggest resource pressure on the host. Potential correlation detected."),
    (("disk_percent", "failure_rate"), "disk_failures", "Abnormal disk utilization together with application failures may indicate a storage-related operational issue. Potential correlation detected."),
    (("net_connections", "latency_ms"), "network_latency", "Unusual network connection growth together with high latency may indicate connection pressure. Potential correlation detected."),
]


@dataclass
class Correlation:
    correlation_id: str
    monitor_id: str
    rule: str
    explanation: str
    anomaly_ids: List[str]
    metrics: List[str]
    severities: List[str]
    score: float
    score_model: str = "0.35 + 0.10*mean(severity weights INFO=0..CRITICAL=4) + 0.10 if sustained, capped at 0.9; evidence strength only, not a probability"
    window_minutes: int = 15
    evidence: List[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _parse(ts: Any) -> datetime:
    return datetime.fromisoformat(str(ts).replace("Z", "+00:00"))


def _overlaps(a: Any, b: Any, window: timedelta) -> bool:
    a_start = _parse(a.first_seen)
    b_start = _parse(b.first_seen)
    a_end = _parse(a.last_seen)
    b_end = _parse(b.last_seen)
    # Windows overlap, or starts are within the correlation window.
    if a_start <= b_end and b_start <= a_end:
        return True
    return abs((a_start - b_start).total_seconds()) <= window.total_seconds()


def correlate(anomalies: List[Any], *, window_minutes: int = 15) -> List[Correlation]:
    if not (1 <= int(window_minutes) <= 120):
        raise ValueError("window_minutes must be between 1 and 120")
    window = timedelta(minutes=int(window_minutes))
    results: List[Correlation] = []
    seen: set[tuple[str, str, str]] = set()
    for i in range(len(anomalies)):
        for j in range(i + 1, len(anomalies)):
            a, b = anomalies[i], anomalies[j]
            if a.monitor_id != b.monitor_id:
                continue  # cross-monitor correlation requires relationship metadata
            if a.metric == b.metric:
                continue
            pair = tuple(sorted((a.metric, b.metric)))
            rule = next(((rid, text) for (ma, mb), rid, text in ((r[0], r[1], r[2]) for r in _RULES) if tuple(sorted((ma, mb))) == pair), None)
            if rule is None:
                continue
            if not _overlaps(a, b, window):
                continue
            ids = tuple(sorted((a.anomaly_id, b.anomaly_id)))
            key = (str(a.monitor_id), rule[0], ids)
            if key in seen:
                continue
            seen.add(key)
            weights = [_SEV_W.get(a.severity, 0), _SEV_W.get(b.severity, 0)]
            sustained = a.kind == "sustained" or b.kind == "sustained"
            score = min(0.9, 0.35 + 0.10 * (sum(weights) / 2) + (0.10 if sustained else 0.0))
            corr = Correlation(
                correlation_id="corr_" + hashlib.sha256(repr(key).encode("utf-8")).hexdigest()[:16],
                monitor_id=str(a.monitor_id),
                rule=rule[0],
                explanation=rule[1],
                anomaly_ids=list(ids),
                metrics=[a.metric, b.metric],
                severities=[a.severity, b.severity],
                score=round(score, 4),
                window_minutes=int(window_minutes),
                evidence=[
                    f"{a.anomaly_id}: {a.metric}={a.observed_value} ({a.severity}, {a.kind}, first seen {a.first_seen})",
                    f"{b.anomaly_id}: {b.metric}={b.observed_value} ({b.severity}, {b.kind}, first seen {b.first_seen})",
                    f"windows overlap within {window_minutes} minutes",
                ],
            )
            results.append(corr)
            a.related_anomaly_ids = sorted(set(a.related_anomaly_ids) | {b.anomaly_id})
            b.related_anomaly_ids = sorted(set(b.related_anomaly_ids) | {a.anomaly_id})
    results.sort(key=lambda c: (c.monitor_id, c.rule, c.anomaly_ids))
    return results


__all__ = ["Correlation", "correlate"]
