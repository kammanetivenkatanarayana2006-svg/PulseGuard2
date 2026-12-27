"""Focused tests for notification creation, leases, history API, and providers."""

from __future__ import annotations

import asyncio
import base64
import logging
import smtplib
import ssl
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Optional

import httpx
import pytest
from bson import ObjectId
from pymongo.errors import DuplicateKeyError, PyMongoError

import backend.notification_providers as providers_module
import backend.notification_service as notification_service_module
from backend.auth import AuthenticatedUser
from backend.config import Settings
from backend.errors import ApiError
from backend.notification_providers import (
    DeliveryError,
    DeliveryNotAuthorized,
    deliver_email,
    deliver_telegram,
    deliver_webhook,
)
from backend.notification_service import (
    _authorize_delivery,
    _claim_one,
    _eligible_channels,
    _deliver_claimed,
    _expire_claims,
    _finalize,
    create_incident_notifications,
    deliver_pending_notifications,
    list_notifications,
    register_notification_delivery_job,
)
from backend.secret_store import SecretCipher, monitor_secret_context, user_secret_context

KEY = b"n" * 32
SECRET_MARKER = "super-secret-marker"


class _Result:
    def __init__(self, **kwargs: Any) -> None:
        self.__dict__.update(kwargs)


class FakeCursor:
    def __init__(self, documents: list[dict[str, Any]]) -> None:
        self._documents = documents
        self._skip = 0
        self._limit: Optional[int] = None

    def sort(self, keys: Any) -> "FakeCursor":
        key_list = keys if isinstance(keys, list) else [keys]
        for key, direction in reversed(key_list):
            self._documents.sort(
                key=lambda document: document.get(key) or 0,
                reverse=direction < 0,
            )
        return self

    def skip(self, value: int) -> "FakeCursor":
        self._skip = value
        return self

    def limit(self, value: int) -> "FakeCursor":
        self._limit = value
        return self

    async def to_list(self, length: Optional[int] = None) -> list[dict[str, Any]]:
        limit = length if length is not None else self._limit
        documents = self._documents[self._skip :]
        return documents if limit is None else documents[:limit]


class FakeCollection:
    def __init__(self, documents: Optional[list[dict[str, Any]]] = None) -> None:
        self.documents = [dict(document) for document in documents or []]
        self.find_calls = 0
        self.fail_find_after: Optional[int] = None

    @staticmethod
    def _matches(document: dict[str, Any], query: dict[str, Any]) -> bool:
        for key, expected in query.items():
            actual = document.get(key)
            if isinstance(expected, dict):
                if "$ne" in expected and actual == expected["$ne"]:
                    return False
                if "$gt" in expected and (actual is None or not actual > expected["$gt"]):
                    return False
                if "$lte" in expected and (actual is None or not actual <= expected["$lte"]):
                    return False
                if "$in" in expected and actual not in expected["$in"]:
                    return False
                if "$exists" in expected and (key in document) is not expected["$exists"]:
                    return False
                if set(expected) & {"$ne", "$gt", "$lte", "$in", "$exists"}:
                    continue
            if actual != expected:
                return False
        return True

    async def find_one(
        self, query: dict[str, Any], projection: Any = None, session: Any = None
    ) -> Optional[dict[str, Any]]:
        del projection, session
        for document in self.documents:
            if self._matches(document, query):
                return dict(document)
        return None

    def find(self, query: dict[str, Any], projection: Any = None) -> FakeCursor:
        del projection
        self.find_calls += 1
        if self.fail_find_after is not None and self.find_calls > self.fail_find_after:
            raise PyMongoError("simulated read failure")
        return FakeCursor([dict(d) for d in self.documents if self._matches(d, query)])

    async def count_documents(self, query: dict[str, Any]) -> int:
        return sum(1 for document in self.documents if self._matches(document, query))

    async def update_one(
        self,
        query: dict[str, Any],
        update: dict[str, Any],
        upsert: bool = False,
        session: Any = None,
    ) -> _Result:
        del session
        for document in self.documents:
            if self._matches(document, query):
                modified = self._apply(document, update)
                return _Result(matched_count=1, modified_count=int(modified))
        if upsert:
            inserted: dict[str, Any] = {}
            self._apply(inserted, update)
            inserted["_id"] = ObjectId()
            self.documents.append(inserted)
            return _Result(matched_count=0, modified_count=0, upserted_id=inserted["_id"])
        return _Result(matched_count=0, modified_count=0)

    @staticmethod
    def _apply(document: dict[str, Any], update: dict[str, Any]) -> bool:
        modified = False
        for field, value in update.get("$set", {}).items():
            if document.get(field) != value:
                modified = True
            document[field] = value
        for field, value in update.get("$setOnInsert", {}).items():
            if field not in document:
                modified = True
                document[field] = value
        for field in update.get("$unset", {}):
            if field in document:
                modified = True
                document.pop(field, None)
        for field, value in update.get("$addToSet", {}).items():
            values = document.setdefault(field, [])
            if value not in values:
                modified = True
                values.append(value)
        return modified

    async def find_one_and_update(
        self,
        query: dict[str, Any],
        update: dict[str, Any],
        sort: Any = None,
        return_document: Any = None,
        session: Any = None,
    ) -> Optional[dict[str, Any]]:
        del sort, return_document, session
        for document in self.documents:
            if self._matches(document, query):
                self._apply(document, update)
                return dict(document)
        return None

    async def delete_many(self, query: dict[str, Any]) -> _Result:
        remaining = [d for d in self.documents if not self._matches(d, query)]
        deleted = len(self.documents) - len(remaining)
        self.documents = remaining
        return _Result(deleted_count=deleted)


class FakeDatabase:
    def __init__(self) -> None:
        self.collections: dict[str, FakeCollection] = {}

    def get_collection(self, name: str) -> FakeCollection:
        return self.collections.setdefault(name, FakeCollection())


@pytest.fixture
def database(monkeypatch: pytest.MonkeyPatch) -> FakeDatabase:
    fake = FakeDatabase()

    def get_collection(name: str) -> FakeCollection:
        return fake.get_collection(name)

    monkeypatch.setattr(notification_service_module, "get_collection", get_collection)
    monkeypatch.setattr(providers_module, "get_collection", get_collection)
    return fake


def _cipher() -> SecretCipher:
    return SecretCipher([KEY])


def _user(user_id: ObjectId, **settings: Any) -> dict[str, Any]:
    return {"_id": user_id, "notification_settings": settings}


def _monitor(user_id: ObjectId, **overrides: Any) -> dict[str, Any]:
    document = {
        "_id": ObjectId(),
        "user_id": user_id,
        "name": "Primary API",
        "url": "https://api.example.com/health",
        "alert_email": "owner@example.com",
        "telegram": None,
        "webhook_url": None,
        "last_checked_at": datetime(2026, 1, 1, 0, 10, tzinfo=timezone.utc),
    }
    document.update(overrides)
    return document


def _incident(monitor: dict[str, Any], user_id: ObjectId) -> dict[str, Any]:
    return {
        "_id": ObjectId(),
        "monitor_id": monitor["_id"],
        "user_id": user_id,
        "status": "OPEN",
        "start_time": datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc),
        "notification_events": [],
    }


def test_open_transition_creates_channel_snapshots(database: FakeDatabase) -> None:
    user_id = ObjectId()
    monitor = _monitor(user_id)
    incident = _incident(monitor, user_id)
    database.get_collection("monitors").documents.append(monitor)
    database.get_collection("incidents").documents.append(incident)
    database.get_collection("users").documents.append(
        _user(
            user_id,
            email_enabled=True,
            telegram_enabled=True,
            webhook_enabled=True,
            smtp={
                "host": "smtp.example.com",
                "port": 587,
                "username": "smtp",
                "password": _cipher().encrypt(
                    "smtp-pass", **user_secret_context(user_id, "notification_settings.smtp.password")
                ),
                "from": "no-reply@example.com",
            },
            telegram={"bot_token": _cipher().encrypt("user-token", **user_secret_context(user_id, "notification_settings.telegram.bot_token")), "chat_id": "user-chat"},
            webhook={"url": _cipher().encrypt("https://user.example.com/hook", **user_secret_context(user_id, "notification_settings.webhook.url"))},
        )
    )

    asyncio.run(
        create_incident_notifications(
            incident_id=incident["_id"],
            event="downtime",
            monitor=monitor,
            incident_start_time=incident["start_time"],
            session=object(),
        )
    )

    notifications = database.get_collection("notifications").documents
    assert {n["channel"] for n in notifications} == {"email", "telegram", "webhook"}
    by_channel = {n["channel"]: n for n in notifications}
    assert by_channel["email"]["credential_source"] == "system"
    assert by_channel["email"]["recipient"] == "owner@example.com"
    assert by_channel["telegram"]["credential_source"] == "user"
    assert by_channel["telegram"]["recipient"] == "user-chat"
    assert by_channel["webhook"]["recipient"] == "[redacted]"
    assert by_channel["webhook"]["payload"]["event"] == "downtime"
    assert by_channel["webhook"]["payload"]["monitor_id"] == str(monitor["_id"])
    assert incident["notification_events"] == ["downtime"]


