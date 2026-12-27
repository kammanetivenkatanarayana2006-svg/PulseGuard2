"""Focused tests for check persistence and monitor status updates.

Mongo collections and DNS/transport are faked. The real Task 4.1
execution and classification logic is exercised.
"""

from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timezone
from typing import Any, Optional

import httpx
import pytest
from bson import ObjectId
from pymongo.errors import OperationFailure, PyMongoError

import backend.check_service as check_service_module
import backend.database as database_module
import backend.incident_service as incident_service_module
import backend.notification_service as notification_service_module
from backend.check_service import execute_and_persist_monitor_check
from backend.errors import ApiError
from bson import encode as bson_encode, decode as bson_decode

PUBLIC_IP = "93.184.216.34"
SECRET_MARKER = "do-not-persist-this-secret"


class _Result:
    def __init__(self, **kwargs: Any) -> None:
        self.__dict__.update(kwargs)


def _bson_roundtrip_document(document: dict[str, Any]) -> dict[str, Any]:
    """Round-trip a document through BSON to model millisecond datetime precision."""

    return bson_decode(bson_encode(document))


class FakeCollection:
    def __init__(self, documents: Optional[list[dict[str, Any]]] = None) -> None:
        self.documents = [_bson_roundtrip_document(dict(document)) for document in documents or []]
        self.fail_operation: Optional[str] = None

    def _fail_if_requested(self, operation: str) -> None:
        if self.fail_operation == operation:
            raise PyMongoError(f"simulated database failure {SECRET_MARKER}")

    @staticmethod
    def _match_value(document: dict[str, Any], key: str, expected: Any) -> bool:
        if key == "$or":
            return any(
                all(FakeCollection._match_value(document, k, v) for k, v in clause.items())
                for clause in expected
            )
        actual = document.get(key)
        if isinstance(expected, dict):
            if "$ne" in expected and actual == expected["$ne"]:
                return False
            if "$exists" in expected:
                exists = key in document
                if exists != expected["$exists"]:
                    return False
            if "$lt" in expected:
                if actual is None or not (actual < expected["$lt"]):
                    return False
            if "$lte" in expected:
                if actual is None or not (actual <= expected["$lte"]):
                    return False
            if "$gt" in expected:
                if actual is None or not (actual > expected["$gt"]):
                    return False
            if "$gte" in expected:
                if actual is None or not (actual >= expected["$gte"]):
                    return False
            if "$in" in expected and actual not in expected["$in"]:
                return False
            handled = {"$ne", "$exists", "$lt", "$lte", "$gt", "$gte", "$in"}
            if handled.intersection(expected.keys()):
                return True
        return actual == expected

    @classmethod
    def _matches(cls, document: dict[str, Any], query: dict[str, Any]) -> bool:
        return all(cls._match_value(document, key, value) for key, value in query.items())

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

    async def insert_one(self, document: dict[str, Any]) -> _Result:
        self._fail_if_requested("insert_one")
        stored = dict(document)
        stored["_id"] = ObjectId()
        self.documents.append(stored)
        return _Result(inserted_id=stored["_id"])

    @staticmethod
    def _eval_expr(document: dict[str, Any], expr: Any) -> Any:
        if isinstance(expr, dict):
            if "$ifNull" in expr:
                value, fallback = expr["$ifNull"]
                resolved = FakeCollection._eval_expr(document, value)
                return fallback if resolved is None else resolved
            if "$add" in expr:
                total = 0
                for part in expr["$add"]:
                    resolved = FakeCollection._eval_expr(document, part)
                    total += resolved if isinstance(resolved, int) else 0
                return total
            if "$eq" in expr:
                left, right = expr["$eq"]
                return FakeCollection._eval_expr(document, left) == FakeCollection._eval_expr(
                    document, right
                )
            if "$cond" in expr:
                condition, when_true, when_false = expr["$cond"]
                branch = when_true if FakeCollection._eval_expr(document, condition) else when_false
                return FakeCollection._eval_expr(document, branch)
            return {k: FakeCollection._eval_expr(document, v) for k, v in expr.items()}
        if isinstance(expr, str) and expr.startswith("$"):
            return document.get(expr[1:])
        return expr

    async def find_one_and_update(
        self,
        query: dict[str, Any],
        update: Any,
        return_document: Any = None,
        session: Any = None,
    ) -> Optional[dict[str, Any]]:
        del return_document, session
        self._fail_if_requested("find_one_and_update")
        for document in self.documents:
            if self._matches(document, query):
                stages = update if isinstance(update, list) else [update]
                for stage in stages:
                    if "$set" in stage:
                        for field, expr in stage["$set"].items():
                            document[field] = self._eval_expr(document, expr)
                    if "$addToSet" in stage:
                        for field, value in stage["$addToSet"].items():
                            values = document.setdefault(field, [])
                            if value not in values:
                                values.append(value)
                return dict(document)
        return None

    async def update_one(
        self, query: dict[str, Any], update: Any, upsert: bool = False, session: Any = None
    ) -> _Result:
        del session
        self._fail_if_requested("update_one")
        for document in self.documents:
            if self._matches(document, query):
                if isinstance(update, list):
                    for stage in update:
                        if "$set" in stage:
                            for field, expr in stage["$set"].items():
                                document[field] = self._eval_expr(document, expr)
                    return _Result(matched_count=1, modified_count=1)
                for field, amount in update.get("$inc", {}).items():
                    current = document.get(field, 0)
                    if type(current) is not int:
                        current = 0
                    document[field] = current + amount
                document.update(update.get("$set", {}))
                return _Result(matched_count=1, modified_count=1)
        if upsert:
            inserted = dict(update.get("$setOnInsert", {}))
            inserted.update(update.get("$set", {}))
            inserted["_id"] = ObjectId()
            self.documents.append(inserted)
            return _Result(matched_count=0, modified_count=0, upserted_id=inserted["_id"])
        return _Result(matched_count=0, modified_count=0)

    async def delete_one(self, query: dict[str, Any]) -> _Result:
        self._fail_if_requested("delete_one")
        for index, document in enumerate(self.documents):
            if self._matches(document, query):
                del self.documents[index]
                return _Result(deleted_count=1)
        return _Result(deleted_count=0)


class FakeDatabase:
    def __init__(self) -> None:
        self.collections: dict[str, FakeCollection] = {}

    def get_collection(self, name: str) -> FakeCollection:
        return self.collections.setdefault(name, FakeCollection())


class FakeSession:
    """Marker session accepted by the faked async collection methods."""


async def _run_callback_inline(callback: Any) -> Any:
    return await callback(FakeSession())


async def _public_resolver(hostname: str, port: int) -> list[str]:
    del hostname, port
    return [PUBLIC_IP]


