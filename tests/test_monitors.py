"""Focused monitor CRUD tests with fake async Mongo collections.

DNS resolution is replaced with deterministic in-memory results. The
real URL syntax/SSRF validation logic is exercised.
"""

from __future__ import annotations

import base64
import re
import socket
from datetime import datetime, timezone
from typing import Any, Iterator, Optional

import pytest
from bson import ObjectId
from fastapi.testclient import TestClient
from pymongo.errors import PyMongoError

import backend.auth as auth_module
import backend.check_service as check_service_module
import backend.monitor_jobs as monitor_jobs_module
import backend.monitors as monitors_module
import backend.url_validation as url_validation_module
from backend.config import Settings
from backend.main import create_app
from backend.monitoring import MonitorCheckResult
from backend.security import create_access_token


async def _noop_reconcile(_scheduler: Any) -> None:
    return None


async def _noop_register(_scheduler: Any, _settings: Any) -> None:
    return None

FAKE_MONGODB_URI = "mongodb://user:fake-test-secret@127.0.0.1:27017"
FAKE_JWT_SECRET = "test-jwt-secret-for-foundation-tests-32"
PUBLIC_IP = "93.184.216.34"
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


class _Result:
    def __init__(self, **kwargs: Any) -> None:
        self.__dict__.update(kwargs)


class FakeCursor:
    def __init__(self, documents: list[dict[str, Any]]) -> None:
        self._documents = documents

    async def to_list(self, length: Optional[int] = None) -> list[dict[str, Any]]:
        del length
        return [dict(document) for document in self._documents]


class FakeCollection:
    def __init__(self, documents: Optional[list[dict[str, Any]]] = None) -> None:
        self.documents = [dict(document) for document in documents or []]
        self.fail_operation: Optional[str] = None

    def _fail_if_requested(self, operation: str) -> None:
        if self.fail_operation == operation:
            raise PyMongoError("simulated database failure with secret-marker")

    def _matches(self, document: dict[str, Any], query: dict[str, Any]) -> bool:
        for key, expected in query.items():
            if key == "$or":
                if not any(self._matches(document, clause) for clause in expected):
                    return False
                continue
            if isinstance(expected, dict) and "$regex" in expected:
                flags = re.IGNORECASE if expected.get("$options") == "i" else 0
                if re.search(expected["$regex"], str(document.get(key, "")), flags) is None:
                    return False
                continue
            if isinstance(expected, dict) and "$in" in expected:
                if document.get(key) not in expected["$in"]:
                    return False
                continue
            if document.get(key) != expected:
                return False
        return True

    async def find_one(self, query: dict[str, Any]) -> Optional[dict[str, Any]]:
        self._fail_if_requested("find_one")
        for document in self.documents:
            if self._matches(document, query):
                return dict(document)
        return None

    def find(self, query: dict[str, Any], projection: Optional[dict[str, Any]] = None) -> FakeCursor:
        del projection
        self._fail_if_requested("find")
        return FakeCursor([document for document in self.documents if self._matches(document, query)])

    async def insert_one(self, document: dict[str, Any]) -> _Result:
        self._fail_if_requested("insert_one")
        stored = dict(document)
        stored.setdefault("_id", ObjectId())
        self.documents.append(stored)
        return _Result(inserted_id=stored["_id"])

    async def update_one(self, query: dict[str, Any], update: dict[str, Any]) -> _Result:
        self._fail_if_requested("update_one")
        changes = update.get("$set", {})
        for document in self.documents:
            if self._matches(document, query):
                document.update(changes)
                return _Result(matched_count=1, modified_count=1)
        return _Result(matched_count=0, modified_count=0)

    async def delete_one(self, query: dict[str, Any]) -> _Result:
        self._fail_if_requested("delete_one")
        for index, document in enumerate(self.documents):
            if self._matches(document, query):
                del self.documents[index]
                return _Result(deleted_count=1)
        return _Result(deleted_count=0)

    async def delete_many(self, query: dict[str, Any]) -> _Result:
        self._fail_if_requested("delete_many")
        remaining = [document for document in self.documents if not self._matches(document, query)]
        deleted = len(self.documents) - len(remaining)
        self.documents = remaining
        return _Result(deleted_count=deleted)


class FakeDatabase:
    def __init__(self) -> None:
        self.collections: dict[str, FakeCollection] = {}

    def get_collection(self, name: str) -> FakeCollection:
        return self.collections.setdefault(name, FakeCollection())


@pytest.fixture
def fake_database() -> FakeDatabase:
    return FakeDatabase()


