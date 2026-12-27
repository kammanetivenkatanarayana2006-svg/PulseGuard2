"""AUD-001 regression tests: remediation lease lifecycle and fencing.

All tests use the in-memory FakeDatabase and fake adapters only; no Docker
daemon, database, or external service is contacted.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from bson import ObjectId
from pymongo.errors import PyMongoError

import backend.remediation as rem_module
from backend.config import Settings
from backend.errors import ApiError
from fake_db import FakeDatabase

FAKE_MONGODB_URI = "mongodb://user:fake-test-secret@127.0.0.1:27017"
FAKE_JWT_SECRET = "test-jwt-secret-for-foundation-tests-32"
SIGNING_KEY = "remediation-signing-key-for-tests-32chars"


def _settings() -> Settings:
    return Settings(
        app_env="test",
        mongodb_uri=FAKE_MONGODB_URI,
        jwt_secret=FAKE_JWT_SECRET,
        remediation_signing_key=SIGNING_KEY,
    )


def _seed(db: FakeDatabase, *, timeout: int = 5) -> tuple[ObjectId, ObjectId, ObjectId]:
    uid = ObjectId()
    mid = ObjectId()
    eid = ObjectId()
    now = datetime.now(timezone.utc)
    db.get_collection("remediation_policies").documents.append({
        "_id": ObjectId(),
        "user_id": uid,
        "monitor_id": mid,
        "enabled": True,
        "dry_run": False,
        "version": 1,
        "execution_timeout_seconds": timeout,
        "consecutive_failures": 0,
        "circuit_open_until": None,
    })
    db.get_collection("remediation_executions").documents.append({
        "_id": eid,
        "nonce": str(eid),
        "idempotency_key": str(eid),
        "user_id": uid,
        "monitor_id": mid,
        "incident_id": None,
        "action": "restart_service",
        "policy_version": 1,
        "state": "PENDING",
        "dry_run": False,
        "execution_result": None,
        "recovery_result": "unknown",
        "service_recovered": None,
        "attempt_number": 1,
        "failure_category": None,
        "adapter_summary": None,
        "verification_summary": None,
        "approval_required": False,
        "approved_by": None,
        "approved_at": None,
        "approval_expires_at": None,
        "evidence_summary": None,
        "fencing_token": 0,
        "lease_owner": None,
        "lease_expires_at": None,
        "lease_acquired_at": None,
        "heartbeat_at": None,
        "signing_status": "pending",
        "key_id": None,
        "created_at": now,
        "started_at": None,
        "completed_at": None,
        "recovered_at": None,
        "cancel_requested_at": None,
    })
    return eid, uid, mid


def _patch_db(monkeypatch: pytest.MonkeyPatch, db: FakeDatabase) -> None:
    monkeypatch.setattr(rem_module, "get_collection", lambda name: db.get_collection(name))


def _lease_tasks() -> list[asyncio.Task]:
    current = asyncio.current_task()
    return [
        task for task in asyncio.all_tasks()
        if task is not current and task.get_name().startswith("remediation-lease-")
    ]


def _remaining_tasks() -> list[asyncio.Task]:
    current = asyncio.current_task()
    return [task for task in asyncio.all_tasks() if task is not current]


def test_long_running_adapter_renews_lease_beyond_original_ttl_and_cleans_up(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    monkeypatch.setattr(rem_module, "LEASE_TTL_SECONDS", 0.14)
    monkeypatch.setattr(rem_module, "LEASE_HEARTBEAT_SECONDS", 0.03)
    monkeypatch.setattr(rem_module, "LEASE_MAX_SECONDS", 5)
    eid, _uid, _mid = _seed(db, timeout=2)

    calls = {"heartbeat": 0}
    original_heartbeat = rem_module.heartbeat

    async def counted_heartbeat(*args: Any, **kwargs: Any) -> bool:
        calls["heartbeat"] += 1
        return await original_heartbeat(*args, **kwargs)

    monkeypatch.setattr(rem_module, "heartbeat", counted_heartbeat)
    observed: dict[str, Any] = {}

    class LongRunningAdapter:
        async def execute(self, envelope: dict[str, Any], timeout_seconds: Any = None) -> dict[str, Any]:
            first = await db.get_collection("remediation_executions").find_one({"_id": eid})
            observed["first_expiry"] = first["lease_expires_at"]
            observed["acquired_at"] = first["lease_acquired_at"]
            await asyncio.sleep(0.32)
            mid = await db.get_collection("remediation_executions").find_one({"_id": eid})
            observed["mid_expiry"] = mid["lease_expires_at"]
            observed["mid_heartbeat"] = mid["heartbeat_at"]
            observed["mid_state"] = mid["state"]
            observed["mid_owner"] = mid["lease_owner"]
            return {"summary": "long adapter completed"}

    monkeypatch.setattr(
        rem_module, "adapter_for", lambda action, settings=None: LongRunningAdapter()
    )

    async def scenario() -> dict[str, Any]:
        result = await rem_module._run_with_settings(eid, _settings(), "worker-a")
        observed["leaked_tasks"] = _lease_tasks()
        return result

    result = asyncio.run(scenario())
    stored = db.get_collection("remediation_executions").documents[0]

    assert result["state"] == "VERIFICATION_PENDING"
    assert observed["mid_state"] == "RUNNING"
    assert observed["mid_owner"] == "worker-a"
    # The lease was renewed while the adapter ran, beyond its original expiry.
    assert observed["mid_expiry"] > observed["first_expiry"]
    assert observed["mid_heartbeat"] > observed["acquired_at"]
    assert calls["heartbeat"] >= 3
    assert observed["leaked_tasks"] == []
    # Completion cleared the lease and recorded completion.
    assert stored["state"] == "VERIFICATION_PENDING"
    assert stored["lease_expires_at"] is None
    assert stored["completed_at"] is not None

    calls_after = calls["heartbeat"]
    asyncio.run(asyncio.sleep(0.1))
    assert calls["heartbeat"] == calls_after


@pytest.mark.parametrize("failure_mode", ["false", "error"])
def test_periodic_heartbeat_failure_stops_adapter_without_stale_completion(
    monkeypatch, failure_mode
):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    monkeypatch.setattr(rem_module, "LEASE_TTL_SECONDS", 1.0)
    monkeypatch.setattr(rem_module, "LEASE_HEARTBEAT_SECONDS", 0.03)
    monkeypatch.setattr(rem_module, "LEASE_MAX_SECONDS", 10)
    eid, _uid, _mid = _seed(db, timeout=5)

    calls = {"heartbeat": 0}
    original_heartbeat = rem_module.heartbeat

    async def failing_after_initial(*args: Any, **kwargs: Any) -> bool:
        calls["heartbeat"] += 1
        if calls["heartbeat"] == 1:
            return await original_heartbeat(*args, **kwargs)
        if failure_mode == "false":
            return False
        raise ApiError(503, "database_unavailable", "Database is unavailable.")

    monkeypatch.setattr(rem_module, "heartbeat", failing_after_initial)
    observed: dict[str, Any] = {}

    class HangingAdapter:
        async def execute(self, envelope: dict[str, Any], timeout_seconds: Any = None) -> dict[str, Any]:
            observed["started"] = True
            try:
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                observed["cancelled"] = True
                raise
            return {"summary": "should not finish"}

    monkeypatch.setattr(
        rem_module, "adapter_for", lambda action, settings=None: HangingAdapter()
    )

    async def scenario() -> ApiError:
        with pytest.raises(ApiError) as excinfo:
            await rem_module._run_with_settings(eid, _settings(), "worker-a")
        observed["leaked_tasks"] = _lease_tasks()
        return excinfo.value

    error = asyncio.run(scenario())
    stored = db.get_collection("remediation_executions").documents[0]

    assert error.status_code == 409 and error.code == "lease_lost"
    assert observed["started"] is True
    assert observed["cancelled"] is True
    assert observed["leaked_tasks"] == []
    # No stale completion was written and the abandoned lease was not cleared.
    assert stored["state"] == "RUNNING"
    assert stored["completed_at"] is None
    assert stored["lease_expires_at"] is not None
    assert stored["lease_owner"] == "worker-a"


def test_concurrent_execution_attempts_do_not_duplicate_adapter(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    monkeypatch.setattr(rem_module, "LEASE_TTL_SECONDS", 1.0)
    monkeypatch.setattr(rem_module, "LEASE_HEARTBEAT_SECONDS", 0.05)
    monkeypatch.setattr(rem_module, "LEASE_MAX_SECONDS", 10)
    eid, _uid, _mid = _seed(db, timeout=5)
    observed: dict[str, Any] = {"calls": 0}

    class BlockingAdapter:
        async def execute(self, envelope: dict[str, Any], timeout_seconds: Any = None) -> dict[str, Any]:
            observed["calls"] += 1
            observed["started"].set()
            await observed["release"].wait()
            return {"summary": "first attempt completed"}

    monkeypatch.setattr(
        rem_module, "adapter_for", lambda action, settings=None: BlockingAdapter()
    )

    async def scenario() -> tuple[dict[str, Any], ApiError, list[asyncio.Task]]:
        observed["started"] = asyncio.Event()
        observed["release"] = asyncio.Event()
        first = asyncio.create_task(
            rem_module._run_with_settings(eid, _settings(), "worker-a")
        )
        await asyncio.wait_for(observed["started"].wait(), timeout=1)
        with pytest.raises(ApiError) as excinfo:
            await rem_module._run_with_settings(eid, _settings(), "worker-b")
        assert await rem_module.acquire_lease(eid, "worker-c") is None
        observed["release"].set()
        result = await first
        return result, excinfo.value, _lease_tasks()

    result, error, leaked = asyncio.run(scenario())
    stored = db.get_collection("remediation_executions").documents[0]

    assert error.status_code == 409 and error.code == "lease_unavailable"
    assert observed["calls"] == 1
    assert result["state"] == "VERIFICATION_PENDING"
    assert stored["fencing_token"] == 1
    assert stored["lease_expires_at"] is None
    assert leaked == []


def test_expired_running_lease_cannot_be_reacquired_or_executed_again(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)
    adapter_calls = {"n": 0}

    def adapter_for(action: str, settings: Any = None) -> Any:
        adapter_calls["n"] += 1
        raise AssertionError("adapter must not be resolved for an expired RUNNING lease")

    monkeypatch.setattr(rem_module, "adapter_for", adapter_for)

    async def scenario() -> ApiError:
        token = await rem_module.acquire_lease(eid, "worker-a")
        assert token == 1
        stored = db.get_collection("remediation_executions").documents[0]
        stored["lease_expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=1)
        assert await rem_module.acquire_lease(eid, "worker-b") is None
        assert stored["fencing_token"] == 1 and stored["lease_owner"] == "worker-a"
        with pytest.raises(ApiError) as excinfo:
            await rem_module._run_with_settings(eid, _settings(), "worker-b")
        return excinfo.value

    error = asyncio.run(scenario())
    stored = db.get_collection("remediation_executions").documents[0]

    assert error.status_code == 409 and error.code == "lease_unavailable"
    assert adapter_calls["n"] == 0
    assert stored["state"] == "RUNNING" and stored["fencing_token"] == 1


def test_stale_fencing_token_and_expired_lease_completion_rejected(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)

    async def scenario() -> None:
        token = await rem_module.acquire_lease(eid, "worker-a")
        assert token == 1
        stored = db.get_collection("remediation_executions").documents[0]
        now = datetime.now(timezone.utc)
        # Simulate a newer fenced lease holder on the RUNNING row.
        stored["fencing_token"] = 2
        stored["lease_owner"] = "worker-b"
        stored["lease_acquired_at"] = now
        stored["heartbeat_at"] = now
        stored["lease_expires_at"] = now + timedelta(seconds=60)
        assert await rem_module.heartbeat(eid, 1, "worker-a") is False
        assert await rem_module._complete(eid, 1, "worker-a", {"state": "FAILED"}) is False
        assert stored["state"] == "RUNNING"
        # Even the current token cannot complete once its lease has expired.
        stored["lease_expires_at"] = now - timedelta(seconds=1)
        assert await rem_module._complete(eid, 2, "worker-b", {"state": "SUCCEEDED"}) is False
        assert stored["state"] == "RUNNING" and stored["completed_at"] is None

    asyncio.run(scenario())


def test_adapter_timeout_cleans_up_lease_and_heartbeat(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    monkeypatch.setattr(rem_module, "LEASE_TTL_SECONDS", 1.0)
    monkeypatch.setattr(rem_module, "LEASE_HEARTBEAT_SECONDS", 0.03)
    monkeypatch.setattr(rem_module, "LEASE_MAX_SECONDS", 10)
    eid, _uid, _mid = _seed(db, timeout=1)
    observed: dict[str, Any] = {}

    class SlowAdapter:
        async def execute(self, envelope: dict[str, Any], timeout_seconds: Any = None) -> dict[str, Any]:
            observed["started"] = True
            try:
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                observed["cancelled"] = True
                raise
            return {"summary": "late"}

    monkeypatch.setattr(
        rem_module, "adapter_for", lambda action, settings=None: SlowAdapter()
    )

    async def scenario() -> dict[str, Any]:
        result = await rem_module._run_with_settings(eid, _settings(), "worker-a")
        observed["leaked_tasks"] = _lease_tasks()
        return result

    result = asyncio.run(scenario())
    stored = db.get_collection("remediation_executions").documents[0]

    assert observed["started"] is True and observed["cancelled"] is True
    assert observed["leaked_tasks"] == []
    assert result["state"] == "TIMED_OUT"
    assert stored["state"] == "TIMED_OUT" and stored["failure_category"] == "timeout"
    assert stored["lease_expires_at"] is None
    assert stored["completed_at"] is not None


def test_cancellation_stops_adapter_and_cleans_up_lease_and_heartbeat(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    monkeypatch.setattr(rem_module, "LEASE_TTL_SECONDS", 1.0)
    monkeypatch.setattr(rem_module, "LEASE_HEARTBEAT_SECONDS", 0.02)
    monkeypatch.setattr(rem_module, "LEASE_MAX_SECONDS", 10)
    eid, _uid, _mid = _seed(db, timeout=5)
    observed: dict[str, Any] = {"heartbeat": 0}
    original_heartbeat = rem_module.heartbeat

    async def counted_heartbeat(*args: Any, **kwargs: Any) -> bool:
        observed["heartbeat"] += 1
        return await original_heartbeat(*args, **kwargs)

    monkeypatch.setattr(rem_module, "heartbeat", counted_heartbeat)

    class CancellableAdapter:
        async def execute(self, envelope: dict[str, Any], timeout_seconds: Any = None) -> dict[str, Any]:
            observed["started"] = True
            try:
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                observed["cancelled"] = True
                raise
            return {"summary": "unexpected"}

    monkeypatch.setattr(
        rem_module, "adapter_for", lambda action, settings=None: CancellableAdapter()
    )

    async def scenario() -> None:
        task = asyncio.create_task(
            rem_module._run_with_settings(eid, _settings(), "worker-a")
        )
        for _ in range(200):
            if observed.get("started"):
                break
            await asyncio.sleep(0.005)
        assert observed.get("started") is True
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0)
        observed["leaked_tasks"] = _lease_tasks()

    asyncio.run(scenario())
    stored = db.get_collection("remediation_executions").documents[0]

    assert observed["cancelled"] is True
    assert observed["leaked_tasks"] == []
    assert stored["state"] == "FAILED"
    assert stored["failure_category"] == "execution_cancelled"
    assert stored["lease_expires_at"] is None
    assert stored["completed_at"] is not None

    heartbeat_after = observed["heartbeat"]
    asyncio.run(asyncio.sleep(0.08))
    assert observed["heartbeat"] == heartbeat_after


def test_adapter_failure_cleans_up_lease_and_records_failure(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    monkeypatch.setattr(rem_module, "LEASE_TTL_SECONDS", 1.0)
    monkeypatch.setattr(rem_module, "LEASE_HEARTBEAT_SECONDS", 0.05)
    monkeypatch.setattr(rem_module, "LEASE_MAX_SECONDS", 10)
    eid, _uid, _mid = _seed(db, timeout=5)

    class FailingAdapter:
        async def execute(self, envelope: dict[str, Any], timeout_seconds: Any = None) -> dict[str, Any]:
            raise RuntimeError("simulated adapter failure")

    monkeypatch.setattr(
        rem_module, "adapter_for", lambda action, settings=None: FailingAdapter()
    )

    async def scenario() -> tuple[dict[str, Any], list[asyncio.Task]]:
        result = await rem_module._run_with_settings(eid, _settings(), "worker-a")
        return result, _lease_tasks()

    result, leaked = asyncio.run(scenario())
    stored = db.get_collection("remediation_executions").documents[0]
    policy = db.get_collection("remediation_policies").documents[0]

    assert leaked == []
    assert result["state"] == "FAILED"
    assert stored["state"] == "FAILED" and stored["failure_category"] == "adapter_error"
    assert stored["lease_expires_at"] is None
    assert stored["completed_at"] is not None
    assert policy["consecutive_failures"] == 1


def test_cancellation_after_lease_acquisition_cleans_up_fenced_state(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)
    adapter_calls = {"n": 0}

    def adapter_for(action: str, settings: Any = None) -> Any:
        adapter_calls["n"] += 1
        raise AssertionError("adapter must not be resolved before pre-adapter setup completes")

    monkeypatch.setattr(rem_module, "adapter_for", adapter_for)
    coll = db.get_collection("remediation_executions")
    original_find_one = coll.find_one
    observed: dict[str, Any] = {"calls": 0}

    async def scenario() -> list[asyncio.Task]:
        entered = asyncio.Event()

        async def gated_find_one(query: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
            observed["calls"] += 1
            if observed["calls"] == 2:
                entered.set()
                await asyncio.Event().wait()
            return await original_find_one(query, *args, **kwargs)

        coll.find_one = gated_find_one
        try:
            task = asyncio.create_task(
                rem_module._run_with_settings(eid, _settings(), "worker-a")
            )
            await asyncio.wait_for(entered.wait(), timeout=1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            return _remaining_tasks()
        finally:
            coll.find_one = original_find_one

    leaked = asyncio.run(scenario())
    stored = db.get_collection("remediation_executions").documents[0]

    assert observed["calls"] == 2
    assert adapter_calls["n"] == 0
    assert stored["state"] == "CANCELLED"
    assert stored["execution_result"] == "cancelled"
    assert stored["failure_category"] == "execution_cancelled"
    assert stored["fencing_token"] == 1
    assert stored["lease_owner"] == "worker-a"
    assert stored["lease_expires_at"] is None
    assert stored["completed_at"] is not None
    assert leaked == []


def test_cancellation_during_policy_loading_cleans_up_fenced_state(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)
    adapter_calls = {"n": 0}

    def adapter_for(action: str, settings: Any = None) -> Any:
        adapter_calls["n"] += 1
        raise AssertionError("adapter must not be resolved during policy loading")

    monkeypatch.setattr(rem_module, "adapter_for", adapter_for)
    policies = db.get_collection("remediation_policies")
    original_find_one = policies.find_one
    observed: dict[str, Any] = {"calls": 0}

    async def scenario() -> list[asyncio.Task]:
        entered = asyncio.Event()

        async def gated_find_one(query: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
            observed["calls"] += 1
            if observed["calls"] == 2:
                entered.set()
                await asyncio.Event().wait()
            return await original_find_one(query, *args, **kwargs)

        policies.find_one = gated_find_one
        try:
            task = asyncio.create_task(
                rem_module._run_with_settings(eid, _settings(), "worker-a")
            )
            await asyncio.wait_for(entered.wait(), timeout=1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            return _remaining_tasks()
        finally:
            policies.find_one = original_find_one

    leaked = asyncio.run(scenario())
    stored = db.get_collection("remediation_executions").documents[0]
    policy = db.get_collection("remediation_policies").documents[0]

    assert observed["calls"] == 2
    assert adapter_calls["n"] == 0
    assert stored["state"] == "CANCELLED"
    assert stored["failure_category"] == "execution_cancelled"
    assert stored["lease_expires_at"] is None
    assert stored["completed_at"] is not None
    assert stored["fencing_token"] == 1
    assert policy["consecutive_failures"] == 0
    assert leaked == []


def test_cancellation_during_envelope_persistence_cleans_up_fenced_state(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)
    adapter_calls = {"n": 0}

    def adapter_for(action: str, settings: Any = None) -> Any:
        adapter_calls["n"] += 1
        raise AssertionError("adapter must not be resolved during envelope persistence")

    monkeypatch.setattr(rem_module, "adapter_for", adapter_for)
    coll = db.get_collection("remediation_executions")
    original_update_one = coll.update_one

    async def scenario() -> list[asyncio.Task]:
        entered = asyncio.Event()

        async def gated_update_one(query: dict[str, Any], update: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
            entered.set()
            await asyncio.Event().wait()
            return await original_update_one(query, update, *args, **kwargs)

        coll.update_one = gated_update_one
        try:
            task = asyncio.create_task(
                rem_module._run_with_settings(eid, _settings(), "worker-a")
            )
            await asyncio.wait_for(entered.wait(), timeout=1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            return _remaining_tasks()
        finally:
            coll.update_one = original_update_one

    leaked = asyncio.run(scenario())
    stored = db.get_collection("remediation_executions").documents[0]

    assert adapter_calls["n"] == 0
    assert stored["state"] == "CANCELLED"
    assert stored["failure_category"] == "execution_cancelled"
    assert stored["lease_expires_at"] is None
    assert stored["completed_at"] is not None
    assert stored["fencing_token"] == 1
    assert "envelope" not in stored
    assert leaked == []


def test_cancellation_during_terminal_completion_settles_fenced_write(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    monkeypatch.setattr(rem_module, "LEASE_TTL_SECONDS", 1.0)
    monkeypatch.setattr(rem_module, "LEASE_HEARTBEAT_SECONDS", 1.0)
    monkeypatch.setattr(rem_module, "LEASE_MAX_SECONDS", 10)
    eid, _uid, _mid = _seed(db, timeout=5)

    class FastAdapter:
        async def execute(self, envelope: dict[str, Any], timeout_seconds: Any = None) -> dict[str, Any]:
            return {"summary": "fast adapter completed"}

    monkeypatch.setattr(
        rem_module, "adapter_for", lambda action, settings=None: FastAdapter()
    )
    coll = db.get_collection("remediation_executions")
    original_find_one_and_update = coll.find_one_and_update

    async def scenario() -> tuple[list[asyncio.Task], bool]:
        entered = asyncio.Event()
        release = asyncio.Event()

        async def gated_find_one_and_update(
            query: dict[str, Any], update: dict[str, Any], *args: Any, **kwargs: Any
        ) -> Any:
            is_terminal = (
                query.get("state") == "RUNNING"
                and "state" in (update.get("$set") or {})
            )
            if is_terminal and not entered.is_set():
                entered.set()
                await release.wait()
            return await original_find_one_and_update(query, update, *args, **kwargs)

        coll.find_one_and_update = gated_find_one_and_update
        try:
            task = asyncio.create_task(
                rem_module._run_with_settings(eid, _settings(), "worker-a")
            )
            await asyncio.wait_for(entered.wait(), timeout=1)
            task.cancel()
            await asyncio.sleep(0.02)
            still_pending = not task.done()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            return _remaining_tasks(), still_pending
        finally:
            coll.find_one_and_update = original_find_one_and_update

    leaked, still_pending = asyncio.run(scenario())
    stored = db.get_collection("remediation_executions").documents[0]
    policy = db.get_collection("remediation_policies").documents[0]

    # Cancellation did not interrupt/orphan the fenced terminal write.
    assert still_pending is True
    assert stored["state"] == "VERIFICATION_PENDING"
    assert stored["execution_result"] == "succeeded"
    assert stored["lease_expires_at"] is None
    assert stored["completed_at"] is not None
    assert stored["fencing_token"] == 1
    # Cancellation still propagated, so post-completion circuit bookkeeping
    # did not run.
    assert policy["consecutive_failures"] == 0
    assert leaked == []


def test_initial_heartbeat_database_failure_preserves_error_and_skips_circuit(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)
    adapter_calls = {"n": 0}

    def adapter_for(action: str, settings: Any = None) -> Any:
        adapter_calls["n"] += 1
        raise AssertionError("adapter must not be resolved after initial heartbeat failure")

    monkeypatch.setattr(rem_module, "adapter_for", adapter_for)

    async def failing_heartbeat(*args: Any, **kwargs: Any) -> bool:
        raise ApiError(503, "database_unavailable", "Database is unavailable.")

    monkeypatch.setattr(rem_module, "heartbeat", failing_heartbeat)

    async def scenario() -> tuple[ApiError, list[asyncio.Task]]:
        with pytest.raises(ApiError) as excinfo:
            await rem_module._run_with_settings(eid, _settings(), "worker-a")
        return excinfo.value, _remaining_tasks()

    error, leaked = asyncio.run(scenario())
    stored = db.get_collection("remediation_executions").documents[0]
    policy = db.get_collection("remediation_policies").documents[0]

    assert error.status_code == 503 and error.code == "database_unavailable"
    assert adapter_calls["n"] == 0
    assert stored["state"] == "FAILED"
    assert stored["failure_category"] == "database_unavailable"
    assert stored["lease_expires_at"] is None
    assert stored["completed_at"] is not None
    assert stored["fencing_token"] == 1
    assert policy["consecutive_failures"] == 0
    assert leaked == []


def test_post_lease_read_failure_cleans_up_and_preserves_error(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)
    adapter_calls = {"n": 0}

    def adapter_for(action: str, settings: Any = None) -> Any:
        adapter_calls["n"] += 1
        raise AssertionError("adapter must not be resolved after post-lease read failure")

    monkeypatch.setattr(rem_module, "adapter_for", adapter_for)
    coll = db.get_collection("remediation_executions")
    original_find_one = coll.find_one
    calls = {"n": 0}

    async def failing_post_lease_read(query: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 2:
            raise PyMongoError("simulated post-lease read failure")
        return await original_find_one(query, *args, **kwargs)

    coll.find_one = failing_post_lease_read

    async def scenario() -> tuple[ApiError, list[asyncio.Task]]:
        with pytest.raises(ApiError) as excinfo:
            await rem_module._run_with_settings(eid, _settings(), "worker-a")
        return excinfo.value, _remaining_tasks()

    error, leaked = asyncio.run(scenario())
    coll.find_one = original_find_one
    stored = db.get_collection("remediation_executions").documents[0]
    policy = db.get_collection("remediation_policies").documents[0]

    assert error.status_code == 503 and error.code == "database_unavailable"
    assert adapter_calls["n"] == 0
    assert stored["state"] == "FAILED"
    assert stored["failure_category"] == "database_unavailable"
    assert stored["lease_expires_at"] is None
    assert stored["completed_at"] is not None
    assert stored["fencing_token"] == 1
    assert policy["consecutive_failures"] == 0
    assert leaked == []


def test_account_deletion_after_lease_acquisition_cleans_up_cancelled(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)
    adapter_calls = {"n": 0}

    def adapter_for(action: str, settings: Any = None) -> Any:
        adapter_calls["n"] += 1
        raise AssertionError("adapter must not be resolved for a deleted account")

    monkeypatch.setattr(rem_module, "adapter_for", adapter_for)
    original_acquire = rem_module.acquire_lease

    async def acquire_then_delete(execution_id: Any, worker_id: str, **kwargs: Any) -> Any:
        token = await original_acquire(execution_id, worker_id, **kwargs)
        if token is not None:
            db.get_collection("remediation_executions").documents[0][
                "account_deleted_at"
            ] = datetime.now(timezone.utc)
        return token

    monkeypatch.setattr(rem_module, "acquire_lease", acquire_then_delete)

    async def scenario() -> tuple[ApiError, list[asyncio.Task]]:
        with pytest.raises(ApiError) as excinfo:
            await rem_module._run_with_settings(eid, _settings(), "worker-a")
        return excinfo.value, _remaining_tasks()

    error, leaked = asyncio.run(scenario())
    stored = db.get_collection("remediation_executions").documents[0]
    policy = db.get_collection("remediation_policies").documents[0]

    assert error.status_code == 409 and error.code == "account_deleted"
    assert adapter_calls["n"] == 0
    assert stored["state"] == "CANCELLED"
    assert stored["execution_result"] == "cancelled"
    assert stored["failure_category"] == "account_deleted"
    assert stored["lease_expires_at"] is None
    assert stored["completed_at"] is not None
    assert stored["fencing_token"] == 1
    assert stored["lease_owner"] == "worker-a"
    assert policy["consecutive_failures"] == 0
    assert leaked == []


def test_cleanup_database_failure_preserves_original_error_and_lease(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)
    coll = db.get_collection("remediation_executions")
    original_find_one = coll.find_one
    original_find_one_and_update = coll.find_one_and_update
    read_calls = {"n": 0}

    async def failing_post_lease_read(query: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        read_calls["n"] += 1
        if read_calls["n"] == 2:
            raise PyMongoError("simulated post-lease read failure")
        return await original_find_one(query, *args, **kwargs)

    async def failing_completion(query: dict[str, Any], update: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        if query.get("state") == "RUNNING" and "state" in (update.get("$set") or {}):
            raise PyMongoError("simulated cleanup write failure")
        return await original_find_one_and_update(query, update, *args, **kwargs)

    coll.find_one = failing_post_lease_read
    coll.find_one_and_update = failing_completion

    async def scenario() -> tuple[ApiError, list[asyncio.Task]]:
        with pytest.raises(ApiError) as excinfo:
            await rem_module._run_with_settings(eid, _settings(), "worker-a")
        return excinfo.value, _remaining_tasks()

    try:
        error, leaked = asyncio.run(scenario())
    finally:
        coll.find_one = original_find_one
        coll.find_one_and_update = original_find_one_and_update
    stored = db.get_collection("remediation_executions").documents[0]

    # Original error is preserved, not masked by the cleanup DB failure.
    assert error.status_code == 503 and error.code == "database_unavailable"
    # Fail-closed: the lease is not cleared when cleanup could not be written.
    assert stored["state"] == "RUNNING"
    assert stored["fencing_token"] == 1
    assert stored["lease_owner"] == "worker-a"
    assert stored["lease_expires_at"] is not None
    assert stored["completed_at"] is None
    assert leaked == []


def test_cancellation_cleanup_database_failure_preserves_cancelled_error(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)
    policies = db.get_collection("remediation_policies")
    original_policy_find_one = policies.find_one
    exec_coll = db.get_collection("remediation_executions")
    original_find_one_and_update = exec_coll.find_one_and_update
    observed: dict[str, Any] = {"calls": 0}

    async def failing_completion(query: dict[str, Any], update: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        if query.get("state") == "RUNNING" and "state" in (update.get("$set") or {}):
            raise PyMongoError("simulated cancellation cleanup failure")
        return await original_find_one_and_update(query, update, *args, **kwargs)

    async def scenario() -> list[asyncio.Task]:
        entered = asyncio.Event()

        async def gated_policy_find_one(query: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
            observed["calls"] += 1
            if observed["calls"] == 2:
                entered.set()
                await asyncio.Event().wait()
            return await original_policy_find_one(query, *args, **kwargs)

        policies.find_one = gated_policy_find_one
        exec_coll.find_one_and_update = failing_completion
        try:
            task = asyncio.create_task(
                rem_module._run_with_settings(eid, _settings(), "worker-a")
            )
            await asyncio.wait_for(entered.wait(), timeout=1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            return _remaining_tasks()
        finally:
            policies.find_one = original_policy_find_one
            exec_coll.find_one_and_update = original_find_one_and_update

    leaked = asyncio.run(scenario())
    stored = db.get_collection("remediation_executions").documents[0]

    assert stored["state"] == "RUNNING"
    assert stored["lease_expires_at"] is not None
    assert stored["completed_at"] is None
    assert stored["fencing_token"] == 1
    assert stored["lease_owner"] == "worker-a"
    assert leaked == []


def test_cancellation_cleanup_preserves_fencing_and_other_worker_lease(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)
    policies = db.get_collection("remediation_policies")
    original_policy_find_one = policies.find_one
    observed: dict[str, Any] = {"calls": 0}

    async def scenario() -> list[asyncio.Task]:
        entered = asyncio.Event()

        async def gated_policy_find_one(query: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
            observed["calls"] += 1
            if observed["calls"] == 2:
                entered.set()
                await asyncio.Event().wait()
            return await original_policy_find_one(query, *args, **kwargs)

        policies.find_one = gated_policy_find_one
        try:
            task = asyncio.create_task(
                rem_module._run_with_settings(eid, _settings(), "worker-a")
            )
            await asyncio.wait_for(entered.wait(), timeout=1)
            stored = db.get_collection("remediation_executions").documents[0]
            now = datetime.now(timezone.utc)
            # Simulate a newer fenced holder on the execution row.
            stored["fencing_token"] = 2
            stored["lease_owner"] = "worker-b"
            stored["lease_acquired_at"] = now
            stored["heartbeat_at"] = now
            observed["other_expiry"] = now + timedelta(seconds=60)
            stored["lease_expires_at"] = observed["other_expiry"]
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            return _remaining_tasks()
        finally:
            policies.find_one = original_policy_find_one

    leaked = asyncio.run(scenario())
    stored = db.get_collection("remediation_executions").documents[0]

    assert stored["state"] == "RUNNING"
    assert stored["fencing_token"] == 2
    assert stored["lease_owner"] == "worker-b"
    assert stored["lease_expires_at"] == observed["other_expiry"]
    assert stored["completed_at"] is None
    assert stored["failure_category"] is None
    assert leaked == []


# ------------------------------------------------ F-1 cleanup cancellation


def test_cleanup_cancellation_during_pre_adapter_failure_propagates_with_original_cause(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)
    adapter_calls = {"n": 0}

    def adapter_for(action: str, settings: Any = None) -> Any:
        adapter_calls["n"] += 1
        raise AssertionError("adapter must not be resolved for a pre-adapter failure")

    monkeypatch.setattr(rem_module, "adapter_for", adapter_for)
    coll = db.get_collection("remediation_executions")
    original_find_one = coll.find_one
    original_find_one_and_update = coll.find_one_and_update
    read_calls = {"n": 0}

    async def failing_post_lease_read(query: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        read_calls["n"] += 1
        if read_calls["n"] == 2:
            raise PyMongoError("simulated post-lease read failure")
        return await original_find_one(query, *args, **kwargs)

    async def scenario() -> tuple[bool, int, asyncio.CancelledError, list[asyncio.Task]]:
        cleanup_entered = asyncio.Event()
        cleanup_release = asyncio.Event()
        cleanup_writes = {"n": 0}

        async def gated_completion(
            query: dict[str, Any], update: dict[str, Any], *args: Any, **kwargs: Any
        ) -> Any:
            if query.get("state") == "RUNNING" and "state" in (update.get("$set") or {}):
                cleanup_writes["n"] += 1
                cleanup_entered.set()
                await cleanup_release.wait()
            return await original_find_one_and_update(query, update, *args, **kwargs)

        coll.find_one = failing_post_lease_read
        coll.find_one_and_update = gated_completion
        try:
            task = asyncio.create_task(
                rem_module._run_with_settings(eid, _settings(), "worker-a")
            )
            await asyncio.wait_for(cleanup_entered.wait(), timeout=1)
            task.cancel()
            await asyncio.sleep(0.02)
            pending_during_cleanup = not task.done()
            cleanup_release.set()
            with pytest.raises(asyncio.CancelledError) as excinfo:
                await task
            return pending_during_cleanup, cleanup_writes["n"], excinfo.value, _remaining_tasks()
        finally:
            coll.find_one = original_find_one
            coll.find_one_and_update = original_find_one_and_update

    pending, writes, error, leaked = asyncio.run(scenario())
    stored = db.get_collection("remediation_executions").documents[0]
    policy = db.get_collection("remediation_policies").documents[0]

    # Cleanup settled before cancellation propagated, and the original
    # pre-adapter failure was recorded and preserved as the cause.
    assert pending is True
    assert writes == 1
    assert isinstance(error.__cause__, ApiError)
    assert error.__cause__.code == "database_unavailable"
    assert adapter_calls["n"] == 0
    assert stored["state"] == "FAILED"
    assert stored["failure_category"] == "database_unavailable"
    assert stored["lease_expires_at"] is None
    assert stored["completed_at"] is not None
    assert policy["consecutive_failures"] == 0
    assert leaked == []


def test_repeated_cancellation_during_cleanup_settles_once_and_propagates(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)
    coll = db.get_collection("remediation_executions")
    original_find_one = coll.find_one
    original_find_one_and_update = coll.find_one_and_update
    read_calls = {"n": 0}

    async def failing_post_lease_read(query: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        read_calls["n"] += 1
        if read_calls["n"] == 2:
            raise PyMongoError("simulated post-lease read failure")
        return await original_find_one(query, *args, **kwargs)

    async def scenario() -> tuple[bool, int, asyncio.CancelledError, list[asyncio.Task]]:
        cleanup_entered = asyncio.Event()
        cleanup_release = asyncio.Event()
        cleanup_writes = {"n": 0}

        async def gated_completion(
            query: dict[str, Any], update: dict[str, Any], *args: Any, **kwargs: Any
        ) -> Any:
            if query.get("state") == "RUNNING" and "state" in (update.get("$set") or {}):
                cleanup_writes["n"] += 1
                cleanup_entered.set()
                await cleanup_release.wait()
            return await original_find_one_and_update(query, update, *args, **kwargs)

        coll.find_one = failing_post_lease_read
        coll.find_one_and_update = gated_completion
        try:
            task = asyncio.create_task(
                rem_module._run_with_settings(eid, _settings(), "worker-a")
            )
            await asyncio.wait_for(cleanup_entered.wait(), timeout=1)
            for _ in range(3):
                task.cancel()
                await asyncio.sleep(0)
            pending_during_cleanup = not task.done()
            cleanup_release.set()
            with pytest.raises(asyncio.CancelledError) as excinfo:
                await task
            return pending_during_cleanup, cleanup_writes["n"], excinfo.value, _remaining_tasks()
        finally:
            coll.find_one = original_find_one
            coll.find_one_and_update = original_find_one_and_update

    pending, writes, error, leaked = asyncio.run(scenario())
    stored = db.get_collection("remediation_executions").documents[0]

    assert pending is True
    assert writes == 1
    assert isinstance(error.__cause__, ApiError)
    assert error.__cause__.code == "database_unavailable"
    assert stored["state"] == "FAILED"
    assert stored["failure_category"] == "database_unavailable"
    assert stored["lease_expires_at"] is None
    assert stored["completed_at"] is not None
    assert leaked == []


def test_cleanup_database_failure_during_cancellation_preserves_lease_and_cancelled_error(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)
    coll = db.get_collection("remediation_executions")
    original_find_one = coll.find_one
    original_find_one_and_update = coll.find_one_and_update
    read_calls = {"n": 0}

    async def failing_post_lease_read(query: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        read_calls["n"] += 1
        if read_calls["n"] == 2:
            raise PyMongoError("simulated post-lease read failure")
        return await original_find_one(query, *args, **kwargs)

    async def scenario() -> tuple[bool, asyncio.CancelledError, list[asyncio.Task]]:
        cleanup_entered = asyncio.Event()
        cleanup_release = asyncio.Event()
        cleanup_writes = {"n": 0}

        async def failing_completion(
            query: dict[str, Any], update: dict[str, Any], *args: Any, **kwargs: Any
        ) -> Any:
            if query.get("state") == "RUNNING" and "state" in (update.get("$set") or {}):
                cleanup_writes["n"] += 1
                cleanup_entered.set()
                await cleanup_release.wait()
                raise PyMongoError("simulated cleanup write failure")
            return await original_find_one_and_update(query, update, *args, **kwargs)

        coll.find_one = failing_post_lease_read
        coll.find_one_and_update = failing_completion
        try:
            task = asyncio.create_task(
                rem_module._run_with_settings(eid, _settings(), "worker-a")
            )
            await asyncio.wait_for(cleanup_entered.wait(), timeout=1)
            task.cancel()
            await asyncio.sleep(0.02)
            pending_during_cleanup = not task.done()
            cleanup_release.set()
            with pytest.raises(asyncio.CancelledError) as excinfo:
                await task
            assert cleanup_writes["n"] == 1
            return pending_during_cleanup, excinfo.value, _remaining_tasks()
        finally:
            coll.find_one = original_find_one
            coll.find_one_and_update = original_find_one_and_update

    pending, error, leaked = asyncio.run(scenario())
    stored = db.get_collection("remediation_executions").documents[0]

    assert pending is True
    assert isinstance(error.__cause__, ApiError)
    assert error.__cause__.code == "database_unavailable"
    assert stored["state"] == "RUNNING"
    assert stored["lease_expires_at"] is not None
    assert stored["completed_at"] is None
    assert stored["fencing_token"] == 1
    assert stored["lease_owner"] == "worker-a"
    assert leaked == []


def test_unexpected_pre_adapter_error_is_preserved_after_fenced_cleanup(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)
    error_obj = RuntimeError("unexpected pre-adapter failure")

    def failing_build_envelope(doc: dict[str, Any]) -> dict[str, Any]:
        raise error_obj

    monkeypatch.setattr(rem_module, "build_envelope", failing_build_envelope)

    async def scenario() -> tuple[BaseException, list[asyncio.Task]]:
        with pytest.raises(RuntimeError) as excinfo:
            await rem_module._run_with_settings(eid, _settings(), "worker-a")
        return excinfo.value, _remaining_tasks()

    error, leaked = asyncio.run(scenario())
    stored = db.get_collection("remediation_executions").documents[0]

    assert error is error_obj
    assert stored["state"] == "FAILED"
    assert stored["failure_category"] == "pre_execution_error"
    assert stored["lease_expires_at"] is None
    assert stored["completed_at"] is not None
    assert leaked == []


def test_best_effort_complete_reports_success_only_for_confirmed_fenced_write(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)

    async def scenario() -> tuple[tuple[bool, bool], tuple[bool, bool], list[asyncio.Task]]:
        token = await rem_module.acquire_lease(eid, "worker-a")
        assert token == 1
        stale = await rem_module._best_effort_complete(
            eid, 999, "worker-a", {"state": "CANCELLED"}, context="stale cleanup"
        )
        confirmed = await rem_module._best_effort_complete(
            eid, token, "worker-a", {"state": "CANCELLED"}, context="fenced cleanup"
        )
        return stale, confirmed, _remaining_tasks()

    stale, confirmed, leaked = asyncio.run(scenario())
    stored = db.get_collection("remediation_executions").documents[0]

    assert stale == (False, False)
    assert confirmed == (True, False)
    assert stored["state"] == "CANCELLED"
    assert stored["lease_expires_at"] is None
    assert stored["completed_at"] is not None
    assert leaked == []


# ------------------------------------------------ F-2 signing circuit gate


def test_missing_signing_key_is_pre_adapter_failure_without_circuit_increment(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)
    adapter_calls = {"n": 0}

    def adapter_for(action: str, settings: Any = None) -> Any:
        adapter_calls["n"] += 1
        raise AssertionError("adapter must not be resolved when signing is unconfigured")

    monkeypatch.setattr(rem_module, "adapter_for", adapter_for)
    unsigned_settings = Settings(
        app_env="test",
        mongodb_uri=FAKE_MONGODB_URI,
        jwt_secret=FAKE_JWT_SECRET,
    )

    async def scenario() -> tuple[ApiError, list[asyncio.Task]]:
        with pytest.raises(ApiError) as excinfo:
            await rem_module._run_with_settings(eid, unsigned_settings, "worker-a")
        return excinfo.value, _remaining_tasks()

    error, leaked = asyncio.run(scenario())
    stored = db.get_collection("remediation_executions").documents[0]
    policy = db.get_collection("remediation_policies").documents[0]

    assert error.status_code == 409 and error.code == "signing_not_configured"
    assert adapter_calls["n"] == 0
    assert stored["state"] == "FAILED"
    assert stored["execution_result"] == "failed"
    assert stored["failure_category"] == "signing_not_configured"
    assert stored["lease_expires_at"] is None
    assert stored["completed_at"] is not None
    assert stored["fencing_token"] == 1
    assert "envelope" not in stored
    # Missing configuration is not an adapter failure and must not advance
    # or open the adapter-health circuit breaker.
    assert policy["consecutive_failures"] == 0
    assert policy["circuit_open_until"] is None
    assert leaked == []


def test_genuine_adapter_failure_still_increments_circuit_breaker(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)

    class FailingAdapter:
        async def execute(self, envelope: dict[str, Any], timeout_seconds: Any = None) -> dict[str, Any]:
            raise RuntimeError("simulated adapter failure")

    monkeypatch.setattr(
        rem_module, "adapter_for", lambda action, settings=None: FailingAdapter()
    )

    async def scenario() -> tuple[dict[str, Any], list[asyncio.Task]]:
        result = await rem_module._run_with_settings(eid, _settings(), "worker-a")
        return result, _remaining_tasks()

    result, leaked = asyncio.run(scenario())
    stored = db.get_collection("remediation_executions").documents[0]
    policy = db.get_collection("remediation_policies").documents[0]

    assert leaked == []
    assert result["state"] == "FAILED"
    assert stored["state"] == "FAILED"
    assert stored["failure_category"] == "adapter_error"
    assert stored["lease_expires_at"] is None
    assert policy["consecutive_failures"] == 1
    assert policy["circuit_open_until"] is None


# ------------------------------------------------ F-3 child-task settlement


def test_settle_protected_multiple_cancellations_still_returns_protected_result():
    async def scenario() -> tuple[bool, tuple[bool, Any, Any], int, list[asyncio.Task]]:
        started = asyncio.Event()
        release = asyncio.Event()
        finished = {"n": 0}

        async def protected() -> str:
            started.set()
            await release.wait()
            finished["n"] += 1
            return "confirmed"

        async def caller() -> tuple[bool, Any, Any]:
            return await rem_module._settle_protected(protected())

        task = asyncio.create_task(caller())
        await asyncio.wait_for(started.wait(), timeout=1)
        for _ in range(3):
            task.cancel()
            await asyncio.sleep(0)
        pending_while_blocked = not task.done()
        release.set()
        result = await task
        return pending_while_blocked, result, finished["n"], _remaining_tasks()

    pending, result, finished, leaked = asyncio.run(scenario())

    assert pending is True
    assert result == (True, "confirmed", None)
    assert finished == 1
    assert leaked == []


def test_settle_protected_retrieves_exception_after_caller_cancellation():
    error_obj = RuntimeError("protected failure")

    async def scenario() -> tuple[bool, tuple[bool, Any, Any], list[asyncio.Task]]:
        started = asyncio.Event()
        release = asyncio.Event()

        async def protected() -> Any:
            started.set()
            await release.wait()
            raise error_obj

        async def caller() -> tuple[bool, Any, Any]:
            return await rem_module._settle_protected(protected())

        task = asyncio.create_task(caller())
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        await asyncio.sleep(0)
        pending_while_blocked = not task.done()
        release.set()
        result = await task
        return pending_while_blocked, result, _remaining_tasks()

    pending, result, leaked = asyncio.run(scenario())
    cancelled, value, error = result

    assert pending is True
    assert cancelled is True
    assert value is None
    assert error is error_obj
    assert leaked == []


def test_settle_protected_reports_protected_task_cancellation():
    async def scenario() -> tuple[Any, ...]:
        async def sleeper() -> None:
            await asyncio.sleep(10)

        inner = asyncio.create_task(sleeper())
        await asyncio.sleep(0)
        inner.cancel()
        caller_cancelled, result, error = await rem_module._settle_task(inner)

        async def self_cancelling() -> Any:
            raise asyncio.CancelledError()

        cancelled, self_result, self_error = await rem_module._settle_protected(self_cancelling())
        return (
            caller_cancelled,
            result,
            error,
            inner.cancelled(),
            cancelled,
            self_result,
            self_error,
            _remaining_tasks(),
        )

    (
        caller_cancelled,
        result,
        error,
        inner_cancelled,
        cancelled,
        self_result,
        self_error,
        leaked,
    ) = asyncio.run(scenario())

    assert caller_cancelled is False
    assert result is None
    assert isinstance(error, asyncio.CancelledError)
    assert inner_cancelled is True
    assert cancelled is False
    assert self_result is None
    assert isinstance(self_error, asyncio.CancelledError)
    assert leaked == []


def test_stop_task_settles_child_despite_repeated_cancellation():
    async def scenario() -> tuple[bool, bool, bool, bool, list[asyncio.Task]]:
        cleanup_started = asyncio.Event()
        cleanup_release = asyncio.Event()
        observed = {"cleaned": False}

        async def child() -> None:
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                cleanup_started.set()
                await cleanup_release.wait()
                observed["cleaned"] = True
                raise

        child_task = asyncio.create_task(child())
        await asyncio.sleep(0)

        async def caller() -> bool:
            return await rem_module._stop_task(child_task)

        outer = asyncio.create_task(caller())
        await asyncio.wait_for(cleanup_started.wait(), timeout=1)
        for _ in range(3):
            outer.cancel()
            await asyncio.sleep(0)
        pending_while_cleanup_blocked = not outer.done() and not child_task.done()
        cleanup_release.set()
        caller_cancelled = await outer
        return (
            pending_while_cleanup_blocked,
            caller_cancelled,
            child_task.done(),
            observed["cleaned"],
            _remaining_tasks(),
        )

    pending, caller_cancelled, child_done, cleaned, leaked = asyncio.run(scenario())

    assert pending is True
    assert caller_cancelled is True
    assert child_done is True
    assert cleaned is True
    assert leaked == []


def test_wait_for_adapter_or_lease_loss_settles_children_under_repeated_cancellation():
    async def scenario() -> tuple[bool, str, bool, list[asyncio.Task]]:
        adapter_started = asyncio.Event()
        cleanup_started = asyncio.Event()
        cleanup_release = asyncio.Event()
        observed = {"adapter_cleaned": False}

        async def adapter() -> dict[str, Any]:
            adapter_started.set()
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                cleanup_started.set()
                await cleanup_release.wait()
                observed["adapter_cleaned"] = True
                raise
            return {"summary": "unreachable"}

        async def caller() -> str:
            try:
                await rem_module._wait_for_adapter_or_lease_loss(adapter(), asyncio.Event())
            except asyncio.CancelledError:
                return "cancelled"
            return "completed"

        outer = asyncio.create_task(caller())
        await asyncio.wait_for(adapter_started.wait(), timeout=1)
        outer.cancel()
        await asyncio.wait_for(cleanup_started.wait(), timeout=1)
        for _ in range(3):
            outer.cancel()
            await asyncio.sleep(0)
        pending_while_cleanup_blocked = not outer.done()
        cleanup_release.set()
        outcome = await outer
        return pending_while_cleanup_blocked, outcome, observed["adapter_cleaned"], _remaining_tasks()

    pending, outcome, adapter_cleaned, leaked = asyncio.run(scenario())

    assert pending is True
    assert outcome == "cancelled"
    assert adapter_cleaned is True
    assert leaked == []


def test_repeated_cancellation_during_terminal_completion_settles_fenced_write_once(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    monkeypatch.setattr(rem_module, "LEASE_TTL_SECONDS", 1.0)
    monkeypatch.setattr(rem_module, "LEASE_HEARTBEAT_SECONDS", 1.0)
    monkeypatch.setattr(rem_module, "LEASE_MAX_SECONDS", 10)
    eid, _uid, _mid = _seed(db, timeout=5)

    class FastAdapter:
        async def execute(self, envelope: dict[str, Any], timeout_seconds: Any = None) -> dict[str, Any]:
            return {"summary": "fast adapter completed"}

    monkeypatch.setattr(
        rem_module, "adapter_for", lambda action, settings=None: FastAdapter()
    )
    coll = db.get_collection("remediation_executions")
    original_find_one_and_update = coll.find_one_and_update

    async def scenario() -> tuple[bool, int, list[asyncio.Task]]:
        entered = asyncio.Event()
        release = asyncio.Event()
        terminal_writes = {"n": 0}

        async def gated_find_one_and_update(
            query: dict[str, Any], update: dict[str, Any], *args: Any, **kwargs: Any
        ) -> Any:
            is_terminal = (
                query.get("state") == "RUNNING"
                and "state" in (update.get("$set") or {})
            )
            if is_terminal and not entered.is_set():
                terminal_writes["n"] += 1
                entered.set()
                await release.wait()
            return await original_find_one_and_update(query, update, *args, **kwargs)

        coll.find_one_and_update = gated_find_one_and_update
        try:
            task = asyncio.create_task(
                rem_module._run_with_settings(eid, _settings(), "worker-a")
            )
            await asyncio.wait_for(entered.wait(), timeout=1)
            for _ in range(3):
                task.cancel()
                await asyncio.sleep(0)
            pending_while_blocked = not task.done()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            return pending_while_blocked, terminal_writes["n"], _remaining_tasks()
        finally:
            coll.find_one_and_update = original_find_one_and_update

    pending, writes, leaked = asyncio.run(scenario())
    stored = db.get_collection("remediation_executions").documents[0]
    policy = db.get_collection("remediation_policies").documents[0]

    assert pending is True
    assert writes == 1
    assert stored["state"] == "VERIFICATION_PENDING"
    assert stored["execution_result"] == "succeeded"
    assert stored["lease_expires_at"] is None
    assert stored["completed_at"] is not None
    assert stored["fencing_token"] == 1
    assert policy["consecutive_failures"] == 0
    assert leaked == []


# --------------------------------------------------------------- AUD-003


def _patch_acquire_then_delete(monkeypatch: pytest.MonkeyPatch, db: FakeDatabase) -> None:
    """Tombstone the execution immediately after a successful lease acquire."""
    original_acquire = rem_module.acquire_lease

    async def acquire_then_delete(execution_id: Any, worker_id: str, **kwargs: Any) -> Any:
        token = await original_acquire(execution_id, worker_id, **kwargs)
        if token is not None:
            db.get_collection("remediation_executions").documents[0][
                "account_deleted_at"
            ] = datetime.now(timezone.utc)
        return token

    monkeypatch.setattr(rem_module, "acquire_lease", acquire_then_delete)


def _forbid_adapter(monkeypatch: pytest.MonkeyPatch, observed: dict[str, Any]) -> None:
    def adapter_for(action: str, settings: Any = None) -> Any:
        observed["adapter_calls"] += 1
        raise AssertionError("adapter must not be resolved for an account-deleted execution")

    monkeypatch.setattr(rem_module, "adapter_for", adapter_for)


def test_aud003_basic_account_deletion_settles_cancelled_without_envelope(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)
    observed = {"adapter_calls": 0}
    _forbid_adapter(monkeypatch, observed)
    _patch_acquire_then_delete(monkeypatch, db)
    coll = db.get_collection("remediation_executions")
    original_update_one = coll.update_one

    async def forbid_envelope_update(query: dict[str, Any], update: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        if "envelope" in (update.get("$set") or {}):
            raise AssertionError("envelope must not be persisted for a deleted account")
        return await original_update_one(query, update, *args, **kwargs)

    coll.update_one = forbid_envelope_update

    async def scenario() -> tuple[ApiError, list[asyncio.Task]]:
        with pytest.raises(ApiError) as excinfo:
            await rem_module._run_with_settings(eid, _settings(), "worker-a")
        return excinfo.value, _remaining_tasks()

    try:
        error, leaked = asyncio.run(scenario())
    finally:
        coll.update_one = original_update_one

    stored = db.get_collection("remediation_executions").documents[0]
    policy = db.get_collection("remediation_policies").documents[0]

    assert error.status_code == 409 and error.code == "account_deleted"
    assert observed["adapter_calls"] == 0
    assert "envelope" not in stored and "signature" not in stored
    assert stored["state"] == "CANCELLED"
    assert stored["execution_result"] == "cancelled"
    assert stored["failure_category"] == "account_deleted"
    assert stored["lease_expires_at"] is None
    assert stored["completed_at"] is not None
    assert stored["fencing_token"] == 1
    assert stored["lease_owner"] == "worker-a"
    assert policy["consecutive_failures"] == 0
    assert policy["circuit_open_until"] is None
    assert leaked == []


def test_aud003_deletion_race_after_lease_before_post_lease_read(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)
    observed = {"adapter_calls": 0}
    _forbid_adapter(monkeypatch, observed)
    coll = db.get_collection("remediation_executions")
    original_find_one = coll.find_one

    async def scenario() -> tuple[ApiError, list[asyncio.Task]]:
        entered = asyncio.Event()
        release = asyncio.Event()
        calls = {"n": 0}

        async def gated_post_lease_find(query: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
            calls["n"] += 1
            if calls["n"] == 2:
                entered.set()
                await release.wait()
            return await original_find_one(query, *args, **kwargs)

        coll.find_one = gated_post_lease_find
        try:
            task = asyncio.create_task(
                rem_module._run_with_settings(eid, _settings(), "worker-a")
            )
            await asyncio.wait_for(entered.wait(), timeout=1)
            # Lease is held (RUNNING) when the tombstone lands before the
            # post-lease execution read returns.
            coll.documents[0]["account_deleted_at"] = datetime.now(timezone.utc)
            release.set()
            with pytest.raises(ApiError) as excinfo:
                await task
            return excinfo.value, _remaining_tasks()
        finally:
            coll.find_one = original_find_one

    error, leaked = asyncio.run(scenario())
    stored = db.get_collection("remediation_executions").documents[0]

    assert error.status_code == 409 and error.code == "account_deleted"
    assert observed["adapter_calls"] == 0
    assert stored["state"] == "CANCELLED"
    assert stored["failure_category"] == "account_deleted"
    assert stored["lease_expires_at"] is None
    assert stored["completed_at"] is not None
    assert leaked == []


def test_aud003_repeated_invocation_does_not_reprocess_cancelled_execution(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)
    observed = {"adapter_calls": 0}
    _forbid_adapter(monkeypatch, observed)
    _patch_acquire_then_delete(monkeypatch, db)

    async def scenario() -> tuple[ApiError, ApiError, ApiError]:
        with pytest.raises(ApiError) as first:
            await rem_module._run_with_settings(eid, _settings(), "worker-a")
        completed_at = db.get_collection("remediation_executions").documents[0]["completed_at"]
        with pytest.raises(ApiError) as repeat_a:
            await rem_module._run_with_settings(eid, _settings(), "worker-a")
        with pytest.raises(ApiError) as repeat_b:
            await rem_module._run_with_settings(eid, _settings(), "worker-b")
        assert db.get_collection("remediation_executions").documents[0]["completed_at"] == completed_at
        return first.value, repeat_a.value, repeat_b.value

    first, repeat_a, repeat_b = asyncio.run(scenario())
    stored = db.get_collection("remediation_executions").documents[0]

    assert first.code == "account_deleted"
    assert repeat_a.status_code == 409 and repeat_a.code == "lease_unavailable"
    assert repeat_b.status_code == 409 and repeat_b.code == "lease_unavailable"
    assert observed["adapter_calls"] == 0
    assert stored["state"] == "CANCELLED"
    assert stored["failure_category"] == "account_deleted"
    assert stored["fencing_token"] == 1
    assert stored["lease_owner"] == "worker-a"
    assert stored["completed_at"] is not None


def test_aud003_stale_cleanup_cannot_overwrite_newer_owner(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)
    observed = {"adapter_calls": 0}
    _forbid_adapter(monkeypatch, observed)
    now = datetime.now(timezone.utc)
    stored = db.get_collection("remediation_executions").documents[0]
    stored.update({
        "state": "RUNNING", "fencing_token": 2, "lease_owner": "worker-b",
        "lease_expires_at": now + timedelta(seconds=60),
        "lease_acquired_at": now, "heartbeat_at": now,
        "account_deleted_at": now,
    })

    async def stale_acquire(execution_id: Any, worker_id: str, **kwargs: Any) -> int:
        # Simulate a stale worker holding token 1 after ownership moved to 2.
        return 1

    monkeypatch.setattr(rem_module, "acquire_lease", stale_acquire)

    async def scenario() -> tuple[ApiError, list[asyncio.Task]]:
        with pytest.raises(ApiError) as excinfo:
            await rem_module._run_with_settings(eid, _settings(), "worker-a")
        return excinfo.value, _remaining_tasks()

    error, leaked = asyncio.run(scenario())
    final = db.get_collection("remediation_executions").documents[0]
    policy = db.get_collection("remediation_policies").documents[0]

    assert error.status_code == 409 and error.code == "account_deleted"
    assert observed["adapter_calls"] == 0
    assert final["state"] == "RUNNING"
    assert final["fencing_token"] == 2
    assert final["lease_owner"] == "worker-b"
    assert final["lease_expires_at"] == now + timedelta(seconds=60)
    assert final["completed_at"] is None
    assert policy["consecutive_failures"] == 0
    assert leaked == []


def test_aud003_expired_lease_cannot_force_terminal_update(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)
    observed = {"adapter_calls": 0}
    _forbid_adapter(monkeypatch, observed)
    _patch_acquire_then_delete(monkeypatch, db)
    tombstoned_acquire = rem_module.acquire_lease

    async def acquire_then_expire(execution_id: Any, worker_id: str, **kwargs: Any) -> Any:
        token = await tombstoned_acquire(execution_id, worker_id, **kwargs)
        if token is not None:
            db.get_collection("remediation_executions").documents[0][
                "lease_expires_at"
            ] = datetime.now(timezone.utc) - timedelta(seconds=1)
        return token

    monkeypatch.setattr(rem_module, "acquire_lease", acquire_then_expire)

    async def scenario() -> tuple[ApiError, list[asyncio.Task]]:
        with pytest.raises(ApiError) as excinfo:
            await rem_module._run_with_settings(eid, _settings(), "worker-a")
        return excinfo.value, _remaining_tasks()

    error, leaked = asyncio.run(scenario())
    final = db.get_collection("remediation_executions").documents[0]

    assert error.status_code == 409 and error.code == "account_deleted"
    assert observed["adapter_calls"] == 0
    assert final["state"] == "RUNNING"
    assert final["fencing_token"] == 1
    assert final["lease_owner"] == "worker-a"
    assert final["lease_expires_at"] < datetime.now(timezone.utc)
    assert final["completed_at"] is None
    assert leaked == []


def test_aud003_database_read_failure_not_misclassified_as_account_deleted(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)
    observed = {"adapter_calls": 0}
    _forbid_adapter(monkeypatch, observed)
    coll = db.get_collection("remediation_executions")
    original_find_one = coll.find_one
    calls = {"n": 0}

    async def failing_post_lease_read(query: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 2:
            raise PyMongoError("simulated account-state read failure")
        return await original_find_one(query, *args, **kwargs)

    coll.find_one = failing_post_lease_read

    async def scenario() -> tuple[ApiError, list[asyncio.Task]]:
        with pytest.raises(ApiError) as excinfo:
            await rem_module._run_with_settings(eid, _settings(), "worker-a")
        return excinfo.value, _remaining_tasks()

    try:
        error, leaked = asyncio.run(scenario())
    finally:
        coll.find_one = original_find_one

    stored = db.get_collection("remediation_executions").documents[0]
    policy = db.get_collection("remediation_policies").documents[0]

    assert error.status_code == 503 and error.code == "database_unavailable"
    assert observed["adapter_calls"] == 0
    assert stored["state"] == "FAILED"
    assert stored["failure_category"] == "database_unavailable"
    assert stored["lease_expires_at"] is None
    assert stored["completed_at"] is not None
    assert policy["consecutive_failures"] == 0
    assert leaked == []


def test_aud003_cleanup_write_failure_preserves_original_error_and_fail_closed_lease(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)
    observed = {"adapter_calls": 0}
    _forbid_adapter(monkeypatch, observed)
    _patch_acquire_then_delete(monkeypatch, db)
    coll = db.get_collection("remediation_executions")
    original_find_one_and_update = coll.find_one_and_update
    writes = {"n": 0}

    async def failing_cleanup(query: dict[str, Any], update: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        if query.get("state") == "RUNNING" and "state" in (update.get("$set") or {}):
            writes["n"] += 1
            raise PyMongoError("simulated account-deletion cleanup failure")
        return await original_find_one_and_update(query, update, *args, **kwargs)

    coll.find_one_and_update = failing_cleanup

    async def scenario() -> tuple[ApiError, list[asyncio.Task]]:
        with pytest.raises(ApiError) as excinfo:
            await rem_module._run_with_settings(eid, _settings(), "worker-a")
        return excinfo.value, _remaining_tasks()

    try:
        error, leaked = asyncio.run(scenario())
    finally:
        coll.find_one_and_update = original_find_one_and_update

    stored = db.get_collection("remediation_executions").documents[0]

    assert error.status_code == 409 and error.code == "account_deleted"
    assert writes["n"] == 1
    assert observed["adapter_calls"] == 0
    assert stored["state"] == "RUNNING"
    assert stored["lease_expires_at"] is not None
    assert stored["completed_at"] is None
    assert stored["fencing_token"] == 1
    assert stored["lease_owner"] == "worker-a"
    assert leaked == []


def test_aud003_cancellation_during_cleanup_settles_and_propagates(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)
    observed = {"adapter_calls": 0}
    _forbid_adapter(monkeypatch, observed)
    _patch_acquire_then_delete(monkeypatch, db)
    coll = db.get_collection("remediation_executions")
    original_find_one_and_update = coll.find_one_and_update

    async def scenario() -> tuple[bool, int, asyncio.CancelledError, list[asyncio.Task]]:
        entered = asyncio.Event()
        release = asyncio.Event()
        writes = {"n": 0}

        async def gated_cleanup(query: dict[str, Any], update: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
            if query.get("state") == "RUNNING" and "state" in (update.get("$set") or {}):
                writes["n"] += 1
                entered.set()
                await release.wait()
            return await original_find_one_and_update(query, update, *args, **kwargs)

        coll.find_one_and_update = gated_cleanup
        try:
            task = asyncio.create_task(
                rem_module._run_with_settings(eid, _settings(), "worker-a")
            )
            await asyncio.wait_for(entered.wait(), timeout=1)
            for _ in range(3):
                task.cancel()
                await asyncio.sleep(0)
            pending_while_blocked = not task.done()
            release.set()
            with pytest.raises(asyncio.CancelledError) as excinfo:
                await task
            return pending_while_blocked, writes["n"], excinfo.value, _remaining_tasks()
        finally:
            coll.find_one_and_update = original_find_one_and_update

    pending, writes, error, leaked = asyncio.run(scenario())
    stored = db.get_collection("remediation_executions").documents[0]

    assert pending is True
    assert writes == 1
    assert isinstance(error.__cause__, ApiError)
    assert error.__cause__.code == "account_deleted"
    assert observed["adapter_calls"] == 0
    assert stored["state"] == "CANCELLED"
    assert stored["failure_category"] == "account_deleted"
    assert stored["lease_expires_at"] is None
    assert stored["completed_at"] is not None
    assert leaked == []


def test_aud003_cancellation_before_adapter_dispatch_cleans_up_without_tasks(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)
    observed = {"adapter_calls": 0}
    _forbid_adapter(monkeypatch, observed)
    coll = db.get_collection("remediation_executions")
    original_find_one = coll.find_one
    calls = {"n": 0}

    async def scenario() -> list[asyncio.Task]:
        entered = asyncio.Event()

        async def gated_post_lease_read(query: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
            calls["n"] += 1
            if calls["n"] == 2:
                entered.set()
                await asyncio.Event().wait()
            return await original_find_one(query, *args, **kwargs)

        coll.find_one = gated_post_lease_read
        try:
            task = asyncio.create_task(
                rem_module._run_with_settings(eid, _settings(), "worker-a")
            )
            await asyncio.wait_for(entered.wait(), timeout=1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            return _remaining_tasks()
        finally:
            coll.find_one = original_find_one

    leaked = asyncio.run(scenario())
    stored = db.get_collection("remediation_executions").documents[0]

    assert observed["adapter_calls"] == 0
    assert "envelope" not in stored
    assert stored["state"] == "CANCELLED"
    assert stored["failure_category"] == "execution_cancelled"
    assert stored["lease_expires_at"] is None
    assert stored["completed_at"] is not None
    assert leaked == []


def test_aud003_account_deletion_does_not_increment_circuit_breaker(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)
    observed = {"adapter_calls": 0}
    _forbid_adapter(monkeypatch, observed)

    template = dict(db.get_collection("remediation_executions").documents[0])
    for _ in range(2):
        extra = dict(template)
        extra["_id"] = ObjectId()
        extra["nonce"] = str(extra["_id"])
        extra["idempotency_key"] = str(extra["_id"])
        extra["account_deleted_at"] = None
        db.get_collection("remediation_executions").documents.append(extra)

    original_acquire = rem_module.acquire_lease

    async def acquire_then_delete(execution_id: Any, worker_id: str, **kwargs: Any) -> Any:
        token = await original_acquire(execution_id, worker_id, **kwargs)
        if token is not None:
            for doc in db.get_collection("remediation_executions").documents:
                if doc["_id"] == execution_id:
                    doc["account_deleted_at"] = datetime.now(timezone.utc)
        return token

    monkeypatch.setattr(rem_module, "acquire_lease", acquire_then_delete)

    async def scenario() -> None:
        for doc in list(db.get_collection("remediation_executions").documents):
            with pytest.raises(ApiError) as excinfo:
                await rem_module._run_with_settings(doc["_id"], _settings(), "worker-a")
            assert excinfo.value.code == "account_deleted"

    asyncio.run(scenario())
    stored_docs = db.get_collection("remediation_executions").documents
    policy = db.get_collection("remediation_policies").documents[0]

    assert len(stored_docs) == 3
    assert all(d["state"] == "CANCELLED" and d["failure_category"] == "account_deleted" for d in stored_docs)
    assert observed["adapter_calls"] == 0
    assert policy["consecutive_failures"] == 0
    assert policy["circuit_open_until"] is None


def test_aud003_policy_disappearance_after_lease_settles_cancelled(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)
    observed = {"adapter_calls": 0}
    _forbid_adapter(monkeypatch, observed)
    coll = db.get_collection("remediation_executions")
    original_find_one = coll.find_one
    calls = {"n": 0}

    async def delete_policy_after_lease(query: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 2:
            db.get_collection("remediation_policies").documents.clear()
        return await original_find_one(query, *args, **kwargs)

    coll.find_one = delete_policy_after_lease

    async def scenario() -> tuple[dict[str, Any], list[asyncio.Task]]:
        result = await rem_module._run_with_settings(eid, _settings(), "worker-a")
        return result, _remaining_tasks()

    try:
        result, leaked = asyncio.run(scenario())
    finally:
        coll.find_one = original_find_one

    stored = db.get_collection("remediation_executions").documents[0]

    assert result["state"] == "CANCELLED"
    assert observed["adapter_calls"] == 0
    assert "envelope" not in stored
    assert stored["state"] == "CANCELLED"
    assert stored["failure_category"] == "policy_or_account_unavailable"
    assert stored["lease_expires_at"] is None
    assert stored["completed_at"] is not None
    assert leaked == []


def test_aud003_normal_non_deleted_execution_still_succeeds(monkeypatch):
    db = FakeDatabase()
    _patch_db(monkeypatch, db)
    eid, _uid, _mid = _seed(db, timeout=5)
    db.get_collection("remediation_executions").documents[0]["dry_run"] = True
    observed = {"adapter_calls": 0}
    _forbid_adapter(monkeypatch, observed)

    async def scenario() -> tuple[dict[str, Any], list[asyncio.Task]]:
        result = await rem_module._run_with_settings(eid, _settings(), "worker-a")
        return result, _remaining_tasks()

    result, leaked = asyncio.run(scenario())
    stored = db.get_collection("remediation_executions").documents[0]
    policy = db.get_collection("remediation_policies").documents[0]

    assert result["state"] == "SUCCEEDED"
    assert stored["state"] == "SUCCEEDED"
    assert stored["execution_result"] == "succeeded_dry_run"
    assert stored["lease_expires_at"] is None
    assert stored["completed_at"] is not None
    assert observed["adapter_calls"] == 0
    assert policy["consecutive_failures"] == 0
    assert leaked == []