@pytest.fixture
def fake_database(monkeypatch: pytest.MonkeyPatch) -> FakeDatabase:
    database = FakeDatabase()
    monkeypatch.setattr(
        check_service_module, "get_collection", lambda name: database.get_collection(name)
    )
    monkeypatch.setattr(
        incident_service_module, "get_collection", lambda name: database.get_collection(name)
    )
    monkeypatch.setattr(
        notification_service_module, "get_collection", lambda name: database.get_collection(name)
    )
    monkeypatch.setattr(check_service_module, "run_in_transaction", _run_callback_inline)
    return database


def _monitor(user_id: ObjectId, **overrides: Any) -> dict[str, Any]:
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    document: dict[str, Any] = {
        "_id": ObjectId(),
        "user_id": user_id,
        "name": "Primary API",
        "url": "https://example.com/health",
        "alert_email": "owner@example.com",
        "interval_minutes": 5,
        "timeout_seconds": 5,
        "success_status_codes": list(range(200, 300)),
        "failure_status_codes": [500, 502, 503, 504],
        "consecutive_failure_threshold": 3,
        "status": "UP",
        "telegram": {"bot_token": SECRET_MARKER, "chat_id": 123},
        "webhook_url": "https://hooks.example.com/secret-path",
        "status_visible": False,
        "created_at": now,
        "updated_at": now,
    }
    document.update(overrides)
    return document


def _run(
    fake_database: FakeDatabase,
    monitor_id: ObjectId,
    user_id: ObjectId,
    handler,
):
    return asyncio.run(
        execute_and_persist_monitor_check(
            monitor_id,
            user_id=user_id,
            resolver=_public_resolver,
            transport=httpx.MockTransport(handler),
        )
    )


class _AsyncTransport(httpx.AsyncBaseTransport):
    def __init__(self, handler):
        self._handler = handler

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        result = self._handler(request)
        if asyncio.iscoroutine(result):
            return await result
        return result


def _seed_monitor(fake_database: FakeDatabase, **overrides: Any) -> tuple[ObjectId, dict[str, Any]]:
    user_id = ObjectId()
    document = _monitor(user_id, **overrides)
    fake_database.get_collection("monitors").documents.append(document)
    return user_id, document


def test_successful_check_persists_ping_and_updates_monitor(
    fake_database: FakeDatabase,
) -> None:
    user_id, document = _seed_monitor(fake_database, consecutive_failed_checks=2)
    before = copy.deepcopy(document)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="response-body-not-persisted", request=request)

    result = _run(fake_database, document["_id"], user_id, handler)

    assert result.success is True
    assert result.is_failure is False
    ping_logs = fake_database.get_collection("ping_logs").documents
    assert len(ping_logs) == 1
    ping = ping_logs[0]
    assert set(ping) == {
        "_id",
        "monitor_id",
        "checked_at",
        "status_code",
        "latency_ms",
        "is_failure",
        "error_code",
        "ssl_days_remaining",
        "certificate_expiry",
        "security_grade",
        "hsts_present",
        "x_frame_options_present",
        "csp_present",
    }
    assert ping["monitor_id"] == document["_id"]
    assert ping["checked_at"] == result.checked_at
    assert ping["status_code"] == 200
    assert ping["latency_ms"] == result.latency_ms
    assert ping["is_failure"] is False
    assert ping["error_code"] == "none"
    assert "response-body-not-persisted" not in repr(ping)
    assert SECRET_MARKER not in repr(ping)

    stored = fake_database.get_collection("monitors").documents[0]
    assert stored["status"] == "UP"
    assert stored["consecutive_failed_checks"] == 0
    assert stored["last_checked_at"] == result.checked_at
    assert stored["last_status_code"] == 200
    assert stored["last_latency_ms"] == result.latency_ms
    assert stored["updated_at"] == result.checked_at
    for field in (
        "user_id",
        "name",
        "url",
        "alert_email",
        "interval_minutes",
        "timeout_seconds",
        "success_status_codes",
        "failure_status_codes",
        "consecutive_failure_threshold",
        "telegram",
        "webhook_url",
        "status_visible",
        "created_at",
    ):
        assert stored[field] == before[field]


def test_configured_failure_persists_and_increments_counter(
    fake_database: FakeDatabase,
) -> None:
    user_id, document = _seed_monitor(fake_database, consecutive_failed_checks=1)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, request=request)

    result = _run(fake_database, document["_id"], user_id, handler)

    assert result.is_failure is True
    ping = fake_database.get_collection("ping_logs").documents[0]
    assert ping["status_code"] == 503
    assert ping["is_failure"] is True
    assert ping["error_code"] == "none"
    stored = fake_database.get_collection("monitors").documents[0]
    assert stored["status"] == "DOWN"
    assert stored["consecutive_failed_checks"] == 2
    assert stored["last_status_code"] == 503


def test_neutral_response_resets_counter_and_marks_up(fake_database: FakeDatabase) -> None:
    user_id, document = _seed_monitor(fake_database, consecutive_failed_checks=3, status="DOWN")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, request=request)

    result = _run(fake_database, document["_id"], user_id, handler)

    assert result.outcome == "neutral"
    assert result.is_failure is False
    ping = fake_database.get_collection("ping_logs").documents[0]
    assert ping["status_code"] == 404
    assert ping["is_failure"] is False
    stored = fake_database.get_collection("monitors").documents[0]
    assert stored["status"] == "UP"
    assert stored["consecutive_failed_checks"] == 0


def test_consecutive_failures_open_then_recovery_resolves_one_incident(
    fake_database: FakeDatabase,
) -> None:
    user_id, document = _seed_monitor(fake_database)
    statuses = iter([503, 503, 503, 200])

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(next(statuses), request=request)

    results = [
        _run(fake_database, document["_id"], user_id, handler) for _ in range(4)
    ]

    assert [result.is_failure for result in results] == [True, True, True, False]
    stored = fake_database.get_collection("monitors").documents[0]
    assert stored["status"] == "UP"
    assert stored["consecutive_failed_checks"] == 0
    assert stored.get("consecutive_failure_started_at") is None
    assert len(fake_database.get_collection("ping_logs").documents) == 4

    incidents = fake_database.get_collection("incidents").documents
    assert len(incidents) == 1
    incident = incidents[0]
    assert incident["monitor_id"] == document["_id"]
    assert incident["user_id"] == user_id
    assert incident["status"] == "RESOLVED"
    assert incident["start_time"] <= incident["end_time"]
    assert incident["downtime_seconds"] == (
        incident["end_time"] - incident["start_time"]
    ).total_seconds()
    assert incident["resolved_at"] == incident["end_time"]