@pytest.fixture
def dns_results() -> dict[str, list[str]]:
    return {
        "example.com": [PUBLIC_IP],
        "api.example.com": [PUBLIC_IP],
        "changed.example.com": [PUBLIC_IP],
        "private.example.com": ["10.0.0.5"],
        "mixed.example.com": [PUBLIC_IP, "192.168.1.10"],
    }


@pytest.fixture
def client(
    monkeypatch: pytest.MonkeyPatch,
    fake_database: FakeDatabase,
    dns_results: dict[str, list[str]],
) -> Iterator[TestClient]:
    def fake_get_collection(name: str) -> FakeCollection:
        return fake_database.get_collection(name)

    async def fake_resolve(hostname: str, port: int) -> list[str]:
        del port
        if hostname == "missing.example.com":
            raise socket.gaierror("simulated DNS failure")
        return dns_results.get(hostname, [PUBLIC_IP])

    monkeypatch.setattr(auth_module, "get_collection", fake_get_collection)
    monkeypatch.setattr(monitors_module, "get_collection", fake_get_collection)
    monkeypatch.setattr(check_service_module, "get_collection", fake_get_collection)

    async def default_sync(monitor: Any, *, monitor_id: Any = None) -> bool:
        del monitor, monitor_id
        return True

    monkeypatch.setattr(monitors_module, "sync_monitor_job", default_sync)
    monkeypatch.setattr(url_validation_module, "_resolve_hostname", fake_resolve)

    async def initialize() -> None:
        return None

    async def shutdown() -> None:
        return None

    app = create_app(
        settings=make_settings(),
        database_initializer=initialize,
        database_shutdown=shutdown,
        monitor_jobs_reconciler=_noop_reconcile,
        notification_job_registrar=_noop_register,
    )
    with TestClient(app) as test_client:
        yield test_client


def _user_document(user_id: ObjectId, username: str = "alice") -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    return {
        "_id": user_id,
        "username": username,
        "email": f"{username}@example.com",
        "password_hash": "$argon2id$not-used-by-monitor-tests",
        "role": "user",
        "status_page_public": False,
        "created_at": now,
        "updated_at": now,
    }


def _auth_headers(fake_database: FakeDatabase, username: str = "alice") -> dict[str, str]:
    user_id = ObjectId()
    fake_database.get_collection("users").documents.append(_user_document(user_id, username))
    token, _ = create_access_token(user_id=user_id, role="user", settings=make_settings())
    return {"Authorization": f"Bearer {token}"}


def _monitor_document(user_id: ObjectId, **overrides: Any) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    document: dict[str, Any] = {
        "_id": ObjectId(),
        "user_id": user_id,
        "name": "Primary API",
        "url": "https://api.example.com/health",
        "alert_email": "alice@example.com",
        "interval_minutes": 5,
        "timeout_seconds": 5,
        "success_status_codes": list(range(200, 300)),
        "failure_status_codes": [500, 502, 503, 504],
        "consecutive_failure_threshold": 3,
        "status": "UP",
        "telegram": None,
        "webhook_url": None,
        "status_visible": False,
        "created_at": now,
        "updated_at": now,
    }
    document.update(overrides)
    return document


def _payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "name": "Primary API",
        "url": "https://api.example.com/health",
        "alert_email": "alice@example.com",
    }
    payload.update(overrides)
    return payload


def test_create_monitor_defaults_and_safe_response(
    client: TestClient,
    fake_database: FakeDatabase,
) -> None:
    headers = _auth_headers(fake_database)

    response = client.post("/api/monitors", headers=headers, json=_payload())

    assert response.status_code == 201
    body = response.json()
    assert set(body) == {
        "id",
        "name",
        "url",
        "alert_email",
        "interval_minutes",
        "timeout_seconds",
        "success_status_codes",
        "failure_status_codes",
        "consecutive_failure_threshold",
        "status",
        "last_checked_at",
        "last_status_code",
        "last_latency_ms",
        "assertion_type",
        "expected_keyword",
        "expected_json_path",
        "expected_json_value",
        "ssl_days_remaining",
        "certificate_expiry",
        "security_grade",
        "hsts_present",
        "x_frame_options_present",
        "csp_present",
        "telegram_configured",
        "webhook_configured",
        # Prompt 4 Phase 6: owner-facing visibility + agent presence.
        "status_visible",
        "agent_configured",
        "created_at",
        "updated_at",
    }
    assert body["status_visible"] is False
    assert body["agent_configured"] is False
    assert body["interval_minutes"] == 5
    assert body["timeout_seconds"] == 5
    assert body["success_status_codes"][0] == 200
    assert body["success_status_codes"][-1] == 299
    assert body["failure_status_codes"] == [500, 502, 503, 504]
    assert body["consecutive_failure_threshold"] == 3
    assert body["status"] == "UP"

    stored = fake_database.get_collection("monitors").documents[0]
    authenticated_user_id = fake_database.get_collection("users").documents[0]["_id"]
    assert stored["user_id"] == authenticated_user_id
    assert stored["status"] == "UP"
    assert stored["telegram"] is None
    assert stored["webhook_url"] is None
    assert stored["status_visible"] is False
    assert "password_hash" not in response.text
    assert "user_id" not in response.text


