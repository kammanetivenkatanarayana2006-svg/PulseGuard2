"""Agent key + ingestion tests, including the standalone agent helpers."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Iterator, Optional

import pytest
from bson import ObjectId
from fastapi.testclient import TestClient

import backend.agent as agent_module
import backend.auth as auth_module
import backend.monitors as monitors_module
from backend.agent import (
    AgentIngestRequest,
    agent_key_matches,
    generate_agent_key,
    hash_agent_key,
)
from backend.config import Settings
from backend.errors import ApiError
from backend.main import create_app
from backend.rate_limit import AGENT_INGEST_RATE_LIMIT, rule_for_path
from backend.security import create_access_token
from fake_db import FakeDatabase

FAKE_MONGODB_URI = "mongodb://user:fake-test-secret@127.0.0.1:27017"
FAKE_JWT_SECRET = "test-jwt-secret-for-foundation-tests-32"


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "app_env": "test",
        "mongodb_uri": FAKE_MONGODB_URI,
        "jwt_secret": FAKE_JWT_SECRET,
    }
    values.update(overrides)
    return Settings(**values)


async def _noop(_scheduler: Any) -> None:
    return None


async def _noop_register(_scheduler: Any, _settings: Any) -> None:
    return None


@pytest.fixture
def agent_db() -> FakeDatabase:
    return FakeDatabase()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, agent_db: FakeDatabase) -> Iterator[TestClient]:
    def fake_get_collection(name: str):
        return agent_db.get_collection(name)

    monkeypatch.setattr(auth_module, "get_collection", fake_get_collection)
    monkeypatch.setattr(agent_module, "get_collection", fake_get_collection)
    monkeypatch.setattr(monitors_module, "get_collection", fake_get_collection)

    async def inline_transaction(callback: Any) -> Any:
        # FakeDatabase has no sessions; the deterministic race test below
        # exercises the transaction fence directly.
        return await callback(object())

    monkeypatch.setattr(agent_module, "run_in_transaction", inline_transaction)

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
    with TestClient(app) as test_client:
        yield test_client


def _add_user(db: FakeDatabase, username: str = "alice") -> ObjectId:
    user_id = ObjectId()
    now = datetime.now(timezone.utc)
    db.get_collection("users").documents.append(
        {
            "_id": user_id,
            "username": username,
            "email": f"{username}@example.com",
            "password_hash": "$argon2id$unused",
            "role": "user",
            "status_page_public": False,
            "created_at": now,
            "updated_at": now,
        }
    )
    return user_id


def _headers(db: FakeDatabase, user_id: ObjectId) -> dict[str, str]:
    token, _ = create_access_token(user_id=user_id, role="user", settings=make_settings())
    return {"Authorization": f"Bearer {token}"}


def _add_monitor(db: FakeDatabase, user_id: ObjectId, *, status: str = "UP") -> ObjectId:
    monitor_id = ObjectId()
    now = datetime.now(timezone.utc)
    db.get_collection("monitors").documents.append(
        {
            "_id": monitor_id,
            "user_id": user_id,
            "name": "Host API",
            "url": "https://api.example.com/health",
            "alert_email": "alice@example.com",
            "interval_minutes": 5,
            "timeout_seconds": 5,
            "success_status_codes": [200],
            "failure_status_codes": [500],
            "consecutive_failure_threshold": 3,
            "status": status,
            "created_at": now,
            "updated_at": now,
        }
    )
    return monitor_id


def _telemetry(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "cpu_percent": 12.5,
        "ram_percent": 40.0,
        "disk_percent": 55.0,
        "net_connections": 7,
    }
    payload.update(overrides)
    return payload


def _create_key(client: TestClient, headers: dict[str, str], monitor_id: ObjectId) -> str:
    response = client.post(f"/api/monitors/{monitor_id}/agent-key", headers=headers)
    assert response.status_code == 201
    return response.json()["agent_key"]


def test_key_generation_hash_only_storage_and_no_exposure(client, agent_db):
    user_id = _add_user(agent_db)
    monitor_id = _add_monitor(agent_db, user_id)
    headers = _headers(agent_db, user_id)
    key = _create_key(client, headers, monitor_id)
    assert key.startswith("pgagent_")
    stored = agent_db.get_collection("monitors").documents[0]
    assert stored["agent_key_hash"] == hash_agent_key(key)
    assert stored["agent_key_hash"] != key
    assert agent_key_matches(key, stored["agent_key_hash"]) is True
    assert agent_key_matches("pgagent_wrong", stored["agent_key_hash"]) is False
    assert agent_key_matches(key, None) is False
    # Ordinary monitor reads never expose key or hash. (The monitors
    # router is exercised through the same app's read endpoint.)
    response = client.get(f"/api/monitors/{monitor_id}", headers=headers)
    assert response.status_code == 200
    assert key not in response.text
    assert stored["agent_key_hash"] not in response.text


def test_generate_agent_key_unique():
    keys = {generate_agent_key() for _ in range(20)}
    assert len(keys) == 20
    assert all(k.startswith("pgagent_") for k in keys)


def test_valid_ingestion_persists_metrics(client, agent_db):
    user_id = _add_user(agent_db)
    monitor_id = _add_monitor(agent_db, user_id)
    key = _create_key(client, _headers(agent_db, user_id), monitor_id)
    response = client.post(
        "/api/agent/ingest", json=_telemetry(), headers={"X-Agent-Key": key}
    )
    assert response.status_code == 201
    assert response.json() == {"status": "accepted", "monitor_id": str(monitor_id)}
    docs = agent_db.get_collection("agent_metrics").documents
    assert len(docs) == 1
    assert docs[0]["monitor_id"] == monitor_id
    assert docs[0]["cpu_percent"] == 12.5
    assert docs[0]["recorded_at"] is not None


def test_ingest_cannot_write_after_monitor_deletion_commits(monkeypatch, agent_db):
    """Force the interleaving: request authenticated, deletion commits,
    then the fenced monitor update resumes."""
    user_id = _add_user(agent_db)
    monitor_id = _add_monitor(agent_db, user_id)
    key = "pgagent_deterministic_race_key"
    agent_db.get_collection("monitors").documents[0]["agent_key_hash"] = hash_agent_key(key)

    async def inline_transaction(callback: Any) -> Any:
        return await callback(object())

    monkeypatch.setattr(agent_module, "run_in_transaction", inline_transaction)
    real_monitors = agent_db.get_collection("monitors")
    update_entered = asyncio.Event()
    release_update = asyncio.Event()

    class BlockingMonitors:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

        async def update_one(self, *args: Any, **kwargs: Any) -> Any:
            update_entered.set()
            await release_update.wait()
            return await real_monitors.update_one(*args, **kwargs)

    def blocking_get_collection(name: str) -> Any:
        collection = agent_db.get_collection(name)
        return BlockingMonitors(collection) if name == "monitors" else collection

    monkeypatch.setattr(agent_module, "get_collection", blocking_get_collection)

    async def exercise() -> None:
        request = asyncio.create_task(
            agent_module.ingest_agent_metrics(
                AgentIngestRequest(
                    cpu_percent=1,
                    ram_percent=2,
                    disk_percent=3,
                    net_connections=4,
                ),
                SimpleNamespace(
                    app=SimpleNamespace(state=SimpleNamespace(rate_limiter=None))
                ),
                x_agent_key=key,
            )
        )
        await asyncio.wait_for(update_entered.wait(), timeout=2)
        # Committed account deletion + post-commit cleanup.
        agent_db.get_collection("monitors").documents.clear()
        agent_db.get_collection("agent_metrics").documents.clear()
        release_update.set()
        with pytest.raises(ApiError) as info:
            await asyncio.wait_for(request, timeout=2)
        assert info.value.code == "invalid_agent_key"
        assert agent_db.get_collection("agent_metrics").documents == []

    asyncio.run(exercise())


def test_invalid_missing_and_revoked_keys_rejected(client, agent_db):
    user_id = _add_user(agent_db)
    monitor_id = _add_monitor(agent_db, user_id)
    headers = _headers(agent_db, user_id)
    key = _create_key(client, headers, monitor_id)
    for bad_headers in ({}, {"X-Agent-Key": "pgagent_nope"}, {"X-Agent-Key": "Bearer abc"}):
        response = client.post("/api/agent/ingest", json=_telemetry(), headers=bad_headers)
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "invalid_agent_key"
    assert agent_db.get_collection("agent_metrics").documents == []

    revoke = client.delete(f"/api/monitors/{monitor_id}/agent-key", headers=headers)
    assert revoke.status_code == 204
    response = client.post(
        "/api/agent/ingest", json=_telemetry(), headers={"X-Agent-Key": key}
    )
    assert response.status_code == 401


def test_rotated_key_invalidates_old_key(client, agent_db):
    user_id = _add_user(agent_db)
    monitor_id = _add_monitor(agent_db, user_id)
    headers = _headers(agent_db, user_id)
    old_key = _create_key(client, headers, monitor_id)
    new_key = _create_key(client, headers, monitor_id)
    assert old_key != new_key
    assert (
        client.post("/api/agent/ingest", json=_telemetry(), headers={"X-Agent-Key": old_key}).status_code
        == 401
    )
    assert (
        client.post("/api/agent/ingest", json=_telemetry(), headers={"X-Agent-Key": new_key}).status_code
        == 201
    )


def test_wrong_owner_cannot_rotate_or_revoke(client, agent_db):
    owner_id = _add_user(agent_db, "alice")
    other_id = _add_user(agent_db, "bob")
    monitor_id = _add_monitor(agent_db, owner_id)
    other_headers = _headers(agent_db, other_id)
    assert client.post(f"/api/monitors/{monitor_id}/agent-key", headers=other_headers).status_code == 404
    assert client.delete(f"/api/monitors/{monitor_id}/agent-key", headers=other_headers).status_code == 404
    assert "agent_key_hash" not in agent_db.get_collection("monitors").documents[0]


def test_paused_monitor_rejects_ingestion_conflict(client, agent_db):
    user_id = _add_user(agent_db)
    monitor_id = _add_monitor(agent_db, user_id, status="PAUSED")
    key = _create_key(client, _headers(agent_db, user_id), monitor_id)
    response = client.post(
        "/api/agent/ingest", json=_telemetry(), headers={"X-Agent-Key": key}
    )
    assert response.status_code == 409


def test_malformed_telemetry_rejected(client, agent_db):
    user_id = _add_user(agent_db)
    monitor_id = _add_monitor(agent_db, user_id)
    key = _create_key(client, _headers(agent_db, user_id), monitor_id)
    headers = {"X-Agent-Key": key}
    bad_payloads = [
        _telemetry(cpu_percent=150),
        _telemetry(ram_percent=-1),
        _telemetry(net_connections=-3),
        _telemetry(disk_percent="high"),
        {k: v for k, v in _telemetry().items() if k != "ram_percent"},
        _telemetry(unexpected=1),
        _telemetry(recorded_at="not-a-date"),
        _telemetry(
            recorded_at=(datetime.now(timezone.utc) + timedelta(hours=2)).isoformat().replace("+00:00", "Z")
        ),
    ]
    for payload in bad_payloads:
        response = client.post("/api/agent/ingest", json=payload, headers=headers)
        assert response.status_code == 422, payload
    assert agent_db.get_collection("agent_metrics").documents == []


def test_agent_rate_limit_rule():
    assert rule_for_path("/api/agent/ingest") == ("agent_ingest", AGENT_INGEST_RATE_LIMIT)


def test_standalone_agent_collect_and_send():
    import agent.pulse_agent as standalone

    metrics = standalone.collect_metrics("/")
    assert 0 <= metrics["cpu_percent"] <= 100
    assert 0 <= metrics["ram_percent"] <= 100
    assert 0 <= metrics["disk_percent"] <= 100
    assert isinstance(metrics["net_connections"], int)
    assert metrics["net_connections"] >= 0

    captured: dict[str, Any] = {}

    class FakeResponse:
        status = 201

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_opener(request, timeout=None):
        captured["timeout"] = timeout
        captured["headers"] = {k.lower(): v for k, v in request.header_items()}
        captured["body"] = json.loads(request.data.decode("utf-8"))
        return FakeResponse()

    status = standalone.send_metrics(
        "https://example.com/api/agent/ingest", "pgagent_secret", metrics, opener=fake_opener
    )
    assert status == 201
    assert captured["headers"]["x-agent-key"] == "pgagent_secret"
    assert captured["body"]["cpu_percent"] == metrics["cpu_percent"]


def test_standalone_agent_endpoint_validation():
    import agent.pulse_agent as standalone

    assert standalone.validate_endpoint("https://example.com/api/agent/ingest")
    assert standalone.validate_endpoint("http://localhost:8000/api/agent/ingest")
    with pytest.raises(ValueError):
        standalone.validate_endpoint("http://example.com/api/agent/ingest")
    with pytest.raises(ValueError):
        standalone.validate_endpoint("ftp://example.com/x")


def test_hash_agent_key_deterministic_digest():
    digest = hash_agent_key("pgagent_test")
    assert digest == hash_agent_key("pgagent_test")
    assert digest != hash_agent_key("pgagent_other")
    assert len(digest) == 64


# ---------------------------------------------------------------------------
# Phase 2 agent trust-boundary regressions
# ---------------------------------------------------------------------------


def test_ingest_rejects_arbitrarily_old_recorded_at(client, agent_db):
    user_id = _add_user(agent_db)
    monitor_id = _add_monitor(agent_db, user_id)
    key = _create_key(client, _headers(agent_db, user_id), monitor_id)
    headers = {"X-Agent-Key": key}
    ancient = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat().replace("+00:00", "Z")
    response = client.post(
        "/api/agent/ingest", json=_telemetry(recorded_at=ancient), headers=headers
    )
    assert response.status_code == 422
    assert agent_db.get_collection("agent_metrics").documents == []

    # Within the documented 24h skew bound, delayed telemetry is kept
    # with its agent-reported time intact (never silently rewritten).
    delayed = (datetime.now(timezone.utc) - timedelta(hours=23)).isoformat().replace("+00:00", "Z")
    ok = client.post(
        "/api/agent/ingest", json=_telemetry(recorded_at=delayed), headers=headers
    )
    assert ok.status_code == 201
    docs = agent_db.get_collection("agent_metrics").documents
    assert len(docs) == 1
    assert docs[0]["recorded_at"].isoformat().replace("+00:00", "Z") == delayed
    assert docs[0]["received_at"] > docs[0]["recorded_at"]


def test_ingest_rejects_non_finite_numbers(client, agent_db):
    user_id = _add_monitor(agent_db, _add_user(agent_db))
    key = _create_key(client, _headers(agent_db, agent_db.get_collection("users").documents[0]["_id"]), user_id)
    for bad in ("NaN", "Infinity", "-Infinity"):
        # Raw JSON tokens: httpx's json= serializer refuses non-finite
        # floats client-side, so send the literal wire form.
        raw = (
            '{"cpu_percent": ' + bad + ', "ram_percent": 40.0,'
            ' "disk_percent": 55.0, "net_connections": 7}'
        )
        response = client.post(
            "/api/agent/ingest",
            content=raw,
            headers={"X-Agent-Key": key, "Content-Type": "application/json"},
        )
        assert response.status_code == 422, bad
    assert agent_db.get_collection("agent_metrics").documents == []


def test_ingest_per_monitor_budget_keyed_by_monitor(client, agent_db):
    user_id = _add_user(agent_db)
    first = _add_monitor(agent_db, user_id)
    second = _add_monitor(agent_db, user_id)
    headers = _headers(agent_db, user_id)
    key_one = _create_key(client, headers, first)
    key_two = _create_key(client, headers, second)

    limiter = client.app.state.rate_limiter  # type: ignore[attr-defined]
    assert client.post(
        "/api/agent/ingest", json=_telemetry(), headers={"X-Agent-Key": key_one}
    ).status_code == 201
    assert f"agent_monitor:{first}" in limiter._buckets
    assert f"agent_monitor:{second}" not in limiter._buckets

    assert client.post(
        "/api/agent/ingest", json=_telemetry(), headers={"X-Agent-Key": key_two}
    ).status_code == 201
    assert f"agent_monitor:{second}" in limiter._buckets

    # Unknown keys create no per-monitor state.
    before = set(limiter._buckets)
    assert client.post(
        "/api/agent/ingest", json=_telemetry(), headers={"X-Agent-Key": "pgagent_nope"}
    ).status_code == 401
    assert set(limiter._buckets) == before