def test_monitor_telegram_overrides_user_as_complete_unit(database: FakeDatabase) -> None:
    user_id = ObjectId()
    monitor = _monitor(user_id, telegram={"bot_token": "enc:monitor", "chat_id": "monitor-chat"})
    incident = _incident(monitor, user_id)
    database.get_collection("incidents").documents.append(incident)
    database.get_collection("users").documents.append(
        _user(
            user_id,
            telegram={"bot_token": "enc:user", "chat_id": "user-chat"},
            webhook={"url": "enc:user-webhook"},
        )
    )

    asyncio.run(
        create_incident_notifications(
            incident_id=incident["_id"],
            event="downtime",
            monitor=monitor,
            incident_start_time=incident["start_time"],
            session=object(),
        )
    )

    telegram = next(
        n for n in database.get_collection("notifications").documents if n["channel"] == "telegram"
    )
    assert telegram["credential_source"] == "monitor"
    assert telegram["recipient"] == "monitor-chat"


def test_repeated_transition_processing_is_idempotent(database: FakeDatabase) -> None:
    user_id = ObjectId()
    monitor = _monitor(user_id)
    incident = _incident(monitor, user_id)
    database.get_collection("incidents").documents.append(incident)
    database.get_collection("users").documents.append(
        _user(user_id, smtp={"host": "h", "port": 1, "username": "u", "password": "enc:p", "from": "a@example.com"})
    )

    async def exercise() -> None:
        for _ in range(2):
            await create_incident_notifications(
                incident_id=incident["_id"],
                event="downtime",
                monitor=monitor,
                incident_start_time=incident["start_time"],
                session=object(),
            )

    asyncio.run(exercise())

    assert len(database.get_collection("notifications").documents) == 1
    assert incident["notification_events"] == ["downtime"]


def test_recovery_transition_creates_recovery_payload(database: FakeDatabase) -> None:
    user_id = ObjectId()
    monitor = _monitor(user_id)
    monitor["webhook_url"] = _cipher().encrypt(
        "https://hooks.example.com/path",
        **monitor_secret_context(user_id, monitor["_id"], "webhook_url"),
    )
    incident = _incident(monitor, user_id)
    database.get_collection("incidents").documents.append(incident)
    database.get_collection("users").documents.append(
        _user(user_id, webhook={"url": "enc:user-webhook"})
    )
    ended_at = monitor["last_checked_at"] + timedelta(minutes=5)
    downtime = (ended_at - incident["start_time"]).total_seconds()

    asyncio.run(
        create_incident_notifications(
            incident_id=incident["_id"],
            event="recovery",
            monitor=monitor,
            incident_start_time=incident["start_time"],
            ended_at=ended_at,
            downtime_seconds=downtime,
            session=object(),
        )
    )

    notifications = database.get_collection("notifications").documents
    notification = next(n for n in notifications if n["channel"] == "webhook")
    assert notification["credential_source"] == "monitor"
    assert notification["payload"]["event"] == "recovery"
    assert notification["payload"]["status"] == "UP"
    assert notification["payload"]["ended_at"] is not None
    assert notification["payload"]["downtime_seconds"] == downtime


class FakeScheduler:
    def __init__(self) -> None:
        self.jobs: dict[str, Any] = {}
        self.added: list[dict[str, Any]] = []
        self.rescheduled: list[dict[str, Any]] = []

    def get_job(self, job_id: str) -> Any:
        return self.jobs.get(job_id)

    def add_job(self, func: Any, trigger: str, **kwargs: Any) -> Any:
        job = type(
            "Job",
            (),
            {
                "id": kwargs["id"],
                "func": func,
                "trigger": type(
                    "Trigger", (), {"interval": timedelta(seconds=kwargs["seconds"])}
                )(),
                "options": kwargs,
            },
        )()
        self.jobs[job.id] = job
        self.added.append(kwargs)
        return job

    def reschedule_job(self, job_id: str, trigger: str, **kwargs: Any) -> None:
        self.rescheduled.append({"job_id": job_id, "trigger": trigger, **kwargs})
        self.jobs[job_id].trigger = type(
            "Trigger", (), {"interval": timedelta(seconds=kwargs["seconds"])}
        )()


def test_notification_job_registration_is_idempotent() -> None:
    scheduler = FakeScheduler()

    async def exercise() -> None:
        await register_notification_delivery_job(scheduler, object())
        await register_notification_delivery_job(scheduler, object())
        scheduler.jobs["notifications:deliver"].trigger.interval = timedelta(seconds=5)
        await register_notification_delivery_job(scheduler, object())

    asyncio.run(exercise())

    assert len(scheduler.added) == 1
    assert scheduler.added[0]["id"] == "notifications:deliver"
    assert scheduler.added[0]["seconds"] == 10
    assert scheduler.added[0]["max_instances"] == 1
    assert scheduler.added[0]["coalesce"] is True
    assert scheduler.rescheduled == [
        {"job_id": "notifications:deliver", "trigger": "interval", "seconds": 10}
    ]