def test_create_monitor_with_custom_valid_configuration(
    client: TestClient,
    fake_database: FakeDatabase,
) -> None:
    headers = _auth_headers(fake_database)

    response = client.post(
        "/api/monitors",
        headers=headers,
        json=_payload(
            interval_minutes=15,
            timeout_seconds=20,
            success_status_codes=[200, 204],
            failure_status_codes=[503],
            consecutive_failure_threshold=5,
            alert_email=" Ops@Example.COM ",
        ),
    )

    assert response.status_code == 201
    body = response.json()
    assert body["interval_minutes"] == 15
    assert body["timeout_seconds"] == 20
    assert body["success_status_codes"] == [200, 204]
    assert body["failure_status_codes"] == [503]
    assert body["consecutive_failure_threshold"] == 5
    assert body["alert_email"] == "ops@example.com"


@pytest.mark.parametrize(
    "payload",
    [
        _payload(name=""),
        _payload(name="x" * 101),
        _payload(name="Bad\nName"),
        _payload(alert_email="not-an-email"),
        _payload(interval_minutes=2),
        _payload(timeout_seconds=0),
        _payload(timeout_seconds=31),
        _payload(consecutive_failure_threshold=0),
        _payload(consecutive_failure_threshold=11),
        _payload(success_status_codes=[200, 200]),
        _payload(success_status_codes=[99]),
        _payload(success_status_codes=[600]),
        _payload(failure_status_codes=[500, 500]),
        _payload(failure_status_codes=[500.5]),
        _payload(status_visible=True),
        _payload(user_id=str(ObjectId())),
        _payload(role="admin"),
    ],
)
def test_create_monitor_rejects_invalid_or_privileged_fields(
    client: TestClient,
    fake_database: FakeDatabase,
    payload: dict[str, Any],
) -> None:
    headers = _auth_headers(fake_database)

    response = client.post("/api/monitors", headers=headers, json=payload)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_failed"
    assert fake_database.get_collection("monitors").documents == []


@pytest.mark.parametrize(
    "field",
    ["interval_minutes", "timeout_seconds", "consecutive_failure_threshold"],
)
@pytest.mark.parametrize("value", [True, False])
def test_create_monitor_rejects_boolean_scalar_integer_fields(
    client: TestClient,
    fake_database: FakeDatabase,
    field: str,
    value: bool,
) -> None:
    headers = _auth_headers(fake_database)

    response = client.post(
        "/api/monitors", headers=headers, json=_payload(**{field: value})
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_failed"
    assert fake_database.get_collection("monitors").documents == []


@pytest.mark.parametrize(
    "field",
    ["interval_minutes", "timeout_seconds", "consecutive_failure_threshold"],
)
@pytest.mark.parametrize("value", [True, False])
def test_update_monitor_rejects_boolean_scalar_integer_fields(
    client: TestClient,
    fake_database: FakeDatabase,
    field: str,
    value: bool,
) -> None:
    headers = _auth_headers(fake_database)
    user_id = fake_database.get_collection("users").documents[0]["_id"]
    document = _monitor_document(user_id)
    fake_database.get_collection("monitors").documents.append(document)

    response = client.put(
        f"/api/monitors/{document['_id']}",
        headers=headers,
        json={field: value},
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_failed"
    assert fake_database.get_collection("monitors").documents == [document]


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/health",
        "//example.com/health",
        "https://user:pass@example.com/health",
        "https://example.com/health path",
        "https://",
        "https://exa mple.com/health",
        "https://example.com:99999/health",
        "https://example.com/" + "a" * 2050,
    ],
)
def test_create_monitor_rejects_invalid_url_syntax(
    client: TestClient,
    fake_database: FakeDatabase,
    url: str,
) -> None:
    headers = _auth_headers(fake_database)

    response = client.post("/api/monitors", headers=headers, json=_payload(url=url))

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_failed"
    assert fake_database.get_collection("monitors").documents == []


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost/health",
        "http://api.localhost/health",
        "http://127.0.0.1/health",
        "http://10.0.0.5/health",
        "http://172.16.0.5/health",
        "http://192.168.1.5/health",
        "http://169.254.1.5/health",
        "http://224.0.0.1/health",
        "http://240.0.0.1/health",
        "http://0.0.0.0/health",
        "http://[::1]/health",
        "http://[fe80::1]/health",
        "http://[fd00::1]/health",
    ],
)
def test_create_monitor_rejects_literal_ssrf_targets(
    client: TestClient,
    fake_database: FakeDatabase,
    url: str,
) -> None:
    headers = _auth_headers(fake_database)

    response = client.post("/api/monitors", headers=headers, json=_payload(url=url))

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_failed"
    assert url not in response.text or response.text.count(url) == 0
    assert fake_database.get_collection("monitors").documents == []


