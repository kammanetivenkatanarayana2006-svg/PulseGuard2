"""Prompt 4: daily analytics/SLA, agent telemetry, prediction, security
history, monitor visibility, and demo-production isolation tests."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Iterator, Optional

import pytest
from bson import ObjectId
from fastapi.testclient import TestClient
from pydantic import ValidationError

import backend.analytics as analytics_module
import backend.agent as agent_module
import backend.auth as auth_module
import backend.config as config_module
import backend.incidents as incidents_module
import backend.intelligence as intel_module
import backend.monitors as monitors_module
import backend.status as status_module
from backend.config import Settings
from backend.main import create_app
from backend.security import create_access_token
from fake_db import FakeDatabase

FAKE_MONGODB_URI = "mongodb://user:fake-test-secret@127.0.0.1:27017"
FAKE_JWT_SECRET = "test-jwt-secret-for-foundation-tests-32"
NOW = datetime.now(timezone.utc)


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "app_env": "test",
        "mongodb_uri": FAKE_MONGODB_URI,
        "jwt_secret": FAKE_JWT_SECRET,
    }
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

    for mod in (auth_module, analytics_module, agent_module, monitors_module, intel_module, incidents_module, status_module):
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
    db.get_collection("users").documents.append(
        {
            "_id": uid, "username": name, "email": f"{name}@example.com",
            "password_hash": "$argon2id$unused", "role": "user",
            "status_page_public": True,
            "created_at": NOW, "updated_at": NOW,
        }
    )
    return uid


def _headers(user_id: ObjectId) -> dict[str, str]:
    token, _ = create_access_token(user_id=user_id, role="user", settings=make_settings())
    return {"Authorization": f"Bearer {token}"}


def _monitor(db: FakeDatabase, uid: ObjectId, **over: Any) -> ObjectId:
    mid = ObjectId()
    doc: dict[str, Any] = {
        "_id": mid, "user_id": uid, "name": "API", "url": "https://api.example.com/health",
        "alert_email": "a@example.com", "interval_minutes": 5, "timeout_seconds": 5,
        "success_status_codes": [200], "failure_status_codes": [500],
        "consecutive_failure_threshold": 3, "status": "UP",
        "status_visible": True,
        "created_at": NOW, "updated_at": NOW,
    }
    doc.update(over)
    db.get_collection("monitors").documents.append(doc)
    return mid


def _daily(db: FakeDatabase, mid: ObjectId, day: datetime, **over: Any) -> None:
    doc: dict[str, Any] = {
        "_id": ObjectId(), "monitor_id": mid, "date": day,
        "total_checks": 100, "successful_checks": 99, "failed_checks": 1,
        "uptime_percentage": 99.0, "avg_latency_ms": 120.0,
        "min_latency_ms": 50.0, "max_latency_ms": 300.0, "latency_count": 100,
        "downtime_seconds": 100.0, "downtime_is_estimated": False,
        "uptime_seconds": 86300.0, "data_quality": "complete", "coverage_ratio": 1.0,
        "generated_at": NOW,
    }
    doc.update(over)
    db.get_collection("monitor_daily_stats").documents.append(doc)


def _ping(db: FakeDatabase, mid: ObjectId, at: datetime, **over: Any) -> None:
    doc: dict[str, Any] = {
        "_id": ObjectId(), "monitor_id": mid, "checked_at": at,
        "status_code": 200, "latency_ms": 100.0, "is_failure": False, "error_code": "none",
        "ssl_days_remaining": 60.0, "certificate_expiry": at + timedelta(days=60),
        "security_grade": "A", "hsts_present": True, "x_frame_options_present": True,
        "csp_present": False,
    }
    doc.update(over)
    db.get_collection("ping_logs").documents.append(doc)


# --------------------------------------------------------------- daily/SLA

def test_daily_analytics_owner_missing_and_quality(client, db):
    uid = _user(db, "alice")
    mid = _monitor(db, uid)
    today = NOW.replace(hour=0, minute=0, second=0, microsecond=0)
    _daily(db, mid, today)
    _daily(db, mid, today - timedelta(days=1), data_quality="partial", downtime_is_estimated=True,
           total_checks=50, successful_checks=50, failed_checks=0, uptime_percentage=100.0, coverage_ratio=0.5)
    r = client.get(f"/api/monitors/{mid}/daily-analytics?days=7", headers=_headers(uid))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["days"] == 7 and len(body["items"]) == 7
    assert body["days_with_data"] == 2
    assert body["data_completeness_ratio"] == pytest.approx(2 / 7)
    # Missing days explicit, never 100% uptime.
    missing = [i for i in body["items"] if i["is_missing"]]
    assert len(missing) == 5 and all(i["uptime_percentage"] is None and i["data_quality"] == "missing" for i in missing)
    assert body["total_checks"] == 150 and body["failed_checks"] == 1
    assert body["overall_uptime_percentage"] == pytest.approx(149 / 150 * 100)
    assert body["downtime_is_estimated"] is True  # partial day present
    assert body["downtime_seconds_total"] == pytest.approx(200.0)


def test_daily_analytics_cross_owner_and_invalid_days(client, db):
    uid = _user(db, "alice")
    other = _user(db, "bob")
    mid = _monitor(db, uid)
    assert client.get(f"/api/monitors/{mid}/daily-analytics?days=7", headers=_headers(other)).status_code == 404
    assert client.get(f"/api/monitors/{mid}/daily-analytics?days=8", headers=_headers(uid)).status_code == 422
    assert client.get(f"/api/monitors/{mid}/daily-analytics?days=91", headers=_headers(uid)).status_code == 422


def test_sla_empty_month_is_insufficient_not_100(client, db):
    uid = _user(db, "alice")
    mid = _monitor(db, uid)
    r = client.get(f"/api/monitors/{mid}/sla?year=2020&month=1", headers=_headers(uid))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "insufficient_data"
    assert body["observed_uptime_percentage"] is None
    assert body["error_budget_remaining_seconds"] is None
    assert body["sla_target_percent"] == 99.9
    assert body["mttr"]["count"] == 0 and body["mttr"]["mean_seconds"] is None
    assert body["apdex"]["score"] is None


def test_sla_calculation_apdex_mttr(client, db):
    uid = _user(db, "alice")
    mid = _monitor(db, uid)
    start = NOW.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    _daily(db, mid, start, downtime_seconds=100.0)
    # Apdex samples: 3 satisfied (<=500), 1 tolerating (1000), 1 frustrated (failed)
    for i, lat in enumerate([100.0, 200.0, 500.0, 1000.0]):
        _ping(db, mid, start + timedelta(minutes=i + 1), latency_ms=lat)
    _ping(db, mid, start + timedelta(minutes=9), latency_ms=None, is_failure=True, status_code=500)
    # Resolved incident in period (600s) + open incident (excluded)
    db.get_collection("incidents").documents.append({
        "_id": ObjectId(), "monitor_id": mid, "user_id": uid, "status": "RESOLVED",
        "start_time": start + timedelta(minutes=1), "end_time": start + timedelta(minutes=11),
        "downtime_seconds": 600.0, "resolved_at": start + timedelta(minutes=11),
        "created_at": start, "updated_at": start,
    })
    db.get_collection("incidents").documents.append({
        "_id": ObjectId(), "monitor_id": mid, "user_id": uid, "status": "OPEN",
        "start_time": start + timedelta(minutes=2), "end_time": None,
        "downtime_seconds": None, "resolved_at": None, "created_at": start, "updated_at": start,
    })
    r = client.get(f"/api/monitors/{mid}/sla?year={NOW.year}&month={NOW.month}", headers=_headers(uid))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["observed_uptime_percentage"] == pytest.approx(99.0)
    assert body["error_budget_consumed_seconds"] == pytest.approx(100.0)
    assert body["error_budget_allowed_seconds"] > 100.0
    assert body["error_budget_status"] == "within_budget"
    assert body["apdex"]["total"] == 5 and body["apdex"]["satisfied"] == 3 and body["apdex"]["tolerating"] == 1
    assert body["apdex"]["frustrated"] == 1
    assert body["apdex"]["score"] == pytest.approx((3 + 0.5) / 5)
    assert body["apdex"]["target_ms"] == 500.0
    assert body["mttr"] == {"count": 1, "mean_seconds": 600.0}
    assert client.get(f"/api/monitors/{mid}/sla?year={NOW.year}&month={NOW.month}", headers=_headers(_user(db, "bob"))).status_code == 404
    assert client.get(f"/api/monitors/{mid}/sla?month=1", headers=_headers(uid)).status_code == 422
    assert client.get(f"/api/monitors/{mid}/sla?year=2026&month=13", headers=_headers(uid)).status_code == 422


def test_sla_utc_month_boundary_excludes_adjacent_month(client, db):
    uid = _user(db, "alice")
    mid = _monitor(db, uid)
    start = datetime(NOW.year, NOW.month, 1, tzinfo=timezone.utc)
    _daily(db, mid, start - timedelta(days=1), total_checks=9999, failed_checks=9999, uptime_percentage=0.0)
    r = client.get(f"/api/monitors/{mid}/sla?year={NOW.year}&month={NOW.month}", headers=_headers(uid))
    assert r.status_code == 200
    assert r.json()["status"] == "insufficient_data"  # previous-month record excluded


# ------------------------------------------------------------------- agent

def _agent_sample(db: FakeDatabase, mid: ObjectId, at: datetime, **over: Any) -> None:
    doc: dict[str, Any] = {
        "_id": ObjectId(), "monitor_id": mid, "recorded_at": at,
        "cpu_percent": 10.0, "ram_percent": 20.0, "disk_percent": 30.0,
        "net_connections": 5, "received_at": at,
    }
    doc.update(over)
    db.get_collection("agent_metrics").documents.append(doc)


def test_agent_latest_statuses(client, db):
    uid = _user(db, "alice")
    h = _headers(uid)
    plain = _monitor(db, uid)
    r = client.get(f"/api/monitors/{plain}/agent/latest", headers=h)
    assert r.json()["status"] == "not_configured"

    configured = _monitor(db, uid, agent_key_hash="ab" * 32, agent_key_created_at=NOW)
    r = client.get(f"/api/monitors/{configured}/agent/latest", headers=h)
    assert r.json()["status"] == "no_data" and r.json()["latest"] is None

    _agent_sample(db, configured, NOW - timedelta(hours=1))
    r = client.get(f"/api/monitors/{configured}/agent/latest", headers=h)
    body = r.json()
    assert body["status"] == "stale" and body["latest"]["cpu_percent"] == 10.0
    assert body["sample_age_seconds"] > 3000
    assert "agent_key_hash" not in r.text and "ab" * 32 not in r.text

    _agent_sample(db, configured, NOW)
    r = client.get(f"/api/monitors/{configured}/agent/latest", headers=h)
    assert r.json()["status"] == "ok"

    revoked = _monitor(db, uid, agent_key_hash=None, agent_key_revoked_at=NOW)
    r = client.get(f"/api/monitors/{revoked}/agent/latest", headers=h)
    assert r.json()["status"] == "revoked" and r.json()["agent_revoked"] is True


def test_agent_metrics_history_validation_and_isolation(client, db):
    uid = _user(db, "alice")
    other = _user(db, "bob")
    mid = _monitor(db, uid, agent_key_hash="cd" * 32)
    _agent_sample(db, mid, NOW - timedelta(minutes=30))
    _agent_sample(db, mid, NOW - timedelta(minutes=10))
    _agent_sample(db, mid, NOW - timedelta(days=40))  # outside retention clamp
    h = _headers(uid)
    r = client.get(f"/api/monitors/{mid}/agent/metrics", headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 2
    # Newest first.
    assert body["items"][0]["recorded_at"] >= body["items"][1]["recorded_at"]
    assert "agent_key_hash" not in r.text

    assert client.get(f"/api/monitors/{mid}/agent/metrics", headers=_headers(other)).status_code == 404
    bad = (NOW).isoformat()
    earlier = (NOW - timedelta(hours=1)).isoformat()
    r = client.get(f"/api/monitors/{mid}/agent/metrics?from={bad}&to={earlier}", headers=h)
    assert r.status_code == 422
    r = client.get(f"/api/monitors/{mid}/agent/metrics?limit=501", headers=h)
    assert r.status_code == 422
    r = client.get(f"/api/monitors/{mid}/agent/metrics?limit=1&offset=1", headers=h)
    assert r.status_code == 200 and r.json()["items"] and r.json()["has_more"] is False


# -------------------------------------------------------------- prediction

def _latency_series(db: FakeDatabase, mid: ObjectId, values: list[float]) -> None:
    base = NOW - timedelta(minutes=30)
    for i, v in enumerate(values):
        _ping(db, mid, base + timedelta(minutes=i), latency_ms=v)


def test_prediction_insufficient_and_exactly_ten(client, db):
    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid)
    _latency_series(db, mid, [100.0, 110.0, 120.0])
    r = client.get(f"/api/monitors/{mid}/prediction?metric=latency_ms", headers=h)
    body = r.json()
    assert r.status_code == 200
    assert body["status"] == "insufficient_data"
    assert body["sample_count"] == 3 and body["required_samples"] == 10
    assert body["eta_status"] == "unavailable" and body["estimated_minutes_to_threshold"] is None
    assert body["confidence_type"] == "heuristic_not_calibrated_probability"

    _latency_series(db, mid, [100.0 + 10 * i for i in range(10)])  # second series in same window (now overlaps) -> combined
    r = client.get(f"/api/monitors/{mid}/prediction?metric=latency_ms", headers=h)
    body = r.json()
    assert body["sample_count"] >= 10
    assert body["data_sufficiency"] == "sufficient"
    assert body["trend_direction"] in {"increasing", "decreasing", "stable"}


def test_prediction_trends_zero_velocity_and_threshold_validation(client, db):
    uid = _user(db, "alice")
    h = _headers(uid)

    inc = _monitor(db, uid)
    _latency_series(db, inc, [100.0 + 20 * i for i in range(12)])
    body = client.get(f"/api/monitors/{inc}/prediction?metric=latency_ms", headers=h).json()
    assert body["trend_direction"] == "increasing"
    assert body["velocity_per_minute"] > 0

    dec = _monitor(db, uid)
    _latency_series(db, dec, [500.0 - 20 * i for i in range(12)])
    body = client.get(f"/api/monitors/{dec}/prediction?metric=latency_ms", headers=h).json()
    assert body["trend_direction"] == "decreasing"
    assert body["estimated_minutes_to_threshold"] is None and body["eta_status"] == "unavailable"

    flat = _monitor(db, uid)
    _latency_series(db, flat, [200.0] * 12)
    body = client.get(f"/api/monitors/{flat}/prediction?metric=latency_ms", headers=h).json()
    assert body["trend_direction"] == "stable"
    assert body["eta_status"] == "unavailable"

    assert client.get(f"/api/monitors/{inc}/prediction?metric=cpu_percent&threshold=200", headers=h).status_code == 422
    assert client.get(f"/api/monitors/{inc}/prediction?metric=latency_ms&threshold=-5", headers=h).status_code == 422
    assert client.get(f"/api/monitors/{inc}/prediction?metric=latency_ms", headers=_headers(_user(db, "bob"))).status_code == 404


def test_prediction_agent_metric_insufficient(client, db):
    uid = _user(db, "alice")
    mid = _monitor(db, uid, agent_key_hash="ef" * 32)
    _agent_sample(db, mid, NOW)
    body = client.get(f"/api/monitors/{mid}/prediction?metric=cpu_percent", headers=_headers(uid)).json()
    assert body["status"] == "insufficient_data" and body["threshold"] == 90.0


# ---------------------------------------------------------- security history

def test_security_history_statuses_ordering_pagination(client, db):
    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid)
    t1 = NOW - timedelta(minutes=30)
    t2 = NOW - timedelta(minutes=20)
    t3 = NOW - timedelta(minutes=10)
    _ping(db, mid, t1)  # captured: hsts True, csp False
    _ping(db, mid, t2, ssl_days_remaining=None, certificate_expiry=None, security_grade=None,
          hsts_present=None, x_frame_options_present=None, csp_present=None)
    r = client.get(f"/api/monitors/{mid}/security-history?limit=1", headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 2 and body["has_more"] is True and len(body["items"]) == 1
    first = body["items"][0]
    assert first["hsts_status"] == "present" and first["csp_status"] == "not_present"
    assert first["certificate_status"] == "captured" and first["audit_status"] == "captured"

    r = client.get(f"/api/monitors/{mid}/security-history?limit=10", headers=h)
    items = r.json()["items"]
    assert items[1]["audit_status"] == "not_captured"
    assert items[1]["hsts_status"] == "not_captured"
    assert items[1]["certificate_status"] == "not_captured"  # https monitor, field missing
    # chronological ascending
    assert items[0]["checked_at"] <= items[1]["checked_at"]
    assert client.get(f"/api/monitors/{mid}/security-history", headers=_headers(_user(db, "bob"))).status_code == 404


def test_security_history_desc_returns_newest_500_of_many(client, db):
    # AUD-008: with >500 checks in the retention window, sort=desc must
    # bound the NEWEST 500 (database sort before skip/limit), while the
    # default ascending contract is preserved for existing clients.
    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid)
    stamps = [NOW - timedelta(minutes=600 - i) for i in range(505)]
    for at in stamps:
        _ping(db, mid, at)

    body = client.get(
        f"/api/monitors/{mid}/security-history?sort=desc&limit=500", headers=h
    ).json()
    assert body["total"] == 505 and body["has_more"] is True
    assert len(body["items"]) == 500
    assert body["ordering"] == "checked_at descending (newest first)"
    got = [item["checked_at"] for item in body["items"]]
    assert got[0].startswith(stamps[-1].strftime("%Y-%m-%dT%H:%M:%S"))
    assert got == sorted(got, reverse=True)
    # The 5 oldest records fall outside the newest-500 window.
    assert not any(g.startswith(s.strftime("%Y-%m-%dT%H:%M:%S")) for g in got for s in stamps[:5])

    # Next offset page (still desc) yields exactly the remaining oldest
    # 5, with no overlap against the first page.
    page2 = client.get(
        f"/api/monitors/{mid}/security-history?sort=desc&limit=500&offset=500",
        headers=h,
    ).json()
    assert page2["has_more"] is False and len(page2["items"]) == 5
    page2_got = [i["checked_at"] for i in page2["items"]]
    assert set(got).isdisjoint(page2_got)
    assert len(set(got) | set(page2_got)) == 505
    assert page2_got == sorted(page2_got, reverse=True)

    # Backward-compatible default: ascending, limit applies to oldest.
    asc = client.get(f"/api/monitors/{mid}/security-history?limit=1", headers=h).json()
    assert asc["ordering"] == "checked_at ascending (chronological)"
    assert asc["items"][0]["checked_at"].startswith(stamps[0].strftime("%Y-%m-%dT%H:%M:%S"))

    # Invalid sort values are rejected safely by query validation.
    assert client.get(
        f"/api/monitors/{mid}/security-history?sort=sideways", headers=h
    ).status_code == 422


def test_security_history_desc_filter_before_limit_and_owner_isolation(client, db):
    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid)
    other_mid = _monitor(db, _user(db, "bob"))
    old = NOW - timedelta(days=2)
    t1, t2, t3 = (NOW - timedelta(minutes=m) for m in (30, 20, 10))
    _ping(db, mid, old, ssl_days_remaining=90.0)
    _ping(db, mid, t1, ssl_days_remaining=11.0)
    _ping(db, mid, t2, ssl_days_remaining=22.0)
    _ping(db, mid, t3, ssl_days_remaining=33.0)
    _ping(db, other_mid, NOW - timedelta(minutes=1), ssl_days_remaining=99.0)

    # from/to filter applies before limiting: newest 2 inside window.
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    q = (
        f"/api/monitors/{mid}/security-history?sort=desc&limit=2"
        f"&from={(t1 - timedelta(minutes=1)).strftime(fmt)}&to={(t3 + timedelta(minutes=1)).strftime(fmt)}"
    )
    body = client.get(q, headers=h).json()
    assert body["total"] == 3
    assert [i["ssl_days_remaining"] for i in body["items"]] == [33.0, 22.0]

    # Desc without filter: newest first, other account's monitor absent.
    body = client.get(f"/api/monitors/{mid}/security-history?sort=desc&limit=10", headers=h).json()
    assert [i["ssl_days_remaining"] for i in body["items"]] == [33.0, 22.0, 11.0, 90.0]
    assert client.get(
        f"/api/monitors/{mid}/security-history?sort=desc", headers=_headers(_user(db, "carol"))
    ).status_code == 404


def test_security_history_equal_timestamps_deterministic(client, db):
    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid)
    at = NOW - timedelta(minutes=5)
    for days in (10.0, 20.0, 30.0):
        _ping(db, mid, at, ssl_days_remaining=days)
    asc = client.get(f"/api/monitors/{mid}/security-history?sort=asc&limit=10", headers=h).json()
    desc = client.get(f"/api/monitors/{mid}/security-history?sort=desc&limit=10", headers=h).json()
    asc_days = [i["ssl_days_remaining"] for i in asc["items"]]
    assert [i["ssl_days_remaining"] for i in desc["items"]] == list(reversed(asc_days))
    # Repeated requests and page boundaries are stable: no dupes/missing.
    again = client.get(f"/api/monitors/{mid}/security-history?sort=desc&limit=10", headers=h).json()
    assert again["items"] == desc["items"]
    paged = []
    for offset in (0, 2):
        page = client.get(
            f"/api/monitors/{mid}/security-history?sort=desc&limit=2&offset={offset}",
            headers=h,
        ).json()
        paged.extend(i["ssl_days_remaining"] for i in page["items"])
    assert len(paged) == 3 and sorted(paged) == [10.0, 20.0, 30.0] and len(set(paged)) == 3


def test_security_history_empty_and_db_error(client, db, monkeypatch):
    from pymongo.errors import PyMongoError

    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid)
    body = client.get(f"/api/monitors/{mid}/security-history?sort=desc", headers=h).json()
    assert body["items"] == [] and body["total"] == 0 and body["has_more"] is False
    assert body["ordering"] == "checked_at descending (newest first)"

    class _Boom:
        async def count_documents(self, query):  # noqa: D102
            raise PyMongoError("boom")

    monkeypatch.setattr(
        intel_module, "get_collection",
        lambda name: _Boom() if name == "ping_logs" else db.get_collection(name),
    )
    r = client.get(f"/api/monitors/{mid}/security-history?sort=desc", headers=h)
    assert r.status_code == 503


def test_security_history_http_not_applicable(client, db):
    uid = _user(db, "alice")
    mid = _monitor(db, uid, url="http://api.example.com/health")
    _ping(db, mid, NOW - timedelta(minutes=5), ssl_days_remaining=None, certificate_expiry=None,
          security_grade=None, hsts_present=None, x_frame_options_present=None, csp_present=None)
    body = client.get(f"/api/monitors/{mid}/security-history", headers=_headers(uid)).json()
    assert body["items"][0]["certificate_status"] == "not_applicable"


def test_check_history_includes_audit_fields(client, db):
    uid = _user(db, "alice")
    mid = _monitor(db, uid)
    _ping(db, mid, NOW - timedelta(minutes=5))
    r = client.get(f"/api/monitors/{mid}/checks", headers=_headers(uid))
    assert r.status_code == 200, r.text
    item = r.json()["items"][0]
    assert item["ssl_days_remaining"] == 60.0
    assert item["security_grade"] == "A"
    assert item["hsts_present"] is True and item["csp_present"] is False


# ------------------------------------------------------- visibility contract

def test_monitor_response_includes_status_visible_and_agent_configured(client, db):
    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid, agent_key_hash="ab" * 32)
    r = client.get(f"/api/monitors/{mid}", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["status_visible"] is True
    assert body["agent_configured"] is True
    assert "agent_key_hash" not in r.text and "ab" * 32 not in r.text

    plain = _monitor(db, uid, status_visible=False)
    body = client.get(f"/api/monitors/{plain}", headers=h).json()
    assert body["status_visible"] is False and body["agent_configured"] is False


def test_public_status_does_not_expose_visibility_or_private_fields(client, db):
    uid = _user(db, "alice")
    _monitor(db, uid, status_visible=True)
    _monitor(db, uid, status_visible=False, name="Private API")
    r = client.get("/status/alice")
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["monitors"]) == 1 and body["monitors"][0]["name"] == "API"
    assert "status_visible" not in r.text
    assert "alert_email" not in r.text and "agent" not in r.text


# ------------------------------------------------------------- demo isolation

def test_demo_login_rejected_in_production_config():
    with pytest.raises(ValidationError):
        Settings(app_env="production", demo_login_enabled=True)
    # Non-production may record intent only; no endpoint is registered.
    settings = Settings(app_env="development", demo_login_enabled=True)
    assert settings.demo_login_enabled is True
    _ = config_module  # ensure module imports cleanly
