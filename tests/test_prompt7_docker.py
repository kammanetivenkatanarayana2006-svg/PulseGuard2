"""Prompt 7: Docker restart adapter — mock transport only, no real Docker."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator, Optional

import httpx
import pytest
from bson import ObjectId
from fastapi.testclient import TestClient
from pydantic import ValidationError

import backend.aiops as aiops_module
import backend.auth as auth_module
import backend.incidents as incidents_module
import backend.intelligence as intel_module
import backend.monitors as monitors_module
import backend.remediation as rem_module
from backend.config import Settings
from backend.docker_adapter import (
    DockerAdapterError, DockerOutcomeUnknown, DockerRemediationAdapter,
    DockerUnavailable, parse_targets,
)
from backend.main import create_app
from backend.remediation import sign_envelope, verify_envelope
from backend.security import create_access_token
from fake_db import FakeDatabase

FAKE_MONGODB_URI = "mongodb://user:fake-test-secret@127.0.0.1:27017"
FAKE_JWT_SECRET = "test-jwt-secret-for-foundation-tests-32"
SIGNING_KEY = "remediation-signing-key-for-tests-32chars"
NOW = datetime.now(timezone.utc)
MONITOR_ID = "66a1b2c3d4e5f6a7b8c9d123"
CONTAINER_ID = "a" * 64
TARGETS_JSON = json.dumps([{"monitor_id": MONITOR_ID, "container_id": CONTAINER_ID, "enabled": True}])


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "app_env": "test", "mongodb_uri": FAKE_MONGODB_URI, "jwt_secret": FAKE_JWT_SECRET,
        "remediation_signing_key": SIGNING_KEY,
    }
    values.update(overrides)
    return Settings(**values)


def _envelope(**over: Any) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    payload: dict[str, Any] = {
        "execution_id": "507f1f77bcf86cd799439011", "nonce": "507f1f77bcf86cd799439011",
        "monitor_id": MONITOR_ID, "owner_id": "507f1f77bcf86cd799439012",
        "action": "restart_service", "policy_version": 2, "fencing_token": 3,
        "issued_at": now.isoformat().replace("+00:00", "Z"),
        "expires_at": (now + timedelta(minutes=5)).isoformat().replace("+00:00", "Z"),
        "dry_run": False,
    }
    payload.update(over)
    return payload


def _signed(**over: Any) -> dict[str, Any]:
    env = _envelope(**over)
    return {**env, "_signature": sign_envelope(env, SIGNING_KEY.encode())}


def _inspect(cid: str = CONTAINER_ID, labels: Optional[dict] = None, status: str = "running") -> dict[str, Any]:
    return {
        "Id": cid,
        "Config": {"Labels": labels if labels is not None else {
            "com.pulseguard.managed": "true", "com.pulseguard.monitor_id": MONITOR_ID,
        }},
        "State": {"Status": status, "Running": status == "running"},
    }


def _adapter(handler, **over: Any) -> DockerRemediationAdapter:
    kwargs: dict[str, Any] = dict(
        targets=parse_targets(TARGETS_JSON),
        transport=httpx.MockTransport(handler),
        signing_keys=[SIGNING_KEY.encode()],
    )
    kwargs.update(over)
    return DockerRemediationAdapter(**kwargs)


def _ok_handler(calls: list[str], inspect_status: int = 200, inspect_body: Optional[dict] = None, restart_status: int = 204):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}?{request.url.query}")
        if request.url.path.endswith("/restart"):
            return httpx.Response(restart_status)
        return httpx.Response(inspect_status, json=inspect_body if inspect_body is not None else _inspect())
    return handler


def _run(coro):
    return asyncio.run(coro)


# ------------------------------------------------------------------ config

def test_parse_targets_strict():
    targets = parse_targets(TARGETS_JSON)
    assert targets[MONITOR_ID].container_id == CONTAINER_ID
    for bad in (
        '[{"monitor_id":"x","container_id":"abc"}]',
        '[{"monitor_id":"%s","container_id":"%s","command":"id"}]' % (MONITOR_ID, CONTAINER_ID),
        '[{"monitor_id":"%s","container_id":"%s"},{"monitor_id":"%s","container_id":"%s"}]' % (MONITOR_ID, CONTAINER_ID, MONITOR_ID, CONTAINER_ID),
        'not-json',
        '{"monitor_id":"%s"}' % MONITOR_ID,
    ):
        with pytest.raises(ValueError):
            parse_targets(bad)
    assert parse_targets(None) == {}


def test_settings_docker_validation():
    with pytest.raises(ValidationError):
        make_settings(docker_remediation_enabled=True)  # no targets
    with pytest.raises(ValidationError):
        make_settings(docker_remediation_enabled=True, docker_remediation_targets=TARGETS_JSON, docker_socket_path="relative.sock")
    with pytest.raises(ValidationError):
        make_settings(docker_remediation_targets='[{"monitor_id":"bad","container_id":"abc"}]')
    s = make_settings(docker_remediation_enabled=True, docker_remediation_targets=TARGETS_JSON)
    assert s.docker_remediation_enabled is True and s.docker_api_version == "v1.43"


# ------------------------------------------------------------------ adapter

def test_valid_restart_flow():
    calls: list[str] = []
    adapter = _adapter(_ok_handler(calls))
    result = _run(adapter.execute(_signed()))
    assert result["docker_restart_accepted"] is True
    assert "/json" in calls[0] and "/restart" in calls[1] and "t=10" in calls[1]
    assert CONTAINER_ID not in result["summary"]


def test_invalid_signature_never_contacts_docker():
    calls: list[str] = []
    adapter = _adapter(_ok_handler(calls))
    env = _signed()
    env["action"] = "purge_cache"  # tamper after signing
    with pytest.raises(DockerAdapterError):
        _run(adapter.execute(env))
    env2 = _signed()
    env2["_signature"] = "0" * 64
    with pytest.raises(DockerAdapterError):
        _run(adapter.execute(env2))
    assert calls == []


def test_expired_envelope_rejected_before_docker():
    calls: list[str] = []
    adapter = _adapter(_ok_handler(calls))
    past = datetime.now(timezone.utc) - timedelta(minutes=10)
    env = _signed(issued_at=past.isoformat().replace("+00:00", "Z"),
                  expires_at=(past + timedelta(minutes=5)).isoformat().replace("+00:00", "Z"))
    with pytest.raises(DockerAdapterError):
        _run(adapter.execute(env))
    assert calls == []


def test_wrong_monitor_and_disabled_and_kill_switch():
    calls: list[str] = []
    adapter = _adapter(_ok_handler(calls))
    with pytest.raises(DockerAdapterError):
        _run(adapter.execute(_signed(monitor_id="66a1b2c3d4e5f6a7b8c9d9999")))
    assert calls == []

    disabled = _adapter(_ok_handler(calls))
    disabled._targets = {MONITOR_ID: parse_targets(TARGETS_JSON)[MONITOR_ID].__class__(
        monitor_id=MONITOR_ID, container_id=CONTAINER_ID, enabled=False)}
    with pytest.raises(DockerAdapterError):
        _run(disabled.execute(_signed()))

    killed = _adapter(_ok_handler(calls), kill_switch_active=True)
    with pytest.raises(DockerAdapterError):
        _run(killed.execute(_signed()))
    assert calls == []


def test_inspect_rejections():
    # Missing managed label.
    body = _inspect(labels={"com.pulseguard.monitor_id": MONITOR_ID})
    with pytest.raises(DockerAdapterError):
        _run(_adapter(_ok_handler([], inspect_body=body)).execute(_signed()))
    # Wrong monitor label.
    body = _inspect(labels={"com.pulseguard.managed": "true", "com.pulseguard.monitor_id": "66a1b2c3d4e5f6a7b8c9d9999"})
    with pytest.raises(DockerAdapterError):
        _run(_adapter(_ok_handler([], inspect_body=body)).execute(_signed()))
    # Identity mismatch.
    with pytest.raises(DockerAdapterError):
        _run(_adapter(_ok_handler([], inspect_body=_inspect(cid="b" * 64))).execute(_signed()))
    # Stopped container.
    with pytest.raises(DockerAdapterError):
        _run(_adapter(_ok_handler([], inspect_body=_inspect(status="exited"))).execute(_signed()))
    # 404 inspect.
    with pytest.raises(DockerAdapterError):
        _run(_adapter(_ok_handler([], inspect_status=404)).execute(_signed()))


def test_socket_unavailable_and_connect_error():
    def handler(request):
        raise httpx.ConnectError("no socket", request=request)
    with pytest.raises(DockerUnavailable):
        _run(_adapter(handler).execute(_signed()))


def test_restart_rejections_known():
    calls: list[str] = []
    with pytest.raises(DockerAdapterError) as ei:
        _run(_adapter(_ok_handler(calls, restart_status=500)).execute(_signed()))
    assert ei.value.category == "docker_error"
    with pytest.raises(DockerAdapterError):
        _run(_adapter(_ok_handler([], restart_status=304)).execute(_signed()))


def test_restart_timeout_is_outcome_unknown_not_retried():
    attempts = {"n": 0}
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/restart"):
            attempts["n"] += 1
            raise httpx.ReadTimeout("lost", request=request)
        return httpx.Response(200, json=_inspect())
    with pytest.raises(DockerOutcomeUnknown) as ei:
        _run(_adapter(handler).execute(_signed()))
    assert ei.value.category == "docker_outcome_unknown"
    assert attempts["n"] == 1  # exactly one restart attempt, no blind retry


def test_invalid_action_and_dry_run_and_fencing():
    calls: list[str] = []
    adapter = _adapter(_ok_handler(calls))
    with pytest.raises(DockerAdapterError):
        _run(adapter.execute(_signed(action="purge_cache")))
    with pytest.raises(DockerAdapterError):
        _run(adapter.execute(_signed(dry_run=True)))
    with pytest.raises(DockerAdapterError):
        _run(adapter.execute(_signed(fencing_token=0)))
    assert calls == []


# ------------------------------------------------------- end-to-end (mocked)

async def _noop(_s: Any) -> None:
    return None


async def _noop_register(_s: Any, _st: Any) -> None:
    return None


@pytest.fixture
def db() -> FakeDatabase:
    return FakeDatabase()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, db: FakeDatabase, tmp_path) -> Iterator[TestClient]:
    def fake_get_collection(name: str):
        return db.get_collection(name)

    for mod in (auth_module, monitors_module, intel_module, incidents_module, aiops_module, rem_module):
        monkeypatch.setattr(mod, "get_collection", fake_get_collection, raising=False)

    sock = tmp_path / "docker.sock"
    sock.write_text("")

    async def initialize() -> None:
        return None

    async def shutdown() -> None:
        return None

    app = create_app(
        settings=make_settings(
            docker_remediation_enabled=True,
            docker_remediation_targets=TARGETS_JSON,
            docker_socket_path=str(sock),
        ),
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


def _monitor(db: FakeDatabase, uid: ObjectId) -> ObjectId:
    # Monitor id must match the configured mapping used in these tests.
    mid = ObjectId(MONITOR_ID)
    db.get_collection("monitors").documents.append({
        "_id": mid, "user_id": uid, "name": "API", "url": "https://api.example.com/health",
        "alert_email": "a@example.com", "interval_minutes": 5, "timeout_seconds": 5,
        "success_status_codes": [200], "failure_status_codes": [500],
        "consecutive_failure_threshold": 3, "status": "DOWN", "status_visible": False,
        "consecutive_failed_checks": 5, "created_at": NOW, "updated_at": NOW,
    })
    db.get_collection("incidents").documents.append({
        "_id": ObjectId(), "monitor_id": mid, "user_id": uid, "status": "OPEN",
        "start_time": NOW - timedelta(minutes=20), "end_time": None, "downtime_seconds": None,
        "created_at": NOW, "resolved_at": None, "updated_at": NOW,
    })
    return mid


def _real_policy(client, headers, mid):
    return client.put(f"/api/monitors/{mid}/remediation-policy", headers=headers, json={
        "enabled": True, "dry_run": False, "confirm_real_execution": True,
        "allowed_actions": ["restart_service"], "trigger_min_severity": "INFO",
        "trigger_required_consecutive_failures": 3, "trigger_require_open_incident": True,
        "max_attempts": 3, "attempt_window_minutes": 60, "cooldown_seconds": 600,
        "execution_timeout_seconds": 30, "require_human_approval": True,
    })


def test_catalog_reports_docker_configured(client, db):
    uid = _user(db, "alice")
    r = client.get("/api/remediation-catalog", headers=_headers(uid))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["real_execution_available"] is True
    restart = next(a for a in body["actions"] if a["id"] == "restart_service")
    assert restart["adapter_status"] == "configured"
    purge = next(a for a in body["actions"] if a["id"] == "purge_cache")
    assert purge["adapter_status"] == "not_configured"
    assert CONTAINER_ID not in r.text and "docker.sock" not in r.text


def test_end_to_end_dry_and_real_restart_via_mock_transport(client, db, monkeypatch):
    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid)
    calls: list[str] = []
    adapter = _adapter(_ok_handler(calls))
    monkeypatch.setattr(rem_module, "adapter_for", lambda action, settings=None: adapter if action == "restart_service" else None)

    assert _real_policy(client, h, mid).status_code == 200
    r = client.post(f"/api/monitors/{mid}/remediation-executions/evaluate", headers=h)
    assert r.status_code == 200, r.text
    ex = r.json()["execution"]
    assert ex["state"] == "AWAITING_APPROVAL" and calls == []  # nothing before approval

    r = client.post(f"/api/remediation-executions/{ex['id']}/approve", headers=h)
    assert r.status_code == 200, r.text
    approved = r.json()
    assert approved["state"] == "VERIFICATION_PENDING"
    assert approved["execution_result"] == "succeeded"
    assert approved["recovery_result"] == "unknown" and approved["service_recovered"] is None
    assert len([c for c in calls if "/restart" in c]) == 1

    # Incident NOT resolved by adapter.
    incident = db.get_collection("incidents").documents[0]
    assert incident["status"] == "OPEN"

    # Two("") successful checks -> VERIFIED via existing lifecycle.
    ex_doc = db.get_collection("remediation_executions").documents[0]
    completed = ex_doc["completed_at"]
    for i in range(2):
        db.get_collection("ping_logs").documents.append({
            "_id": ObjectId(), "monitor_id": mid,
            "checked_at": completed + timedelta(minutes=1 + i),
            "latency_ms": 100.0, "is_failure": False,
        })
    r = client.get(f"/api/remediation-executions/{ex['id']}", headers=h)
    assert r.json()["state"] == "VERIFIED" and r.json()["service_recovered"] is True
    assert CONTAINER_ID not in r.text


def test_end_to_end_unknown_outcome_not_retried(client, db, monkeypatch):
    uid = _user(db, "alice")
    h = _headers(uid)
    mid = _monitor(db, uid)
    attempts = {"n": 0}
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/restart"):
            attempts["n"] += 1
            raise httpx.ReadTimeout("lost", request=request)
        return httpx.Response(200, json=_inspect())
    adapter = _adapter(handler)
    monkeypatch.setattr(rem_module, "adapter_for", lambda action, settings=None: adapter if action == "restart_service" else None)
    assert _real_policy(client, h, mid).status_code == 200
    ex = client.post(f"/api/monitors/{mid}/remediation-executions/evaluate", headers=h).json()["execution"]
    r = client.post(f"/api/remediation-executions/{ex['id']}/approve", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "FAILED" and r.json()["failure_category"] == "docker_outcome_unknown"
    assert attempts["n"] == 1