@pytest.mark.parametrize(
    "url",
    [
        "https://private.example.com/health",
        "https://mixed.example.com/health",
        "https://missing.example.com/health",
    ],
)
def test_create_monitor_rejects_unsafe_or_failed_dns_resolution(
    client: TestClient,
    fake_database: FakeDatabase,
    url: str,
) -> None:
    headers = _auth_headers(fake_database)

    response = client.post("/api/monitors", headers=headers, json=_payload(url=url))

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_failed"
    assert fake_database.get_collection("monitors").documents == []


def test_create_monitor_with_notification_configuration(
    client: TestClient,
    fake_database: FakeDatabase,
) -> None:
    headers = _auth_headers(fake_database)

    response = client.post(
        "/api/monitors",
        headers=headers,
        json=_payload(
            telegram={"bot_token": "1234567890", "chat_id": "123"},
            webhook_url="https://hooks.example.com/path",
        ),
    )

    assert response.status_code == 201
    body = response.json()
    assert body["telegram_configured"] is True
    assert body["webhook_configured"] is True
    assert "1234567890" not in response.text
    assert "hooks.example.com" not in response.text
    stored = fake_database.get_collection("monitors").documents[0]
    assert stored["telegram"]["bot_token"].startswith("enc:v1:")
    assert stored["telegram"]["chat_id"] == "123"
    assert stored["webhook_url"].startswith("enc:v1:")


def test_update_monitor_notification_configuration_merge_and_clear(
    client: TestClient,
    fake_database: FakeDatabase,
) -> None:
    headers = _auth_headers(fake_database)
    user_id = fake_database.get_collection("users").documents[0]["_id"]
    document = _monitor_document(user_id)
    fake_database.get_collection("monitors").documents.append(document)
    monitor_id = document["_id"]

    response = client.put(
        f"/api/monitors/{monitor_id}",
        headers=headers,
        json={
            "telegram": {"bot_token": "1234567890", "chat_id": "123"},
            "webhook_url": "https://hooks.example.com/path",
        },
    )
    assert response.status_code == 200
    stored = fake_database.get_collection("monitors").documents[0]
    encrypted_token = stored["telegram"]["bot_token"]
    encrypted_webhook = stored["webhook_url"]
    assert encrypted_token.startswith("enc:v1:")
    assert encrypted_webhook.startswith("enc:v1:")

    response = client.put(
        f"/api/monitors/{monitor_id}",
        headers=headers,
        json={"name": "Renamed", "telegram": {"chat_id": "456"}},
    )
    assert response.status_code == 200
    stored = fake_database.get_collection("monitors").documents[0]
    assert stored["name"] == "Renamed"
    assert stored["telegram"]["bot_token"] == encrypted_token
    assert stored["telegram"]["chat_id"] == "456"
    assert stored["webhook_url"] == encrypted_webhook

    response = client.put(
        f"/api/monitors/{monitor_id}",
        headers=headers,
        json={"telegram": {"bot_token": None, "chat_id": None}, "webhook_url": None},
    )
    assert response.status_code == 200
    stored = fake_database.get_collection("monitors").documents[0]
    assert stored["telegram"] is None
    assert stored["webhook_url"] is None
    assert response.json()["telegram_configured"] is False
    assert response.json()["webhook_configured"] is False


@pytest.mark.parametrize(
    "payload",
    [
        {"telegram": {"bot_token": "short", "chat_id": "123"}},
    ],
)
def test_monitor_notification_configuration_validation(
    client: TestClient,
    fake_database: FakeDatabase,
    payload: dict[str, Any],
) -> None:
    headers = _auth_headers(fake_database)
    user_id = fake_database.get_collection("users").documents[0]["_id"]
    document = _monitor_document(user_id)
    fake_database.get_collection("monitors").documents.append(document)

    response = client.put(f"/api/monitors/{document['_id']}", headers=headers, json=payload)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_failed"


