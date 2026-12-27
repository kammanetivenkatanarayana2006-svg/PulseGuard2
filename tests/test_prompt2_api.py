"""Prompt 2 API contract tests: assertion config validation + clearing."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
from typing import Any, Iterator

import pytest
from bson import ObjectId
from fastapi.testclient import TestClient

import backend.auth as auth_module
import backend.monitors as monitors_module
from backend.config import Settings
from backend.main import create_app
from backend.security import create_access_token
from fake_db import FakeDatabase

FAKE_MONGODB_URI = "mongodb://user:fake-test-secret@127.0.0.1:27017"
FAKE_JWT_SECRET = "test-jwt-secret-for-foundation-tests-32"
ENCRYPTION_KEY = base64.b64encode(b"m" * 32).decode("ascii")


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "app_env": "test",
        "mongodb_uri": FAKE_MONGODB_URI,
        "jwt_secret": FAKE_JWT_SECRET,
        "secret_encryption_keys": ENCRYPTION_KEY,
    }
    values.update(overrides)
    return Settings(**values)


async def _noop(_s: Any) -> None:
    return None


async def _noop_register(_s: Any, _settings: Any) -> None:
    return None


@pytest.fixture
def api_db() -> FakeDatabase:
    return FakeDatabase()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, api_db: FakeDatabase) -> Iterator[TestClient]:
    def fake_get_collection(name: str):
        return api_db.get_collection(name)

    monkeypatch.setattr(auth_module, "get_collection", fake_get_collection)
    monkeypatch.setattr(monitors_module, "get_collection", fake_get_collection)

    async def fake_sync(monitor: Any, *, monitor_id: Any = None) -> bool:
        del monitor, monitor_id
        return True

    monkeypatch.setattr(monitors_module, "sync_monitor_job", fake_sync)

    async def fake_resolve(hostname: str, port: int) -> list[str]:
        del hostname, port
        return ["93.184.216.34"]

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
        aggregation_job_registrar=_noop_register,
    )
    with TestClient(app) as test_client:
        yield test_client


def _headers(db: FakeDatabase) -> dict[str, str]:
    user_id = ObjectId()
    now = datetime.now(timezone.utc)
    db.get_collection("users").documents.append(
        {
            "_id": user_id,
            "username": "alice",
            "email": "alice@example.com",
            "password_hash": "$argon2id$unused",
            "role": "user",
            "status_page_public": False,
            "created_at": now,
            "updated_at": now,
        }
    )
    token, _ = create_access_token(user_id=user_id, role="user", settings=make_settings())
    return {"Authorization": f"Bearer {token}"}


def _payload(**overrides: Any) -> dict[str, Any]:
    payload = {
        "name": "Primary API",
        "url": "https://api.example.com/health",
        "alert_email": "alice@example.com",
    }
    payload.update(overrides)
    return payload


def test_create_with_keyword_assertion(client, api_db):
    headers = _headers(api_db)
    response = client.post(
        "/api/monitors",
        headers=headers,
        json=_payload(assertion_type="keyword", expected_keyword="healthy"),
    )
    assert response.status_code == 201
    body = response.json()
    assert body["assertion_type"] == "keyword"
    assert body["expected_keyword"] == "healthy"
    assert body["expected_json_path"] is None
    stored = api_db.get_collection("monitors").documents[0]
    assert stored["assertion_type"] == "keyword"


def test_create_with_json_assertion(client, api_db):
    headers = _headers(api_db)
    response = client.post(
        "/api/monitors",
        headers=headers,
        json=_payload(
            assertion_type="json",
            expected_json_path="data.status",
            expected_json_value="ok",
        ),
    )
    assert response.status_code == 201
    assert response.json()["expected_json_value"] == "ok"


@pytest.mark.parametrize(
    "overrides",
    [
        {"assertion_type": "keyword"},  # missing keyword
        {"expected_keyword": "x"},  # keyword without type
        {"assertion_type": "json", "expected_json_path": "status"},  # missing value
        {"assertion_type": "json", "expected_json_value": "ok"},  # missing path
        {
            "assertion_type": "keyword",
            "expected_keyword": "x",
            "expected_json_path": "status",
            "expected_json_value": "ok",
        },
        {"assertion_type": "bogus", "expected_keyword": "x"},
        {"assertion_type": "json", "expected_json_path": "a..b", "expected_json_value": "1"},
        {"assertion_type": "json", "expected_json_path": "[0]", "expected_json_value": "1"},
        {"assertion_type": "json", "expected_json_path": ".status", "expected_json_value": "1"},
        {"assertion_type": "keyword", "expected_keyword": ""},
        {"assertion_type": "keyword", "expected_keyword": "x" * 501},
    ],
)
def test_invalid_assertion_configs_rejected(client, api_db, overrides):
    headers = _headers(api_db)
    response = client.post("/api/monitors", headers=headers, json=_payload(**overrides))
    assert response.status_code == 422
    assert api_db.get_collection("monitors").documents == []


def test_update_assertion_merge_clear_and_switch(client, api_db):
    headers = _headers(api_db)
    created = client.post(
        "/api/monitors",
        headers=headers,
        json=_payload(assertion_type="keyword", expected_keyword="healthy"),
    )
    monitor_id = created.json()["id"]

    # Partial update of the keyword only (type kept from stored doc).
    updated = client.put(
        f"/api/monitors/{monitor_id}",
        headers=headers,
        json={"expected_keyword": "ready"},
    )
    assert updated.status_code == 200
    assert updated.json()["expected_keyword"] == "ready"
    assert updated.json()["assertion_type"] == "keyword"

    # Conflicting merge (keyword value while type=json in storage) rejected.
    switched = client.put(
        f"/api/monitors/{monitor_id}",
        headers=headers,
        json={
            "assertion_type": "json",
            "expected_keyword": None,
            "expected_json_path": "status",
            "expected_json_value": "ok",
        },
    )
    assert switched.status_code == 200
    assert switched.json()["assertion_type"] == "json"
    assert switched.json()["expected_keyword"] is None

    # Explicit clear-all.
    cleared = client.put(
        f"/api/monitors/{monitor_id}",
        headers=headers,
        json={"assertion_type": None},
    )
    assert cleared.status_code == 200
    body = cleared.json()
    assert body["assertion_type"] is None
    assert body["expected_json_path"] is None
    assert body["expected_json_value"] is None
    stored = api_db.get_collection("monitors").documents[0]
    assert stored["assertion_type"] is None


def test_update_conflicting_assertion_rejected(client, api_db):
    headers = _headers(api_db)
    created = client.post(
        "/api/monitors",
        headers=headers,
        json=_payload(assertion_type="json", expected_json_path="status", expected_json_value="ok"),
    )
    monitor_id = created.json()["id"]
    # Setting a keyword while stored type is json (without clearing json fields) conflicts.
    response = client.put(
        f"/api/monitors/{monitor_id}",
        headers=headers,
        json={"expected_keyword": "x"},
    )
    assert response.status_code == 422
    stored = api_db.get_collection("monitors").documents[0]
    assert stored["assertion_type"] == "json"
    assert stored.get("expected_keyword") is None


def test_monitor_without_assertion_defaults_none(client, api_db):
    headers = _headers(api_db)
    response = client.post("/api/monitors", headers=headers, json=_payload())
    assert response.status_code == 201
    body = response.json()
    assert body["assertion_type"] is None
    assert body["ssl_days_remaining"] is None
    assert body["security_grade"] is None
    assert body["hsts_present"] is None
