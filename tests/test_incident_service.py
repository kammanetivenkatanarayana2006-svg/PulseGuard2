"""Focused tests for incident lifecycle transitions.

MongoDB is faked. The real transaction session is supplied by the check
service; these tests pass a marker session and verify every collection
operation receives it.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import pytest
from bson import ObjectId
from pymongo.errors import DuplicateKeyError, OperationFailure, PyMongoError

import backend.incident_service as incident_service_module
import backend.notification_service as notification_service_module
from backend.incident_service import apply_incident_transition

SECRET_MARKER = "do-not-leak-this-database-detail"


class FakeSession:
    pass


class _Result:
    def __init__(self, **kwargs: Any) -> None:
        self.__dict__.update(kwargs)


class FakeCollection:
    def __init__(self, documents: Optional[list[dict[str, Any]]] = None) -> None:
        self.documents = [dict(document) for document in documents or []]
        self.fail_operation: Optional[str] = None
        self.fail_exception: Optional[BaseException] = None
        self.duplicate_on_upsert = False
        self.enforce_open_unique = False
        self.yield_between_operations = False
        self.sessions: list[Any] = []

    def _fail_if_requested(self, operation: str) -> None:
        if self.fail_operation == operation:
            if self.fail_exception is not None:
                raise self.fail_exception
            raise PyMongoError(SECRET_MARKER)

    @staticmethod
    def _matches(document: dict[str, Any], query: dict[str, Any]) -> bool:
        for key, expected in query.items():
            if isinstance(expected, dict) and "$ne" in expected:
                if document.get(key) == expected["$ne"]:
                    return False
                continue
            if document.get(key) != expected:
                return False
        return True

    async def find_one(
        self,
        query: dict[str, Any],
        projection: Optional[dict[str, Any]] = None,
        session: Any = None,
    ) -> Optional[dict[str, Any]]:
        del projection
        self.sessions.append(session)
        if self.yield_between_operations:
            await asyncio.sleep(0)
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
        self.sessions.append(session)
        if self.yield_between_operations:
            await asyncio.sleep(0)
        self._fail_if_requested("update_one")
        for document in self.documents:
            if self._matches(document, query):
                document.update(update.get("$set", {}))
                return _Result(matched_count=1, modified_count=1)
        if upsert:
            inserted = dict(update.get("$setOnInsert", {}))
            inserted.update(update.get("$set", {}))
            if self.duplicate_on_upsert:
                raise DuplicateKeyError("duplicate open incident")
            if self.enforce_open_unique and inserted.get("status") == "OPEN":
                if any(
                    document.get("monitor_id") == inserted.get("monitor_id")
                    and document.get("status") == "OPEN"
                    for document in self.documents
                ):
                    raise DuplicateKeyError("duplicate open incident")
            inserted["_id"] = ObjectId()
            self.documents.append(inserted)
            return _Result(matched_count=0, modified_count=0, upserted_id=inserted["_id"])
        return _Result(matched_count=0, modified_count=0)

    async def find_one_and_update(
        self,
        query: dict[str, Any],
        update: dict[str, Any],
        return_document: Any = None,
        session: Any = None,
    ) -> Optional[dict[str, Any]]:
        del return_document, session
        for document in self.documents:
            if self._matches(document, query):
                for field, value in update.get("$set", {}).items():
                    document[field] = value
                for field, value in update.get("$addToSet", {}).items():
                    current = document.setdefault(field, [])
                    if value not in current:
                        current.append(value)
                return dict(document)
        return None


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

    monkeypatch.setattr(incident_service_module, "get_collection", get_collection)
    monkeypatch.setattr(notification_service_module, "get_collection", get_collection)
    return fake


def _monitor(user_id: ObjectId, **overrides: Any) -> dict[str, Any]:
    started = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    document: dict[str, Any] = {
        "_id": ObjectId(),
        "user_id": user_id,
        "status": "DOWN",
        "consecutive_failed_checks": 3,
        "consecutive_failure_threshold": 3,
        "consecutive_failure_started_at": started,
        "last_checked_at": started + timedelta(minutes=10),
    }
    document.update(overrides)
    return document


def _apply(document: dict[str, Any], user_id: ObjectId, session: Any = None) -> None:
    asyncio.run(
        apply_incident_transition(
            document,
            user_id=user_id,
            session=session if session is not None else FakeSession(),
        )
    )


def test_database_defines_partial_unique_index_for_open_incidents() -> None:
    from backend.database import _INDEXES

    incident_indexes = _INDEXES["incidents"]
    assert any(
        options.get("unique") is True
        and options.get("partialFilterExpression") == {"status": "OPEN"}
        for keys, options in incident_indexes
        if keys == [("monitor_id", 1)]
    )


def test_below_threshold_does_not_open_incident(database: FakeDatabase) -> None:
    user_id = ObjectId()
    document = _monitor(user_id, consecutive_failed_checks=2)

    _apply(document, user_id)

    assert database.get_collection("incidents").documents == []


def test_threshold_boundary_opens_incident_with_streak_start(database: FakeDatabase) -> None:
    user_id = ObjectId()
    document = _monitor(user_id, consecutive_failed_checks=3)

    _apply(document, user_id)

    incidents = database.get_collection("incidents").documents
    assert len(incidents) == 1
    incident = incidents[0]
    assert incident["monitor_id"] == document["_id"]
    assert incident["user_id"] == user_id
    assert incident["status"] == "OPEN"
    assert incident["start_time"] == document["consecutive_failure_started_at"]
    assert incident["end_time"] is None
    assert incident["downtime_seconds"] is None
    assert incident["resolved_at"] is None
    assert isinstance(incident["created_at"], datetime)


def test_all_incident_operations_use_the_transaction_session(
    database: FakeDatabase,
) -> None:
    user_id = ObjectId()
    document = _monitor(user_id)
    session = FakeSession()

    _apply(document, user_id, session)

    incidents = database.get_collection("incidents")
    assert incidents.sessions
    assert all(item is session for item in incidents.sessions)


def test_repeated_failures_do_not_create_duplicate_open_incident(
    database: FakeDatabase,
) -> None:
    user_id = ObjectId()
    document = _monitor(user_id)

    _apply(document, user_id)
    _apply(document, user_id)

    assert len(database.get_collection("incidents").documents) == 1


def test_recovery_resolves_open_incident(database: FakeDatabase) -> None:
    user_id = ObjectId()
    document = _monitor(user_id)
    _apply(document, user_id)
    incident = database.get_collection("incidents").documents[0]

    resolved_at = document["last_checked_at"] + timedelta(minutes=5)
    recovered = {
        **document,
        "status": "UP",
        "consecutive_failed_checks": 0,
        "consecutive_failure_started_at": None,
        "last_checked_at": resolved_at,
    }

    _apply(recovered, user_id)

    stored = database.get_collection("incidents").documents[0]
    assert stored["status"] == "RESOLVED"
    assert stored["end_time"] == resolved_at
    assert stored["resolved_at"] == resolved_at
    assert stored["downtime_seconds"] == (
        resolved_at - incident["start_time"]
    ).total_seconds()


def test_recovery_without_open_incident_is_noop(database: FakeDatabase) -> None:
    user_id = ObjectId()
    document = _monitor(
        user_id,
        status="UP",
        consecutive_failed_checks=0,
        consecutive_failure_started_at=None,
    )

    _apply(document, user_id)

    assert database.get_collection("incidents").documents == []


def test_concurrent_failures_without_shared_lock_create_single_incident(
    database: FakeDatabase,
) -> None:
    user_id = ObjectId()
    document = _monitor(user_id)
    incidents = database.get_collection("incidents")
    incidents.yield_between_operations = True
    incidents.enforce_open_unique = True

    async def exercise() -> None:
        await asyncio.gather(
            apply_incident_transition(document, user_id=user_id, session=FakeSession()),
            apply_incident_transition(document, user_id=user_id, session=FakeSession()),
        )

    asyncio.run(exercise())

    assert len(incidents.documents) == 1
    assert incidents.documents[0]["status"] == "OPEN"


def test_stale_failure_does_not_reopen_after_recovery(database: FakeDatabase) -> None:
    user_id = ObjectId()
    document = _monitor(user_id)
    database.get_collection("incidents").documents.append(
        {
            "_id": ObjectId(),
            "monitor_id": document["_id"],
            "user_id": user_id,
            "status": "RESOLVED",
            "start_time": datetime(2026, 1, 1, tzinfo=timezone.utc),
            "end_time": datetime(2026, 1, 2, tzinfo=timezone.utc),
            "downtime_seconds": 86400.0,
            "resolved_at": datetime(2026, 1, 2, tzinfo=timezone.utc),
        }
    )
    recovered = {
        **document,
        "status": "UP",
        "consecutive_failed_checks": 0,
        "consecutive_failure_started_at": None,
    }

    _apply(recovered, user_id)

    incidents = database.get_collection("incidents").documents
    assert len(incidents) == 1
    assert incidents[0]["status"] == "RESOLVED"


def test_monitor_without_object_id_is_noop(database: FakeDatabase) -> None:
    _apply({"user_id": ObjectId(), "status": "DOWN"}, ObjectId())

    assert database.get_collection("incidents").documents == []


def test_foreign_owner_monitor_is_ignored(database: FakeDatabase) -> None:
    owner_id = ObjectId()
    document = _monitor(owner_id)

    _apply(document, ObjectId())

    assert database.get_collection("incidents").documents == []


def test_paused_monitor_is_noop(database: FakeDatabase) -> None:
    user_id = ObjectId()
    document = _monitor(user_id, status="PAUSED")

    _apply(document, user_id)

    assert database.get_collection("incidents").documents == []


def test_database_failure_reading_incident_propagates_original_error(
    database: FakeDatabase,
) -> None:
    user_id = ObjectId()
    document = _monitor(user_id)
    database.get_collection("incidents").fail_operation = "find_one"

    with pytest.raises(PyMongoError):
        _apply(document, user_id)


def test_database_failure_persisting_incident_propagates_original_error(
    database: FakeDatabase,
) -> None:
    user_id = ObjectId()
    document = _monitor(user_id)
    database.get_collection("incidents").fail_operation = "update_one"

    with pytest.raises(PyMongoError):
        _apply(document, user_id)


def test_transient_transaction_error_label_is_preserved(database: FakeDatabase) -> None:
    user_id = ObjectId()
    document = _monitor(user_id)
    incidents = database.get_collection("incidents")
    incidents.fail_operation = "find_one"
    transient = OperationFailure(
        "transaction conflict",
        code=251,
        details={"errorLabels": ["TransientTransactionError"]},
    )
    incidents.fail_exception = transient

    with pytest.raises(OperationFailure) as exc_info:
        _apply(document, user_id)

    assert exc_info.value is transient
    assert exc_info.value.has_error_label("TransientTransactionError")


def test_duplicate_open_incident_key_is_not_reported_as_success(
    database: FakeDatabase,
) -> None:
    user_id = ObjectId()
    document = _monitor(user_id)
    incidents = database.get_collection("incidents")
    incidents.duplicate_on_upsert = True

    # The unique-index violation must abort/retry the transaction rather
    # than pretending the incident transition committed.
    with pytest.raises(DuplicateKeyError):
        _apply(document, user_id)

    assert incidents.documents == []