def test_monitor_telegram_token_clearing_keeps_chat_and_reports_unconfigured(
    client: TestClient,
    fake_database: FakeDatabase,
) -> None:
    headers = _auth_headers(fake_database)
    user_id = fake_database.get_collection("users").documents[0]["_id"]
    document = _monitor_document(user_id)
    fake_database.get_collection("monitors").documents.append(document)
    monitor_id = document["_id"]

    configured = client.put(
        f"/api/monitors/{monitor_id}",
        headers=headers,
        json={"telegram": {"bot_token": "1234567890", "chat_id": "123"}},
    )
    assert configured.status_code == 200
    assert configured.json()["telegram_configured"] is True

    response = client.put(
        f"/api/monitors/{monitor_id}",
        headers=headers,
        json={"telegram": {"bot_token": None}},
    )

    assert response.status_code == 200
    assert response.json()["telegram_configured"] is False
    stored = fake_database.get_collection("monitors").documents[0]
    assert "bot_token" not in stored["telegram"]
    assert stored["telegram"]["chat_id"] == "123"


def test_monitor_undecryptable_telegram_is_not_reported_configured(
    client: TestClient,
    fake_database: FakeDatabase,
) -> None:
    headers = _auth_headers(fake_database)
    user_id = fake_database.get_collection("users").documents[0]["_id"]
    document = _monitor_document(
        user_id,
        telegram={"bot_token": "enc:v1:0000000000000000:AAAAAAAAAAAAAAAA:BBBBBBBB", "chat_id": "123"},
        webhook_url="enc:v1:0000000000000000:AAAAAAAAAAAAAAAA:BBBBBBBB",
    )
    fake_database.get_collection("monitors").documents.append(document)

    response = client.get(f"/api/monitors/{document['_id']}", headers=headers)

    assert response.status_code == 200
    assert response.json()["telegram_configured"] is False
    assert response.json()["webhook_configured"] is False