def test_transport_failure_persists_safe_error_and_updates_last_fields(
    fake_database: FakeDatabase,
) -> None:
    user_id, document = _seed_monitor(fake_database, consecutive_failed_checks=0)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"failed {SECRET_MARKER}", request=request)

    result = _run(fake_database, document["_id"], user_id, handler)

    assert result.error_code == "connection_error"
    ping = fake_database.get_collection("ping_logs").documents[0]
    assert ping["status_code"] is None
    assert ping["latency_ms"] is None
    assert ping["is_failure"] is True
    assert ping["error_code"] == "connection_error"
    assert SECRET_MARKER not in repr(ping)
    stored = fake_database.get_collection("monitors").documents[0]
    assert stored["status"] == "DOWN"
    assert stored["consecutive_failed_checks"] == 1
    assert stored["last_checked_at"] == result.checked_at
    assert stored["last_status_code"] is None
    assert stored["last_latency_ms"] is None


def test_missing_and_other_users_monitor_return_404_without_transport(
    fake_database: FakeDatabase,
) -> None:
    owner_id, document = _seed_monitor(fake_database)
    other_user_id = ObjectId()
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, request=request)

    with pytest.raises(ApiError) as missing:
        _run(fake_database, ObjectId(), owner_id, handler)
    with pytest.raises(ApiError) as other_owner:
        _run(fake_database, document["_id"], other_user_id, handler)

    assert missing.value.status_code == 404
    assert other_owner.value.status_code == 404
    assert missing.value.code == other_owner.value.code == "not_found"
    assert calls == []
    assert fake_database.get_collection("ping_logs").documents == []


def test_paused_monitor_is_not_executed_or_persisted(fake_database: FakeDatabase) -> None:
    user_id, document = _seed_monitor(fake_database, status="PAUSED", consecutive_failed_checks=2)
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, request=request)

    with pytest.raises(ApiError) as exc_info:
        _run(fake_database, document["_id"], user_id, handler)

    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "conflict"
    assert calls == []
    assert fake_database.get_collection("ping_logs").documents == []
    assert fake_database.get_collection("monitors").documents == [document]


def test_ping_insert_failure_returns_safe_503_and_does_not_update_monitor(
    fake_database: FakeDatabase,
) -> None:
    user_id, document = _seed_monitor(fake_database, consecutive_failed_checks=1)
    before = copy.deepcopy(document)
    fake_database.get_collection("ping_logs").fail_operation = "insert_one"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, request=request)

    with pytest.raises(ApiError) as exc_info:
        _run(fake_database, document["_id"], user_id, handler)

    assert exc_info.value.status_code == 503
    assert exc_info.value.code == "database_unavailable"
    assert SECRET_MARKER not in str(exc_info.value)
    assert fake_database.get_collection("monitors").documents == [before]


def test_bson_datetime_roundtrip_truncates_microseconds() -> None:
    dt = datetime(2026, 1, 1, 0, 0, 0, 1500, tzinfo=timezone.utc)
    decoded = bson_decode(bson_encode({"t": dt}))["t"]
    assert decoded.microsecond == 1000
    # BSON datetimes decode as naive UTC in PyMongo.
    assert decoded.replace(tzinfo=timezone.utc) == datetime(2026, 1, 1, 0, 0, 0, 1000, tzinfo=timezone.utc)


