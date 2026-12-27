"""Prompt 5: baseline engine, anomaly detector, correlation, AIOps APIs,
incident intelligence, persistence-equivalent guarantees (deterministic
idempotent recomputation), and failure isolation."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator, Optional

import pytest
from bson import ObjectId
from fastapi.testclient import TestClient

import backend.aiops as aiops_module
import backend.analytics as analytics_module
import backend.auth as auth_module
import backend.incidents as incidents_module
import backend.intelligence as intel_module
import backend.monitors as monitors_module
from backend.anomaly_detector import evaluate_series, severity_for
from backend.baseline_engine import compute_baseline
from backend.config import Settings
from backend.correlation_engine import correlate
from backend.main import create_app
from backend.security import create_access_token
from fake_db import FakeDatabase

FAKE_MONGODB_URI = "mongodb://user:fake-test-secret@127.0.0.1:27017"
FAKE_JWT_SECRET = "test-jwt-secret-for-foundation-tests-32"
NOW = datetime.now(timezone.utc)


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {"app_env": "test", "mongodb_uri": FAKE_MONGODB_URI, "jwt_secret": FAKE_JWT_SECRET}
    values.update(overrides)
    return Settings(**values)


async def _noop(_s: Any) -> None:
    return None


async def _noop_register(_s: Any, _st: Any) -> None:
    return None


@pytest.fixture
def db() -> FakeDatabase:
    return FakeDatabase()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, db: FakeDatabase) -> Iterator[TestClient]:
    def fake_get_collection(name: str):
        return db.get_collection(name)

    for mod in (auth_module, aiops_module, analytics_module, monitors_module, intel_module, incidents_module):
        monkeypatch.setattr(mod, "get_collection", fake_get_collection, raising=False)

    async def initialize() -> None:
        return None

    async def shutdown() -> None:
        return None

    app = create_app(
        settings=make_settings(),
        database_initializer=initialize,
        database_shutdown=shutdown,
        monitor_jobs_reconciler=_noop,
        notification_job_registrar=_noop_register,
    )
    with TestClient(app) as tc:
        yield tc


def _user(db: FakeDatabase, name: str) -> ObjectId:
    uid = ObjectId()
    db.get_collection("users").documents.append({
        "_id": uid, "username": name, "email": f"{name}@example.com", "password_hash": "$x",
        "role": "user", "status_page_public": False, "created_at": NOW, "updated_at": NOW,
    })
    return uid


def _headers(uid: ObjectId) -> dict[str, str]:
    token, _ = create_access_token(user_id=uid, role="user", settings=make_settings())
    return {"Authorization": f"Bearer {token}"}


def _monitor(db: FakeDatabase, uid: ObjectId, **over: Any) -> ObjectId:
    mid = ObjectId()
    doc: dict[str, Any] = {
        "_id": mid, "user_id": uid, "name": "API", "url": "https://api.example.com/health",
        "alert_email": "a@example.com", "interval_minutes": 5, "timeout_seconds": 5,
        "success_status_codes": [200], "failure_status_codes": [500],
        "consecutive_failure_threshold": 3, "status": "UP", "status_visible": False,
        "created_at": NOW, "updated_at": NOW,
    }
    doc.update(over)
    db.get_collection("monitors").documents.append(doc)
    return mid


def _series(values: list[float], *, start: datetime = NOW, step_minutes: int = 5) -> list[dict[str, Any]]:
    return [{"checked_at": start + timedelta(minutes=i * step_minutes), "latency_ms": v} for i, v in enumerate(values)]


def _ping(db: FakeDatabase, mid: ObjectId, at: datetime, latency: float = 100.0, failed: bool = False) -> None:
    db.get_collection("ping_logs").documents.append({
        "_id": ObjectId(), "monitor_id": mid, "checked_at": at, "latency_ms": latency,
        "is_failure": failed, "status_code": 500 if failed else 200, "error_code": "none",
    })


def _seed_stable_pings(db: FakeDatabase, mid: ObjectId, *, hours: int = 30, latency: float = 100.0) -> None:
    # One check per 5 min for `hours` hours, alternating 90/100/110 for variance.
    vals = [90.0, 100.0, 110.0]
    for i in range(hours * 12):
        _ping(db, mid, NOW - timedelta(hours=hours) + timedelta(minutes=5 * i), latency=vals[i % 3])


# ------------------------------------------------------------- baseline unit

def test_baseline_stable_stats_and_percentiles():
    values = [100.0] * 20 + [110.0] * 10
    b = compute_baseline("latency_ms", _series(values))
    assert b.status in {"learning", "ready"}
    assert b.median == 100.0
    assert b.p90 is not None and b.p95 is not None
    assert b.minimum == 100.0 and b.maximum == 110.0


def test_baseline_insufficient_and_empty():
    assert compute_baseline("latency_ms", []).status == "insufficient_data"
    b = compute_baseline("latency_ms", _series([1.0, 2.0, 3.0]))
    assert b.status == "insufficient_data" and b.data_quality == "insufficient"
    assert b.p95 is None  # never invented from 3 points


def test_baseline_outlier_winsorized_and_invalid_filtered():
    values = _series([100.0] * 30 + [100_000.0])
    values.append({"checked_at": NOW, "latency_ms": float("inf")})
    values.append({"checked_at": NOW, "latency_ms": None})
    values.append({"checked_at": NOW, "latency_ms": "bad"})
    b = compute_baseline("latency_ms", values)
    assert b.sample_count == 31
    assert b.outliers_clipped == 1
    assert b.mean < 1000.0  # extreme value clipped, baseline not distorted


def test_baseline_adaptation_and_zero_variance():
    older = _series([100.0] * 10)
    newer = _series([200.0] * 10, start=NOW + timedelta(hours=2))
    combined = compute_baseline("latency_ms", older + newer)
    assert combined.median == 150.0  # adapts as new observations arrive
    flat = compute_baseline("latency_ms", _series([0.0] * 15))
    assert flat.coefficient_of_variation is None  # no division by zero
    assert flat.standard_deviation == 0.0


def test_baseline_window_boundaries():
    from backend.baseline_engine import baseline_window_start
    start = baseline_window_start("24h", now=NOW)
    assert start == NOW - timedelta(days=1)
    with pytest.raises(ValueError):
        baseline_window_start("30d", now=NOW)


def test_severity_boundaries():
    assert severity_for(3.1, 1, False) == "INFO"
    assert severity_for(4.1, 1, False) == "LOW"
    assert severity_for(6.1, 1, False) == "MEDIUM"
    assert severity_for(8.1, 1, False) == "HIGH"
    assert severity_for(12.1, 1, False) == "CRITICAL"
    assert severity_for(3.1, 3, False) == "MEDIUM"
    assert severity_for(10.1, 1, True) == "CRITICAL"


# ------------------------------------------------------------ detector unit

def test_detector_normal_series_no_anomalies():
    events = evaluate_series("latency_ms", "m1", _series([100.0, 105.0, 95.0] * 20))
    assert events == []


def test_detector_single_spike_and_recovery():
    values = [100.0, 102.0, 98.0, 101.0, 99.0] * 6 + [5000.0] + [100.0, 101.0, 99.0, 100.0]
    events = evaluate_series("latency_ms", "m1", _series(values))
    assert len(events) == 1
    e = events[0]
    assert e.kind == "spike" and e.status == "RECOVERED"
    assert e.observed_value == 5000.0 and e.recovered_at is not None
    assert e.evidence_quality in {"moderate", "high"}
    assert "not a probability" in e.explanation


def test_detector_sustained_and_gradual():
    sustained_values = [100.0, 101.0, 99.0, 100.0, 102.0] * 6 + [800.0] * 5 + [100.0, 100.0]
    events = evaluate_series("latency_ms", "m1", _series(sustained_values))
    assert any(e.kind == "sustained" for e in events)

    gradual_base = [100.0, 100.0, 101.0, 99.0, 100.0] * 6
    gradual = gradual_base + [150.0, 220.0, 320.0, 460.0, 700.0]
    events = evaluate_series("latency_ms", "m1", _series(gradual))
    assert events and events[-1].observation_count >= 1


def test_detector_insufficient_history_and_invalid_values():
    assert evaluate_series("latency_ms", "m1", _series([9999.0] * 5)) == []
    bad = _series([100.0] * 15)
    bad.append({"checked_at": NOW, "latency_ms": float("nan")})
    assert evaluate_series("latency_ms", "m1", bad) == []


def test_detector_deterministic_ids_and_grouping_idempotency():
    values = [100.0, 101.0, 99.0, 100.0, 102.0] * 6 + [900.0] * 4 + [100.0, 100.0] + [900.0] * 3
    first = evaluate_series("latency_ms", "m1", _series(values))
    second = evaluate_series("latency_ms", "m1", _series(values))
    assert [e.anomaly_id for e in first] == [e.anomaly_id for e in second]
    # No duplicate active events share a fingerprint+first_seen identity.
    assert len({e.anomaly_id for e in first}) == len(first)


def _fake_anomaly(mid: str, metric: str, first: datetime, **over: Any):
    from backend.anomaly_detector import Anomaly
    base: dict[str, Any] = dict(
        anomaly_id=f"an_{metric}_{first.minute}", monitor_id=mid, metric=metric,
        category=metric, kind="sustained", severity="HIGH", status="ACTIVE",
        observed_value=900.0, baseline_value=100.0, deviation=800.0, robust_z=9.0,
        classic_z=9.0, detection_method="test", first_seen=first.isoformat().replace("+00:00", "Z"),
        last_seen=first.isoformat().replace("+00:00", "Z"), recovered_at=None,
        consecutive_observations=3, observation_count=3, baseline_sample_count=30,
        evidence_quality="high", explanation="x",
    )
    base.update(over)
    return Anomaly(**base)


def test_correlation_valid_unrelated_window_and_cross_monitor():
    a = _fake_anomaly("m1", "latency_ms", NOW)
    b = _fake_anomaly("m1", "cpu_percent", NOW + timedelta(minutes=5))
    c = _fake_anomaly("m1", "cpu_percent", NOW + timedelta(hours=5))
    d = _fake_anomaly("m2", "cpu_percent", NOW + timedelta(minutes=5))
    corrs = correlate([a, b], window_minutes=15)
    assert len(corrs) == 1 and corrs[0].rule == "latency_cpu"
    assert "Potential correlation" in corrs[0].explanation
    assert set(corrs[0].anomaly_ids) == {a.anomaly_id, b.anomaly_id}
    assert a.related_anomaly_ids == [b.anomaly_id]
    assert correlate([a, c], window_minutes=15) == []  # outside window
    assert correlate([a, d], window_minutes=15) == []  # cross-monitor unsupported
    unrelated = _fake_anomaly("m1", "disk_percent", NOW)
    assert correlate([a, unrelated], window_minutes=15) == []  # no rule for pair


def test_detector_performance_bounded():
    values = _series([100.0 + (i % 7) for i in range(1000)])
    started = time.perf_counter()
    events = evaluate_series("latency_ms", "m1", values)
    elapsed = time.perf_counter() - started
    assert events == []
    assert elapsed < 2.0, f"1000-sample scan took {elapsed:.2f}s"


# --------------------------------------------------------------------- APIs

def test_baselines_and_anomalies_api(client, db):
    uid = _user(db, "alice")
    mid = _monitor(db, uid)
    _seed_stable_pings(db, mid, hours=30)
    # Sudden latency spike near now.
    _ping(db, mid, NOW - timedelta(minutes=5), latency=5000.0)
    _ping(db, mid, NOW - timedelta(minutes=1), latency=4800.0)
    h = _headers(uid)

    r = client.get(f"/api/monitors/{mid}/baselines?window=7d&metric=latency_ms", headers=h)
    assert r.status_code == 200, r.text
    b = r.json()["baselines"][0]
    assert b["metric"] == "latency_ms" and b["sample_count"] >= 300
    assert b["status"] in {"ready", "learning", "degraded"}
    assert b["latest_value"] == 4800.0

    r = client.get(f"/api/monitors/{mid}/anomalies?metric=latency_ms", headers=h)
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert items and items[0]["category"] == "latency_anomaly"
    assert items[0]["severity"] in {"INFO", "LOW", "MEDIUM", "HIGH", "CRITICAL"}

    r = client.get(f"/api/monitors/{mid}/anomalies/active?metric=latency_ms", headers=h)
    assert r.status_code == 200 and all(i["status"] == "ACTIVE" for i in r.json()["items"])

    anomaly_id = items[0]["anomaly_id"]
    r = client.get(f"/api/monitors/{mid}/anomalies/{anomaly_id}", headers=h)
    assert r.status_code == 200 and r.json()["items"][0]["anomaly_id"] == anomaly_id


def test_failure_rate_anomaly_api(client, db):
    uid = _user(db, "alice")
    mid = _monitor(db, uid)
    _seed_stable_pings(db, mid, hours=30)
    # Recent hours: mostly failures.
    for hr in (2, 1):
        for k in range(10):
            _ping(db, mid, NOW - timedelta(hours=hr) + timedelta(minutes=5 * k), failed=True)
    r = client.get(f"/api/monitors/{mid}/anomalies?metric=failure_rate", headers=_headers(uid))
    assert r.status_code == 200, r.text
    assert any(i["category"] == "failure_rate_anomaly" for i in r.json()["items"])


def test_agent_anomalies_and_stale(client, db):
    uid = _user(db, "alice")
    mid = _monitor(db, uid, agent_key_hash="ab" * 32)
    for i in range(40):
        db.get_collection("agent_metrics").documents.append({
            "_id": ObjectId(), "monitor_id": mid,
            "recorded_at": NOW - timedelta(hours=3) + timedelta(minutes=5 * i),
            "cpu_percent": 20.0 + (i % 3), "ram_percent": 40.0, "disk_percent": 50.0,
            "net_connections": 10,
        })
    for i in range(4):
        db.get_collection("agent_metrics").documents.append({
            "_id": ObjectId(), "monitor_id": mid,
            "recorded_at": NOW - timedelta(minutes=20 - 5 * i),
            "cpu_percent": 98.0, "ram_percent": 40.0, "disk_percent": 50.0, "net_connections": 10,
        })
    h = _headers(uid)
    r = client.get(f"/api/monitors/{mid}/anomalies?metric=cpu_percent", headers=h)
    assert r.status_code == 200, r.text
    assert any(i["category"] == "cpu_anomaly" for i in r.json()["items"])
    # Agent not configured: metrics still queryable as empty (no fabrication).
    plain = _monitor(db, uid)
    r = client.get(f"/api/monitors/{plain}/anomalies?metric=cpu_percent", headers=h)
    assert r.status_code == 200 and r.json()["items"] == []


def test_aiops_cross_owner_and_invalid_filters(client, db):
    uid = _user(db, "alice")
    other = _user(db, "bob")
    mid = _monitor(db, uid)
    for path in ("anomalies", "anomalies/active", "baselines", "correlations"):
        assert client.get(f"/api/monitors/{mid}/{path}", headers=_headers(other)).status_code == 404, path
    h = _headers(uid)
    assert client.get(f"/api/monitors/{mid}/anomalies?severity=BOGUS", headers=h).status_code == 422
    assert client.get(f"/api/monitors/{mid}/anomalies?status=ACKNOWLEDGED", headers=h).status_code == 422
    assert client.get(f"/api/monitors/{mid}/anomalies?metric=nope", headers=h).status_code == 422
    assert client.get(f"/api/monitors/{mid}/baselines?window=30d", headers=h).status_code == 422
    assert client.get(f"/api/monitors/{mid}/anomalies?limit=501", headers=h).status_code == 422
    assert client.get(f"/api/monitors/{mid}/anomalies/an_missing", headers=h).status_code == 404
    assert "agent_key_hash" not in client.get(f"/api/monitors/{mid}/baselines", headers=h).text


def test_correlations_api_and_incident_intelligence(client, db):
    uid = _user(db, "alice")
    mid = _monitor(db, uid, agent_key_hash="cd" * 32)
    _seed_stable_pings(db, mid, hours=30)
    incident_id = ObjectId()
    start = NOW - timedelta(minutes=30)
    db.get_collection("incidents").documents.append({
        "_id": incident_id, "monitor_id": mid, "user_id": uid, "status": "RESOLVED",
        "start_time": start, "end_time": NOW - timedelta(minutes=5), "downtime_seconds": 1500.0,
        "created_at": start, "resolved_at": NOW - timedelta(minutes=5), "updated_at": NOW,
    })
    for k in range(4):
        _ping(db, mid, start + timedelta(minutes=5 * k), latency=4000.0)
    _ping(db, mid, NOW - timedelta(minutes=1), latency=100.0)
    h = _headers(uid)

    r = client.get(f"/api/monitors/{mid}/correlations", headers=h)
    assert r.status_code == 200, r.text
    assert isinstance(r.json()["items"], list)

    r = client.get(f"/api/incidents/{incident_id}/intelligence", headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["related_anomaly_count"] >= 1
    assert body["highest_severity"] is not None
    assert "root cause" not in body["explanation"].lower().replace("never a confirmed root cause", "")
    assert body["timeline"]
    # Incident itself unchanged by intelligence computation.
    stored = db.get_collection("incidents").documents[0]
    assert stored["status"] == "RESOLVED" and stored["downtime_seconds"] == 1500.0

    other = _user(db, "bob")
    assert client.get(f"/api/incidents/{incident_id}/intelligence", headers=_headers(other)).status_code == 404


def test_incident_intelligence_no_anomalies_still_ok(client, db):
    uid = _user(db, "alice")
    mid = _monitor(db, uid)
    incident_id = ObjectId()
    db.get_collection("incidents").documents.append({
        "_id": incident_id, "monitor_id": mid, "user_id": uid, "status": "OPEN",
        "start_time": NOW - timedelta(minutes=10), "end_time": None, "downtime_seconds": None,
        "created_at": NOW, "resolved_at": None, "updated_at": NOW,
    })
    r = client.get(f"/api/incidents/{incident_id}/intelligence", headers=_headers(uid))
    assert r.status_code == 200, r.text
    assert r.json()["related_anomaly_count"] == 0
    assert r.json()["data_quality"] == "insufficient"


def test_intelligence_failure_isolation_core_apis_still_work(client, db):
    """Even with empty agent/ping data the core monitor read works."""
    uid = _user(db, "alice")
    mid = _monitor(db, uid)
    r = client.get(f"/api/monitors/{mid}", headers=_headers(uid))
    assert r.status_code == 200
    r = client.get(f"/api/monitors/{mid}/baselines", headers=_headers(uid))
    assert r.status_code == 200
    for b in r.json()["baselines"]:
        assert b["status"] == "insufficient_data"