def test_monitor_webhook_rejects_private_destination(
    client: TestClient,
    fake_database: FakeDatabase,
) -> None:
    headers = _auth_headers(fake_database)

    response = client.post(
        "/api/monitors",
        headers=headers,
        json=_payload(webhook_url="https://private.example.com/hook"),
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_failed"
    assert "10.0.0.5" not in response.text
    assert fake_database.get_collection("monitors").documents == []


def test_pause_and_resume_monitor(
    client: TestClient,
    fake_database: FakeDatabase,
) -> None:
    headers = _auth_headers(fake_database)
    user_id = fake_database.get_collection("users").documents[0]["_id"]
    document = _monitor_document(user_id, status="UP")
    fake_database.get_collection("monitors").documents.append(document)
    monitor_id = document["_id"]

    paused = client.post(f"/api/monitors/{monitor_id}/pause", headers=headers)
    assert paused.status_code == 200
    assert paused.json()["status"] == "PAUSED"
    assert client.post(f"/api/monitors/{monitor_id}/pause", headers=headers).status_code == 409

    resumed = client.post(f"/api/monitors/{monitor_id}/resume", headers=headers)
    assert resumed.status_code == 200
    assert resumed.json()["status"] == "UP"
    assert client.post(f"/api/monitors/{monitor_id}/resume", headers=headers).status_code == 409


def test_monitor_action_endpoints_enforce_ownership(
    client: TestClient,
    fake_database: FakeDatabase,
) -> None:
    _auth_headers(fake_database, "alice")
    bob_headers = _auth_headers(fake_database, "bob")
    alice_id = fake_database.get_collection("users").documents[0]["_id"]
    document = _monitor_document(alice_id)
    fake_database.get_collection("monitors").documents.append(document)

    for action in ("pause", "resume", "check-now"):
        response = client.post(f"/api/monitors/{document['_id']}/{action}", headers=bob_headers)
        assert response.status_code == 404


def test_check_now_delegates_to_approved_check_service(
    client: TestClient,
    fake_database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = _auth_headers(fake_database)
    user_id = fake_database.get_collection("users").documents[0]["_id"]
    document = _monitor_document(user_id)
    fake_database.get_collection("monitors").documents.append(document)
    calls: list[tuple[ObjectId, ObjectId]] = []

    async def fake_check(monitor_id: ObjectId, *, user_id: ObjectId, **kwargs: Any) -> MonitorCheckResult:
        del kwargs
        calls.append((monitor_id, user_id))
        return MonitorCheckResult(
            checked_at=datetime.now(timezone.utc),
            success=True,
            status_code=200,
            latency_ms=12.5,
            is_failure=False,
            outcome="success",
            error_code="none",
            error_message=None,
        )

    monkeypatch.setattr(monitors_module, "execute_and_persist_monitor_check", fake_check)

    response = client.post(f"/api/monitors/{document['_id']}/check-now", headers=headers)

    assert response.status_code == 200
    assert response.json()["status_code"] == 200
    assert response.json()["latency_ms"] == 12.5
    assert calls == [(document["_id"], user_id)]


def test_check_now_rejects_paused_monitor(
    client: TestClient,
    fake_database: FakeDatabase,
) -> None:
    headers = _auth_headers(fake_database)
    user_id = fake_database.get_collection("users").documents[0]["_id"]
    document = _monitor_document(user_id, status="PAUSED")
    fake_database.get_collection("monitors").documents.append(document)

    response = client.post(f"/api/monitors/{document['_id']}/check-now", headers=headers)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "conflict"


def test_check_now_rejects_deleted_monitor(
    client: TestClient,
    fake_database: FakeDatabase,
) -> None:
    headers = _auth_headers(fake_database)

    response = client.post(f"/api/monitors/{ObjectId()}/check-now", headers=headers)

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_monitor_mutations_synchronize_scheduler(
    client: TestClient,
    fake_database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = _auth_headers(fake_database)
    calls: list[tuple[Optional[ObjectId], bool]] = []

    async def fake_sync(monitor: Any, *, monitor_id: Any = None) -> bool:
        resolved_id = monitor.get("_id") if monitor is not None else monitor_id
        calls.append((resolved_id, monitor is None))
        return True

    monkeypatch.setattr(monitors_module, "sync_monitor_job", fake_sync)

    created = client.post("/api/monitors", headers=headers, json=_payload())
    monitor_id = ObjectId(created.json()["id"])
    client.put(f"/api/monitors/{monitor_id}", headers=headers, json={"timeout_seconds": 15})
    client.post(f"/api/monitors/{monitor_id}/pause", headers=headers)
    client.post(f"/api/monitors/{monitor_id}/resume", headers=headers)
    client.delete(f"/api/monitors/{monitor_id}", headers=headers)

    assert calls == [
        (monitor_id, False),
        (monitor_id, False),
        (monitor_id, False),
        (monitor_id, False),
        (monitor_id, True),
    ]


def test_scheduler_sync_failure_is_reported_after_persisted_mutation(
    client: TestClient,
    fake_database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = _auth_headers(fake_database)

    async def failing_sync(monitor: Any, *, monitor_id: Any = None) -> bool:
        del monitor, monitor_id
        raise RuntimeError("scheduler unavailable")

    monkeypatch.setattr(monitors_module, "sync_monitor_job", failing_sync)

    response = client.post("/api/monitors", headers=headers, json=_payload())

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "scheduler_unavailable"
    # The database mutation is authoritative and is not falsely rolled back.
    assert len(fake_database.get_collection("monitors").documents) == 1


def test_check_now_rejects_overlapping_execution(
    client: TestClient,
    fake_database: FakeDatabase,
) -> None:
    headers = _auth_headers(fake_database)
    user_id = fake_database.get_collection("users").documents[0]["_id"]
    document = _monitor_document(user_id)
    fake_database.get_collection("monitors").documents.append(document)
    monitor_jobs_module._running_monitor_ids.add(str(document["_id"]))

    try:
        response = client.post(f"/api/monitors/{document['_id']}/check-now", headers=headers)
    finally:
        monitor_jobs_module._running_monitor_ids.discard(str(document["_id"]))

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "conflict"


def test_scheduler_unavailable_is_explicit_for_every_mutation(
    client: TestClient,
    fake_database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = _auth_headers(fake_database)

    async def unavailable_sync(monitor: Any, *, monitor_id: Any = None) -> bool:
        del monitor, monitor_id
        return False

    monkeypatch.setattr(monitors_module, "sync_monitor_job", unavailable_sync)

    created = client.post("/api/monitors", headers=headers, json=_payload())
    assert created.status_code == 503
    assert created.json()["error"]["code"] == "scheduler_unavailable"
    monitor_id = fake_database.get_collection("monitors").documents[0]["_id"]

    for method, path, body in (
        ("put", f"/api/monitors/{monitor_id}", {"timeout_seconds": 12}),
        ("post", f"/api/monitors/{monitor_id}/pause", None),
        ("post", f"/api/monitors/{monitor_id}/resume", None),
        ("delete", f"/api/monitors/{monitor_id}", None),
    ):
        response = client.request(method.upper(), path, headers=headers, json=body)
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "scheduler_unavailable"

    # The committed database mutation is authoritative and not rolled back.
    assert fake_database.get_collection("monitors").documents == []


def test_monitor_endpoints_require_authentication(client: TestClient) -> None:
    assert client.get("/api/monitors").status_code == 401
    assert client.post("/api/monitors", json=_payload()).status_code == 401


def test_list_monitors_filters_status_and_search_and_isolates_users(
    client: TestClient,
    fake_database: FakeDatabase,
) -> None:
    alice_headers = _auth_headers(fake_database, "alice")
    alice_id = fake_database.get_collection("users").documents[0]["_id"]
    bob_headers = _auth_headers(fake_database, "bob")
    bob_id = fake_database.get_collection("users").documents[1]["_id"]
    monitors = fake_database.get_collection("monitors")
    monitors.documents.extend(
        [
            _monitor_document(alice_id, name="API [prod]", url="https://api.example.com/health"),
            _monitor_document(
                alice_id,
                name="Website",
                url="https://example.com/site",
                status="DOWN",
            ),
            _monitor_document(bob_id, name="Bob API", url="https://api.example.com/bob"),
        ]
    )

    all_response = client.get("/api/monitors", headers=alice_headers)
    assert all_response.status_code == 200
    assert {item["name"] for item in all_response.json()} == {"API [prod]", "Website"}

    down_response = client.get("/api/monitors", params={"status": "DOWN"}, headers=alice_headers)
    assert [item["name"] for item in down_response.json()] == ["Website"]

    search_response = client.get("/api/monitors", params={"q": "[prod]"}, headers=alice_headers)
    assert [item["name"] for item in search_response.json()] == ["API [prod]"]

    bob_response = client.get("/api/monitors", headers=bob_headers)
    assert [item["name"] for item in bob_response.json()] == ["Bob API"]


def test_get_update_delete_isolate_other_users_monitor(
    client: TestClient,
    fake_database: FakeDatabase,
) -> None:
    _auth_headers(fake_database, "alice")
    alice_id = fake_database.get_collection("users").documents[0]["_id"]
    bob_headers = _auth_headers(fake_database, "bob")
    bob_monitor = _monitor_document(alice_id, name="Alice private monitor")
    fake_database.get_collection("monitors").documents.append(bob_monitor)
    monitor_id = str(bob_monitor["_id"])

    for method in ("GET", "PUT", "DELETE"):
        response = client.request(
            method,
            f"/api/monitors/{monitor_id}",
            headers=bob_headers,
            json={"name": "Changed"} if method == "PUT" else None,
        )
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "not_found"

    assert fake_database.get_collection("monitors").documents == [bob_monitor]


@pytest.mark.parametrize("monitor_id", ["not-an-object-id", str(ObjectId())])
def test_get_update_delete_invalid_or_nonexistent_monitor_returns_404(
    client: TestClient,
    fake_database: FakeDatabase,
    monitor_id: str,
) -> None:
    headers = _auth_headers(fake_database)

    for method in ("GET", "PUT", "DELETE"):
        response = client.request(
            method,
            f"/api/monitors/{monitor_id}",
            headers=headers,
            json={"name": "Changed"} if method == "PUT" else None,
        )
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "not_found"


def test_partial_update_preserves_unspecified_fields(
    client: TestClient,
    fake_database: FakeDatabase,
) -> None:
    headers = _auth_headers(fake_database)
    user_id = fake_database.get_collection("users").documents[0]["_id"]
    original_time = datetime(2026, 1, 1, tzinfo=timezone.utc)
    document = _monitor_document(
        user_id,
        created_at=original_time,
        updated_at=original_time,
    )
    fake_database.get_collection("monitors").documents.append(document)

    response = client.put(
        f"/api/monitors/{document['_id']}",
        headers=headers,
        json={"timeout_seconds": 25, "alert_email": " NewOps@Example.COM "},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["timeout_seconds"] == 25
    assert body["alert_email"] == "newops@example.com"
    assert body["name"] == document["name"]
    assert body["url"] == document["url"]
    assert body["interval_minutes"] == document["interval_minutes"]
    stored = fake_database.get_collection("monitors").documents[0]
    assert stored["created_at"] == original_time
    assert stored["updated_at"] > original_time
    assert stored["user_id"] == user_id


def test_update_rejects_privileged_fields_and_nulls(
    client: TestClient,
    fake_database: FakeDatabase,
) -> None:
    headers = _auth_headers(fake_database)
    user_id = fake_database.get_collection("users").documents[0]["_id"]
    document = _monitor_document(user_id)
    fake_database.get_collection("monitors").documents.append(document)

    for payload in ({"user_id": str(ObjectId())}, {"status": "DOWN"}, {"_id": str(ObjectId())}, {"name": None}):
        response = client.put(f"/api/monitors/{document['_id']}", headers=headers, json=payload)
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "validation_failed"

    assert fake_database.get_collection("monitors").documents == [document]


def test_update_revalidates_changed_url_with_ssrf_rules(
    client: TestClient,
    fake_database: FakeDatabase,
    dns_results: dict[str, list[str]],
) -> None:
    headers = _auth_headers(fake_database)
    user_id = fake_database.get_collection("users").documents[0]["_id"]
    document = _monitor_document(user_id, url="https://example.com/health")
    fake_database.get_collection("monitors").documents.append(document)

    rejected = client.put(
        f"/api/monitors/{document['_id']}",
        headers=headers,
        json={"url": "https://private.example.com/health"},
    )
    assert rejected.status_code == 422
    assert fake_database.get_collection("monitors").documents[0]["url"] == "https://example.com/health"

    dns_results["changed.example.com"] = [PUBLIC_IP]
    accepted = client.put(
        f"/api/monitors/{document['_id']}",
        headers=headers,
        json={"url": "https://changed.example.com/health"},
    )
    assert accepted.status_code == 200
    assert accepted.json()["url"] == "https://changed.example.com/health"


def test_delete_cascades_only_owned_monitor_children(
    client: TestClient,
    fake_database: FakeDatabase,
) -> None:
    headers = _auth_headers(fake_database)
    user_id = fake_database.get_collection("users").documents[0]["_id"]
    other_id = ObjectId()
    owned = _monitor_document(user_id)
    other = _monitor_document(other_id, name="Other monitor")
    fake_database.get_collection("monitors").documents.extend([owned, other])
    fake_database.get_collection("ping_logs").documents.extend(
        [
            {"_id": ObjectId(), "monitor_id": owned["_id"]},
            {"_id": ObjectId(), "monitor_id": other["_id"]},
        ]
    )
    same_monitor_other_user_incident = {
        "_id": ObjectId(),
        "monitor_id": owned["_id"],
        "user_id": other_id,
    }
    fake_database.get_collection("incidents").documents.extend(
        [
            {"_id": ObjectId(), "monitor_id": owned["_id"], "user_id": user_id},
            same_monitor_other_user_incident,
            {"_id": ObjectId(), "monitor_id": other["_id"], "user_id": other_id},
        ]
    )
    incidents = fake_database.get_collection("incidents").documents
    owned_incident = next(
        doc for doc in incidents if doc["monitor_id"] == owned["_id"] and doc["user_id"] == user_id
    )
    other_monitor_incident = next(
        doc for doc in incidents if doc["monitor_id"] == other["_id"]
    )
    fake_database.get_collection("notifications").documents.extend(
        [
            {"_id": ObjectId(), "incident_id": owned_incident["_id"], "user_id": user_id},
            {
                "_id": ObjectId(),
                "incident_id": same_monitor_other_user_incident["_id"],
                "user_id": other_id,
            },
            {
                "_id": ObjectId(),
                "incident_id": other_monitor_incident["_id"],
                "user_id": other_id,
            },
        ]
    )

    response = client.delete(f"/api/monitors/{owned['_id']}", headers=headers)

    assert response.status_code == 204
    assert response.content == b""
    assert fake_database.get_collection("monitors").documents == [other]
    assert [doc["monitor_id"] for doc in fake_database.get_collection("ping_logs").documents] == [other["_id"]]
    remaining_incidents = fake_database.get_collection("incidents").documents
    assert [(doc["monitor_id"], doc["user_id"]) for doc in remaining_incidents] == [
        (owned["_id"], other_id),
        (other["_id"], other_id),
    ]
    assert same_monitor_other_user_incident in remaining_incidents
    remaining_notifications = fake_database.get_collection("notifications").documents
    assert {doc["incident_id"] for doc in remaining_notifications} == {
        same_monitor_other_user_incident["_id"],
        other_monitor_incident["_id"],
    }


def test_database_failure_returns_safe_503(
    client: TestClient,
    fake_database: FakeDatabase,
) -> None:
    headers = _auth_headers(fake_database)
    fake_database.get_collection("monitors").fail_operation = "find"

    response = client.get("/api/monitors", headers=headers)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "database_unavailable"
    assert "secret-marker" not in response.text
