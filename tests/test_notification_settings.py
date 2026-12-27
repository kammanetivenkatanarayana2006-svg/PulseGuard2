"""Focused tests for the user notification-settings API."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
from typing import Any, Iterator, Optional

import pytest
from bson import ObjectId
from fastapi.testclient import TestClient
from pymongo.errors import PyMongoError

import backend.auth as auth_module
import backend.notification_settings as notification_settings_module
import backend.url_validation as url_validation_module
from backend.config import Settings
from backend.main import create_app
from backend.notification_service import _eligible_channels
from backend.security import create_access_token

KEY = base64.b64encode(b"k" * 32).decode("ascii")


async def _noop_register(_scheduler: Any, _settings: Any) -> None:
    return None
FAKE_MONGODB_URI = "mongodb://user:fake-test-secret@127.0.0.1:27017"
FAKE_JWT_SECRET = "test-jwt-secret-for-foundation-tests-32"
PUBLIC_IP = "93.184.216.34"


class _Result:
    def __init__(self, **kwargs: Any) -> None:
        self.__dict__.update(kwargs)


class FakeCollection:
    def __init__(self, documents: Optional[list[dict[str, Any]]] = None) -> None:
        self.documents = [dict(document) for document in documents or []]
        self.fail_operation: Optional[str] = None
        self.before_update: Optional[Any] = None

    def _fail_if_requested(self, operation: str) -> None:
        if self.fail_operation == operation:
            raise PyMongoError("simulated database failure")

    @staticmethod
    def _matches(document: dict[str, Any], query: dict[str, Any]) -> bool:
        for key, expected in query.items():
            actual = document.get(key)
            if isinstance(expected, dict) and "$exists" in expected:
                if (key in document) is not expected["$exists"]:
                    return False
            elif actual != expected:
                return False
        return True

    async def find_one(
        self,
        query: dict[str, Any],
        projection: Optional[dict[str, Any]] = None,
        session: Any = None,
    ) -> Optional[dict[str, Any]]:
        del projection, session
        self._fail_if_requested("find_one")
        for document in self.documents:
            if self._matches(document, query):
                return dict(document)
        return None

    async def update_one(
        self,
        query: dict[str, Any],
        update: dict[str, Any],
        upsert: bool = False,
        session: Any = None,
    ) -> _Result:
        del upsert, session
        self._fail_if_requested("update_one")
        if self.before_update is not None:
            hook = self.before_update
            self.before_update = None
            await hook(self.documents[0])
            return _Result(matched_count=0, modified_count=0)
        for document in self.documents:
            if self._matches(document, query):
                document.update(update.get("$set", {}))
                for field, amount in update.get("$inc", {}).items():
                    document[field] = document.get(field, 0) + amount
                return _Result(matched_count=1, modified_count=1)
        return _Result(matched_count=0, modified_count=0)


class FakeDatabase:
    def __init__(self) -> None:
        self.collections: dict[str, FakeCollection] = {}

    def get_collection(self, name: str) -> FakeCollection:
        return self.collections.setdefault(name, FakeCollection())


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "app_env": "test",
        "mongodb_uri": FAKE_MONGODB_URI,
        "jwt_secret": FAKE_JWT_SECRET,
        "secret_encryption_keys": KEY,
    }
    values.update(overrides)
    return Settings(**values)


@pytest.fixture
def database(monkeypatch: pytest.MonkeyPatch) -> FakeDatabase:
    fake = FakeDatabase()

    def get_collection(name: str) -> FakeCollection:
        return fake.get_collection(name)

    monkeypatch.setattr(auth_module, "get_collection", get_collection)
    monkeypatch.setattr(notification_settings_module, "get_collection", get_collection)
    return fake


@pytest.fixture
def client(
    database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    async def initialize() -> None:
        return None

    async def shutdown() -> None:
        return None

    async def start_scheduler() -> object:
        return object()

    async def stop_scheduler() -> None:
        return None

    async def reconcile(_scheduler: object) -> None:
        return None

    async def fake_resolve(hostname: str, port: int) -> list[str]:
        del hostname, port
        return [PUBLIC_IP]

    monkeypatch.setattr(url_validation_module, "_resolve_hostname", fake_resolve)

    app = create_app(
        settings=make_settings(),
        database_initializer=initialize,
        database_shutdown=shutdown,
        scheduler_starter=start_scheduler,
        scheduler_shutdown=stop_scheduler,
        monitor_jobs_reconciler=reconcile,
        notification_job_registrar=_noop_register,
    )
    with TestClient(app) as test_client:
        yield test_client


def _add_user(database: FakeDatabase, username: str = "alice") -> tuple[ObjectId, dict[str, str]]:
    user_id = ObjectId()
    now = datetime.now(timezone.utc)
    database.get_collection("users").documents.append(
        {
            "_id": user_id,
            "username": username,
            "email": f"{username}@example.com",
            "password_hash": "$argon2id$not-used",
            "role": "user",
            "status_page_public": False,
            "created_at": now,
            "updated_at": now,
        }
    )
    token, _ = create_access_token(user_id=user_id, role="user", settings=make_settings())
    return user_id, {"Authorization": f"Bearer {token}"}


def test_get_returns_safe_defaults_without_secrets(client: TestClient, database: FakeDatabase) -> None:
    _, headers = _add_user(database)

    response = client.get("/api/me/notification-settings", headers=headers)

    assert response.status_code == 200
    assert response.json() == {
        "email_enabled": True,
        "telegram_enabled": True,
        "webhook_enabled": True,
        "system_email_configured": False,
        "smtp": None,
        "telegram": None,
        "webhook": None,
    }
    assert "password" not in response.text
    assert "bot_token" not in response.text


def test_put_configures_and_redacts_all_channels(
    client: TestClient, database: FakeDatabase
) -> None:
    user_id, headers = _add_user(database)

    response = client.put(
        "/api/me/notification-settings",
        headers=headers,
        json={
            "email_enabled": True,
            "telegram_enabled": True,
            "webhook_enabled": True,
            "smtp": {
                "host": "smtp.example.com",
                "port": 587,
                "username": "smtp-user",
                "password": "smtp-secret",
                "from": "PulseGuard <no-reply@example.com>",
                "use_tls": True,
            },
            "telegram": {"bot_token": "1234567890", "chat_id": "123"},
            "webhook": {"url": "https://hooks.example.com/path"},
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["smtp"]["configured"] is True
    assert body["smtp"]["password_configured"] is True
    assert body["smtp"]["from"] == "no-reply@example.com"
    assert "from_address" not in body["smtp"]
    assert body["telegram"] == {"configured": True, "chat_id": "123"}
    assert body["webhook"] == {"configured": True}
    assert "smtp-secret" not in response.text
    assert "1234567890" not in response.text
    assert "hooks.example.com" not in response.text

    stored = database.get_collection("users").documents[0]["notification_settings"]
    assert stored["smtp"]["password"].startswith("enc:v1:")
    assert stored["smtp"]["password"] != "smtp-secret"
    assert stored["telegram"]["bot_token"].startswith("enc:v1:")
    assert stored["webhook"]["url"].startswith("enc:v1:")
    assert user_id == database.get_collection("users").documents[0]["_id"]


def test_partial_update_preserves_unrelated_configuration(
    client: TestClient, database: FakeDatabase
) -> None:
    _, headers = _add_user(database)
    client.put(
        "/api/me/notification-settings",
        headers=headers,
        json={
            "smtp": {
                "host": "smtp.example.com",
                "username": "smtp-user",
                "password": "smtp-secret",
                "from": "no-reply@example.com",
            },
            "telegram": {"bot_token": "1234567890", "chat_id": "123"},
        },
    )
    stored_before = database.get_collection("users").documents[0]["notification_settings"]
    encrypted_password = stored_before["smtp"]["password"]
    encrypted_token = stored_before["telegram"]["bot_token"]

    response = client.put(
        "/api/me/notification-settings",
        headers=headers,
        json={"smtp": {"port": 2525}, "telegram": {"chat_id": "456"}},
    )

    assert response.status_code == 200
    stored = database.get_collection("users").documents[0]["notification_settings"]
    assert stored["smtp"]["port"] == 2525
    assert stored["smtp"]["password"] == encrypted_password
    assert stored["telegram"]["bot_token"] == encrypted_token
    assert stored["telegram"]["chat_id"] == "456"


def test_concurrent_updates_to_separate_channels_are_merged(
    client: TestClient, database: FakeDatabase
) -> None:
    _, headers = _add_user(database)
    client.put(
        "/api/me/notification-settings",
        headers=headers,
        json={
            "smtp": {
                "host": "smtp.example.com",
                "username": "smtp-user",
                "password": "smtp-secret",
                "from": "no-reply@example.com",
            }
        },
    )
    users = database.get_collection("users")

    async def concurrent_change(document: dict[str, Any]) -> None:
        settings = document.setdefault("notification_settings", {})
        settings["webhook"] = {"url": "enc:concurrent-webhook"}
        document["notification_settings_version"] = (
            document.get("notification_settings_version", 0) + 1
        )

    users.before_update = concurrent_change

    response = client.put(
        "/api/me/notification-settings",
        headers=headers,
        json={"telegram": {"bot_token": "1234567890", "chat_id": "123"}},
    )

    assert response.status_code == 200
    stored = users.documents[0]["notification_settings"]
    assert stored["smtp"]["host"] == "smtp.example.com"
    assert stored["telegram"]["chat_id"] == "123"
    assert stored["webhook"]["url"] == "enc:concurrent-webhook"


def test_undecryptable_stored_credentials_are_not_reported_configured(
    client: TestClient, database: FakeDatabase
) -> None:
    _, headers = _add_user(database)
    document = database.get_collection("users").documents[0]
    document["notification_settings"] = {
        "smtp": {
            "host": "smtp.example.com",
            "port": 587,
            "username": "user",
            "password": "enc:v1:0000000000000000:AAAAAAAAAAAAAAAA:BBBBBBBB",
            "from": "no-reply@example.com",
        },
        "telegram": {
            "bot_token": "enc:v1:0000000000000000:AAAAAAAAAAAAAAAA:BBBBBBBB",
            "chat_id": "123",
        },
        "webhook": {"url": "enc:v1:0000000000000000:AAAAAAAAAAAAAAAA:BBBBBBBB"},
    }

    response = client.get("/api/me/notification-settings", headers=headers)

    assert response.status_code == 200
    body = response.json()
    assert body["smtp"]["configured"] is False
    assert body["smtp"]["password_configured"] is False
    assert body["telegram"]["configured"] is False
    assert body["webhook"]["configured"] is False
    assert "BBBBBBBB" not in response.text


@pytest.mark.parametrize(
    "chat_id",
    [
        "x" * 65,
        "chat id with spaces",
        "",
        2**63,
    ],
)
def test_invalid_telegram_chat_ids_are_rejected(
    client: TestClient, database: FakeDatabase, chat_id: Any
) -> None:
    _, headers = _add_user(database)

    response = client.put(
        "/api/me/notification-settings",
        headers=headers,
        json={"telegram": {"bot_token": "1234567890", "chat_id": chat_id}},
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_failed"


def test_null_clears_channel_and_secret(client: TestClient, database: FakeDatabase) -> None:
    _, headers = _add_user(database)
    client.put(
        "/api/me/notification-settings",
        headers=headers,
        json={
            "smtp": {
                "host": "smtp.example.com",
                "username": "smtp-user",
                "password": "smtp-secret",
                "from": "no-reply@example.com",
            },
            "telegram": {"bot_token": "1234567890", "chat_id": "123"},
            "webhook": {"url": "https://hooks.example.com/path"},
        },
    )

    response = client.put(
        "/api/me/notification-settings",
        headers=headers,
        json={"smtp": None, "telegram": None, "webhook": None},
    )

    assert response.status_code == 200
    stored = database.get_collection("users").documents[0]["notification_settings"]
    assert "smtp" not in stored
    assert "telegram" not in stored
    assert "webhook" not in stored


@pytest.mark.parametrize(
    "payload",
    [
        {"smtp": {"password": ""}},
        {"email_enabled": None},
        {"unknown": True},
    ],
)
def test_invalid_updates_are_rejected(
    client: TestClient, database: FakeDatabase, payload: dict[str, Any]
) -> None:
    _, headers = _add_user(database)

    response = client.put("/api/me/notification-settings", headers=headers, json=payload)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_failed"


@pytest.mark.parametrize(
    "payload",
    [
        {"smtp": {"host": "smtp.example.com"}},
        {"telegram": {"chat_id": "123"}},
    ],
)
def test_incomplete_channel_configuration_is_reported_unconfigured(
    client: TestClient, database: FakeDatabase, payload: dict[str, Any]
) -> None:
    _, headers = _add_user(database)

    response = client.put("/api/me/notification-settings", headers=headers, json=payload)

    assert response.status_code == 200
    body = response.json()
    if "smtp" in payload:
        assert body["smtp"]["configured"] is False
        assert body["smtp"]["password_configured"] is False
    else:
        assert body["telegram"] == {"configured": False, "chat_id": "123"}


def test_smtp_password_clearing_keeps_non_secret_fields(
    client: TestClient, database: FakeDatabase
) -> None:
    _, headers = _add_user(database)
    client.put(
        "/api/me/notification-settings",
        headers=headers,
        json={
            "smtp": {
                "host": "smtp.example.com",
                "username": "smtp-user",
                "password": "smtp-secret",
                "from": "no-reply@example.com",
            }
        },
    )

    response = client.put(
        "/api/me/notification-settings",
        headers=headers,
        json={"smtp": {"password": None}},
    )

    assert response.status_code == 200
    assert response.json()["smtp"]["configured"] is False
    assert response.json()["smtp"]["password_configured"] is False
    assert response.json()["smtp"]["host"] == "smtp.example.com"
    stored = database.get_collection("users").documents[0]["notification_settings"]
    assert "password" not in stored["smtp"]
    assert stored["smtp"]["host"] == "smtp.example.com"


def test_telegram_token_clearing_keeps_chat_id(
    client: TestClient, database: FakeDatabase
) -> None:
    _, headers = _add_user(database)
    client.put(
        "/api/me/notification-settings",
        headers=headers,
        json={"telegram": {"bot_token": "1234567890", "chat_id": "123"}},
    )

    response = client.put(
        "/api/me/notification-settings",
        headers=headers,
        json={"telegram": {"bot_token": None}},
    )

    assert response.status_code == 200
    assert response.json()["telegram"] == {"configured": False, "chat_id": "123"}
    stored = database.get_collection("users").documents[0]["notification_settings"]
    assert "bot_token" not in stored["telegram"]
    assert stored["telegram"]["chat_id"] == "123"


def test_private_webhook_destination_is_rejected(
    client: TestClient,
    database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, headers = _add_user(database)

    async def private_resolve(hostname: str, port: int) -> list[str]:
        del hostname, port
        return ["10.0.0.5"]

    monkeypatch.setattr(url_validation_module, "_resolve_hostname", private_resolve)

    response = client.put(
        "/api/me/notification-settings",
        headers=headers,
        json={"webhook": {"url": "https://internal.example.com/hook"}},
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_failed"
    assert "10.0.0.5" not in response.text


def test_users_are_isolated(client: TestClient, database: FakeDatabase) -> None:
    alice_id, alice_headers = _add_user(database, "alice")
    _, bob_headers = _add_user(database, "bob")
    client.put(
        "/api/me/notification-settings",
        headers=alice_headers,
        json={"telegram": {"bot_token": "1234567890", "chat_id": "alice-chat"}},
    )

    bob_response = client.get("/api/me/notification-settings", headers=bob_headers)

    assert bob_response.status_code == 200
    assert bob_response.json()["telegram"] is None
    alice_document = next(
        document
        for document in database.get_collection("users").documents
        if document["_id"] == alice_id
    )
    assert alice_document["notification_settings"]["telegram"]["chat_id"] == "alice-chat"


def test_missing_encryption_key_returns_safe_error(
    database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def initialize() -> None:
        return None

    async def shutdown() -> None:
        return None

    async def start_scheduler() -> object:
        return object()

    async def stop_scheduler() -> None:
        return None

    async def reconcile(_scheduler: object) -> None:
        return None

    app = create_app(
        settings=make_settings(secret_encryption_keys=None),
        database_initializer=initialize,
        database_shutdown=shutdown,
        scheduler_starter=start_scheduler,
        scheduler_shutdown=stop_scheduler,
        monitor_jobs_reconciler=reconcile,
        notification_job_registrar=_noop_register,
    )
    with TestClient(app) as test_client:
        _, headers = _add_user(database)
        response = test_client.put(
            "/api/me/notification-settings",
            headers=headers,
            json={"telegram": {"bot_token": "1234567890", "chat_id": "123"}},
        )

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    assert "1234567890" not in response.text


def test_database_failure_is_reported_safely(
    client: TestClient, database: FakeDatabase
) -> None:
    _, headers = _add_user(database)
    database.get_collection("users").fail_operation = "find_one"

    response = client.get("/api/me/notification-settings", headers=headers)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "database_unavailable"


def test_get_returns_only_safe_user_configurable_fields(
    client: TestClient, database: FakeDatabase
) -> None:
    _, headers = _add_user(database)
    client.put(
        "/api/me/notification-settings",
        headers=headers,
        json={
            "smtp": {
                "host": "smtp.example.com",
                "username": "smtp-user",
                "password": "smtp-secret",
                "from": "no-reply@example.com",
            },
            "telegram": {"bot_token": "1234567890", "chat_id": "123"},
            "webhook": {"url": "https://hooks.example.com/path"},
        },
    )

    response = client.get("/api/me/notification-settings", headers=headers)

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {
        "email_enabled",
        "telegram_enabled",
        "webhook_enabled",
        "system_email_configured",
        "smtp",
        "telegram",
        "webhook",
    }
    assert body["system_email_configured"] is False
    assert set(body["smtp"]) == {
        "configured",
        "host",
        "port",
        "username",
        "from",
        "use_tls",
        "password_configured",
    }
    assert set(body["telegram"]) == {"configured", "chat_id"}
    assert set(body["webhook"]) == {"configured"}
    assert "smtp-secret" not in response.text
    assert "1234567890" not in response.text
    assert "hooks.example.com" not in response.text


@pytest.mark.parametrize(
    "payload",
    [
        {"smtp": {"bogus": 1}},
        {"telegram": {"bogus": 1}},
        {"webhook": {"bogus": 1}},
    ],
)
def test_nested_unknown_fields_are_rejected(
    client: TestClient, database: FakeDatabase, payload: dict[str, Any]
) -> None:
    _, headers = _add_user(database)

    response = client.put("/api/me/notification-settings", headers=headers, json=payload)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_failed"


def test_legacy_plaintext_smtp_record_is_never_exposed(
    client: TestClient, database: FakeDatabase
) -> None:
    _, headers = _add_user(database)
    document = database.get_collection("users").documents[0]
    document["notification_settings"] = {
        "smtp": {
            "host": "smtp.example.com",
            "port": 587,
            "username": "smtp-user",
            "password": "plaintext-secret",
            "from": "no-reply@example.com",
            "use_tls": True,
        }
    }

    response = client.get("/api/me/notification-settings", headers=headers)

    assert response.status_code == 200
    body = response.json()
    assert body["smtp"]["host"] == "smtp.example.com"
    assert body["smtp"]["password_configured"] is False
    assert body["smtp"]["configured"] is False
    assert "plaintext-secret" not in response.text


def test_per_user_smtp_does_not_change_email_delivery_source(
    client: TestClient, database: FakeDatabase
) -> None:
    _, headers = _add_user(database)
    client.put(
        "/api/me/notification-settings",
        headers=headers,
        json={
            "smtp": {
                "host": "smtp.example.com",
                "username": "smtp-user",
                "password": "smtp-secret",
                "from": "no-reply@example.com",
            }
        },
    )
    document = database.get_collection("users").documents[0]
    user_settings = document.get("notification_settings") or {}

    monitor = {"alert_email": "owner@example.com"}
    eligible = _eligible_channels(monitor, user_settings)
    assert eligible == [("email", "system", "owner@example.com")]


def test_system_email_configured_reflects_global_settings_without_details() -> None:
    configured = make_settings(
        system_smtp_host="smtp.system.test",
        system_smtp_port=587,
        system_smtp_username="system-user",
        system_smtp_password="system-secret-marker",
        system_smtp_from="system@example.com",
        system_smtp_use_tls=True,
    )
    body = notification_settings_module._settings_response(
        {"smtp": {"host": "legacy.example.com"}},
        user_id=ObjectId(),
        settings=configured,
    )
    assert body.system_email_configured is True
    serialized = body.model_dump_json(by_alias=True)
    assert "smtp.system.test" not in serialized
    assert "system-user" not in serialized
    assert "system-secret-marker" not in serialized
    assert "system@example.com" not in serialized

    incomplete = make_settings(system_smtp_host="smtp.system.test")
    assert notification_settings_module._system_email_configured(incomplete) is False
    assert notification_settings_module._system_email_configured(make_settings()) is False

    invalid_sender = make_settings(
        system_smtp_host="smtp.system.test",
        system_smtp_username="system-user",
        system_smtp_password="system-secret-marker",
        system_smtp_from="not-an-email",
    )
    assert notification_settings_module._system_email_configured(invalid_sender) is False


def test_system_email_configured_is_read_only_in_update_schema(
    client: TestClient, database: FakeDatabase
) -> None:
    _, headers = _add_user(database)
    response = client.put(
        "/api/me/notification-settings",
        headers=headers,
        json={"system_email_configured": True},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_failed"


def test_blank_secret_fields_keep_existing_encrypted_values(
    client: TestClient, database: FakeDatabase
) -> None:
    _, headers = _add_user(database)
    client.put(
        "/api/me/notification-settings",
        headers=headers,
        json={
            "telegram": {"bot_token": "1234567890", "chat_id": "123"},
            "webhook": {"url": "https://hooks.example.com/path"},
        },
    )
    stored = database.get_collection("users").documents[0]["notification_settings"]
    token_before = stored["telegram"]["bot_token"]
    webhook_before = stored["webhook"]["url"]

    response = client.put(
        "/api/me/notification-settings",
        headers=headers,
        json={
            "email_enabled": False,
            "telegram": {"bot_token": "   ", "chat_id": "456"},
            "webhook": {"url": ""},
        },
    )

    assert response.status_code == 200, response.text
    stored = database.get_collection("users").documents[0]["notification_settings"]
    assert stored["telegram"]["bot_token"] == token_before
    assert stored["telegram"]["chat_id"] == "456"
    assert stored["webhook"]["url"] == webhook_before
    assert response.json()["telegram"]["configured"] is True
    assert response.json()["webhook"] == {"configured": True}
    assert "1234567890" not in response.text
    assert "hooks.example.com" not in response.text


def test_short_bot_token_rejected_without_modifying_existing_secret(
    client: TestClient, database: FakeDatabase
) -> None:
    _, headers = _add_user(database)
    client.put(
        "/api/me/notification-settings",
        headers=headers,
        json={"telegram": {"bot_token": "1234567890", "chat_id": "123"}},
    )
    before = database.get_collection("users").documents[0]["notification_settings"]["telegram"]["bot_token"]

    response = client.put(
        "/api/me/notification-settings",
        headers=headers,
        json={"telegram": {"bot_token": "short", "chat_id": "999"}},
    )

    assert response.status_code == 422
    stored = database.get_collection("users").documents[0]["notification_settings"]["telegram"]
    assert stored["bot_token"] == before
    assert stored["chat_id"] == "123"


def test_legacy_plaintext_secrets_report_configured_without_exposure(
    client: TestClient, database: FakeDatabase
) -> None:
    _, headers = _add_user(database)
    document = database.get_collection("users").documents[0]
    document["notification_settings"] = {
        "telegram": {"bot_token": "legacy-token-marker", "chat_id": "123"},
        "webhook": {"url": "https://hooks.example.com/legacy-path"},
    }

    response = client.get("/api/me/notification-settings", headers=headers)

    assert response.status_code == 200
    body = response.json()
    assert body["telegram"] == {"configured": True, "chat_id": "123"}
    assert body["webhook"] == {"configured": True}
    assert "legacy-token-marker" not in response.text
    assert "hooks.example.com" not in response.text


def test_missing_encryption_key_never_persists_new_webhook_plaintext(database: FakeDatabase) -> None:
    async def initialize() -> None:
        return None

    async def shutdown() -> None:
        return None

    async def start_scheduler() -> object:
        return object()

    async def reconcile(_scheduler: object) -> None:
        return None

    app = create_app(
        settings=make_settings(secret_encryption_keys=None),
        database_initializer=initialize,
        database_shutdown=shutdown,
        scheduler_starter=start_scheduler,
        scheduler_shutdown=shutdown,
        monitor_jobs_reconciler=reconcile,
        notification_job_registrar=_noop_register,
    )
    with TestClient(app) as test_client:
        _, headers = _add_user(database)
        response = test_client.put(
            "/api/me/notification-settings",
            headers=headers,
            json={"webhook": {"url": "https://93.184.216.34/secret-path"}},
        )
        assert response.status_code == 500
        assert response.json()["error"]["code"] == "internal_error"
        assert "93.184.216.34" not in response.text
        stored = database.get_collection("users").documents[0].get("notification_settings") or {}
        assert stored.get("webhook") in (None, {})
        assert "https://93.184.216.34/secret-path" not in repr(stored)