def test_deleted_monitor_prevents_claimed_delivery(
    database: FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = ObjectId()
    monitor = _monitor(user_id)
    database.get_collection("monitors").documents.append(monitor)
    notifications = database.get_collection("notifications")
    notifications.documents.append(
        {
            "_id": ObjectId(),
            "user_id": user_id,
            "monitor_id": monitor["_id"],
            "status": "pending",
            "claim_token": None,
            "created_at": datetime.now(timezone.utc),
        }
    )
    sent: list[Any] = []

    async def fake_deliver(notification: dict[str, Any], settings: Any) -> None:
        sent.append(notification)

    monkeypatch.setattr(notification_service_module, "deliver_notification", fake_deliver)
    claimed = asyncio.run(_claim_one(datetime.now(timezone.utc)))
    assert claimed is not None
    database.get_collection("monitors").documents.clear()

    asyncio.run(_deliver_claimed(claimed, object()))

    assert sent == []
    stored = database.get_collection("notifications").documents[0]
    assert stored["status"] == "failed"
    assert stored["error"] == "monitor_unavailable"


def test_duplicate_notification_key_is_not_swallowed(database: FakeDatabase) -> None:
    user_id = ObjectId()
    monitor = _monitor(user_id)
    incident = _incident(monitor, user_id)
    database.get_collection("incidents").documents.append(incident)
    database.get_collection("users").documents.append(
        _user(
            user_id,
            smtp={
                "host": "h",
                "port": 1,
                "username": "u",
                "password": "enc:p",
                "from": "a@example.com",
            },
        )
    )
    notifications = database.get_collection("notifications")

    async def duplicate_update(*args: Any, **kwargs: Any) -> None:
        del args, kwargs
        raise DuplicateKeyError("duplicate")

    notifications.update_one = duplicate_update  # type: ignore[method-assign]

    with pytest.raises(DuplicateKeyError):
        asyncio.run(
            create_incident_notifications(
                incident_id=incident["_id"],
                event="downtime",
                monitor=monitor,
                incident_start_time=incident["start_time"],
                session=object(),
            )
        )


def test_claim_is_atomic_and_expired_claim_is_never_reclaimed(database: FakeDatabase) -> None:
    notifications = database.get_collection("notifications")
    notifications.documents.append(
        {"_id": ObjectId(), "status": "pending", "claim_token": None, "created_at": datetime.now(timezone.utc)}
    )
    now = datetime.now(timezone.utc)

    async def exercise() -> None:
        first = await _claim_one(now)
        second = await _claim_one(now)
        assert first is not None
        assert second is None
        assert first["claim_token"] is not None

        await _expire_claims(now + timedelta(seconds=61))
        stored = notifications.documents[0]
        assert stored["status"] == "failed"
        assert stored["error"] == "delivery_outcome_unknown"
        assert "claim_token" not in stored
        assert await _claim_one(now + timedelta(seconds=62)) is None

    asyncio.run(exercise())


def test_stale_worker_finalization_is_fenced_out(database: FakeDatabase) -> None:
    notifications = database.get_collection("notifications")
    notifications.documents.append(
        {"_id": ObjectId(), "status": "pending", "claim_token": None, "created_at": datetime.now(timezone.utc)}
    )
    now = datetime.now(timezone.utc)

    async def exercise() -> None:
        claimed = await _claim_one(now)
        assert claimed is not None
        await _expire_claims(now + timedelta(seconds=61))
        await _finalize(claimed, status="sent", error=None)

    asyncio.run(exercise())

    stored = notifications.documents[0]
    assert stored["status"] == "failed"
    assert stored["error"] == "delivery_outcome_unknown"


def test_delivery_batch_is_bounded(database: FakeDatabase, monkeypatch: pytest.MonkeyPatch) -> None:
    notifications = database.get_collection("notifications")
    now = datetime.now(timezone.utc)
    notifications.documents.extend(
        {"_id": ObjectId(), "status": "pending", "claim_token": None, "created_at": now}
        for _ in range(55)
    )
    delivered: list[Any] = []

    async def fake_deliver(notification: dict[str, Any], settings: Any) -> None:
        delivered.append(notification["_id"])

    monkeypatch.setattr(notification_service_module, "_deliver_claimed", fake_deliver)
    monkeypatch.setattr(notification_service_module, "_legacy_reconciled", True)

    asyncio.run(deliver_pending_notifications(object()))

    assert len(delivered) == 50
    assert sum(1 for d in notifications.documents if d["claim_token"] is None) == 5


def test_history_api_filters_scopes_and_redacts(database: FakeDatabase) -> None:
    user_id = ObjectId()
    other_id = ObjectId()
    now = datetime.now(timezone.utc)
    notifications = database.get_collection("notifications")
    notifications.documents.extend(
        [
            {
                "_id": ObjectId(),
                "user_id": user_id,
                "incident_id": ObjectId(),
                "monitor_id": ObjectId(),
                "event": "downtime",
                "channel": "webhook",
                "credential_source": "monitor",
                "recipient": "[redacted]",
                "payload": {"event": "downtime"},
                "status": "sent",
                "sent_at": now,
                "error": None,
                "created_at": now,
                "claim_token": ObjectId(),
            },
            {
                "_id": ObjectId(),
                "user_id": user_id,
                "incident_id": ObjectId(),
                "monitor_id": ObjectId(),
                "event": "recovery",
                "channel": "email",
                "credential_source": "user",
                "recipient": "owner@example.com",
                "payload": {"event": "recovery"},
                "status": "failed",
                "sent_at": None,
                "error": "smtp_error",
                "created_at": now - timedelta(minutes=1),
            },
            {
                "_id": ObjectId(),
                "user_id": other_id,
                "incident_id": ObjectId(),
                "monitor_id": ObjectId(),
                "event": "downtime",
                "channel": "email",
                "credential_source": "user",
                "recipient": "other@example.com",
                "payload": {},
                "status": "sent",
                "sent_at": now,
                "error": None,
                "created_at": now,
            },
        ]
    )
    user = AuthenticatedUser(id=user_id, username="alice", email="a@example.com", role="user")

    async def exercise() -> None:
        response = await list_notifications(
            incident_id=None,
            event=None,
            channel=None,
            status=None,
            limit=50,
            offset=0,
            current_user=user,
        )
        assert response.total == 2
        assert [item.event for item in response.items] == ["downtime", "recovery"]
        assert response.items[0].recipient == "[redacted]"
        assert not hasattr(response.items[0], "claim_token")

        filtered = await list_notifications(
            incident_id=None,
            event="recovery",
            channel="email",
            status="failed",
            limit=50,
            offset=0,
            current_user=user,
        )
        assert filtered.total == 1
        assert filtered.items[0].error == "smtp_error"

        page = await list_notifications(
            incident_id=None,
            event=None,
            channel=None,
            status=None,
            limit=1,
            offset=1,
            current_user=user,
        )
        assert len(page.items) == 1
        assert page.has_more is False

        with pytest.raises(ApiError):
            await list_notifications(
                incident_id=None,
                event="invalid",
                channel=None,
                status=None,
                limit=50,
                offset=0,
                current_user=user,
            )

    asyncio.run(exercise())


def test_email_failure_does_not_suppress_telegram(
    database: FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = ObjectId()
    monitor_id = ObjectId()
    database.get_collection("monitors").documents.append(
        {"_id": monitor_id, "user_id": user_id}
    )
    now = datetime.now(timezone.utc)
    database.get_collection("notifications").documents.extend(
        [
            {
                "_id": ObjectId(),
                "user_id": user_id,
                "monitor_id": monitor_id,
                "channel": "email",
                "event": "downtime",
                "status": "pending",
                "claim_token": None,
                "created_at": now,
                "payload": {},
            },
            {
                "_id": ObjectId(),
                "user_id": user_id,
                "monitor_id": monitor_id,
                "channel": "telegram",
                "event": "downtime",
                "status": "pending",
                "claim_token": None,
                "created_at": now + timedelta(seconds=1),
                "payload": {},
            },
            {
                "_id": ObjectId(),
                "user_id": user_id,
                "monitor_id": monitor_id,
                "channel": "webhook",
                "event": "downtime",
                "status": "pending",
                "claim_token": None,
                "created_at": now + timedelta(seconds=2),
                "payload": {},
            },
        ]
    )
    delivered: list[str] = []

    async def fake_deliver(notification: dict[str, Any], settings: Any, authorize: Any) -> None:
        del settings, authorize
        channel = notification["channel"]
        delivered.append(channel)
        if channel == "email":
            raise DeliveryError("smtp_error")

    monkeypatch.setattr(notification_service_module, "deliver_notification", fake_deliver)
    monkeypatch.setattr(notification_service_module, "_legacy_reconciled", True)

    asyncio.run(deliver_pending_notifications(object()))

    assert delivered == ["email", "telegram", "webhook"]
    stored = {n["channel"]: n for n in database.get_collection("notifications").documents}
    assert stored["email"]["status"] == "failed"
    assert stored["email"]["error"] == "smtp_error"
    assert stored["telegram"]["status"] == "sent"
    assert stored["webhook"]["status"] == "sent"


class FakeSMTP:
    messages: list[Any] = []
    instances: list[Any] = []
    login_calls: list[tuple[str, str]] = []
    quit_exception: Optional[BaseException] = None
    last_tls_context = None
    last_host: Optional[str] = None

    def __init__(self, host: str, port: int, timeout: int) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self.tls_context = None
        FakeSMTP.instances.append(self)
        FakeSMTP.last_host = host

    def starttls(self, context=None) -> None:
        self.tls_context = context
        FakeSMTP.last_tls_context = context
        return None

    def login(self, username: str, password: str) -> None:
        FakeSMTP.login_calls.append((username, password))
        return None

    def send_message(self, message: Any) -> None:
        self.messages.append(message)

    def quit(self) -> None:
        if self.quit_exception is not None:
            raise self.quit_exception
        return None


class FakeResponse:
    def __init__(self, status_code: int, body: Any = None) -> None:
        self.status_code = status_code
        self._body = body

    def json(self) -> Any:
        return self._body


class FakeAsyncClient:
    response = FakeResponse(200, {"ok": True})
    exception: Optional[BaseException] = None
    requests: list[Any] = []
    delay = 0.0
    post_calls = 0
    send_calls = 0

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        del args, kwargs

    async def __aenter__(self) -> "FakeAsyncClient":
        return self

    async def __aexit__(self, *exc_info: Any) -> bool:
        return False

    async def post(self, url: str, json: Any = None) -> FakeResponse:
        type(self).post_calls += 1
        self.requests.append((url, json))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.exception is not None:
            raise self.exception
        return self.response

    async def send(self, request: Any) -> FakeResponse:
        type(self).send_calls += 1
        self.requests.append(request)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.exception is not None:
            raise self.exception
        return self.response


def _email_notification() -> dict[str, Any]:
    return {
        "_id": ObjectId(),
        "user_id": ObjectId(),
        "monitor_id": ObjectId(),
        "recipient": "owner@example.com",
        "payload": {"event": "downtime", "monitor_name": "API", "url": "https://api.example.com"},
    }


def test_email_provider_success_and_missing_credentials(
    database: FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    notification = _email_notification()
    user_id = notification["user_id"]
    # A legacy per-user SMTP configuration exists but must be ignored:
    # delivery uses centralized system SMTP (system host and sender).
    password = _cipher().encrypt(
        "smtp-pass", **user_secret_context(user_id, "notification_settings.smtp.password")
    )
    database.get_collection("users").documents.append(
        _user(
            user_id,
            smtp={
                "host": "smtp.example.com",
                "port": 587,
                "username": "smtp",
                "password": password,
                "from": "no-reply@example.com",
                "use_tls": True,
            },
        )
    )
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    FakeSMTP.messages.clear()
    FakeSMTP.instances.clear()
    FakeSMTP.login_calls.clear()
    FakeSMTP.quit_exception = None

    asyncio.run(deliver_email(notification, _system_settings()))

    assert len(FakeSMTP.messages) == 1
    assert FakeSMTP.last_host == "smtp.system.test"
    assert FakeSMTP.messages[0]["From"] == "system@example.test"
    assert FakeSMTP.login_calls == [("system-user", "system-smtp-secret")]
    assert isinstance(FakeSMTP.last_tls_context, ssl.SSLContext)
    assert FakeSMTP.last_tls_context.verify_mode == ssl.CERT_REQUIRED
    assert FakeSMTP.last_tls_context.check_hostname is True

    # Without system SMTP configured, email fails safely even though the
    # legacy per-user SMTP settings above are still present.
    FakeSMTP.messages.clear()
    FakeSMTP.instances.clear()
    with pytest.raises(DeliveryError) as exc_info:
        asyncio.run(deliver_email(notification, _settings()))
    assert exc_info.value.code == "credential_unavailable"
    assert FakeSMTP.instances == []


@pytest.mark.parametrize(
    ("event", "expected_subject"),
    [("downtime", "DOWN"), ("recovery", "RECOVERED")],
)
def test_email_uses_central_system_smtp_without_user_config(
    database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
    event: str,
    expected_subject: str,
) -> None:
    notification = _email_notification()
    notification["payload"]["event"] = event
    settings = Settings(
        app_env="test",
        secret_encryption_keys=base64.b64encode(KEY).decode("ascii"),
        system_smtp_host="smtp.system.test",
        system_smtp_port=587,
        system_smtp_username="system-user",
        system_smtp_password="system-smtp-secret",
        system_smtp_from="system@example.test",
        system_smtp_use_tls=True,
    )
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    FakeSMTP.messages.clear()
    FakeSMTP.quit_exception = None
    FakeSMTP.last_tls_context = None

    asyncio.run(deliver_email(notification, settings))

    assert len(FakeSMTP.messages) == 1
    message = FakeSMTP.messages[0]
    assert message["From"] == "system@example.test"
    assert message["To"] == notification["recipient"]
    assert expected_subject in message["Subject"]
    assert isinstance(FakeSMTP.last_tls_context, ssl.SSLContext)
    assert FakeSMTP.last_tls_context.verify_mode == ssl.CERT_REQUIRED
    assert FakeSMTP.last_tls_context.check_hostname is True


def test_email_eligibility_depends_only_on_alert_email_and_enabled_flag() -> None:
    monitor = _monitor(ObjectId())
    # No user SMTP settings at all: email is still eligible via system SMTP.
    assert ("email", "system", "owner@example.com") in _eligible_channels(monitor, {})
    assert ("email", "system", "owner@example.com") in _eligible_channels(
        monitor, {"email_enabled": True, "smtp": {"host": "ignored.example.com"}}
    )
    assert not any(
        channel == "email"
        for channel, _, _ in _eligible_channels(monitor, {"email_enabled": False})
    )
    for invalid in ("", "   ", None):
        blank = dict(monitor, alert_email=invalid)
        assert not any(
            channel == "email" for channel, _, _ in _eligible_channels(blank, {})
        )


@pytest.mark.parametrize(
    "refusal",
    [
        smtplib.SMTPResponseException(550, b"sender refused"),
        smtplib.SMTPSenderRefused(553, b"sender refused", "system@example.test"),
        smtplib.SMTPRecipientsRefused({"owner@example.com": (550, b"no mailbox")}),
        smtplib.SMTPDataError(554, b"message refused"),
    ],
)
def test_email_definitive_smtp_refusal_is_known_failure_not_unknown(
    database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
    refusal: BaseException,
) -> None:
    # A positive server rejection is a definitive refusal, not an unknown
    # outcome, and must never be reported as (or retried like) success.
    notification = _email_notification()
    FailingSMTP.stage = "send"
    FailingSMTP.exception = refusal
    monkeypatch.setattr(smtplib, "SMTP", FailingSMTP)
    FakeSMTP.messages.clear()

    try:
        with pytest.raises(DeliveryError) as exc_info:
            asyncio.run(deliver_email(notification, _system_settings()))
    finally:
        FailingSMTP.stage = None
        FailingSMTP.exception = None

    assert exc_info.value.code == "smtp_error"
    assert FakeSMTP.messages == []


def test_email_starttls_failure_prevents_login_and_dispatch(
    database: FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    notification = _email_notification()
    FailingSMTP.stage = "starttls"
    FailingSMTP.exception = ssl.SSLCertVerificationError("certificate invalid")
    monkeypatch.setattr(smtplib, "SMTP", FailingSMTP)
    FakeSMTP.messages.clear()
    FakeSMTP.login_calls.clear()

    try:
        with pytest.raises(DeliveryError) as exc_info:
            asyncio.run(deliver_email(notification, _system_settings()))
    finally:
        FailingSMTP.stage = None
        FailingSMTP.exception = None

    assert exc_info.value.code == "smtp_error"
    assert FakeSMTP.login_calls == []
    assert FakeSMTP.messages == []


def test_legacy_user_source_email_row_delivers_via_system_smtp(
    database: FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Existing pending rows (credential_source="user") remain deliverable
    # through centralized system SMTP using their recipient snapshot.
    notification = _email_notification()
    notification["credential_source"] = "user"
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    FakeSMTP.messages.clear()
    FakeSMTP.instances.clear()
    FakeSMTP.quit_exception = None

    asyncio.run(deliver_email(notification, _system_settings()))

    assert len(FakeSMTP.messages) == 1
    assert FakeSMTP.last_host == "smtp.system.test"
    assert FakeSMTP.messages[0]["From"] == "system@example.test"
    assert FakeSMTP.messages[0]["To"] == notification["recipient"]


def _settings() -> Settings:
    return Settings(
        app_env="test",
        secret_encryption_keys=base64.b64encode(KEY).decode("ascii"),
    )


def _system_settings() -> Settings:
    """Settings with centralized system SMTP configured (no user SMTP)."""
    return Settings(
        app_env="test",
        secret_encryption_keys=base64.b64encode(KEY).decode("ascii"),
        system_smtp_host="smtp.system.test",
        system_smtp_port=587,
        system_smtp_username="system-user",
        system_smtp_password="system-smtp-secret",
        system_smtp_from="system@example.test",
        system_smtp_use_tls=True,
    )


def test_telegram_provider_success_and_sanitized_failure(
    database: FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = ObjectId()
    monitor = _monitor(user_id, telegram={"bot_token": "enc-token", "chat_id": "chat"})
    database.get_collection("monitors").documents.append(monitor)
    token = _cipher().encrypt(
        SECRET_MARKER,
        **monitor_secret_context(user_id, monitor["_id"], "telegram.bot_token"),
    )
    monitor["telegram"]["bot_token"] = token
    notification = {
        "_id": ObjectId(),
        "user_id": user_id,
        "monitor_id": monitor["_id"],
        "credential_source": "monitor",
        "recipient": "chat",
        "payload": {"event": "downtime", "monitor_name": "API", "url": "https://api.example.com"},
    }
    monkeypatch.setattr(providers_module.httpx, "AsyncClient", FakeAsyncClient)
    FakeAsyncClient.response = FakeResponse(200, {"ok": True})
    FakeAsyncClient.exception = None

    asyncio.run(deliver_telegram(notification, _settings()))

    FakeAsyncClient.response = FakeResponse(400, {"description": SECRET_MARKER})
    with pytest.raises(DeliveryError) as exc_info:
        asyncio.run(deliver_telegram(notification, _settings()))
    assert exc_info.value.code == "telegram_error"
    assert SECRET_MARKER not in str(exc_info.value)


def test_webhook_provider_success_rejection_and_redirect(
    database: FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = ObjectId()
    monitor = _monitor(user_id)
    monitor["webhook_url"] = _cipher().encrypt(
        "https://hooks.example.com/path",
        **monitor_secret_context(user_id, monitor["_id"], "webhook_url"),
    )
    database.get_collection("monitors").documents.append(monitor)
    notification = {
        "_id": ObjectId(),
        "user_id": user_id,
        "monitor_id": monitor["_id"],
        "credential_source": "monitor",
        "event": "downtime",
        "payload": {"event": "downtime"},
    }
    request = httpx.Request("POST", "https://93.184.216.34/hook")

    async def fake_build(*args: Any, **kwargs: Any) -> httpx.Request:
        return request

    monkeypatch.setattr(providers_module, "build_pinned_request", fake_build)
    monkeypatch.setattr(providers_module.httpx, "AsyncClient", FakeAsyncClient)
    FakeAsyncClient.response = FakeResponse(200)
    FakeAsyncClient.exception = None
    asyncio.run(deliver_webhook(notification, _settings()))

    FakeAsyncClient.response = FakeResponse(302)
    with pytest.raises(DeliveryError) as redirect_error:
        asyncio.run(deliver_webhook(notification, _settings()))
    assert redirect_error.value.code == "webhook_error"

    FakeAsyncClient.response = FakeResponse(200)
    FakeAsyncClient.exception = httpx.TimeoutException("timeout")
    with pytest.raises(DeliveryError) as timeout_error:
        asyncio.run(deliver_webhook(notification, _settings()))
    assert timeout_error.value.code == "delivery_outcome_unknown"
    assert "timeout" not in str(timeout_error.value)


def _claimed_row(
    database: FakeDatabase,
    *,
    lease_seconds: int = 60,
    claim_token: Optional[ObjectId] = None,
    status: str = "pending",
) -> tuple[dict[str, Any], dict[str, Any]]:
    user_id = ObjectId()
    monitor = _monitor(user_id)
    database.get_collection("monitors").documents.append(monitor)
    row = {
        "_id": ObjectId(),
        "user_id": user_id,
        "monitor_id": monitor["_id"],
        "status": status,
        "claim_token": claim_token or ObjectId(),
        "claimed_at": datetime.now(timezone.utc),
        "claimed_by": "worker",
        "lease_expires_at": datetime.now(timezone.utc) + timedelta(seconds=lease_seconds),
        "channel": "email",
        "recipient": "owner@example.com",
        "event": "downtime",
        "payload": {},
    }
    database.get_collection("notifications").documents.append(row)
    return dict(row), monitor


@pytest.mark.parametrize(
    ("lease_seconds", "token_mismatch", "status", "expect_send"),
    [
        (60, False, "pending", True),
        (-1, False, "pending", False),
        (-1, False, "failed", False),
        (60, True, "pending", False),
        (60, False, "sent", False),
    ],
)
def test_final_authorization_requires_valid_unexpired_claim(
    database: FakeDatabase,
    lease_seconds: int,
    token_mismatch: bool,
    status: str,
    expect_send: bool,
) -> None:
    claimed, _ = _claimed_row(
        database,
        lease_seconds=lease_seconds,
        status=status,
    )
    if token_mismatch:
        database.get_collection("notifications").documents[0]["claim_token"] = ObjectId()

    authorized = asyncio.run(_authorize_delivery(claimed))

    assert authorized is expect_send


def test_concurrent_expiry_wins_cannot_authorize_delivery(
    database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    claimed, _ = _claimed_row(database, lease_seconds=-1)
    sent: list[Any] = []

    async def fake_deliver(notification: dict[str, Any], settings: Any) -> None:
        sent.append(notification)

    monkeypatch.setattr(notification_service_module, "deliver_notification", fake_deliver)

    async def exercise() -> None:
        # Simulate the expiry worker processing the row before the worker's
        # final claim verification.
        await _expire_claims(datetime.now(timezone.utc))
        await _deliver_claimed(claimed, object())

    asyncio.run(exercise())

    assert sent == []
    stored = database.get_collection("notifications").documents[0]
    assert stored["status"] == "failed"
    assert stored["error"] == "delivery_outcome_unknown"


def test_authorization_renews_lease_atomically(database: FakeDatabase) -> None:
    claimed, _ = _claimed_row(database, lease_seconds=1)
    original_lease = claimed["lease_expires_at"]

    authorized = asyncio.run(_authorize_delivery(claimed))

    assert authorized is True
    stored = database.get_collection("notifications").documents[0]
    assert stored["lease_expires_at"] > original_lease


def test_legacy_marker_reconciliation_processes_every_batch(database: FakeDatabase) -> None:
    incidents = database.get_collection("incidents")
    notifications = database.get_collection("notifications")
    for _ in range(501):
        incident_id = ObjectId()
        incidents.documents.append(
            {"_id": incident_id, "status": "OPEN", "notification_events": []}
        )
        notifications.documents.append(
            {"_id": ObjectId(), "incident_id": incident_id, "event": "downtime"}
        )
    incidents.documents.append({"_id": ObjectId(), "status": "OPEN", "notification_events": []})
    notifications.documents.extend(
        [
            {"_id": ObjectId(), "incident_id": ObjectId(), "event": "recovery"},
            {"_id": ObjectId(), "incident_id": "invalid", "event": "downtime"},
            {"_id": ObjectId(), "incident_id": incidents.documents[0]["_id"], "event": "invalid"},
        ]
    )

    reconciled = asyncio.run(
        notification_service_module.reconcile_legacy_notification_markers(batch_size=100)
    )

    assert reconciled == 501
    assert all(
        document["notification_events"] == ["downtime"]
        for document in incidents.documents[:501]
    )
    assert len(notifications.documents) == 504

    again = asyncio.run(
        notification_service_module.reconcile_legacy_notification_markers(batch_size=100)
    )
    assert again == 0


def test_legacy_marker_reconciliation_resumes_after_interruption(
    database: FakeDatabase,
) -> None:
    incidents = database.get_collection("incidents")
    notifications = database.get_collection("notifications")
    for _ in range(120):
        incident_id = ObjectId()
        incidents.documents.append(
            {"_id": incident_id, "status": "OPEN", "notification_events": []}
        )
        notifications.documents.append(
            {"_id": ObjectId(), "incident_id": incident_id, "event": "downtime"}
        )
    notifications.fail_find_after = 1

    with pytest.raises(PyMongoError):
        asyncio.run(
            notification_service_module.reconcile_legacy_notification_markers(batch_size=50)
        )

    assert sum(bool(d["notification_events"]) for d in incidents.documents) == 50

    notifications.fail_find_after = None
    asyncio.run(
        notification_service_module.reconcile_legacy_notification_markers(batch_size=50)
    )

    assert all(d["notification_events"] == ["downtime"] for d in incidents.documents)


def test_delivery_does_not_start_before_reconciliation(
    database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    claimed: list[Any] = []

    async def failing_reconcile(batch_size: int = 500) -> int:
        del batch_size
        raise PyMongoError("read failed")

    async def fake_claim(now: Any) -> Optional[dict[str, Any]]:
        claimed.append(now)
        return None

    monkeypatch.setattr(notification_service_module, "_legacy_reconciled", False)
    monkeypatch.setattr(
        notification_service_module,
        "reconcile_legacy_notification_markers",
        failing_reconcile,
    )
    monkeypatch.setattr(notification_service_module, "_claim_one", fake_claim)

    with pytest.raises(ApiError):
        asyncio.run(deliver_pending_notifications(object()))

    assert claimed == []
    assert notification_service_module._legacy_reconciled is False


class FailingSMTP(FakeSMTP):
    stage: Optional[str] = None
    exception: Optional[BaseException] = None

    def __init__(self, host: str, port: int, timeout: int) -> None:
        if self.stage == "connect":
            raise self.exception or TimeoutError()
        super().__init__(host, port, timeout)

    def starttls(self, context=None) -> None:
        if self.stage == "starttls":
            raise self.exception or RuntimeError("starttls")
        return super().starttls(context=context)

    def login(self, username: str, password: str) -> None:
        if self.stage == "login":
            raise self.exception or RuntimeError("login")
        return super().login(username, password)

    def send_message(self, message: Any) -> None:
        if self.stage == "send":
            raise self.exception or TimeoutError()
        return super().send_message(message)


@pytest.mark.parametrize(
    ("stage", "expected_code"),
    [
        ("connect", "smtp_error"),
        ("starttls", "smtp_error"),
        ("login", "smtp_error"),
        ("send", "delivery_outcome_unknown"),
    ],
)
def test_smtp_failures_are_bounded_and_sanitized(
    database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
    expected_code: str,
) -> None:
    notification = _email_notification()
    FailingSMTP.stage = stage
    FailingSMTP.exception = TimeoutError(SECRET_MARKER)
    monkeypatch.setattr(smtplib, "SMTP", FailingSMTP)
    FakeSMTP.messages.clear()
    FakeSMTP.login_calls.clear()

    try:
        with pytest.raises(DeliveryError) as exc_info:
            asyncio.run(deliver_email(notification, _system_settings()))
    finally:
        FailingSMTP.stage = None
        FailingSMTP.exception = None

    assert exc_info.value.code == expected_code
    assert SECRET_MARKER not in str(exc_info.value)
    if stage == "starttls":
        # STARTTLS failure must prevent authentication and dispatch.
        assert FakeSMTP.login_calls == []
        assert FakeSMTP.messages == []


def test_email_cancellation_propagates_without_retry(
    database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    notification = _email_notification()
    attempts = 0

    async def cancelled(*args: Any, **kwargs: Any) -> Any:
        nonlocal attempts
        attempts += 1
        raise asyncio.CancelledError()

    monkeypatch.setattr(providers_module.asyncio, "to_thread", cancelled)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(deliver_email(notification, _system_settings()))

    assert attempts == 1


def _telegram_notification(
    user_id: ObjectId, monitor_id: ObjectId, recipient: str
) -> dict[str, Any]:
    return {
        "_id": ObjectId(),
        "user_id": user_id,
        "monitor_id": monitor_id,
        "credential_source": "user",
        "recipient": recipient,
        "payload": {"event": "downtime", "monitor_name": "API", "url": "https://api.example.com"},
    }


def test_telegram_uses_immutable_recipient_with_rotated_token(
    database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = ObjectId()
    monitor = _monitor(user_id)
    database.get_collection("monitors").documents.append(monitor)
    user = _user(
        user_id,
        telegram={
            "bot_token": _cipher().encrypt(
                "old-token", **user_secret_context(user_id, "notification_settings.telegram.bot_token")
            ),
            "chat_id": "original-chat",
        },
    )
    database.get_collection("users").documents.append(user)
    notification = _telegram_notification(user_id, monitor["_id"], "original-chat")
    monkeypatch.setattr(providers_module.httpx, "AsyncClient", FakeAsyncClient)
    FakeAsyncClient.response = FakeResponse(200, {"ok": True})
    FakeAsyncClient.exception = None
    FakeAsyncClient.requests.clear()

    user["notification_settings"]["telegram"] = {
        "bot_token": _cipher().encrypt(
            "new-token", **user_secret_context(user_id, "notification_settings.telegram.bot_token")
        ),
        "chat_id": "changed-chat",
    }

    asyncio.run(deliver_telegram(notification, _settings()))

    url, body = FakeAsyncClient.requests[0]
    assert "new-token" in url
    assert "old-token" not in url
    assert body["chat_id"] == "original-chat"


def test_telegram_monitor_source_never_falls_back_to_user(
    database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = ObjectId()
    monitor = _monitor(user_id, telegram={"bot_token": None, "chat_id": "monitor-chat"})
    database.get_collection("monitors").documents.append(monitor)
    database.get_collection("users").documents.append(
        _user(
            user_id,
            telegram={
                "bot_token": _cipher().encrypt(
                    "user-token", **user_secret_context(user_id, "notification_settings.telegram.bot_token")
                ),
                "chat_id": "user-chat",
            },
        )
    )
    notification = {
        "_id": ObjectId(),
        "user_id": user_id,
        "monitor_id": monitor["_id"],
        "credential_source": "monitor",
        "recipient": "monitor-chat",
        "payload": {},
    }
    monkeypatch.setattr(providers_module.httpx, "AsyncClient", FakeAsyncClient)

    with pytest.raises(DeliveryError) as exc_info:
        asyncio.run(deliver_telegram(notification, _settings()))

    assert exc_info.value.code == "credential_unavailable"


def test_telegram_invalid_recipient_is_rejected(
    database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = ObjectId()
    monitor = _monitor(user_id)
    database.get_collection("monitors").documents.append(monitor)
    database.get_collection("users").documents.append(
        _user(
            user_id,
            telegram={
                "bot_token": _cipher().encrypt(
                    "token", **user_secret_context(user_id, "notification_settings.telegram.bot_token")
                ),
                "chat_id": "valid-chat",
            },
        )
    )
    notification = _telegram_notification(user_id, monitor["_id"], "bad chat id")
    monkeypatch.setattr(providers_module.httpx, "AsyncClient", FakeAsyncClient)

    with pytest.raises(DeliveryError) as exc_info:
        asyncio.run(deliver_telegram(notification, _settings()))

    assert exc_info.value.code == "credential_unavailable"


def test_webhook_rotates_within_snapshotted_source_only(
    database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = ObjectId()
    monitor = _monitor(user_id)
    monitor["webhook_url"] = _cipher().encrypt(
        "https://old.example.com/hook",
        **monitor_secret_context(user_id, monitor["_id"], "webhook_url"),
    )
    database.get_collection("monitors").documents.append(monitor)
    database.get_collection("users").documents.append(
        _user(
            user_id,
            webhook={
                "url": _cipher().encrypt(
                    "https://user.example.com/hook",
                    **user_secret_context(user_id, "notification_settings.webhook.url"),
                )
            },
        )
    )
    notification = {
        "_id": ObjectId(),
        "user_id": user_id,
        "monitor_id": monitor["_id"],
        "credential_source": "monitor",
        "recipient": "[redacted]",
        "event": "downtime",
        "payload": {"event": "downtime"},
    }
    captured: list[str] = []

    async def fake_build(url: str, **kwargs: Any) -> httpx.Request:
        captured.append(url)
        return httpx.Request("POST", "https://93.184.216.34/hook")

    monkeypatch.setattr(providers_module, "build_pinned_request", fake_build)
    monkeypatch.setattr(providers_module.httpx, "AsyncClient", FakeAsyncClient)
    FakeAsyncClient.response = FakeResponse(200)
    FakeAsyncClient.exception = None

    monitor["webhook_url"] = _cipher().encrypt(
        "https://new.example.com/hook",
        **monitor_secret_context(user_id, monitor["_id"], "webhook_url"),
    )
    asyncio.run(deliver_webhook(notification, _settings()))
    assert captured == ["https://new.example.com/hook"]

    monitor["webhook_url"] = None
    with pytest.raises(DeliveryError) as exc_info:
        asyncio.run(deliver_webhook(notification, _settings()))
    assert exc_info.value.code == "credential_unavailable"
    assert captured == ["https://new.example.com/hook"]


def test_email_authorization_failure_prevents_smtp(
    database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    notification = _email_notification()
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    FakeSMTP.messages.clear()
    FakeSMTP.instances.clear()

    async def deny() -> bool:
        return False

    with pytest.raises(DeliveryNotAuthorized):
        asyncio.run(deliver_email(notification, _system_settings(), deny))

    # Authorization runs before any SMTP connection is opened.
    assert FakeSMTP.messages == []
    assert FakeSMTP.instances == []


def test_telegram_authorization_failure_prevents_post(
    database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = ObjectId()
    monitor = _monitor(user_id)
    database.get_collection("monitors").documents.append(monitor)
    database.get_collection("users").documents.append(
        _user(
            user_id,
            telegram={
                "bot_token": _cipher().encrypt(
                    "token", **user_secret_context(user_id, "notification_settings.telegram.bot_token")
                ),
                "chat_id": "chat",
            },
        )
    )
    notification = _telegram_notification(user_id, monitor["_id"], "chat")
    monkeypatch.setattr(providers_module.httpx, "AsyncClient", FakeAsyncClient)
    FakeAsyncClient.requests.clear()

    async def deny() -> bool:
        return False

    with pytest.raises(DeliveryNotAuthorized):
        asyncio.run(deliver_telegram(notification, _settings(), deny))

    assert FakeAsyncClient.requests == []


def test_webhook_prepares_request_before_final_authorization(
    database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = ObjectId()
    monitor = _monitor(user_id)
    monitor["webhook_url"] = _cipher().encrypt(
        "https://hooks.example.com/path",
        **monitor_secret_context(user_id, monitor["_id"], "webhook_url"),
    )
    database.get_collection("monitors").documents.append(monitor)
    notification = {
        "_id": ObjectId(),
        "user_id": user_id,
        "monitor_id": monitor["_id"],
        "credential_source": "monitor",
        "recipient": "[redacted]",
        "event": "downtime",
        "payload": {"event": "downtime"},
    }
    events: list[str] = []

    async def fake_build(*args: Any, **kwargs: Any) -> httpx.Request:
        events.append("prepared")
        return httpx.Request("POST", "https://93.184.216.34/hook")

    async def deny() -> bool:
        events.append("authorized")
        return False

    monkeypatch.setattr(providers_module, "build_pinned_request", fake_build)
    monkeypatch.setattr(providers_module.httpx, "AsyncClient", FakeAsyncClient)
    FakeAsyncClient.requests.clear()

    with pytest.raises(DeliveryNotAuthorized):
        asyncio.run(deliver_webhook(notification, _settings(), deny))

    assert events == ["prepared", "authorized"]
    assert FakeAsyncClient.requests == []


@pytest.mark.parametrize(
    ("channel", "settings_document", "monitor_override"),
    [
        ("email", "not-a-dict", None),
        ("email", {"smtp": "not-a-dict"}, None),
        ("telegram", {"telegram": "not-a-dict"}, None),
        ("telegram", {"telegram": {"bot_token": "enc:v1:bad"}}, None),
        ("webhook", {"webhook": "not-a-dict"}, None),
        ("telegram_monitor", {}, {"telegram": "not-a-dict"}),
    ],
)
def test_malformed_notification_settings_fail_safely(
    database: FakeDatabase,
    channel: str,
    settings_document: Any,
    monitor_override: Optional[dict[str, Any]],
) -> None:
    user_id = ObjectId()
    monitor = _monitor(user_id, **(monitor_override or {}))
    database.get_collection("monitors").documents.append(monitor)
    user = {"_id": user_id}
    if settings_document != "not-a-dict":
        user["notification_settings"] = settings_document
    else:
        user["notification_settings"] = "not-a-dict"
    database.get_collection("users").documents.append(user)
    notification = {
        "_id": ObjectId(),
        "user_id": user_id,
        "monitor_id": monitor["_id"],
        "credential_source": "monitor" if channel == "telegram_monitor" else "user",
        "recipient": "chat" if "telegram" in channel else "owner@example.com",
        "event": "downtime",
        "payload": {"event": "downtime"},
    }

    with pytest.raises(DeliveryError) as exc_info:
        if channel.startswith("email"):
            asyncio.run(deliver_email(notification, _settings()))
        elif channel.startswith("telegram"):
            asyncio.run(deliver_telegram(notification, _settings()))
        else:
            asyncio.run(deliver_webhook(notification, _settings()))

    assert exc_info.value.code == "credential_unavailable"


def test_smtp_cleanup_failure_does_not_override_success(
    database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    notification = _email_notification()
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    FakeSMTP.messages.clear()
    FakeSMTP.quit_exception = RuntimeError("cleanup failed")

    try:
        asyncio.run(deliver_email(notification, _system_settings()))
    finally:
        FakeSMTP.quit_exception = None

    assert len(FakeSMTP.messages) == 1


def test_webhook_preparation_timeout_prevents_send(
    database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = ObjectId()
    monitor = _monitor(user_id)
    monitor["webhook_url"] = _cipher().encrypt(
        "https://hooks.example.com/path",
        **monitor_secret_context(user_id, monitor["_id"], "webhook_url"),
    )
    database.get_collection("monitors").documents.append(monitor)
    notification = {
        "_id": ObjectId(),
        "user_id": user_id,
        "monitor_id": monitor["_id"],
        "credential_source": "monitor",
        "recipient": "[redacted]",
        "event": "downtime",
        "payload": {},
    }

    async def slow_build(*args: Any, **kwargs: Any) -> httpx.Request:
        await asyncio.sleep(0.05)
        return httpx.Request("POST", "https://93.184.216.34/hook")

    monkeypatch.setattr(providers_module, "build_pinned_request", slow_build)
    monkeypatch.setattr(providers_module, "TOTAL_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(providers_module.httpx, "AsyncClient", FakeAsyncClient)
    FakeAsyncClient.requests.clear()

    with pytest.raises(DeliveryError) as exc_info:
        asyncio.run(deliver_webhook(notification, _settings()))

    assert exc_info.value.code == "webhook_error"
    assert FakeAsyncClient.requests == []


def test_telegram_overall_deadline_is_bounded(
    database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = ObjectId()
    monitor = _monitor(user_id)
    database.get_collection("monitors").documents.append(monitor)
    database.get_collection("users").documents.append(
        _user(
            user_id,
            telegram={
                "bot_token": _cipher().encrypt(
                    "token", **user_secret_context(user_id, "notification_settings.telegram.bot_token")
                ),
                "chat_id": "chat",
            },
        )
    )
    notification = _telegram_notification(user_id, monitor["_id"], "chat")
    monkeypatch.setattr(providers_module.httpx, "AsyncClient", FakeAsyncClient)
    monkeypatch.setattr(providers_module, "TOTAL_TIMEOUT_SECONDS", 0.01)
    FakeAsyncClient.delay = 0.05
    FakeAsyncClient.post_calls = 0
    FakeAsyncClient.exception = None

    try:
        with pytest.raises(DeliveryError) as exc_info:
            asyncio.run(deliver_telegram(notification, _settings()))
    finally:
        FakeAsyncClient.delay = 0.0

    assert exc_info.value.code == "delivery_outcome_unknown"
    assert FakeAsyncClient.post_calls == 1


def test_webhook_send_deadline_is_bounded(
    database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = ObjectId()
    monitor = _monitor(user_id)
    monitor["webhook_url"] = _cipher().encrypt(
        "https://hooks.example.com/path",
        **monitor_secret_context(user_id, monitor["_id"], "webhook_url"),
    )
    database.get_collection("monitors").documents.append(monitor)
    notification = {
        "_id": ObjectId(),
        "user_id": user_id,
        "monitor_id": monitor["_id"],
        "credential_source": "monitor",
        "recipient": "[redacted]",
        "event": "downtime",
        "payload": {},
    }

    async def fast_build(*args: Any, **kwargs: Any) -> httpx.Request:
        return httpx.Request("POST", "https://93.184.216.34/hook")

    monkeypatch.setattr(providers_module, "build_pinned_request", fast_build)
    monkeypatch.setattr(providers_module.httpx, "AsyncClient", FakeAsyncClient)
    monkeypatch.setattr(providers_module, "TOTAL_TIMEOUT_SECONDS", 0.01)
    FakeAsyncClient.delay = 0.05
    FakeAsyncClient.send_calls = 0
    FakeAsyncClient.exception = None

    try:
        with pytest.raises(DeliveryError) as exc_info:
            asyncio.run(deliver_webhook(notification, _settings()))
    finally:
        FakeAsyncClient.delay = 0.0

    assert exc_info.value.code == "delivery_outcome_unknown"
    assert FakeAsyncClient.send_calls == 1


def test_telegram_cancellation_propagates(
    database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = ObjectId()
    monitor = _monitor(user_id)
    database.get_collection("monitors").documents.append(monitor)
    database.get_collection("users").documents.append(
        _user(
            user_id,
            telegram={
                "bot_token": _cipher().encrypt(
                    "token", **user_secret_context(user_id, "notification_settings.telegram.bot_token")
                ),
                "chat_id": "chat",
            },
        )
    )
    notification = _telegram_notification(user_id, monitor["_id"], "chat")
    monkeypatch.setattr(providers_module.httpx, "AsyncClient", FakeAsyncClient)
    FakeAsyncClient.exception = asyncio.CancelledError()

    try:
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(deliver_telegram(notification, _settings()))
    finally:
        FakeAsyncClient.exception = None


@pytest.mark.parametrize("port", ["587", 0, 70_000, True, None])
def test_smtp_invalid_port_does_not_start_thread(
    database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
    port: Any,
) -> None:
    notification = _email_notification()
    # Invalid system SMTP port: construction fails safely and no SMTP
    # connection/thread is started. (Per-user SMTP port is irrelevant.)
    settings = SimpleNamespace(
        system_smtp_host="smtp.system.test",
        system_smtp_port=port,
        system_smtp_username="system-user",
        system_smtp_password="system-smtp-secret",
        system_smtp_from="system@example.test",
        system_smtp_use_tls=True,
    )
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    FakeSMTP.messages.clear()
    FakeSMTP.instances.clear()

    with pytest.raises(DeliveryError) as exc_info:
        asyncio.run(deliver_email(notification, settings))

    assert exc_info.value.code == "credential_unavailable"
    assert FakeSMTP.messages == []
    assert FakeSMTP.instances == []


def _seed_telegram_delivery(database: FakeDatabase) -> dict[str, Any]:
    user_id = ObjectId()
    monitor = _monitor(user_id)
    database.get_collection("monitors").documents.append(monitor)
    database.get_collection("users").documents.append(
        _user(
            user_id,
            telegram={
                "bot_token": _cipher().encrypt(
                    "token", **user_secret_context(user_id, "notification_settings.telegram.bot_token")
                ),
                "chat_id": "chat",
            },
        )
    )
    return _telegram_notification(user_id, monitor["_id"], "chat")


@pytest.mark.parametrize(
    "exception",
    [
        httpx.ReadError("read failed"),
        httpx.WriteError("write failed"),
        httpx.RemoteProtocolError("protocol failed"),
    ],
)
def test_telegram_ambiguous_transport_failures_after_dispatch(
    database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
    exception: BaseException,
) -> None:
    notification = _seed_telegram_delivery(database)
    monkeypatch.setattr(providers_module.httpx, "AsyncClient", FakeAsyncClient)
    FakeAsyncClient.requests.clear()
    FakeAsyncClient.post_calls = 0
    FakeAsyncClient.exception = exception

    try:
        with pytest.raises(DeliveryError) as exc_info:
            asyncio.run(deliver_telegram(notification, _settings()))
    finally:
        FakeAsyncClient.exception = None

    assert exc_info.value.code == "delivery_outcome_unknown"
    assert FakeAsyncClient.post_calls == 1


def test_telegram_connect_timeout_is_definitive(
    database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    notification = _seed_telegram_delivery(database)
    monkeypatch.setattr(providers_module.httpx, "AsyncClient", FakeAsyncClient)
    FakeAsyncClient.exception = httpx.ConnectTimeout("connect failed")

    try:
        with pytest.raises(DeliveryError) as exc_info:
            asyncio.run(deliver_telegram(notification, _settings()))
    finally:
        FakeAsyncClient.exception = None

    assert exc_info.value.code == "telegram_error"


@pytest.mark.parametrize(
    "exception",
    [
        httpx.ReadError("read failed"),
        httpx.WriteError("write failed"),
        httpx.RemoteProtocolError("protocol failed"),
    ],
)
def test_webhook_ambiguous_transport_failures_after_dispatch(
    database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
    exception: BaseException,
) -> None:
    user_id = ObjectId()
    monitor = _monitor(user_id)
    monitor["webhook_url"] = _cipher().encrypt(
        "https://hooks.example.com/path",
        **monitor_secret_context(user_id, monitor["_id"], "webhook_url"),
    )
    database.get_collection("monitors").documents.append(monitor)
    notification = {
        "_id": ObjectId(),
        "user_id": user_id,
        "monitor_id": monitor["_id"],
        "credential_source": "monitor",
        "recipient": "[redacted]",
        "event": "downtime",
        "payload": {},
    }

    async def fake_build(*args: Any, **kwargs: Any) -> httpx.Request:
        return httpx.Request("POST", "https://93.184.216.34/hook")

    monkeypatch.setattr(providers_module, "build_pinned_request", fake_build)
    monkeypatch.setattr(providers_module.httpx, "AsyncClient", FakeAsyncClient)
    FakeAsyncClient.requests.clear()
    FakeAsyncClient.send_calls = 0
    FakeAsyncClient.exception = exception

    try:
        with pytest.raises(DeliveryError) as exc_info:
            asyncio.run(deliver_webhook(notification, _settings()))
    finally:
        FakeAsyncClient.exception = None

    assert exc_info.value.code == "delivery_outcome_unknown"
    assert FakeAsyncClient.send_calls == 1


def test_webhook_connect_timeout_is_definitive(
    database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = ObjectId()
    monitor = _monitor(user_id)
    monitor["webhook_url"] = _cipher().encrypt(
        "https://hooks.example.com/path",
        **monitor_secret_context(user_id, monitor["_id"], "webhook_url"),
    )
    database.get_collection("monitors").documents.append(monitor)
    notification = {
        "_id": ObjectId(),
        "user_id": user_id,
        "monitor_id": monitor["_id"],
        "credential_source": "monitor",
        "recipient": "[redacted]",
        "event": "downtime",
        "payload": {},
    }

    async def fake_build(*args: Any, **kwargs: Any) -> httpx.Request:
        return httpx.Request("POST", "https://93.184.216.34/hook")

    monkeypatch.setattr(providers_module, "build_pinned_request", fake_build)
    monkeypatch.setattr(providers_module.httpx, "AsyncClient", FakeAsyncClient)
    FakeAsyncClient.exception = httpx.ConnectTimeout("connect failed")

    try:
        with pytest.raises(DeliveryError) as exc_info:
            asyncio.run(deliver_webhook(notification, _settings()))
    finally:
        FakeAsyncClient.exception = None

    assert exc_info.value.code == "webhook_error"


def test_aud010_legacy_plaintext_user_webhook_migrates_and_delivers(
    database: FakeDatabase, monkeypatch: pytest.MonkeyPatch, caplog: Any
) -> None:
    user_id = ObjectId()
    monitor = _monitor(user_id)
    database.get_collection("monitors").documents.append(monitor)
    database.get_collection("users").documents.append(
        _user(user_id, webhook={"url": "https://93.184.216.34/legacy-hook-secret"})
    )
    notification = {
        "_id": ObjectId(), "user_id": user_id, "monitor_id": monitor["_id"],
        "credential_source": "user", "recipient": "[redacted]",
        "event": "downtime", "payload": {},
    }
    captured: list[str] = []

    async def fake_build(url: str, **kwargs: Any) -> httpx.Request:
        captured.append(url)
        return httpx.Request("POST", "https://93.184.216.34/hook")

    monkeypatch.setattr(providers_module, "build_pinned_request", fake_build)
    monkeypatch.setattr(providers_module.httpx, "AsyncClient", FakeAsyncClient)
    FakeAsyncClient.response = FakeResponse(200)
    FakeAsyncClient.exception = None
    FakeAsyncClient.requests.clear()

    with caplog.at_level(logging.INFO):
        asyncio.run(deliver_webhook(notification, _settings()))

    assert captured == ["https://93.184.216.34/legacy-hook-secret"]
    stored = database.get_collection("users").documents[0]["notification_settings"]["webhook"]["url"]
    assert stored.startswith("enc:v1:")
    assert "legacy-hook-secret" not in stored
    assert _cipher().decrypt(
        stored, **user_secret_context(user_id, "notification_settings.webhook.url")
    ) == "https://93.184.216.34/legacy-hook-secret"
    assert "legacy-hook-secret" not in caplog.text
    assert stored not in caplog.text

    first_envelope = stored
    asyncio.run(deliver_webhook(notification, _settings()))
    assert database.get_collection("users").documents[0]["notification_settings"]["webhook"]["url"] == first_envelope


def test_aud010_legacy_plaintext_monitor_webhook_migrates_and_delivers(
    database: FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = ObjectId()
    monitor = _monitor(user_id, webhook_url="https://93.184.216.34/monitor-hook")
    database.get_collection("monitors").documents.append(monitor)
    notification = {
        "_id": ObjectId(), "user_id": user_id, "monitor_id": monitor["_id"],
        "credential_source": "monitor", "recipient": "[redacted]",
        "event": "downtime", "payload": {},
    }
    captured: list[str] = []

    async def fake_build(url: str, **kwargs: Any) -> httpx.Request:
        captured.append(url)
        return httpx.Request("POST", "https://93.184.216.34/hook")

    monkeypatch.setattr(providers_module, "build_pinned_request", fake_build)
    monkeypatch.setattr(providers_module.httpx, "AsyncClient", FakeAsyncClient)
    FakeAsyncClient.response = FakeResponse(200)
    FakeAsyncClient.exception = None

    asyncio.run(deliver_webhook(notification, _settings()))

    assert captured == ["https://93.184.216.34/monitor-hook"]
    stored = database.get_collection("monitors").documents[0]["webhook_url"]
    assert stored.startswith("enc:v1:")
    assert _cipher().decrypt(
        stored, **monitor_secret_context(user_id, monitor["_id"], "webhook_url")
    ) == "https://93.184.216.34/monitor-hook"


def test_aud010_legacy_plaintext_telegram_token_migrates_and_delivers(
    database: FakeDatabase, monkeypatch: pytest.MonkeyPatch, caplog: Any
) -> None:
    user_id = ObjectId()
    monitor = _monitor(user_id)
    database.get_collection("monitors").documents.append(monitor)
    database.get_collection("users").documents.append(
        _user(user_id, telegram={"bot_token": "legacy-token-marker", "chat_id": "chat-123"})
    )
    notification = _telegram_notification(user_id, monitor["_id"], "chat-123")
    monkeypatch.setattr(providers_module.httpx, "AsyncClient", FakeAsyncClient)
    FakeAsyncClient.response = FakeResponse(200, {"ok": True})
    FakeAsyncClient.exception = None
    FakeAsyncClient.requests.clear()

    with caplog.at_level(logging.INFO):
        asyncio.run(deliver_telegram(notification, _settings()))

    stored = database.get_collection("users").documents[0]["notification_settings"]["telegram"]["bot_token"]
    assert stored.startswith("enc:v1:")
    assert _cipher().decrypt(
        stored, **user_secret_context(user_id, "notification_settings.telegram.bot_token")
    ) == "legacy-token-marker"
    assert "legacy-token-marker" in FakeAsyncClient.requests[0][0]
    assert "legacy-token-marker" not in caplog.text


def test_aud010_lazy_migration_retries_after_concurrent_update_miss(
    database: FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = ObjectId()
    monitor = _monitor(user_id, webhook_url="https://93.184.216.34/race-hook")
    monitors = database.get_collection("monitors")
    monitors.documents.append(monitor)
    original_update = monitors.update_one
    attempts = {"n": 0}

    async def flaky_update(query: Any, update: Any, *args: Any, **kwargs: Any) -> Any:
        attempts["n"] += 1
        if attempts["n"] == 1:
            return _Result(matched_count=0, modified_count=0)
        return await original_update(query, update, *args, **kwargs)

    monitors.update_one = flaky_update  # type: ignore[method-assign]
    notification = {
        "_id": ObjectId(), "user_id": user_id, "monitor_id": monitor["_id"],
        "credential_source": "monitor", "recipient": "[redacted]",
        "event": "downtime", "payload": {},
    }

    async def fake_build(url: str, **kwargs: Any) -> httpx.Request:
        del url, kwargs
        return httpx.Request("POST", "https://93.184.216.34/hook")

    monkeypatch.setattr(providers_module, "build_pinned_request", fake_build)
    monkeypatch.setattr(providers_module.httpx, "AsyncClient", FakeAsyncClient)
    FakeAsyncClient.response = FakeResponse(200)
    FakeAsyncClient.exception = None

    asyncio.run(deliver_webhook(notification, _settings()))

    assert attempts["n"] == 2
    stored = monitors.documents[0]["webhook_url"]
    assert stored.startswith("enc:v1:")
    assert _cipher().decrypt(
        stored, **monitor_secret_context(user_id, monitor["_id"], "webhook_url")
    ) == "https://93.184.216.34/race-hook"


def test_aud010_malformed_ciphertext_and_cleared_webhook_fail_safely(
    database: FakeDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = ObjectId()
    monitor = _monitor(user_id)
    database.get_collection("monitors").documents.append(monitor)
    database.get_collection("users").documents.append(
        _user(user_id, webhook={"url": "enc:v1:bad-envelope"})
    )
    notification = {
        "_id": ObjectId(), "user_id": user_id, "monitor_id": monitor["_id"],
        "credential_source": "user", "recipient": "[redacted]",
        "event": "downtime", "payload": {},
    }
    monkeypatch.setattr(providers_module.httpx, "AsyncClient", FakeAsyncClient)
    FakeAsyncClient.send_calls = 0

    with pytest.raises(DeliveryError) as exc_info:
        asyncio.run(deliver_webhook(notification, _settings()))
    assert exc_info.value.code == "credential_unavailable"
    assert database.get_collection("users").documents[0]["notification_settings"]["webhook"]["url"] == "enc:v1:bad-envelope"
    assert FakeAsyncClient.send_calls == 0

    database.get_collection("users").documents[0]["notification_settings"] = {}
    with pytest.raises(DeliveryError) as cleared:
        asyncio.run(deliver_webhook(notification, _settings()))
    assert cleared.value.code == "credential_unavailable"
    assert FakeAsyncClient.send_calls == 0