def test_same_bson_millisecond_older_failure_after_newer_success_does_not_mutate(
    fake_database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id, document = _seed_monitor(fake_database, consecutive_failed_checks=0)
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    call_count = 0

    import backend.monitoring as monitoring_module

    # Distinct Python timestamps that collapse to same BSON millisecond (001000us).
    # Newer result (later checked_at) is applied first; older result (earlier
    # checked_at) completes later and must not overwrite monitor state.
    ticks = iter(
        [
            datetime(2026, 1, 1, 0, 0, 0, 1800, tzinfo=timezone.utc),  # newer success (applied first)
            datetime(2026, 1, 1, 0, 0, 0, 1200, tzinfo=timezone.utc),  # older failure (applied later)
        ]
    )

    class _FakeDateTime:
        @staticmethod
        def now(tz=None):
            del tz
            return next(ticks)

    monkeypatch.setattr(monitoring_module, "datetime", _FakeDateTime)

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            first_started.set()
            await release_first.wait()
            return httpx.Response(503, request=request)
        return httpx.Response(200, request=request)

    async def exercise() -> None:
        first = asyncio.create_task(
            execute_and_persist_monitor_check(
                document["_id"],
                user_id=user_id,
                resolver=_public_resolver,
                transport=_AsyncTransport(handler),
            )
        )
        await first_started.wait()
        second = await execute_and_persist_monitor_check(
            document["_id"],
            user_id=user_id,
            resolver=_public_resolver,
            transport=_AsyncTransport(handler),
        )
        assert second.is_failure is False
        assert second.checked_at == datetime(2026, 1, 1, 0, 0, 0, 1000, tzinfo=timezone.utc)
        release_first.set()
        first_result = await first
        assert first_result.is_failure is True
        assert first_result.checked_at == datetime(2026, 1, 1, 0, 0, 0, 1000, tzinfo=timezone.utc)

    asyncio.run(exercise())

    stored = fake_database.get_collection("monitors").documents[0]
    assert stored["status"] == "UP"
    assert stored["consecutive_failed_checks"] == 0
    assert stored["last_status_code"] == 200
    assert stored["last_checked_at"] == datetime(2026, 1, 1, 0, 0, 0, 1000, tzinfo=timezone.utc)
    pings = fake_database.get_collection("ping_logs").documents
    assert len(pings) == 2
    assert {p["is_failure"] for p in pings} == {True, False}


def test_same_bson_millisecond_older_failure_after_newer_failure_does_not_mutate(
    fake_database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id, document = _seed_monitor(fake_database, consecutive_failed_checks=0)
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    call_count = 0

    import backend.monitoring as monitoring_module

    # Distinct Python timestamps, same BSON millisecond. Newer failure first.
    ticks = iter(
        [
            datetime(2026, 1, 1, 0, 0, 0, 1800, tzinfo=timezone.utc),  # newer failure
            datetime(2026, 1, 1, 0, 0, 0, 1200, tzinfo=timezone.utc),  # older failure
        ]
    )

    class _FakeDateTime:
        @staticmethod
        def now(tz=None):
            del tz
            return next(ticks)

    monkeypatch.setattr(monitoring_module, "datetime", _FakeDateTime)

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            first_started.set()
            await release_first.wait()
            return httpx.Response(503, request=request)
        return httpx.Response(500, request=request)

    async def exercise() -> None:
        first = asyncio.create_task(
            execute_and_persist_monitor_check(
                document["_id"],
                user_id=user_id,
                resolver=_public_resolver,
                transport=_AsyncTransport(handler),
            )
        )
        await first_started.wait()
        second = await execute_and_persist_monitor_check(
            document["_id"],
            user_id=user_id,
            resolver=_public_resolver,
            transport=_AsyncTransport(handler),
        )
        assert second.status_code == 500
        release_first.set()
        first_result = await first
        assert first_result.status_code == 503

    asyncio.run(exercise())

    stored = fake_database.get_collection("monitors").documents[0]
    assert stored["status"] == "DOWN"
    assert stored["consecutive_failed_checks"] == 1
    assert stored["last_status_code"] == 500
    assert stored["last_checked_at"] == datetime(2026, 1, 1, 0, 0, 0, 1000, tzinfo=timezone.utc)
    pings = fake_database.get_collection("ping_logs").documents
    assert len(pings) == 2
    assert all(p["is_failure"] is True for p in pings)

def test_legacy_monitor_equal_millisecond_result_does_not_mutate_state(
    fake_database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Legacy monitor: has last_checked_at but no ordering fields.
    user_id, document = _seed_monitor(
        fake_database,
        status="UP",
        consecutive_failed_checks=0,
        last_checked_at=datetime(2026, 1, 1, 0, 0, 0, 1000, tzinfo=timezone.utc),
        last_status_code=200,
        last_latency_ms=10,
    )
    before = copy.deepcopy(fake_database.get_collection("monitors").documents[0])

    import backend.monitoring as monitoring_module

    class _FakeDateTime:
        @staticmethod
        def now(tz=None):
            del tz
            return datetime(2026, 1, 1, 0, 0, 0, 1500, tzinfo=timezone.utc)  # same BSON ms

    monkeypatch.setattr(monitoring_module, "datetime", _FakeDateTime)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, request=request)

    result = _run(fake_database, document["_id"], user_id, handler)
    assert result.is_failure is True
    assert result.checked_at == datetime(2026, 1, 1, 0, 0, 0, 1000, tzinfo=timezone.utc)

    stored = fake_database.get_collection("monitors").documents[0]
    assert stored["status"] == before["status"] == "UP"
    assert stored["consecutive_failed_checks"] == before["consecutive_failed_checks"] == 0
    assert stored["last_status_code"] == before["last_status_code"] == 200
    assert stored["last_latency_ms"] == before["last_latency_ms"] == 10
    assert stored.get("last_checked_at_us") is None
    assert stored.get("last_check_id") is None
    # Executed check is still recorded.
    pings = fake_database.get_collection("ping_logs").documents
    assert len(pings) == 1
    assert pings[0]["is_failure"] is True
    assert pings[0]["status_code"] == 503


def test_legacy_monitor_newer_millisecond_initializes_ordering_fields(
    fake_database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id, document = _seed_monitor(
        fake_database,
        status="UP",
        consecutive_failed_checks=0,
        last_checked_at=datetime(2026, 1, 1, 0, 0, 0, 1000, tzinfo=timezone.utc),
        last_status_code=200,
        last_latency_ms=10,
    )

    import backend.monitoring as monitoring_module

    class _FakeDateTime:
        @staticmethod
        def now(tz=None):
            del tz
            return datetime(2026, 1, 1, 0, 0, 0, 2500, tzinfo=timezone.utc)  # newer BSON ms

    monkeypatch.setattr(monitoring_module, "datetime", _FakeDateTime)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, request=request)

    result = _run(fake_database, document["_id"], user_id, handler)
    assert result.checked_at == datetime(2026, 1, 1, 0, 0, 0, 2000, tzinfo=timezone.utc)

    stored = fake_database.get_collection("monitors").documents[0]
    assert stored["status"] == "DOWN"
    assert stored["consecutive_failed_checks"] == 1
    assert stored["last_status_code"] == 503
    assert stored["last_checked_at"] == datetime(2026, 1, 1, 0, 0, 0, 2000, tzinfo=timezone.utc)
    assert stored["last_checked_at_us"] == 2500
    assert isinstance(stored["last_check_id"], ObjectId)
    assert len(fake_database.get_collection("ping_logs").documents) == 1


def test_complete_ordering_fields_newer_same_millisecond_tuple_updates(
    fake_database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id, document = _seed_monitor(
        fake_database,
        status="UP",
        consecutive_failed_checks=0,
        last_checked_at=datetime(2026, 1, 1, 0, 0, 0, 1000, tzinfo=timezone.utc),
        last_checked_at_us=1200,
        last_check_id=ObjectId("000000000000000000000001"),
        last_status_code=200,
        last_latency_ms=10,
    )

    import backend.monitoring as monitoring_module

    class _FakeDateTime:
        @staticmethod
        def now(tz=None):
            del tz
            return datetime(2026, 1, 1, 0, 0, 0, 1800, tzinfo=timezone.utc)  # same ms, newer us

    monkeypatch.setattr(monitoring_module, "datetime", _FakeDateTime)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, request=request)

    result = _run(fake_database, document["_id"], user_id, handler)
    assert result.checked_at == datetime(2026, 1, 1, 0, 0, 0, 1000, tzinfo=timezone.utc)

    stored = fake_database.get_collection("monitors").documents[0]
    assert stored["status"] == "DOWN"
    assert stored["consecutive_failed_checks"] == 1
    assert stored["last_status_code"] == 503
    assert stored["last_checked_at_us"] == 1800
    assert stored["last_check_id"] != ObjectId("000000000000000000000001")
    assert len(fake_database.get_collection("ping_logs").documents) == 1


def test_complete_ordering_fields_older_same_millisecond_tuple_rejected(
    fake_database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id, document = _seed_monitor(
        fake_database,
        status="UP",
        consecutive_failed_checks=0,
        last_checked_at=datetime(2026, 1, 1, 0, 0, 0, 1000, tzinfo=timezone.utc),
        last_checked_at_us=1800,
        last_check_id=ObjectId("ffffffffffffffffffffffff"),
        last_status_code=200,
        last_latency_ms=10,
    )
    before = copy.deepcopy(fake_database.get_collection("monitors").documents[0])

    import backend.monitoring as monitoring_module

    class _FakeDateTime:
        @staticmethod
        def now(tz=None):
            del tz
            return datetime(2026, 1, 1, 0, 0, 0, 1200, tzinfo=timezone.utc)  # same ms, older us

    monkeypatch.setattr(monitoring_module, "datetime", _FakeDateTime)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, request=request)

    result = _run(fake_database, document["_id"], user_id, handler)
    assert result.checked_at == datetime(2026, 1, 1, 0, 0, 0, 1000, tzinfo=timezone.utc)

    stored = fake_database.get_collection("monitors").documents[0]
    assert stored["status"] == "UP"
    assert stored["consecutive_failed_checks"] == 0
    assert stored["last_status_code"] == 200
    assert stored["last_checked_at_us"] == before["last_checked_at_us"]
    assert stored["last_check_id"] == before["last_check_id"]
    # Ping still recorded for the executed stale/older check.
    pings = fake_database.get_collection("ping_logs").documents
    assert len(pings) == 1
    assert pings[0]["is_failure"] is True

def test_partial_legacy_ordering_last_check_id_without_us_rejects_equal_millisecond(
    fake_database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Partial legacy metadata: last_check_id exists but last_checked_at_us is missing.
    user_id, document = _seed_monitor(
        fake_database,
        status="UP",
        consecutive_failed_checks=0,
        last_checked_at=datetime(2026, 1, 1, 0, 0, 0, 1000, tzinfo=timezone.utc),
        last_check_id=ObjectId("000000000000000000000001"),
        last_status_code=200,
        last_latency_ms=10,
    )
    before = copy.deepcopy(fake_database.get_collection("monitors").documents[0])

    import backend.monitoring as monitoring_module

    class _FakeDateTime:
        @staticmethod
        def now(tz=None):
            del tz
            return datetime(2026, 1, 1, 0, 0, 0, 1800, tzinfo=timezone.utc)  # same BSON ms

    monkeypatch.setattr(monitoring_module, "datetime", _FakeDateTime)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, request=request)

    result = _run(fake_database, document["_id"], user_id, handler)
    assert result.checked_at == datetime(2026, 1, 1, 0, 0, 0, 1000, tzinfo=timezone.utc)

    stored = fake_database.get_collection("monitors").documents[0]
    assert stored["status"] == "UP"
    assert stored["consecutive_failed_checks"] == 0
    assert stored["last_status_code"] == 200
    assert stored.get("last_checked_at_us") is None
    assert stored["last_check_id"] == before["last_check_id"]
    pings = fake_database.get_collection("ping_logs").documents
    assert len(pings) == 1
    assert pings[0]["is_failure"] is True
    assert pings[0]["status_code"] == 503


def test_partial_ordering_us_without_check_id_allows_newer_us_but_rejects_equal_us(
    fake_database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Has ms+us but missing final tie-breaker (last_check_id).
    user_id, document = _seed_monitor(
        fake_database,
        status="UP",
        consecutive_failed_checks=0,
        last_checked_at=datetime(2026, 1, 1, 0, 0, 0, 1000, tzinfo=timezone.utc),
        last_checked_at_us=1200,
        last_status_code=200,
        last_latency_ms=10,
    )

    import backend.monitoring as monitoring_module

    ticks = iter(
        [
            datetime(2026, 1, 1, 0, 0, 0, 1800, tzinfo=timezone.utc),  # same ms, newer us
            datetime(2026, 1, 1, 0, 0, 0, 1800, tzinfo=timezone.utc),  # same ms, equal us
        ]
    )

    class _FakeDateTime:
        @staticmethod
        def now(tz=None):
            del tz
            return next(ticks)

    monkeypatch.setattr(monitoring_module, "datetime", _FakeDateTime)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, request=request)

    # Newer microseconds within same BSON millisecond: unambiguous, may update.
    _run(fake_database, document["_id"], user_id, handler)
    stored = fake_database.get_collection("monitors").documents[0]
    assert stored["status"] == "DOWN"
    assert stored["consecutive_failed_checks"] == 1
    assert stored["last_status_code"] == 503
    assert stored["last_checked_at"] == datetime(2026, 1, 1, 0, 0, 0, 1000, tzinfo=timezone.utc)
    assert stored["last_checked_at_us"] == 1800
    assert isinstance(stored.get("last_check_id"), ObjectId)

    # Recreate partial state: same ms+us present, but missing final tie-breaker.
    stored.pop("last_check_id", None)
    stored["status"] = "UP"
    stored["consecutive_failed_checks"] = 0
    stored["last_status_code"] = 200
    stored["last_latency_ms"] = 10
    stored["last_checked_at_us"] = 1800
    before_equal = copy.deepcopy(stored)

    # Equal microseconds with missing final tie-breaker must not update.
    _run(fake_database, document["_id"], user_id, handler)
    stored_after = fake_database.get_collection("monitors").documents[0]
    assert stored_after["status"] == "UP"
    assert stored_after["consecutive_failed_checks"] == 0
    assert stored_after["last_status_code"] == 200
    assert stored_after.get("last_check_id") is None
    assert stored_after["last_checked_at_us"] == before_equal["last_checked_at_us"]

    pings = fake_database.get_collection("ping_logs").documents
    assert len(pings) == 2
    assert all(p["is_failure"] is True for p in pings)
    assert all(p["status_code"] == 503 for p in pings)


def test_monitor_update_failure_after_insert_is_safe_503_and_leaves_ping(
    fake_database: FakeDatabase,
) -> None:
    user_id, document = _seed_monitor(fake_database, consecutive_failed_checks=1)
    before = copy.deepcopy(document)
    fake_database.get_collection("monitors").fail_operation = "find_one_and_update"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, request=request)

    with pytest.raises(ApiError) as exc_info:
        _run(fake_database, document["_id"], user_id, handler)

    assert exc_info.value.status_code == 503
    assert exc_info.value.code == "database_unavailable"
    assert SECRET_MARKER not in str(exc_info.value)
    assert len(fake_database.get_collection("ping_logs").documents) == 1
    assert fake_database.get_collection("monitors").documents == [before]


def test_monitor_deleted_during_check_compensates_ping_and_returns_404(
    fake_database: FakeDatabase,
) -> None:
    user_id, document = _seed_monitor(fake_database)
    monitors = fake_database.get_collection("monitors")
    open_incident = {
        "_id": ObjectId(),
        "monitor_id": document["_id"],
        "user_id": user_id,
        "status": "OPEN",
    }
    fake_database.get_collection("incidents").documents.append(open_incident)

    def handler(request: httpx.Request) -> httpx.Response:
        monitors.documents.clear()
        return httpx.Response(200, request=request)

    with pytest.raises(ApiError) as exc_info:
        _run(fake_database, document["_id"], user_id, handler)

    assert exc_info.value.status_code == 404
    assert exc_info.value.code == "not_found"
    assert fake_database.get_collection("ping_logs").documents == []
    assert fake_database.get_collection("monitors").documents == []
    # No incident transition is attempted for a deleted monitor.
    assert fake_database.get_collection("incidents").documents == [open_incident]


def test_concurrent_failed_checks_increment_counter_atomically(
    fake_database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id, document = _seed_monitor(fake_database, consecutive_failed_checks=0)
    first_started = asyncio.Event()
    release = asyncio.Event()
    call_count = 0

    # Deterministic, increasing timestamps so the out-of-order guard is
    # predictable even when checks complete close together.
    import backend.monitoring as monitoring_module

    ticks = iter(
        [
            datetime(2026, 1, 1, 0, 0, 1, tzinfo=timezone.utc),
            datetime(2026, 1, 1, 0, 0, 2, tzinfo=timezone.utc),
            datetime(2026, 1, 1, 0, 0, 3, tzinfo=timezone.utc),
            datetime(2026, 1, 1, 0, 0, 4, tzinfo=timezone.utc),
        ]
    )

    class _FakeDateTime:
        @staticmethod
        def now(tz=None):
            del tz
            return next(ticks)

    monkeypatch.setattr(monitoring_module, "datetime", _FakeDateTime)

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            first_started.set()
            await release.wait()
        else:
            release.set()
        return httpx.Response(503, request=request)

    async def exercise() -> list[Any]:
        task1 = asyncio.create_task(
            execute_and_persist_monitor_check(
                document["_id"],
                user_id=user_id,
                resolver=_public_resolver,
                transport=_AsyncTransport(handler),
            )
        )
        await first_started.wait()
        task2 = asyncio.create_task(
            execute_and_persist_monitor_check(
                document["_id"],
                user_id=user_id,
                resolver=_public_resolver,
                transport=_AsyncTransport(handler),
            )
        )
        return await asyncio.gather(task1, task2)

    results = asyncio.run(exercise())

    assert [result.is_failure for result in results] == [True, True]
    stored = fake_database.get_collection("monitors").documents[0]
    assert stored["status"] == "DOWN"
    assert stored["consecutive_failed_checks"] == 2
    pings = fake_database.get_collection("ping_logs").documents
    assert len(pings) == 2
    assert all(ping["is_failure"] is True for ping in pings)
    assert all(ping["status_code"] == 503 for ping in pings)
    # Most recent completed check was task1 (later timestamp).
    assert stored["last_checked_at"] == datetime(2026, 1, 1, 0, 0, 2, tzinfo=timezone.utc)


def test_pause_during_inflight_check_does_not_overwrite_paused(
    fake_database: FakeDatabase,
) -> None:
    user_id, document = _seed_monitor(fake_database, status="UP", consecutive_failed_checks=1)
    open_incident = {
        "_id": ObjectId(),
        "monitor_id": document["_id"],
        "user_id": user_id,
        "status": "OPEN",
    }
    fake_database.get_collection("incidents").documents.append(open_incident)
    started = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        started.set()
        # Simulate user pausing the monitor while the HTTP request is in flight.
        fake_database.get_collection("monitors").documents[0]["status"] = "PAUSED"
        return httpx.Response(200, request=request)

    async def exercise() -> Any:
        task = asyncio.create_task(
            execute_and_persist_monitor_check(
                document["_id"],
                user_id=user_id,
                resolver=_public_resolver,
                transport=_AsyncTransport(handler),
            )
        )
        await started.wait()
        return await task

    with pytest.raises(ApiError) as exc_info:
        asyncio.run(exercise())

    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "conflict"
    stored = fake_database.get_collection("monitors").documents[0]
    assert stored["status"] == "PAUSED"
    assert stored["consecutive_failed_checks"] == 1
    # The in-flight executed check was persisted then compensated.
    assert fake_database.get_collection("ping_logs").documents == []
    # No incident transition is attempted for a paused monitor.
    assert fake_database.get_collection("incidents").documents == [open_incident]


def test_out_of_order_failure_after_newer_success_does_not_mutate_monitor(
    fake_database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id, document = _seed_monitor(fake_database, consecutive_failed_checks=2)
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    call_count = 0

    import backend.monitoring as monitoring_module

    # now() is called when building the check result (after handler returns).
    # Newer success completes first -> gets 00:02; older failure completes later -> 00:01.
    ticks = iter(
        [
            datetime(2026, 1, 1, 0, 0, 2, tzinfo=timezone.utc),
            datetime(2026, 1, 1, 0, 0, 1, tzinfo=timezone.utc),
        ]
    )

    class _FakeDateTime:
        @staticmethod
        def now(tz=None):
            del tz
            return next(ticks)

    monkeypatch.setattr(monitoring_module, "datetime", _FakeDateTime)

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            first_started.set()
            await release_first.wait()
            return httpx.Response(503, request=request)
        return httpx.Response(200, request=request)

    async def exercise() -> None:
        first = asyncio.create_task(
            execute_and_persist_monitor_check(
                document["_id"],
                user_id=user_id,
                resolver=_public_resolver,
                transport=_AsyncTransport(handler),
            )
        )
        await first_started.wait()
        # Newer check completes first with success.
        second = await execute_and_persist_monitor_check(
            document["_id"],
            user_id=user_id,
            resolver=_public_resolver,
            transport=_AsyncTransport(handler),
        )
        assert second.is_failure is False
        assert second.checked_at == datetime(2026, 1, 1, 0, 0, 2, tzinfo=timezone.utc)
        release_first.set()
        first_result = await first
        assert first_result.is_failure is True
        assert first_result.checked_at == datetime(2026, 1, 1, 0, 0, 1, tzinfo=timezone.utc)

    asyncio.run(exercise())

    stored = fake_database.get_collection("monitors").documents[0]
    # Most recent completed check was the successful one (newer timestamp).
    assert stored["status"] == "UP"
    assert stored["consecutive_failed_checks"] == 0
    assert stored["last_status_code"] == 200
    assert stored["last_checked_at"] == datetime(2026, 1, 1, 0, 0, 2, tzinfo=timezone.utc)
    pings = fake_database.get_collection("ping_logs").documents
    assert len(pings) == 2
    assert {ping["is_failure"] for ping in pings} == {True, False}
    # The stale failure (which would have crossed the threshold) must not open
    # an incident after the newer success was applied.
    assert fake_database.get_collection("incidents").documents == []


def test_out_of_order_success_does_not_resolve_newer_failure_incident(
    fake_database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id, document = _seed_monitor(
        fake_database,
        status="DOWN",
        consecutive_failed_checks=3,
        consecutive_failure_started_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    started = datetime(2026, 1, 1, tzinfo=timezone.utc)
    fake_database.get_collection("incidents").documents.append(
        {
            "_id": ObjectId(),
            "monitor_id": document["_id"],
            "user_id": user_id,
            "status": "OPEN",
            "start_time": started,
            "end_time": None,
            "downtime_seconds": None,
            "created_at": started,
            "resolved_at": None,
        }
    )
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    call_count = 0

    import backend.monitoring as monitoring_module

    # Newer failure completes first -> 00:02; older success completes later -> 00:01.
    ticks = iter(
        [
            datetime(2026, 1, 1, 0, 0, 2, tzinfo=timezone.utc),
            datetime(2026, 1, 1, 0, 0, 1, tzinfo=timezone.utc),
        ]
    )

    class _FakeDateTime:
        @staticmethod
        def now(tz=None):
            del tz
            return next(ticks)

    monkeypatch.setattr(monitoring_module, "datetime", _FakeDateTime)

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            first_started.set()
            await release_first.wait()
            return httpx.Response(200, request=request)
        return httpx.Response(503, request=request)

    async def exercise() -> None:
        first = asyncio.create_task(
            execute_and_persist_monitor_check(
                document["_id"],
                user_id=user_id,
                resolver=_public_resolver,
                transport=_AsyncTransport(handler),
            )
        )
        await first_started.wait()
        second = await execute_and_persist_monitor_check(
            document["_id"],
            user_id=user_id,
            resolver=_public_resolver,
            transport=_AsyncTransport(handler),
        )
        assert second.is_failure is True
        release_first.set()
        first_result = await first
        assert first_result.is_failure is False

    asyncio.run(exercise())

    stored = fake_database.get_collection("monitors").documents[0]
    assert stored["status"] == "DOWN"
    assert stored["consecutive_failed_checks"] == 4
    incidents = fake_database.get_collection("incidents").documents
    assert len(incidents) == 1
    assert incidents[0]["status"] == "OPEN"


def test_out_of_order_failure_after_newer_failure_keeps_newest_state(
    fake_database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id, document = _seed_monitor(fake_database, consecutive_failed_checks=0)
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    call_count = 0

    import backend.monitoring as monitoring_module

    # Newer failure completes first -> gets 00:02; older failure completes later -> 00:01.
    ticks = iter(
        [
            datetime(2026, 1, 1, 0, 0, 2, tzinfo=timezone.utc),
            datetime(2026, 1, 1, 0, 0, 1, tzinfo=timezone.utc),
        ]
    )

    class _FakeDateTime:
        @staticmethod
        def now(tz=None):
            del tz
            return next(ticks)

    monkeypatch.setattr(monitoring_module, "datetime", _FakeDateTime)

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            first_started.set()
            await release_first.wait()
            return httpx.Response(503, request=request)
        return httpx.Response(500, request=request)

    async def exercise() -> None:
        first = asyncio.create_task(
            execute_and_persist_monitor_check(
                document["_id"],
                user_id=user_id,
                resolver=_public_resolver,
                transport=_AsyncTransport(handler),
            )
        )
        await first_started.wait()
        second = await execute_and_persist_monitor_check(
            document["_id"],
            user_id=user_id,
            resolver=_public_resolver,
            transport=_AsyncTransport(handler),
        )
        assert second.is_failure is True
        assert second.status_code == 500
        release_first.set()
        first_result = await first
        assert first_result.status_code == 503

    asyncio.run(exercise())

    stored = fake_database.get_collection("monitors").documents[0]
    # Newest completed check (by checked_at) remains authoritative.
    assert stored["status"] == "DOWN"
    assert stored["consecutive_failed_checks"] == 1
    assert stored["last_status_code"] == 500
    assert stored["last_checked_at"] == datetime(2026, 1, 1, 0, 0, 2, tzinfo=timezone.utc)
    pings = fake_database.get_collection("ping_logs").documents
    assert len(pings) == 2
    assert all(ping["is_failure"] is True for ping in pings)


def test_compensation_delete_failure_still_returns_not_found(
    fake_database: FakeDatabase,
) -> None:
    user_id, document = _seed_monitor(fake_database)
    monitors = fake_database.get_collection("monitors")
    real_delete = fake_database.get_collection("ping_logs").delete_one

    async def failing_delete(query: dict[str, Any]) -> _Result:
        fake_database.get_collection("ping_logs").fail_operation = None
        # Simulate cleanup failure after the insert already happened.
        raise PyMongoError(f"cleanup failed {SECRET_MARKER}")

    def handler(request: httpx.Request) -> httpx.Response:
        monitors.documents.clear()
        # Make the compensation delete fail; insert already succeeded.
        fake_database.get_collection("ping_logs").delete_one = failing_delete  # type: ignore[method-assign]
        return httpx.Response(200, request=request)

    with pytest.raises(ApiError) as exc_info:
        _run(fake_database, document["_id"], user_id, handler)

    assert exc_info.value.status_code == 404
    assert exc_info.value.code == "not_found"
    assert SECRET_MARKER not in str(exc_info.value)
    # Ping remains because compensation failed; this is the documented risk.
    assert len(fake_database.get_collection("ping_logs").documents) == 1


def _snapshot_database(database: FakeDatabase) -> dict[str, list[dict[str, Any]]]:
    return {
        name: copy.deepcopy(collection.documents)
        for name, collection in database.collections.items()
    }


def _restore_database(database: FakeDatabase, snapshot: dict[str, list[dict[str, Any]]]) -> None:
    for name in list(database.collections):
        if name not in snapshot:
            del database.collections[name]
    for name, documents in snapshot.items():
        database.get_collection(name).documents = copy.deepcopy(documents)


def test_incident_persistence_failure_aborts_monitor_update(
    fake_database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id, document = _seed_monitor(fake_database, consecutive_failed_checks=2)
    before = copy.deepcopy(fake_database.get_collection("monitors").documents[0])
    fake_database.get_collection("incidents").fail_operation = "update_one"

    async def aborting_transaction(callback: Any) -> Any:
        snapshot = _snapshot_database(fake_database)
        try:
            return await callback(FakeSession())
        except BaseException:
            _restore_database(fake_database, snapshot)
            raise

    monkeypatch.setattr(check_service_module, "run_in_transaction", aborting_transaction)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, request=request)

    with pytest.raises(ApiError) as exc_info:
        _run(fake_database, document["_id"], user_id, handler)

    assert exc_info.value.status_code == 503
    assert exc_info.value.code == "database_unavailable"
    # The monitor write and incident write are one transaction: neither remains.
    assert fake_database.get_collection("monitors").documents[0] == before
    assert fake_database.get_collection("incidents").documents == []
    # The ping log was written before the transaction and is retained.
    assert len(fake_database.get_collection("ping_logs").documents) == 1


def test_transaction_retry_after_concurrent_recovery_leaves_no_open_incident(
    fake_database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id, document = _seed_monitor(fake_database, consecutive_failed_checks=2)
    monitors = fake_database.get_collection("monitors")
    attempts = 0

    async def conflicting_transaction(callback: Any) -> Any:
        """Model a commit-time write conflict followed by a retry."""
        nonlocal attempts
        attempts += 1
        snapshot = _snapshot_database(fake_database)
        result = await callback(FakeSession())
        if attempts > 1:
            return result
        # The first attempt conflicts at commit: discard all of its writes,
        # then a concurrent successful check commits the monitor as UP.
        _restore_database(fake_database, snapshot)
        monitors.documents[0].update(
            {
                "status": "UP",
                "consecutive_failed_checks": 0,
                "consecutive_failure_started_at": None,
                "last_checked_at": datetime(2030, 1, 1, tzinfo=timezone.utc),
                "last_checked_at_us": 0,
                "last_check_id": ObjectId("ffffffffffffffffffffffff"),
            }
        )
        attempts += 1
        return await callback(FakeSession())

    monkeypatch.setattr(check_service_module, "run_in_transaction", conflicting_transaction)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, request=request)

    _run(fake_database, document["_id"], user_id, handler)

    assert attempts == 2
    stored = monitors.documents[0]
    assert stored["status"] == "UP"
    assert stored["consecutive_failed_checks"] == 0
    assert fake_database.get_collection("incidents").documents == []


def test_run_in_transaction_uses_session_with_transaction_retry_api(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[Any] = []

    class FakeTransactionSession:
        async def with_transaction(self, callback: Any) -> Any:
            calls.append(callback)
            return await callback(self)

    class SessionContext:
        def __init__(self, session: FakeTransactionSession) -> None:
            self._session = session

        async def __aenter__(self) -> FakeTransactionSession:
            return self._session

        async def __aexit__(self, *exc_info: Any) -> bool:
            return False

    class FakeClient:
        def __init__(self, session: FakeTransactionSession) -> None:
            self._session = session

        def start_session(self) -> SessionContext:
            return SessionContext(self._session)

    session = FakeTransactionSession()
    monkeypatch.setattr(database_module, "get_client", lambda: FakeClient(session))

    async def callback(active_session: Any) -> tuple[str, Any]:
        return "committed", active_session

    result = asyncio.run(database_module.run_in_transaction(callback))

    assert result == ("committed", session)
    assert calls == [callback]


def test_transient_transaction_error_reaches_runner_and_retries(
    fake_database: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id, document = _seed_monitor(fake_database)
    monitors = fake_database.get_collection("monitors")
    original_find_one_and_update = monitors.find_one_and_update
    transient = OperationFailure(
        "transaction conflict",
        code=251,
        details={"errorLabels": ["TransientTransactionError"]},
    )
    seen: list[BaseException] = []
    first_attempt = True

    async def flaky_find_one_and_update(*args: Any, **kwargs: Any) -> Any:
        nonlocal first_attempt
        if first_attempt:
            first_attempt = False
            raise transient
        return await original_find_one_and_update(*args, **kwargs)

    monitors.find_one_and_update = flaky_find_one_and_update  # type: ignore[method-assign]

    async def retrying_transaction(callback: Any) -> Any:
        try:
            return await callback(FakeSession())
        except PyMongoError as exc:
            seen.append(exc)
            if exc.has_error_label("TransientTransactionError"):
                return await callback(FakeSession())
            raise

    monkeypatch.setattr(check_service_module, "run_in_transaction", retrying_transaction)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, request=request)

    _run(fake_database, document["_id"], user_id, handler)

    assert seen == [transient]
    assert seen[0].has_error_label("TransientTransactionError")
    stored = monitors.documents[0]
    assert stored["consecutive_failed_checks"] == 1
    assert stored["status"] == "DOWN"


def test_run_in_transaction_preserves_unknown_commit_result_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commit_error = OperationFailure(
        "commit result unknown",
        code=251,
        details={"errorLabels": ["UnknownTransactionCommitResult"]},
    )

    class FailingSession:
        async def with_transaction(self, callback: Any) -> Any:
            del callback
            raise commit_error

    class SessionContext:
        async def __aenter__(self) -> FailingSession:
            return FailingSession()

        async def __aexit__(self, *exc_info: Any) -> bool:
            return False

    class FakeClient:
        def start_session(self) -> SessionContext:
            return SessionContext()

    monkeypatch.setattr(database_module, "get_client", lambda: FakeClient())

    async def callback(session: Any) -> Any:
        del session
        return "never"

    with pytest.raises(OperationFailure) as exc_info:
        asyncio.run(database_module.run_in_transaction(callback))

    assert exc_info.value is commit_error
    assert exc_info.value.has_error_label("UnknownTransactionCommitResult")


def test_update_zero_match_lookup_failure_returns_safe_503(
    fake_database: FakeDatabase,
) -> None:
    user_id, document = _seed_monitor(fake_database)
    monitors = fake_database.get_collection("monitors")
    original_find_one = monitors.find_one
    find_calls = 0

    async def find_one_then_fail(
        query: dict[str, Any],
        projection: Optional[dict[str, Any]] = None,
        session: Any = None,
    ) -> Optional[dict[str, Any]]:
        nonlocal find_calls
        find_calls += 1
        if find_calls == 1:
            return await original_find_one(query, projection)
        raise PyMongoError(f"lookup failed {SECRET_MARKER}")

    monitors.find_one = find_one_then_fail  # type: ignore[method-assign]

    def handler(request: httpx.Request) -> httpx.Response:
        # Force update to match nothing (deleted) so service does post-lookup.
        monitors.documents.clear()
        return httpx.Response(200, request=request)

    with pytest.raises(ApiError) as exc_info:
        _run(fake_database, document["_id"], user_id, handler)

    assert exc_info.value.status_code == 503
    assert exc_info.value.code == "database_unavailable"
    assert SECRET_MARKER not in str(exc_info.value)


def test_success_and_neutral_persist_approved_error_code_none(
    fake_database: FakeDatabase,
) -> None:
    user_id, document = _seed_monitor(fake_database)

    def ok_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, request=request)

    _run(fake_database, document["_id"], user_id, ok_handler)

    # Neutral response (404 not in configured success/failure defaults).
    def neutral_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, request=request)

    _run(fake_database, document["_id"], user_id, neutral_handler)

    pings = fake_database.get_collection("ping_logs").documents
    assert [p["status_code"] for p in pings] == [200, 404]
    assert [p["is_failure"] for p in pings] == [False, False]
    # PRD/Architecture schema lists "none" as the no-error value.
    assert [p["error_code"] for p in pings] == ["none", "none"]


def test_failure_check_persists_safe_error_code_and_no_secret_leakage(
    fake_database: FakeDatabase,
) -> None:
    user_id, document = _seed_monitor(fake_database)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"secret={SECRET_MARKER}", request=request)

    result = _run(fake_database, document["_id"], user_id, handler)
    assert result.error_code == "connection_error"
    assert result.is_failure is True

    ping = fake_database.get_collection("ping_logs").documents[0]
    assert ping["error_code"] == "connection_error"
    assert ping["status_code"] is None
    assert ping["latency_ms"] is None
    assert ping["is_failure"] is True
    serialized = repr(ping) + repr(result)
    assert SECRET_MARKER not in serialized
    assert "secret=" not in serialized
