"""Prompt 1 contract fixes: MonitorResponse fields, visibility, indexes."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
from typing import Any, Iterator, Optional

import pytest
from bson import ObjectId
from fastapi.testclient import TestClient

import backend.auth as auth_module
import backend.database as database_module
import backend.monitors as monitors_module
from backend.config import Settings
from backend.database import (
    AGENT_METRICS_TTL_SECONDS,
    MONITOR_DAILY_STATS_TTL_SECONDS,
    OTP_CODE_TTL_SECONDS,
    PING_LOG_TTL_SECONDS,
)
from backend.main import create_app
from backend.security import create_access_token
from fake_db import FakeDatabase

FAKE_MONGODB_URI = "mongodb://user:fake-test-secret@127.0.0.1:27017"
FAKE_JWT_SECRET = "test-jwt-secret-for-foundation-tests-32"
ENCRYPTION_KEY = base64.b64encode(b"m" * 32).decode("ascii")
PUBLIC_IP = "93.184.216.34"


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "app_env": "test",
        "mongodb_uri": FAKE_MONGODB_URI,
        "jwt_secret": FAKE_JWT_SECRET,
        "secret_encryption_keys": ENCRYPTION_KEY,
    }
    values.update(overrides)
    return Settings(**values)


async def _noop(_scheduler: Any) -> None:
    return None


async def _noop_register(_scheduler: Any, _settings: Any) -> None:
    return None


@pytest.fixture
def contract_db() -> FakeDatabase:
    return FakeDatabase()


@pytest.fixture
def client(
    monkeypatch: pytest.MonkeyPatch, contract_db: FakeDatabase
) -> Iterator[TestClient]:
    def fake_get_collection(name: str):
        return contract_db.get_collection(name)

    monkeypatch.setattr(auth_module, "get_collection", fake_get_collection)
    monkeypatch.setattr(monitors_module, "get_collection", fake_get_collection)

    async def fake_sync(monitor: Any, *, monitor_id: Any = None) -> bool:
        del monitor, monitor_id
        return True

    monkeypatch.setattr(monitors_module, "sync_monitor_job", fake_sync)

    async def fake_resolve(hostname: str, port: int) -> list[str]:
        del hostname, port
        return [PUBLIC_IP]

    import backend.url_validation as url_validation_module

    monkeypatch.setattr(url_validation_module, "_resolve_hostname", fake_resolve)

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


def _headers(user_id: ObjectId) -> dict[str, str]:
    token, _ = create_access_token(user_id=user_id, role="user", settings=make_settings())
    return {"Authorization": f"Bearer {token}"}


def _monitor_payload(**overrides: Any) -> dict[str, Any]:
    payload = {
        "name": "Primary API",
        "url": "https://api.example.com/health",
        "alert_email": "alice@example.com",
    }
    payload.update(overrides)
    return payload


def test_monitor_response_includes_last_fields_null_then_populated(client, contract_db):
    user_id = _add_user(contract_db)
    headers = _headers(user_id)
    created = client.post("/api/monitors", headers=headers, json=_monitor_payload())
    assert created.status_code == 201
    body = created.json()
    assert body["last_checked_at"] is None
    assert body["last_status_code"] is None
    assert body["last_latency_ms"] is None

    monitor_id = body["id"]
    checked_at = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    stored = contract_db.get_collection("monitors").documents[0]
    stored["last_checked_at"] = checked_at
    stored["last_status_code"] = 503
    stored["last_latency_ms"] = 42.5

    fetched = client.get(f"/api/monitors/{monitor_id}", headers=headers)
    assert fetched.status_code == 200
    fetched_body = fetched.json()
    assert fetched_body["last_checked_at"].startswith("2026-01-02T03:04:05")
    assert fetched_body["last_status_code"] == 503
    assert fetched_body["last_latency_ms"] == 42.5

    listed = client.get("/api/monitors", headers=headers)
    assert listed.json()[0]["last_status_code"] == 503

    updated = client.put(
        f"/api/monitors/{monitor_id}", headers=headers, json={"name": "Renamed"}
    )
    assert updated.status_code == 200
    assert updated.json()["last_latency_ms"] == 42.5


def test_monitor_status_visible_update_owner_only_and_not_implicit(client, contract_db):
    owner_id = _add_user(contract_db, "alice")
    other_id = _add_user(contract_db, "bob")
    owner_headers = _headers(owner_id)
    other_headers = _headers(other_id)
    created = client.post("/api/monitors", headers=owner_headers, json=_monitor_payload())
    assert created.status_code == 201
    monitor_id = created.json()["id"]
    stored = contract_db.get_collection("monitors").documents[0]
    assert stored["status_visible"] is False

    # Creation still rejects status_visible as a privileged field.
    rejected = client.post(
        "/api/monitors", headers=owner_headers, json=_monitor_payload(status_visible=True)
    )
    assert rejected.status_code == 422

    # Another user cannot change (or even see) this monitor.
    as_other = client.put(
        f"/api/monitors/{monitor_id}", headers=other_headers, json={"status_visible": True}
    )
    assert as_other.status_code == 404
    assert stored["status_visible"] is False

    # Explicit owner update works.
    updated = client.put(
        f"/api/monitors/{monitor_id}", headers=owner_headers, json={"status_visible": True}
    )
    assert updated.status_code == 200
    assert stored["status_visible"] is True

    # Unrelated updates do not change visibility implicitly.
    renamed = client.put(
        f"/api/monitors/{monitor_id}", headers=owner_headers, json={"name": "Still Visible"}
    )
    assert renamed.status_code == 200
    assert contract_db.get_collection("monitors").documents[0]["status_visible"] is True

    hidden = client.put(
        f"/api/monitors/{monitor_id}", headers=owner_headers, json={"status_visible": False}
    )
    assert hidden.status_code == 200
    assert contract_db.get_collection("monitors").documents[0]["status_visible"] is False


def test_user_status_page_visibility_update_owner_only(client, contract_db):
    alice_id = _add_user(contract_db, "alice")
    bob_id = _add_user(contract_db, "bob")
    alice_headers = _headers(alice_id)

    response = client.put(
        "/api/me/status-page", headers=alice_headers, json={"status_page_public": True}
    )
    assert response.status_code == 200
    assert response.json()["status_page_public"] is True
    assert response.json()["username"] == "alice"

    users = contract_db.get_collection("users").documents
    alice_doc = next(d for d in users if d["_id"] == alice_id)
    bob_doc = next(d for d in users if d["_id"] == bob_id)
    assert alice_doc["status_page_public"] is True
    assert bob_doc["status_page_public"] is False

    me = client.get("/api/me", headers=alice_headers)
    assert me.json()["status_page_public"] is True

    bad = client.put(
        "/api/me/status-page", headers=alice_headers, json={"status_page_public": "yes"}
    )
    assert bad.status_code == 422
    extra = client.put(
        "/api/me/status-page",
        headers=alice_headers,
        json={"status_page_public": True, "role": "admin"},
    )
    assert extra.status_code == 422

    # Unauthenticated cannot update anyone's visibility.
    assert (
        client.put("/api/me/status-page", json={"status_page_public": True}).status_code
        == 401
    )


def test_database_indexes_for_new_collections():
    indexes = database_module._INDEXES
    ttls = database_module._TTL_INDEXES

    assert indexes["agent_metrics"] == [
        ([("monitor_id", 1), ("recorded_at", 1)], {})
    ]
    assert ttls["agent_metrics"] == (
        [("recorded_at", 1)],
        {"expireAfterSeconds": AGENT_METRICS_TTL_SECONDS},
    )
    assert AGENT_METRICS_TTL_SECONDS == 30 * 24 * 60 * 60

    assert ([("email", 1)], {}) in indexes["otp_codes"]
    assert ttls["otp_codes"] == (
        [("expires_at", 1)],
        {"expireAfterSeconds": OTP_CODE_TTL_SECONDS},
    )
    assert OTP_CODE_TTL_SECONDS == 300

    assert indexes["monitor_daily_stats"] == [
        ([("monitor_id", 1), ("date", 1)], {"unique": True})
    ]
    assert MONITOR_DAILY_STATS_TTL_SECONDS == 90 * 24 * 60 * 60

    monitor_indexes = indexes["monitors"]
    assert ([("agent_key_hash", 1)], {"sparse": True}) in monitor_indexes

    # Pre-existing definitions are preserved.
    assert ttls["ping_logs"][1]["expireAfterSeconds"] == PING_LOG_TTL_SECONDS
    assert ([("username", 1)], {"unique": True}) in indexes["users"]
    assert any(
        opts.get("partialFilterExpression") == {"status": "OPEN"}
        for _keys, opts in indexes["incidents"]
    )
