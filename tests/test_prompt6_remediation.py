"""Prompt 6: remediation policy, HMAC envelope, atomic cooldown,
fencing, approval, dry-run/adapter honesty, circuit breaker,
verification, kill switch, and cross-owner isolation."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator, Optional

import pytest
from bson import ObjectId
from fastapi.testclient import TestClient
from pymongo.errors import PyMongoError

import backend.aiops as aiops_module
import backend.auth as auth_module
import backend.incidents as incidents_module
import backend.intelligence as intel_module
import backend.monitors as monitors_module
import backend.remediation as rem_module
from backend.config import Settings
from backend.errors import ApiError
from backend.main import create_app
from backend.security import create_access_token
from fake_db import FakeDatabase

FAKE_MONGODB_URI = "mongodb://user:fake-test-secret@127.0.0.1:27017"
FAKE_JWT_SECRET = "test-jwt-secret-for-foundation-tests-32"
SIGNING_KEY = "remediation-signing-key-for-tests-32chars"
NOW = datetime.now(timezone.utc)


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "app_env": "test", "mongodb_uri": FAKE_MONGODB_URI, "jwt_secret": FAKE_JWT_SECRET,
        "remediation_signing_key": SIGNING_KEY,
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

    for mod in (auth_module, monitors_module, intel_module, incidents_module, aiops_module, rem_module):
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
        remediation_job_registrar=_noop_register,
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
        "consecutive_failure_threshold": 3, "status": "DOWN", "status_visible": False,
        "consecutive_failed_checks": 5,
        "created_at": NOW, "updated_at": NOW,
    }
    doc.update(over)
    db.get_collection("monitors").documents.append(doc)
    return mid


def _incident(db: FakeDatabase, uid: ObjectId, mid: ObjectId) -> ObjectId:
    iid = ObjectId()
    db.get_collection("incidents").documents.append({
        "_id": iid, "monitor_id": mid, "user_id": uid, "status": "OPEN",
        "start_time": NOW - timedelta(minutes=20), "end_time": None, "downtime_seconds": None,
        "created_at": NOW, "resolved_at": None, "updated_at": NOW,
    })
    return iid


def _policy_payload(**over: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "enabled": True, "dry_run": True, "allowed_actions": ["purge_cache"],
        "trigger_min_severity": "INFO", "trigger_required_consecutive_failures": 3,
        "trigger_require_open_incident": True, "max_attempts": 3,
        "attempt_window_minutes": 60, "cooldown_seconds": 600,
        "execution_timeout_seconds": 30, "require_human_approval": False,
    }
    payload.update(over)
    return payload


def _put_policy(client, headers, mid, **over):
    return client.put(f"/api/monitors/{mid}/remediation-policy", headers=headers, json=_policy_payload(**over))


# ------------------------------------------------------------------- policy

def test_policy_defaults_disabled_dry_run(client, db):
    uid = _user(db, "alice")
    mid = _monitor(db, uid)
    r = client.get(f"/api/monitors/{mid}/remediation-policy", headers=_headers(uid))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["enabled"] is False and body["dry_run"] is True and body["exists"] is False


def test_policy_put_validation_and_versioning(client, db):
    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid)
    r = _put_policy(client, h, mid)
    assert r.status_code == 200 and r.json()["version"] == 1 and r.json()["exists"] is True

    assert _put_policy(client, h, mid, allowed_actions=["rm_rf"]).status_code == 422
    assert _put_policy(client, h, mid, allowed_actions=["purge_cache", "purge_cache"]).status_code == 422
    assert _put_policy(client, h, mid, dry_run=False).status_code == 422  # needs confirm
    assert _put_policy(client, h, mid, execution_timeout_seconds=9999).status_code == 422
    assert _put_policy(client, h, mid, cooldown_seconds=10).status_code == 422
    assert _put_policy(client, h, mid, unexpected_command="rm -rf /").status_code == 422

    r = _put_policy(client, h, mid, expected_version=99)
    assert r.status_code == 409
    r = _put_policy(client, h, mid, expected_version=1, cooldown_seconds=900)
    assert r.status_code == 200 and r.json()["version"] == 2


def test_policy_cross_owner_and_disable(client, db):
    uid = _user(db, "alice")
    other = _user(db, "bob")
    mid = _monitor(db, uid)
    assert client.get(f"/api/monitors/{mid}/remediation-policy", headers=_headers(other)).status_code == 404
    assert _put_policy(client, _headers(other), mid).status_code == 404
    assert _put_policy(client, _headers(uid), mid).status_code == 200
    r = client.post(f"/api/monitors/{mid}/remediation-policy/disable", headers=_headers(uid))
    assert r.status_code == 200 and r.json()["enabled"] is False
    r = client.delete(f"/api/monitors/{mid}/remediation-policy", headers=_headers(uid))
    assert r.status_code == 200 and r.json()["exists"] is False


def test_catalog_honest_no_adapter(client, db):
    uid = _user(db, "alice")
    r = client.get("/api/remediation-catalog", headers=_headers(uid))
    assert r.status_code == 200
    body = r.json()
    assert body["real_execution_available"] is False
    assert {a["id"] for a in body["actions"]} == {"restart_service", "purge_cache", "rotate_tls_certificate"}
    assert all(a["adapter_status"] == "not_configured" for a in body["actions"])


def test_catalog_requires_authentication(client, db):
    # Phase 2: deployment posture (adapter/kill-switch state) is no
    # longer anonymous; authenticated product users keep full access.
    _user(db, "alice")
    anon = client.get("/api/remediation-catalog")
    assert anon.status_code == 401
    assert "real_execution_available" not in anon.text
    assert "global_kill_switch_active" not in anon.text


# --------------------------------------------------------------------- HMAC

def test_hmac_sign_verify_tamper_expiry_replay_window():
    from backend.remediation import build_envelope, sign_envelope, verify_envelope
    key = b"k" * 32
    now = datetime.now(timezone.utc)
    payload = {
        "execution_id": "e1", "nonce": "e1", "monitor_id": "m1", "owner_id": "u1",
        "action": "purge_cache", "policy_version": 3, "fencing_token": 7,
        "issued_at": now.isoformat().replace("+00:00", "Z"),
        "expires_at": (now + timedelta(minutes=5)).isoformat().replace("+00:00", "Z"),
        "dry_run": True,
    }
    sig = sign_envelope(payload, key)
    assert verify_envelope(payload, sig, [key], now=now) is True
    # Canonicalisation: dict order irrelevant.
    reordered = dict(reversed(list(payload.items())))
    assert sign_envelope(reordered, key) == sig
    # Tampered payload / wrong key.
    tampered = {**payload, "action": "restart_service"}
    assert verify_envelope(tampered, sig, [key], now=now) is False
    assert verify_envelope(payload, sig, [b"x" * 32], now=now) is False
    # Expired.
    assert verify_envelope(payload, sig, [key], now=now + timedelta(minutes=6)) is False
    # Future-issued beyond skew.
    future = {**payload, "issued_at": (now + timedelta(hours=1)).isoformat().replace("+00:00", "Z"),
              "expires_at": (now + timedelta(hours=1, minutes=5)).isoformat().replace("+00:00", "Z")}
    assert verify_envelope(future, sign_envelope(future, key), [key], now=now) is False
    # Revoked (no keys).
    assert verify_envelope(payload, sig, [], now=now) is False
    _ = build_envelope


# ------------------------------------------------------- evaluate / dry-run

def test_evaluate_dry_run_honest_and_cooldown(client, db):
    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid)
    _incident(db, uid, mid)
    assert _put_policy(client, h, mid).status_code == 200

    r = client.post(f"/api/monitors/{mid}/remediation-executions/evaluate", headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["executed"] is True
    ex = body["execution"]
    assert ex["state"] == "SUCCEEDED" and ex["dry_run"] is True
    assert ex["execution_result"] == "succeeded_dry_run"
    assert ex["recovery_result"] == "not_applicable_dry_run"
    assert ex["service_recovered"] is None
    assert "no remediation action was taken" in ex["adapter_summary"]

    # Immediate duplicate: atomic cooldown rejects.
    r = client.post(f"/api/monitors/{mid}/remediation-executions/evaluate", headers=h)
    assert r.status_code == 409 and r.json()["error"]["code"] == "cooldown_active"

    r = client.get(f"/api/monitors/{mid}/remediation-executions", headers=h)
    assert r.status_code == 200 and r.json()["total"] == 1
    assert "signature" not in r.text and SIGNING_KEY not in r.text


def test_evaluate_no_evidence_no_execution(client, db):
    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid, status="UP", consecutive_failed_checks=0)
    assert _put_policy(client, h, mid).status_code == 200
    r = client.post(f"/api/monitors/{mid}/remediation-executions/evaluate", headers=h)
    assert r.status_code == 200 and r.json()["executed"] is False
    assert db.get_collection("remediation_executions").documents == []


def test_real_mode_without_adapter_fails_honestly(client, db):
    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid)
    _incident(db, uid, mid)
    r = _put_policy(client, h, mid, dry_run=False, confirm_real_execution=True)
    assert r.status_code == 200, r.text
    r = client.post(f"/api/monitors/{mid}/remediation-executions/evaluate", headers=h)
    assert r.status_code == 200, r.text
    ex = r.json()["execution"]
    assert ex["state"] == "FAILED" and ex["failure_category"] == "adapter_not_configured"
    assert ex["execution_result"] == "failed" and ex["service_recovered"] is None
    assert ex["signing_status"] == "signed"


def test_attempt_limit(client, db):
    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid)
    _incident(db, uid, mid)
    assert _put_policy(client, h, mid, max_attempts=1, cooldown_seconds=60).status_code == 200
    assert client.post(f"/api/monitors/{mid}/remediation-executions/evaluate", headers=h).status_code == 200
    # Cooldown expired but attempt window exhausted.
    coord = db.get_collection("remediation_cooldowns").documents[0]
    coord["cooldown_until"] = NOW - timedelta(seconds=1)
    r = client.post(f"/api/monitors/{mid}/remediation-executions/evaluate", headers=h)
    assert r.status_code == 409 and r.json()["error"]["code"] == "attempt_limit_reached"


def test_kill_switch_blocks(client, db):
    uid = _user(db, "alice")
    mid = _monitor(db, uid)
    _incident(db, uid, mid)
    assert _put_policy(client, _headers(uid), mid).status_code == 200
    # Flip the live app settings kill switch.
    client.app.state.settings.remediation_kill_switch = True
    r = client.post(f"/api/monitors/{mid}/remediation-executions/evaluate", headers=_headers(uid))
    assert r.status_code == 409 and r.json()["error"]["code"] == "remediation_disabled_globally"
    r = client.get("/api/remediation-catalog", headers=_headers(uid))
    assert r.json()["global_kill_switch_active"] is True


def test_circuit_breaker_opens_after_repeated_failures(client, db):
    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid)
    assert _put_policy(client, h, mid, dry_run=False, confirm_real_execution=True, cooldown_seconds=60).status_code == 200
    for i in range(3):
        _incident(db, uid, mid)
        r = client.post(f"/api/monitors/{mid}/remediation-executions/evaluate", headers=h)
        assert r.status_code == 200, r.text
        assert r.json()["execution"]["state"] == "FAILED"
        db.get_collection("remediation_cooldowns").documents.clear()
    _incident(db, uid, mid)
    r = client.post(f"/api/monitors/{mid}/remediation-executions/evaluate", headers=h)
    assert r.status_code == 409 and r.json()["error"]["code"] == "circuit_open"
    policy = client.get(f"/api/monitors/{mid}/remediation-policy", headers=h).json()
    assert policy["circuit_open"] is True and policy["consecutive_failures"] >= 3


# ------------------------------------------------------------------ approval

def test_approval_flow_and_duplicate(client, db):
    uid = _user(db, "alice")
    other = _user(db, "bob")
    h = _headers(uid)
    mid = _monitor(db, uid)
    _incident(db, uid, mid)
    # restart_service always requires approval (catalog HIGH).
    assert _put_policy(client, h, mid, allowed_actions=["restart_service"]).status_code == 200
    r = client.post(f"/api/monitors/{mid}/remediation-executions/evaluate", headers=h)
    ex = r.json()["execution"]
    assert ex["state"] == "AWAITING_APPROVAL" and ex["approval_required"] is True
    eid = ex["id"]

    assert client.post(f"/api/remediation-executions/{eid}/approve", headers=_headers(other)).status_code == 404
    r = client.post(f"/api/remediation-executions/{eid}/approve", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "SUCCEEDED" and r.json()["dry_run"] is True
    # Duplicate approval rejected.
    assert client.post(f"/api/remediation-executions/{eid}/approve", headers=h).status_code == 409


def test_reject_and_expired_approval(client, db):
    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid)
    _incident(db, uid, mid)
    assert _put_policy(client, h, mid, allowed_actions=["restart_service"]).status_code == 200
    ex = client.post(f"/api/monitors/{mid}/remediation-executions/evaluate", headers=h).json()["execution"]
    r = client.post(f"/api/remediation-executions/{ex['id']}/reject", headers=h)
    assert r.status_code == 200 and r.json()["state"] == "CANCELLED"
    assert r.json()["failure_category"] == "rejected_by_owner"

    mid2 = _monitor(db, uid)
    _incident(db, uid, mid2)
    assert _put_policy(client, h, mid2, allowed_actions=["restart_service"]).status_code == 200
    ex2 = client.post(f"/api/monitors/{mid2}/remediation-executions/evaluate", headers=h).json()["execution"]
    doc = db.get_collection("remediation_executions").documents[-1]
    doc["approval_expires_at"] = NOW - timedelta(minutes=1)
    r = client.post(f"/api/remediation-executions/{ex2['id']}/approve", headers=h)
    assert r.status_code == 409
    stored = db.get_collection("remediation_executions").documents[-1]
    assert stored["state"] == "CANCELLED" and stored["failure_category"] == "approval_expired"


def test_approval_policy_version_mismatch(client, db):
    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid)
    _incident(db, uid, mid)
    assert _put_policy(client, h, mid, allowed_actions=["restart_service"]).status_code == 200
    ex = client.post(f"/api/monitors/{mid}/remediation-executions/evaluate", headers=h).json()["execution"]
    assert _put_policy(client, h, mid, allowed_actions=["restart_service"], cooldown_seconds=900).status_code == 200
    r = client.post(f"/api/remediation-executions/{ex['id']}/approve", headers=h)
    assert r.status_code == 409 and r.json()["error"]["code"] == "policy_version_changed"


# ------------------------------------------------------------------- fencing

def test_fencing_lease_and_stale_worker():
    async def scenario():
        db = FakeDatabase()

        def fake_get_collection(name: str):
            return db.get_collection(name)

        orig = rem_module.get_collection
        rem_module.get_collection = fake_get_collection  # type: ignore[misc]
        try:
            eid = ObjectId()
            db.get_collection("remediation_executions").documents.append({
                "_id": eid, "state": "APPROVED", "fencing_token": 0,
                "lease_expires_at": None, "lease_owner": None,
            })
            t1 = await rem_module.acquire_lease(eid, "worker-a")
            assert t1 == 1
            # Held lease: second worker cannot acquire.
            assert await rem_module.acquire_lease(eid, "worker-b") is None
            doc = db.get_collection("remediation_executions").documents[0]
            assert await rem_module.heartbeat(eid, 999, "worker-a", doc) is False
            assert await rem_module.heartbeat(eid, t1, "worker-a", doc) is True
            # An expired RUNNING lease cannot be re-leased while the original
            # worker might still be executing (no duplicate side effects).
            doc["lease_expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=1)
            assert await rem_module.acquire_lease(eid, "worker-b") is None
            # The expired lease holder cannot complete after losing the lease.
            assert await rem_module._complete(eid, t1, "worker-a", {"state": "FAILED"}) is False
            # Simulate a newer fencing token taking over the RUNNING row: the
            # stale token is rejected while the current unexpired holder wins.
            now = datetime.now(timezone.utc)
            doc["fencing_token"] = 2
            doc["lease_owner"] = "worker-b"
            doc["lease_acquired_at"] = now
            doc["heartbeat_at"] = now
            doc["lease_expires_at"] = now + timedelta(seconds=60)
            assert await rem_module._complete(eid, t1, "worker-a", {"state": "FAILED"}) is False
            assert await rem_module._complete(eid, 2, "worker-b", {"state": "SUCCEEDED"}) is True
            assert db.get_collection("remediation_executions").documents[0]["state"] == "SUCCEEDED"
        finally:
            rem_module.get_collection = orig  # type: ignore[misc]

    asyncio.run(scenario())


def test_concurrent_claims_cooldown_atomic():
    async def scenario():
        db = FakeDatabase()

        def fake_get_collection(name: str):
            return db.get_collection(name)

        orig = rem_module.get_collection
        rem_module.get_collection = fake_get_collection  # type: ignore[misc]
        try:
            monitor = {"_id": ObjectId(), "user_id": ObjectId()}
            policy = {"cooldown_seconds": 600, "max_attempts": 3, "attempt_window_minutes": 60}
            results = await asyncio.gather(
                rem_module._claim_attempt(monitor, policy, NOW),
                rem_module._claim_attempt(monitor, policy, NOW),
                return_exceptions=True,
            )
            successes = [r for r in results if not isinstance(r, Exception)]
            failures = [r for r in results if isinstance(r, Exception)]
            assert len(successes) == 1 and len(failures) == 1
        finally:
            rem_module.get_collection = orig  # type: ignore[misc]

    asyncio.run(scenario())


# --------------------------------------------------------------- verification

def test_verification_requires_real_checks(client, db):
    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid)
    eid = ObjectId()
    completed = NOW - timedelta(minutes=10)
    db.get_collection("remediation_executions").documents.append({
        "_id": eid, "nonce": str(eid), "idempotency_key": "k1", "user_id": uid,
        "monitor_id": mid, "incident_id": None, "action": "restart_service",
        "policy_version": 1, "state": "VERIFICATION_PENDING", "dry_run": False,
        "execution_result": "succeeded", "recovery_result": "unknown", "service_recovered": None,
        "created_at": completed, "completed_at": completed,
    })
    # No post-execution checks yet: stays unknown.
    r = client.get(f"/api/remediation-executions/{eid}", headers=h)
    assert r.status_code == 200 and r.json()["recovery_result"] == "unknown"
    assert r.json()["state"] == "VERIFICATION_PENDING"
    # Two successful checks -> VERIFIED (execution success != recovery was shown by unknown above).
    for i in range(2):
        db.get_collection("ping_logs").documents.append({
            "_id": ObjectId(), "monitor_id": mid,
            "checked_at": completed + timedelta(minutes=1 + i),
            "latency_ms": 100.0, "is_failure": False,
        })
    r = client.get(f"/api/remediation-executions/{eid}", headers=h)
    body = r.json()
    assert body["state"] == "VERIFIED" and body["service_recovered"] is True
    assert body["recovered_at"] is not None
    assert body["execution_result"] == "succeeded"


def test_execution_timeout_with_stub_adapter(monkeypatch: pytest.MonkeyPatch, client, db):
    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid)
    _incident(db, uid, mid)
    assert _put_policy(client, h, mid, dry_run=False, confirm_real_execution=True).status_code == 200
    # Insert timeout policy value directly (below API min) for a fast test.
    db.get_collection("remediation_policies").documents[0]["execution_timeout_seconds"] = 1

    class SlowAdapter:
        async def execute(self, envelope, timeout_seconds=None):
            await asyncio.sleep(5)
            return {"summary": "late"}

    monkeypatch.setattr(rem_module, "adapter_for", lambda action, settings=None: SlowAdapter())
    r = client.post(f"/api/monitors/{mid}/remediation-executions/evaluate", headers=h)
    assert r.status_code == 200, r.text
    ex = r.json()["execution"]
    assert ex["state"] == "TIMED_OUT" and ex["failure_category"] == "timeout"


def test_execution_cross_owner_404(client, db):
    uid = _user(db, "alice")
    other = _user(db, "bob")
    h = _headers(uid)
    mid = _monitor(db, uid)
    _incident(db, uid, mid)
    assert _put_policy(client, h, mid).status_code == 200
    ex = client.post(f"/api/monitors/{mid}/remediation-executions/evaluate", headers=h).json()["execution"]
    assert client.get(f"/api/remediation-executions/{ex['id']}", headers=_headers(other)).status_code == 404
    assert client.get(f"/api/monitors/{mid}/remediation-executions", headers=_headers(other)).status_code == 404
    assert "lease_owner" not in ex and "fencing_token" not in ex


# ------------------------------------------- AUD-002 recovery verification

def _seed_recovery_execution(
    db: FakeDatabase, uid: ObjectId, mid: ObjectId, *, completed: Any = None, **over: Any
) -> tuple[ObjectId, datetime]:
    eid = ObjectId()
    completed = completed or NOW - timedelta(minutes=10)
    doc: dict[str, Any] = {
        "_id": eid, "nonce": str(eid), "idempotency_key": f"aud002-{eid}",
        "user_id": uid, "monitor_id": mid, "incident_id": None,
        "action": "restart_service", "policy_version": 1,
        "state": "VERIFICATION_PENDING", "dry_run": False,
        "execution_result": "succeeded", "recovery_result": "unknown", "service_recovered": None,
        "fencing_token": 1, "lease_owner": "worker-a", "lease_expires_at": None,
        "created_at": completed - timedelta(minutes=2),
        "started_at": completed - timedelta(seconds=30),
        "completed_at": completed, "recovered_at": None,
    }
    doc.update(over)
    db.get_collection("remediation_executions").documents.append(doc)
    return eid, completed


def _append_pings(
    db: FakeDatabase,
    mid: ObjectId,
    completed: datetime,
    outcomes: list[bool],
    *,
    start_minutes: int = 1,
    step_minutes: int = 1,
) -> None:
    coll = db.get_collection("ping_logs")
    for i, is_failure in enumerate(outcomes):
        coll.documents.append({
            "_id": ObjectId(),
            "monitor_id": mid,
            "checked_at": completed + timedelta(minutes=start_minutes + i * step_minutes),
            "latency_ms": 100.0,
            "is_failure": is_failure,
        })


def _stored_execution(db: FakeDatabase, eid: ObjectId) -> dict[str, Any]:
    return db.get_collection("remediation_executions").documents[0]


def test_recovery_first_two_failures_then_late_success_verifies(client, db):
    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid)
    eid, completed = _seed_recovery_execution(db, uid, mid)

    _append_pings(db, mid, completed, [True, True, True])
    r = client.get(f"/api/remediation-executions/{eid}", headers=h)
    assert r.status_code == 200
    assert r.json()["state"] == "VERIFICATION_PENDING"
    assert r.json()["recovery_result"] == "not_recovered"
    assert r.json()["service_recovered"] is False
    stored = _stored_execution(db, eid)
    assert stored["state"] == "VERIFICATION_PENDING"
    assert stored["service_recovered"] is None

    _append_pings(db, mid, completed, [False, False], start_minutes=4)
    r = client.get(f"/api/remediation-executions/{eid}", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["state"] == "VERIFIED"
    assert body["recovery_result"] == "recovered"
    assert body["service_recovered"] is True
    assert body["recovered_at"] is not None
    assert body["execution_result"] == "succeeded"
    stored = _stored_execution(db, eid)
    assert stored["state"] == "VERIFIED"
    assert stored["recovery_result"] == "recovered"
    assert stored["service_recovered"] is True
    assert stored["recovered_at"] is not None

    listed = client.get(f"/api/monitors/{mid}/remediation-executions", headers=h)
    assert listed.status_code == 200 and listed.json()["items"][0]["state"] == "VERIFIED"


def test_recovery_beyond_original_two_check_limit_fail_success_success(client, db):
    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid)
    eid, completed = _seed_recovery_execution(db, uid, mid)

    _append_pings(db, mid, completed, [True, False])
    r = client.get(f"/api/remediation-executions/{eid}", headers=h)
    assert r.status_code == 200
    assert r.json()["state"] == "VERIFICATION_PENDING"
    assert r.json()["recovery_result"] == "unknown"
    assert _stored_execution(db, eid)["state"] == "VERIFICATION_PENDING"

    # The third post-execution check supplies the second success that the
    # original limit(2) query could never reach.
    _append_pings(db, mid, completed, [False], start_minutes=3)
    r = client.get(f"/api/remediation-executions/{eid}", headers=h)
    assert r.status_code == 200
    assert r.json()["state"] == "VERIFIED"
    assert r.json()["service_recovered"] is True
    assert _stored_execution(db, eid)["state"] == "VERIFIED"


def test_recovery_monitor_unavailable_then_delayed_checks(client, db):
    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid)
    eid, completed = _seed_recovery_execution(db, uid, mid)

    _append_pings(db, mid, completed, [True] * 6)
    r = client.get(f"/api/remediation-executions/{eid}", headers=h)
    assert r.status_code == 200
    assert r.json()["state"] == "VERIFICATION_PENDING"
    assert r.json()["recovery_result"] == "not_recovered"
    assert r.json()["service_recovered"] is False
    assert _stored_execution(db, eid)["state"] == "VERIFICATION_PENDING"

    # Delayed insertion of later recovery evidence is still evaluated.
    _append_pings(db, mid, completed, [False, False], start_minutes=30)
    r = client.get(f"/api/remediation-executions/{eid}", headers=h)
    assert r.status_code == 200
    assert r.json()["state"] == "VERIFIED"
    assert r.json()["recovery_result"] == "recovered"
    assert r.json()["service_recovered"] is True
    assert _stored_execution(db, eid)["state"] == "VERIFIED"


def test_recovery_excludes_pre_execution_and_other_monitor_checks(client, db):
    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid)
    other_mid = _monitor(db, uid)
    eid, completed = _seed_recovery_execution(db, uid, mid)

    # Pre-execution successes (including checks from an earlier execution on
    # the same monitor) must not indicate recovery.
    _append_pings(db, mid, completed - timedelta(minutes=10), [False, False, False])
    # Post-execution successes for an unrelated monitor must not count.
    _append_pings(db, other_mid, completed, [False, False, False])
    r = client.get(f"/api/remediation-executions/{eid}", headers=h)
    assert r.status_code == 200
    assert r.json()["state"] == "VERIFICATION_PENDING"
    assert r.json()["recovery_result"] == "unknown"

    _append_pings(db, mid, completed, [True, True])
    r = client.get(f"/api/remediation-executions/{eid}", headers=h)
    assert r.json()["recovery_result"] == "not_recovered"
    assert r.json()["service_recovered"] is False
    assert _stored_execution(db, eid)["state"] == "VERIFICATION_PENDING"

    _append_pings(db, mid, completed, [False, False], start_minutes=3)
    r = client.get(f"/api/remediation-executions/{eid}", headers=h)
    assert r.json()["state"] == "VERIFIED"
    assert r.json()["service_recovered"] is True
    assert _stored_execution(db, eid)["state"] == "VERIFIED"


def test_recovery_intermittent_success_then_failures_and_preserved_verified(client, db):
    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid)
    eid, completed = _seed_recovery_execution(db, uid, mid)

    # One intermittent success followed by failures is not recovery.
    _append_pings(db, mid, completed, [True, False, True, True])
    r = client.get(f"/api/remediation-executions/{eid}", headers=h)
    assert r.json()["recovery_result"] == "not_recovered"
    assert r.json()["service_recovered"] is False
    assert _stored_execution(db, eid)["state"] == "VERIFICATION_PENDING"

    # A second success anywhere in the retained window meets the documented
    # >=2 successful checks policy despite intervening/later failures.
    _append_pings(db, mid, completed, [False, True], start_minutes=5)
    r = client.get(f"/api/remediation-executions/{eid}", headers=h)
    assert r.json()["state"] == "VERIFIED"
    assert r.json()["recovery_result"] == "recovered"
    recovered_at = _stored_execution(db, eid)["recovered_at"]
    assert recovered_at is not None

    # Subsequent failures must not downgrade an already VERIFIED execution.
    _append_pings(db, mid, completed, [True, True, True, True], start_minutes=7)
    r = client.get(f"/api/remediation-executions/{eid}", headers=h)
    assert r.json()["state"] == "VERIFIED"
    assert r.json()["service_recovered"] is True
    assert _stored_execution(db, eid)["recovered_at"] == recovered_at

    # Early recovery also wins when subsequent checks fail in the same window.
    eid2, completed2 = _seed_recovery_execution(db, uid, mid)
    _append_pings(db, mid, completed2, [False, False, True, True])
    r = client.get(f"/api/remediation-executions/{eid2}", headers=h)
    assert r.json()["state"] == "VERIFIED"
    assert r.json()["service_recovered"] is True


def test_recovery_repeated_calls_idempotent_without_adapter_dispatch(client, db, monkeypatch):
    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid)
    eid, completed = _seed_recovery_execution(db, uid, mid)
    _append_pings(db, mid, completed, [True, False, False])

    def no_adapter(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("recovery verification must not dispatch an adapter")

    monkeypatch.setattr(rem_module, "adapter_for", no_adapter)

    async def verify_twice() -> tuple[dict[str, Any], dict[str, Any]]:
        first = await rem_module.verify_recovery(_stored_execution(db, eid))
        second = await rem_module.verify_recovery(_stored_execution(db, eid))
        return first, second

    first, second = asyncio.run(verify_twice())
    assert first == second
    assert first["recovery_result"] == "recovered"

    for _ in range(3):
        r = client.get(f"/api/remediation-executions/{eid}", headers=h)
        assert r.json()["state"] == "VERIFIED"
        assert r.json()["recovery_result"] == "recovered"
    listing = client.get(f"/api/monitors/{mid}/remediation-executions", headers=h)
    assert listing.json()["items"][0]["state"] == "VERIFIED"

    stored = _stored_execution(db, eid)
    assert stored["state"] == "VERIFIED"
    assert stored["fencing_token"] == 1 and stored["lease_owner"] == "worker-a"
    assert stored["execution_result"] == "succeeded"
    assert db.get_collection("notifications").documents == []


def test_recovery_timestamp_boundary_and_out_of_order_insertion(client, db):
    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid)
    eid, completed = _seed_recovery_execution(db, uid, mid)
    pings = db.get_collection("ping_logs")

    # A check stamped exactly at completed_at is not post-execution evidence.
    pings.documents.append({
        "_id": ObjectId(), "monitor_id": mid, "checked_at": completed,
        "is_failure": False, "latency_ms": 100.0,
    })
    r = client.get(f"/api/remediation-executions/{eid}", headers=h)
    assert r.json()["state"] == "VERIFICATION_PENDING"
    assert r.json()["recovery_result"] == "unknown"

    # Insert records out of chronological order; the query must sort before
    # evaluating them.
    for minutes, is_failure in [(5, False), (1, True), (3, False)]:
        pings.documents.append({
            "_id": ObjectId(), "monitor_id": mid,
            "checked_at": completed + timedelta(minutes=minutes),
            "is_failure": is_failure, "latency_ms": 100.0,
        })
    r = client.get(f"/api/remediation-executions/{eid}", headers=h)
    assert r.json()["state"] == "VERIFIED"
    assert r.json()["recovery_result"] == "recovered"
    assert r.json()["service_recovered"] is True
    assert _stored_execution(db, eid)["state"] == "VERIFIED"


def test_recovery_duplicate_checks_are_deterministic(client, db):
    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid)
    eid, completed = _seed_recovery_execution(db, uid, mid)
    duplicates = db.get_collection("ping_logs")

    for _ in range(4):
        duplicates.documents.append({
            "_id": ObjectId(), "monitor_id": mid,
            "checked_at": completed + timedelta(minutes=1),
            "is_failure": True, "latency_ms": 100.0,
        })
    r = client.get(f"/api/remediation-executions/{eid}", headers=h)
    assert r.json()["recovery_result"] == "not_recovered"
    assert r.json()["state"] == "VERIFICATION_PENDING"

    for _ in range(2):
        duplicates.documents.append({
            "_id": ObjectId(), "monitor_id": mid,
            "checked_at": completed + timedelta(minutes=2),
            "is_failure": False, "latency_ms": 100.0,
        })
    first = client.get(f"/api/remediation-executions/{eid}", headers=h).json()
    second = client.get(f"/api/remediation-executions/{eid}", headers=h).json()
    assert first == second
    assert first["state"] == "VERIFIED"
    assert first["recovery_result"] == "recovered"
    assert _stored_execution(db, eid)["state"] == "VERIFIED"


def test_recovery_database_read_failure_propagates_503(client, db, monkeypatch):
    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid)
    eid, completed = _seed_recovery_execution(db, uid, mid)
    _append_pings(db, mid, completed, [False, False])
    pings = db.get_collection("ping_logs")
    original_find = pings.find

    def failing_find(*args: Any, **kwargs: Any) -> Any:
        raise PyMongoError("simulated ping_logs read failure")

    monkeypatch.setattr(pings, "find", failing_find)
    r = client.get(f"/api/remediation-executions/{eid}", headers=h)
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "database_unavailable"
    assert _stored_execution(db, eid)["state"] == "VERIFICATION_PENDING"

    class FailingMidScanCursor:
        def __init__(self) -> None:
            self._emitted = False

        def sort(self, *args: Any, **kwargs: Any) -> "FailingMidScanCursor":
            del args, kwargs
            return self

        def __aiter__(self) -> "FailingMidScanCursor":
            self._emitted = False
            return self

        async def __anext__(self) -> dict[str, Any]:
            if not self._emitted:
                self._emitted = True
                return {"is_failure": False}
            raise PyMongoError("simulated cursor failure after first row")

    monkeypatch.setattr(pings, "find", lambda *args, **kwargs: FailingMidScanCursor())

    async def direct_verify() -> Any:
        return await rem_module.verify_recovery(_stored_execution(db, eid))

    with pytest.raises(ApiError) as excinfo:
        asyncio.run(direct_verify())
    assert excinfo.value.status_code == 503 and excinfo.value.code == "database_unavailable"
    r = client.get(f"/api/remediation-executions/{eid}", headers=h)
    assert r.status_code == 503
    assert _stored_execution(db, eid)["state"] == "VERIFICATION_PENDING"

    monkeypatch.setattr(pings, "find", original_find)
    r = client.get(f"/api/remediation-executions/{eid}", headers=h)
    assert r.status_code == 200
    assert r.json()["state"] == "VERIFIED"
    assert r.json()["service_recovered"] is True


def test_recovery_missing_timestamp_and_dry_run_compatibility(client, db):
    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid)
    eid, _completed = _seed_recovery_execution(db, uid, mid, completed_at=None, state="PENDING")
    dry_eid, completed = _seed_recovery_execution(db, uid, mid, dry_run=True, state="SUCCEEDED")
    _append_pings(db, mid, completed, [False, False])

    r = client.get(f"/api/remediation-executions/{eid}", headers=h)
    assert r.status_code == 200
    assert r.json()["recovery_result"] == "unknown"
    assert r.json()["state"] == "PENDING"
    assert _stored_execution(db, eid)["state"] == "PENDING"

    stored_dry = [
        doc for doc in db.get_collection("remediation_executions").documents if doc["_id"] == dry_eid
    ][0]
    assert stored_dry["state"] == "SUCCEEDED"

    async def verify_dry() -> dict[str, Any]:
        return await rem_module.verify_recovery(stored_dry)

    assert asyncio.run(verify_dry())["recovery_result"] == "not_applicable_dry_run"
    # The endpoint only evaluates VERIFICATION_PENDING executions; SUCCEEDED
    # dry-runs keep their stored view unchanged.
    r = client.get(f"/api/remediation-executions/{dry_eid}", headers=h)
    assert r.json()["state"] == "SUCCEEDED"
    assert r.json()["recovery_result"] == "unknown"


def test_recovery_preserves_aud001_fencing_and_no_reacquisition(client, db, monkeypatch):
    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid)
    eid, completed = _seed_recovery_execution(db, uid, mid)
    stored = _stored_execution(db, eid)
    # Simulate an expired lease left by the completed worker.
    stored["lease_expires_at"] = completed - timedelta(seconds=1)
    _append_pings(db, mid, completed, [True, False, False])

    def no_adapter(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("recovery verification must not dispatch an adapter")

    monkeypatch.setattr(rem_module, "adapter_for", no_adapter)
    r = client.get(f"/api/remediation-executions/{eid}", headers=h)
    assert r.json()["state"] == "VERIFIED"
    assert _stored_execution(db, eid)["state"] == "VERIFIED"

    async def fencing_checks() -> tuple[Any, bool, bool]:
        reacquired = await rem_module.acquire_lease(eid, "worker-b")
        stale = await rem_module._complete(eid, 0, "worker-b", {"state": "SUCCEEDED"})
        terminal = await rem_module._complete(eid, 1, "worker-a", {"state": "FAILED"})
        return reacquired, stale, terminal

    reacquired, stale, terminal = asyncio.run(fencing_checks())
    assert reacquired is None
    assert stale is False
    assert terminal is False
    final = _stored_execution(db, eid)
    assert final["state"] == "VERIFIED"
    assert final["fencing_token"] == 1
    assert final["lease_owner"] == "worker-a"
