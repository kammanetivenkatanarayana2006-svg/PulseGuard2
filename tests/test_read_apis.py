"""Focused tests for dashboard, incident, analytics, and public-status APIs."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Iterator, Optional

import pytest
from bson import ObjectId
from fastapi.testclient import TestClient
from pymongo.errors import PyMongoError

import backend.analytics as analytics_module
import backend.auth as auth_module
import backend.dashboard as dashboard_module
import backend.incidents as incidents_module
import backend.status as status_module
from backend.config import Settings
from backend.main import create_app
from backend.security import create_access_token

FAKE_MONGODB_URI = "mongodb://user:fake-test-secret@127.0.0.1:27017"
FAKE_JWT_SECRET = "test-jwt-secret-for-foundation-tests-32"


class FakeCursor:
    def __init__(self, documents: list[dict[str, Any]]) -> None:
        self._documents = documents
        self._skip = 0
        self._limit: Optional[int] = None
        self._index = 0

    def __aiter__(self) -> "FakeCursor":
        return self

    async def __anext__(self) -> dict[str, Any]:
        documents = self._documents[self._skip :]
        if self._limit is not None:
            documents = documents[: self._limit]
        if self._index >= len(documents):
            raise StopAsyncIteration
        document = documents[self._index]
        self._index += 1
        return dict(document)

    def sort(self, keys: Any) -> "FakeCursor":
        key_list = keys if isinstance(keys, list) else [keys]
        for key, direction in reversed(key_list):
            self._documents.sort(
                key=lambda document: document.get(key) or datetime.min.replace(tzinfo=timezone.utc),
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
        return [dict(document) for document in documents] if limit is None else [
            dict(document) for document in documents[:limit]
        ]


class FakeCollection:
    def __init__(self, documents: Optional[list[dict[str, Any]]] = None) -> None:
        self.documents = [dict(document) for document in documents or []]
        self.fail_operation: Optional[str] = None
        self.queries: list[tuple[dict[str, Any], Any]] = []

    def _fail_if_requested(self, operation: str) -> None:
        if self.fail_operation == operation:
            raise PyMongoError("simulated database failure")

    @staticmethod
    def _matches(document: dict[str, Any], query: dict[str, Any]) -> bool:
        for key, expected in query.items():
            actual = document.get(key)
            if isinstance(expected, dict):
                if "$in" in expected and actual not in expected["$in"]:
                    return False
                if "$gte" in expected and (actual is None or not actual >= expected["$gte"]):
                    return False
                if "$lte" in expected and (actual is None or not actual <= expected["$lte"]):
                    return False
                if "$lt" in expected and (actual is None or not actual < expected["$lt"]):
                    return False
                if "$ne" in expected and actual == expected["$ne"]:
                    return False
                if set(expected) & {"$in", "$gte", "$lte", "$lt", "$ne"}:
                    continue
            if actual != expected:
                return False
        return True

    async def find_one(
        self,
        query: dict[str, Any],
        projection: Any = None,
        session: Any = None,
        sort: Any = None,
    ) -> Optional[dict[str, Any]]:
        del projection, session
        self._fail_if_requested("find_one")
        documents = [d for d in self.documents if self._matches(d, query)]
        if sort:
            for key, direction in reversed(sort):
                documents.sort(key=lambda d: d.get(key) or 0, reverse=direction < 0)
        return dict(documents[0]) if documents else None

    def find(self, query: dict[str, Any], projection: Any = None) -> FakeCursor:
        self.queries.append((dict(query), projection))
        self._fail_if_requested("find")
        return FakeCursor([d for d in self.documents if self._matches(d, query)])

    async def count_documents(self, query: dict[str, Any]) -> int:
        self._fail_if_requested("count_documents")
        return sum(1 for d in self.documents if self._matches(d, query))


class FakeDatabase:
    def __init__(self) -> None:
        self.collections: dict[str, FakeCollection] = {}

    def get_collection(self, name: str) -> FakeCollection:
        return self.collections.setdefault(name, FakeCollection())


def make_settings(**overrides: Any) -> Settings:
    values = {
        "app_env": "test",
        "mongodb_uri": FAKE_MONGODB_URI,
        "jwt_secret": FAKE_JWT_SECRET,
    }
    values.update(overrides)
    return Settings(**values)


@pytest.fixture
def database(monkeypatch: pytest.MonkeyPatch) -> FakeDatabase:
    fake = FakeDatabase()

    def get_collection(name: str) -> FakeCollection:
        return fake.get_collection(name)

    for module in (
        auth_module,
        dashboard_module,
        incidents_module,
        analytics_module,
        status_module,
    ):
        monkeypatch.setattr(module, "get_collection", get_collection)
    return fake


@pytest.fixture
def client(database: FakeDatabase) -> Iterator[TestClient]:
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

    async def register_notifications(_scheduler: object, _settings: object) -> None:
        return None

    app = create_app(
        settings=make_settings(),
        database_initializer=initialize,
        database_shutdown=shutdown,
        scheduler_starter=start_scheduler,
        scheduler_shutdown=stop_scheduler,
        monitor_jobs_reconciler=reconcile,
        notification_job_registrar=register_notifications,
    )
    with TestClient(app) as test_client:
        yield test_client


def _add_user(database: FakeDatabase, username: str = "alice", **overrides: Any) -> tuple[ObjectId, dict[str, str]]:
    user_id = ObjectId()
    now = datetime.now(timezone.utc)
    document = {
        "_id": user_id,
        "username": username,
        "email": f"{username}@example.com",
        "password_hash": "$argon2id$unused",
        "role": "user",
        "status_page_public": False,
        "created_at": now,
        "updated_at": now,
    }
    document.update(overrides)
    database.get_collection("users").documents.append(document)
    token, _ = create_access_token(user_id=user_id, role="user", settings=make_settings())
    return user_id, {"Authorization": f"Bearer {token}"}


def _monitor(user_id: ObjectId, **overrides: Any) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    document = {
        "_id": ObjectId(),
        "user_id": user_id,
        "name": "Primary API",
        "url": "https://api.example.com/health",
        "alert_email": "owner@example.com",
        "interval_minutes": 5,
        "timeout_seconds": 5,
        "consecutive_failure_threshold": 3,
        "status": "UP",
        "status_visible": False,
        "telegram": {"bot_token": "secret-token", "chat_id": "123"},
        "webhook_url": "https://hooks.example.com/secret",
        "created_at": now,
        "updated_at": now,
    }
    document.update(overrides)
    return document


def _ping(monitor_id: ObjectId, *, minutes_ago: int, failure: bool, latency: Any) -> dict[str, Any]:
    return {
        "_id": ObjectId(),
        "monitor_id": monitor_id,
        "checked_at": datetime.now(timezone.utc) - timedelta(minutes=minutes_ago),
        "status_code": 503 if failure else 200,
        "latency_ms": latency,
        "is_failure": failure,
        "error_code": "none",
    }


def test_dashboard_empty_user(client: TestClient, database: FakeDatabase) -> None:
    _add_user(database)

    response = client.get("/api/me/dashboard", headers=_headers(database))

    assert response.status_code == 200
    body = response.json()
    assert body["total_monitors"] == 0
    assert body["operational_monitors"] == 0
    assert body["average_response_latency_ms"] is None
    assert body["overall_uptime_percentage"] is None
    assert len(body["latency_chart"]) == 24
    assert all(bucket["avg_latency_ms"] is None for bucket in body["latency_chart"])
    assert body["recent_incidents"] == []


def _headers(database: FakeDatabase) -> dict[str, str]:
    user_id = database.get_collection("users").documents[0]["_id"]
    token, _ = create_access_token(user_id=user_id, role="user", settings=make_settings())
    return {"Authorization": f"Bearer {token}"}


def test_dashboard_summary_and_isolation(client: TestClient, database: FakeDatabase) -> None:
    user_id, _ = _add_user(database)
    other_id = ObjectId()
    up = _monitor(user_id, status="UP")
    down = _monitor(user_id, status="DOWN")
    paused = _monitor(user_id, status="PAUSED")
    foreign = _monitor(other_id, status="UP")
    database.get_collection("monitors").documents.extend([up, down, paused, foreign])
    database.get_collection("ping_logs").documents.extend(
        [
            _ping(up["_id"], minutes_ago=5, failure=False, latency=10),
            _ping(up["_id"], minutes_ago=10, failure=True, latency=20),
            _ping(up["_id"], minutes_ago=15, failure=False, latency=30),
            _ping(foreign["_id"], minutes_ago=1, failure=False, latency=999),
        ]
    )
    database.get_collection("incidents").documents.append(
        {
            "_id": ObjectId(),
            "monitor_id": down["_id"],
            "user_id": user_id,
            "status": "OPEN",
            "start_time": datetime.now(timezone.utc),
            "created_at": datetime.now(timezone.utc),
        }
    )

    response = client.get("/api/me/dashboard", headers=_headers(database))

    assert response.status_code == 200
    body = response.json()
    assert body["total_monitors"] == 3
    assert body["operational_monitors"] == 1
    assert body["down_monitors"] == 1
    assert body["paused_monitors"] == 1
    assert body["average_response_latency_ms"] == 20.0
    assert body["overall_uptime_percentage"] == pytest.approx(200 / 3)
    assert len(body["recent_incidents"]) == 1
    assert {monitor["status"] for monitor in body["monitors"]} == {"UP", "DOWN", "PAUSED"}
    non_empty = [bucket for bucket in body["latency_chart"] if bucket["avg_latency_ms"] is not None]
    assert non_empty
    assert all(bucket["p95_latency_ms"] is not None for bucket in non_empty)


def test_incidents_list_filters_detail_and_isolation(client: TestClient, database: FakeDatabase) -> None:
    user_id, _ = _add_user(database)
    other_id = ObjectId()
    monitor = _monitor(user_id)
    open_incident = {
        "_id": ObjectId(),
        "monitor_id": monitor["_id"],
        "user_id": user_id,
        "status": "OPEN",
        "start_time": datetime.now(timezone.utc),
        "created_at": datetime.now(timezone.utc),
    }
    resolved_incident = {
        "_id": ObjectId(),
        "monitor_id": monitor["_id"],
        "user_id": user_id,
        "status": "RESOLVED",
        "start_time": datetime.now(timezone.utc) - timedelta(hours=1),
        "end_time": datetime.now(timezone.utc),
        "downtime_seconds": 3600.0,
        "created_at": datetime.now(timezone.utc),
        "notification_events": ["downtime", "recovery"],
    }
    foreign_incident = {
        "_id": ObjectId(),
        "monitor_id": ObjectId(),
        "user_id": other_id,
        "status": "OPEN",
    }
    database.get_collection("incidents").documents.extend(
        [open_incident, resolved_incident, foreign_incident]
    )

    listing = client.get("/api/incidents", headers=_headers(database))
    assert listing.status_code == 200
    assert len(listing.json()) == 2
    assert "notification_events" not in listing.json()[0]

    filtered = client.get("/api/incidents", params={"status": "RESOLVED"}, headers=_headers(database))
    assert [item["status"] for item in filtered.json()] == ["RESOLVED"]

    detail = client.get(f"/api/incidents/{resolved_incident['_id']}", headers=_headers(database))
    assert detail.status_code == 200
    assert detail.json()["downtime_seconds"] == 3600.0

    foreign = client.get(f"/api/incidents/{foreign_incident['_id']}", headers=_headers(database))
    assert foreign.status_code == 404
    missing = client.get(f"/api/incidents/{ObjectId()}", headers=_headers(database))
    assert missing.status_code == 404
    invalid = client.get("/api/incidents/not-an-id", headers=_headers(database))
    assert invalid.status_code == 404


def test_check_history_and_analytics(client: TestClient, database: FakeDatabase) -> None:
    user_id, _ = _add_user(database)
    monitor = _monitor(user_id)
    database.get_collection("monitors").documents.append(monitor)
    pings = [
        _ping(monitor["_id"], minutes_ago=1, failure=False, latency=10),
        _ping(monitor["_id"], minutes_ago=2, failure=True, latency=20),
        _ping(monitor["_id"], minutes_ago=3, failure=False, latency=None),
        _ping(monitor["_id"], minutes_ago=4, failure=False, latency=-5),
        _ping(monitor["_id"], minutes_ago=5, failure=False, latency=True),
        _ping(monitor["_id"], minutes_ago=60 * 24 * 8, failure=True, latency=99),
    ]
    database.get_collection("ping_logs").documents.extend(pings)

    history = client.get(f"/api/monitors/{monitor['_id']}/checks", headers=_headers(database))
    assert history.status_code == 200
    assert history.json()["total"] == 6
    assert history.json()["items"][0]["latency_ms"] == 10
    assert history.json()["has_more"] is False

    page = client.get(
        f"/api/monitors/{monitor['_id']}/checks",
        params={"limit": 1, "offset": 1},
        headers=_headers(database),
    )
    assert page.json()["items"][0]["latency_ms"] == 20
    assert page.json()["has_more"] is True

    now = datetime.now(timezone.utc)
    ranged = client.get(
        f"/api/monitors/{monitor['_id']}/checks",
        params={"from": (now - timedelta(minutes=6)).isoformat(), "to": now.isoformat()},
        headers=_headers(database),
    )
    assert ranged.json()["total"] == 5
    invalid_range = client.get(
        f"/api/monitors/{monitor['_id']}/checks",
        params={"from": now.isoformat(), "to": (now - timedelta(minutes=5)).isoformat()},
        headers=_headers(database),
    )
    assert invalid_range.status_code == 422

    analytics = client.get(
        f"/api/monitors/{monitor['_id']}/analytics",
        params={"window": "24h"},
        headers=_headers(database),
    )
    assert analytics.status_code == 200
    body = analytics.json()
    assert body["total_checks"] == 5
    assert body["failed_checks"] == 1
    assert body["uptime_percentage"] == pytest.approx(80.0)
    assert body["average_latency_ms"] == 15.0

    seven_day = client.get(
        f"/api/monitors/{monitor['_id']}/analytics",
        params={"window": "7d"},
        headers=_headers(database),
    )
    assert seven_day.json()["total_checks"] == 5

    latency = client.get(
        f"/api/monitors/{monitor['_id']}/latency",
        params={"window": "24h"},
        headers=_headers(database),
    )
    assert latency.status_code == 200
    assert [sample["latency_ms"] for sample in latency.json()["samples"]] == [20.0, 10.0]

    invalid_window = client.get(
        f"/api/monitors/{monitor['_id']}/analytics",
        params={"window": "30d"},
        headers=_headers(database),
    )
    assert invalid_window.status_code == 422

    foreign = client.get(f"/api/monitors/{ObjectId()}/checks", headers=_headers(database))
    assert foreign.status_code == 404


def test_public_status_visibility_and_safe_fields(client: TestClient, database: FakeDatabase) -> None:
    user_id, _ = _add_user(database, status_page_public=True)
    visible = _monitor(user_id, status_visible=True, name="Visible API")
    private = _monitor(user_id, status_visible=False, name="Private API")
    database.get_collection("monitors").documents.extend([visible, private])
    database.get_collection("ping_logs").documents.extend(
        [
            _ping(visible["_id"], minutes_ago=1, failure=False, latency=10),
            _ping(visible["_id"], minutes_ago=2, failure=True, latency=20),
        ]
    )
    open_incident = {
        "_id": ObjectId(),
        "monitor_id": visible["_id"],
        "user_id": user_id,
        "status": "OPEN",
        "start_time": datetime.now(timezone.utc),
    }
    resolved_incident = {
        "_id": ObjectId(),
        "monitor_id": visible["_id"],
        "user_id": user_id,
        "status": "RESOLVED",
        "end_time": datetime.now(timezone.utc),
        "downtime_seconds": 120.0,
        "resolved_at": datetime.now(timezone.utc),
    }
    database.get_collection("incidents").documents.extend([open_incident, resolved_incident])

    response = client.get("/status/alice")

    assert response.status_code == 200
    body = response.json()
    assert body["username"] == "alice"
    assert [monitor["name"] for monitor in body["monitors"]] == ["Visible API"]
    monitor = body["monitors"][0]
    assert monitor["uptime_percentage"] == 50.0
    assert len(monitor["active_incidents"]) == 1
    assert monitor["latest_recovery"]["downtime_seconds"] == 120.0
    serialized = response.text
    for sensitive in ("owner@example.com", "secret-token", "hooks.example.com"):
        assert sensitive not in serialized


def test_dashboard_chart_query_is_bounded_and_bucket_statistics(
    client: TestClient, database: FakeDatabase
) -> None:
    user_id, _ = _add_user(database)
    monitor = _monitor(user_id)
    database.get_collection("monitors").documents.append(monitor)
    now = datetime.now(timezone.utc)
    bucket = (now - timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
    database.get_collection("ping_logs").documents.extend(
        {
            "_id": ObjectId(),
            "monitor_id": monitor["_id"],
            "checked_at": bucket + timedelta(minutes=index % 60),
            "latency_ms": index,
            "is_failure": False,
        }
        for index in range(1, 101)
    )

    response = client.get("/api/me/dashboard", headers=_headers(database))

    assert response.status_code == 200
    chart_queries = [
        query
        for query, _projection in database.get_collection("ping_logs").queries
        if "checked_at" in query and isinstance(query["checked_at"], dict)
        and "$lte" in query["checked_at"]
    ]
    assert len(chart_queries) == 1
    assert "$gte" in chart_queries[0]["checked_at"]
    assert "$lte" in chart_queries[0]["checked_at"]
    populated = [
        bucket_data
        for bucket_data in response.json()["latency_chart"]
        if bucket_data["avg_latency_ms"] is not None
    ]
    assert len(populated) == 1
    assert populated[0]["avg_latency_ms"] == 50.5
    assert populated[0]["min_latency_ms"] == 1.0
    assert populated[0]["max_latency_ms"] == 100.0
    assert populated[0]["p95_latency_ms"] == 95.0


def test_public_status_batches_queries_for_many_visible_monitors(
    client: TestClient, database: FakeDatabase
) -> None:
    user_id, _ = _add_user(database, status_page_public=True)
    monitors = [
        _monitor(user_id, status_visible=True, name=f"API {index}")
        for index in range(20)
    ]
    database.get_collection("monitors").documents.extend(monitors)
    now = datetime.now(timezone.utc)
    for index, monitor in enumerate(monitors):
        database.get_collection("ping_logs").documents.extend(
            [
                _ping(monitor["_id"], minutes_ago=1, failure=False, latency=10),
                _ping(monitor["_id"], minutes_ago=2, failure=True, latency=20),
            ]
        )
        database.get_collection("incidents").documents.extend(
            [
                {
                    "_id": ObjectId(),
                    "monitor_id": monitor["_id"],
                    "user_id": user_id,
                    "status": "OPEN",
                    "start_time": now,
                },
                {
                    "_id": ObjectId(),
                    "monitor_id": monitor["_id"],
                    "user_id": user_id,
                    "status": "RESOLVED",
                    "end_time": now + timedelta(minutes=index),
                    "downtime_seconds": float(index),
                    "resolved_at": now + timedelta(minutes=index),
                },
            ]
        )

    response = client.get("/status/alice")

    assert response.status_code == 200
    body = response.json()
    assert len(body["monitors"]) == 20
    assert all(monitor["uptime_percentage"] == 50.0 for monitor in body["monitors"])
    assert all(len(monitor["active_incidents"]) == 1 for monitor in body["monitors"])
    assert all(monitor["latest_recovery"] is not None for monitor in body["monitors"])
    # One ping scan, one open-incident query, one resolved-incident query.
    assert len(database.get_collection("ping_logs").queries) == 1
    assert len(database.get_collection("incidents").queries) == 2


def test_public_status_disabled_unknown_and_no_visible_monitors(
    client: TestClient, database: FakeDatabase
) -> None:
    _add_user(database, "private_user", status_page_public=False)
    _add_user(database, "empty_user", status_page_public=True)

    disabled = client.get("/status/private_user")
    assert disabled.status_code == 200
    assert disabled.json()["monitors"] == []

    empty = client.get("/status/empty_user")
    assert empty.status_code == 200
    assert empty.json()["monitors"] == []

    unknown = client.get("/status/nobody")
    assert unknown.status_code == 404
    invalid = client.get("/status/bad-name")
    assert invalid.status_code == 404
