"""Prompt 17 account-management tests: profile, password change,
verified email change, and transactional account deletion.

Uses the shared in-memory FakeDatabase with a snapshot/restore
transaction runner, so rollback semantics are exercised against the
real handler code. Password hashing and JWTs use the real
implementations.
"""

from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Iterator, Optional

import pytest
from bson import ObjectId
from fastapi.testclient import TestClient
from pymongo.errors import DuplicateKeyError, PyMongoError

import backend.account as account_module
import backend.auth as auth_module
import backend.remediation as remediation_module
import backend.security as security_module
from backend.account import BLOCKING_REMEDIATION_STATES, TOMBSTONE_USER_ID
from backend.auth import AuthenticatedUser
from backend.config import Settings
from backend.errors import ApiError
from backend.main import create_app
from backend.rate_limit import AUTH_RATE_LIMIT, rule_for_path
from backend.security import create_access_token, hash_password, verify_password
from fake_db import FakeDatabase

FAKE_MONGODB_URI = "mongodb://user:fake-test-secret@127.0.0.1:27017"
FAKE_JWT_SECRET = "test-jwt-secret-for-foundation-tests-32"
PASSWORD = "correct horse battery staple"
NEW_PASSWORD = "brand new passphrase 9"


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "app_env": "test",
        "mongodb_uri": FAKE_MONGODB_URI,
        "jwt_secret": FAKE_JWT_SECRET,
        "otp_console_fallback": False,
    }
    values.update(overrides)
    return Settings(**values)


async def _noop_reconcile(_scheduler: Any) -> None:
    return None


async def _noop_register(_scheduler: Any, _settings: Any) -> None:
    return None


class RecordingMailer:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def send_otp_email(self, recipient: str, code: str) -> None:
        self.sent.append((recipient, code))


class FakeSession:
    """Marker session accepted by the faked async collection methods."""


@pytest.fixture(autouse=True)
def clear_token_revocations() -> Iterator[None]:
    security_module._REVOKED_TOKEN_EXPIRIES.clear()
    yield
    security_module._REVOKED_TOKEN_EXPIRIES.clear()


@pytest.fixture
def db() -> FakeDatabase:
    return FakeDatabase()


@pytest.fixture
def mailer() -> RecordingMailer:
    return RecordingMailer()


@pytest.fixture
def client(
    monkeypatch: pytest.MonkeyPatch, db: FakeDatabase, mailer: RecordingMailer
) -> Iterator[TestClient]:
    monkeypatch.setattr(auth_module, "get_collection", lambda name: db.get_collection(name))
    monkeypatch.setattr(account_module, "get_collection", lambda name: db.get_collection(name))

    async def _run_inline(callback: Any) -> Any:
        return await callback(FakeSession())

    monkeypatch.setattr(account_module, "run_in_transaction", _run_inline)
    monkeypatch.setattr(account_module, "get_system_mailer", lambda _settings: mailer)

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


def _user_doc(
    username: str = "alice",
    email: str = "alice@example.com",
    password: str = PASSWORD,
    **overrides: Any,
) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    doc: dict[str, Any] = {
        "_id": ObjectId(),
        "username": username,
        "email": email,
        "password_hash": hash_password(password),
        "role": "user",
        "status_page_public": False,
        "created_at": now,
        "updated_at": now,
    }
    doc.update(overrides)
    return doc


def _seed(db: FakeDatabase, **kwargs: Any) -> dict[str, Any]:
    doc = _user_doc(**kwargs)
    db.get_collection("users").documents.append(doc)
    return doc


def _token(doc: dict[str, Any]) -> str:
    version = doc.get("token_version", 0)
    token, _ = create_access_token(
        user_id=doc["_id"],
        role=doc.get("role", "user"),
        settings=make_settings(),
        token_version=version if type(version) is int else 0,
    )
    return token


def _headers(doc: dict[str, Any]) -> dict[str, str]:
    return {"Authorization": f"Bearer {_token(doc)}"}


def _find(db: FakeDatabase, collection: str, **query: Any) -> list[dict[str, Any]]:
    return [
        d
        for d in db.get_collection(collection).documents
        if all(d.get(k) == v for k, v in query.items())
    ]


def _login(client: TestClient, identifier: str, password: str) -> Any:
    return client.post("/api/auth/login", json={"identifier": identifier, "password": password})


# ---------------------------------------------------------------------------
# Profile editing
# ---------------------------------------------------------------------------


def test_patch_profile_updates_username_and_returns_safe_response(client, db):
    alice = _seed(db)
    resp = client.patch("/api/me", json={"username": "alice_new"}, headers=_headers(alice))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["username"] == "alice_new"
    assert body["email"] == alice["email"]
    assert "password" not in resp.text
    assert "password_hash" not in resp.text
    assert "token_version" not in resp.text
    assert _find(db, "users", _id=alice["_id"])[0]["username"] == "alice_new"


def test_patch_profile_same_username_is_idempotent(client, db):
    alice = _seed(db)
    resp = client.patch("/api/me", json={"username": "alice"}, headers=_headers(alice))
    assert resp.status_code == 200


def test_patch_profile_rejects_forbidden_security_fields(client, db):
    alice = _seed(db)
    for payload in (
        {"username": "alice2", "role": "admin"},
        {"username": "alice2", "password_hash": "x"},
        {"username": "alice2", "token_version": 99},
        {"username": "alice2", "status_page_public": True},
        {"username": "alice2", "id": str(ObjectId())},
    ):
        resp = client.patch("/api/me", json=payload, headers=_headers(alice))
        assert resp.status_code == 422, payload
    stored = _find(db, "users", _id=alice["_id"])[0]
    assert stored["username"] == "alice"
    assert stored["role"] == "user"


def test_patch_profile_rejects_unverified_email_change(client, db):
    alice = _seed(db)
    resp = client.patch(
        "/api/me",
        json={"username": "alice2", "email": "new@example.com"},
        headers=_headers(alice),
    )
    assert resp.status_code == 422
    assert _find(db, "users", _id=alice["_id"])[0]["email"] == "alice@example.com"


def test_patch_profile_duplicate_username_conflict(client, db):
    alice = _seed(db)
    _seed(db, username="bob", email="bob@example.com")
    resp = client.patch("/api/me", json={"username": "bob"}, headers=_headers(alice))
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "username_taken"
    assert _find(db, "users", _id=alice["_id"])[0]["username"] == "alice"


def test_patch_profile_owner_isolation(client, db):
    alice = _seed(db)
    bob = _seed(db, username="bob", email="bob@example.com")
    resp = client.patch("/api/me", json={"username": "alice_renamed"}, headers=_headers(alice))
    assert resp.status_code == 200
    assert _find(db, "users", _id=bob["_id"])[0]["username"] == "bob"


def test_patch_profile_requires_auth(client, db):
    _seed(db)
    assert client.patch("/api/me", json={"username": "alice2"}).status_code == 401


# ---------------------------------------------------------------------------
# Password change
# ---------------------------------------------------------------------------


def test_change_password_success_invalidates_old_token_and_allows_new_login(client, db):
    alice = _seed(db)
    headers = _headers(alice)
    resp = client.post(
        "/api/me/change-password",
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"status": "password_changed"}

    # Every old-version token is rejected, including the caller's.
    assert client.get("/api/me", headers=headers).status_code == 401
    # Old password no longer authenticates; new password does.
    assert _login(client, "alice", PASSWORD).status_code == 401
    login = _login(client, "alice", NEW_PASSWORD)
    assert login.status_code == 200
    assert client.get("/api/me", headers={"Authorization": f"Bearer {login.json()['access_token']}"}).status_code == 200


def test_change_password_wrong_current_rejected_and_session_preserved(client, db):
    alice = _seed(db)
    headers = _headers(alice)
    resp = client.post(
        "/api/me/change-password",
        json={"current_password": "wrong password", "new_password": NEW_PASSWORD},
        headers=headers,
    )
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "invalid_credentials"
    # Password and token version untouched.
    assert client.get("/api/me", headers=headers).status_code == 200
    assert _login(client, "alice", PASSWORD).status_code == 200


def test_change_password_invalid_new_password(client, db):
    alice = _seed(db)
    headers = _headers(alice)
    short = client.post(
        "/api/me/change-password",
        json={"current_password": PASSWORD, "new_password": "short"},
        headers=headers,
    )
    assert short.status_code == 422
    same = client.post(
        "/api/me/change-password",
        json={"current_password": PASSWORD, "new_password": PASSWORD},
        headers=headers,
    )
    assert same.status_code == 422
    assert same.json()["error"]["code"] == "password_unchanged"
    assert _login(client, "alice", PASSWORD).status_code == 200


def test_change_password_other_session_same_version_also_invalidated(client, db):
    alice = _seed(db)
    first = _headers(alice)
    # Second concurrent session: same version, distinct token string via
    # a fresh login before the change.
    login = _login(client, "alice", PASSWORD)
    second = {"Authorization": f"Bearer {login.json()['access_token']}"}
    resp = client.post(
        "/api/me/change-password",
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        headers=first,
    )
    assert resp.status_code == 200
    assert client.get("/api/me", headers=second).status_code == 401


def test_change_password_rate_limited_under_auth_bucket(client, db):
    alice = _seed(db)
    scope, rule = rule_for_path("/api/me/change-password")
    assert scope == "auth"
    assert rule is AUTH_RATE_LIMIT
    headers = _headers(alice)
    statuses = [
        client.post(
            "/api/me/change-password",
            json={"current_password": "wrong password", "new_password": NEW_PASSWORD},
            headers=headers,
        ).status_code
        for _ in range(AUTH_RATE_LIMIT.limit + 1)
    ]
    assert statuses[-1] == 429
    assert all(s == 401 for s in statuses[:-1])


def test_account_sensitive_paths_use_auth_rate_limit():
    for path in (
        "/api/me/change-password",
        "/api/me/delete",
        "/api/me/email-change/start",
        "/api/me/email-change/verify",
    ):
        scope, rule = rule_for_path(path)
        assert scope == "auth", path
        assert rule is AUTH_RATE_LIMIT, path


def test_change_password_concurrent_winner_is_not_overwritten_or_extra_revoked(
    client, db, monkeypatch
):
    alice = _seed(db)
    headers = _headers(alice)
    winner_password = "winner changed this password"
    real_hash = account_module.hash_password

    def racing_hash(password):
        encoded = real_hash(password)
        # Another request commits between our verification and our
        # compare-and-set update.
        stored = db.get_collection("users").documents[0]
        stored["password_hash"] = hash_password(winner_password)
        stored["token_version"] = 1
        return encoded

    monkeypatch.setattr(account_module, "hash_password", racing_hash)
    resp = client.post(
        "/api/me/change-password",
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        headers=headers,
    )
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "password_changed_concurrently"
    stored = _find(db, "users", _id=alice["_id"])[0]
    assert verify_password(winner_password, stored["password_hash"])
    assert stored["token_version"] == 1
    # The losing request must not add a revocation or rotate anything.
    assert security_module._REVOKED_TOKEN_EXPIRIES == {}


# ---------------------------------------------------------------------------
# Verified email change
# ---------------------------------------------------------------------------


def test_email_change_happy_path(client, db, mailer):
    alice = _seed(db)
    headers = _headers(alice)
    start = client.post(
        "/api/me/email-change/start", json={"new_email": "New@Example.com", "password": PASSWORD}, headers=headers
    )
    assert start.status_code == 200, start.text
    assert start.json() == {"status": "accepted"}
    assert "code" not in start.json()
    # Verified email untouched until verification succeeds.
    assert _find(db, "users", _id=alice["_id"])[0]["email"] == "alice@example.com"
    assert len(mailer.sent) == 1
    recipient, code = mailer.sent[0]
    assert recipient == "new@example.com"

    wrong = "000000" if code != "000000" else "111111"
    bad = client.post("/api/me/email-change/verify", json={"code": wrong}, headers=headers)
    assert bad.status_code == 401
    assert _find(db, "users", _id=alice["_id"])[0]["email"] == "alice@example.com"

    ok = client.post("/api/me/email-change/verify", json={"code": code}, headers=headers)
    assert ok.status_code == 200, ok.text
    assert _find(db, "users", _id=alice["_id"])[0]["email"] == "new@example.com"
    # Pending request consumed; all old sessions invalidated.
    assert _find(db, "email_change_requests", user_id=alice["_id"]) == []
    assert client.get("/api/me", headers=headers).status_code == 401
    assert _login(client, "alice@example.com", PASSWORD).status_code == 401
    assert _login(client, "new@example.com", PASSWORD).status_code == 200


def test_email_change_duplicate_and_unchanged_rejected(client, db):
    alice = _seed(db)
    _seed(db, username="bob", email="bob@example.com")
    headers = _headers(alice)
    taken = client.post(
        "/api/me/email-change/start", json={"new_email": "bob@example.com", "password": PASSWORD}, headers=headers
    )
    assert taken.status_code == 409
    assert taken.json()["error"]["code"] == "email_in_use"
    same = client.post(
        "/api/me/email-change/start", json={"new_email": "ALICE@example.com", "password": PASSWORD}, headers=headers
    )
    assert same.status_code == 422


def test_email_change_verify_without_start_rejected(client, db):
    alice = _seed(db)
    resp = client.post(
        "/api/me/email-change/verify", json={"code": "123456"}, headers=_headers(alice)
    )
    assert resp.status_code == 401


def test_email_change_code_cannot_verify_another_users_email(client, db):
    alice = _seed(db)
    bob = _seed(db, username="bob", email="bob@example.com")
    code = "654321"
    db.get_collection("email_change_requests").documents.append(
        {
            "_id": ObjectId(),
            "user_id": bob["_id"],
            "new_email": "bob-new@example.com",
            "code_hash": account_module.hash_otp(
                code, account_module._hash_key(make_settings())
            ),
            "attempts": 0,
            "created_at": datetime.now(timezone.utc),
            "last_sent_at": datetime.now(timezone.utc),
            "expires_at": datetime.now(timezone.utc) + timedelta(minutes=5),
        }
    )
    resp = client.post(
        "/api/me/email-change/verify", json={"code": code}, headers=_headers(alice)
    )
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "invalid_code"
    assert _find(db, "users", _id=bob["_id"])[0]["email"] == "bob@example.com"
    assert len(_find(db, "email_change_requests", user_id=bob["_id"])) == 1


def test_email_change_duplicate_race_at_verify_preserves_current_email(client, db, mailer):
    alice = _seed(db)
    headers = _headers(alice)
    start = client.post(
        "/api/me/email-change/start", json={"new_email": "new@example.com", "password": PASSWORD}, headers=headers
    )
    assert start.status_code == 200
    _, code = mailer.sent[0]
    _seed(db, username="bob", email="new@example.com")
    resp = client.post("/api/me/email-change/verify", json={"code": code}, headers=headers)
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "email_in_use"
    assert _find(db, "users", _id=alice["_id"])[0]["email"] == "alice@example.com"
    assert _find(db, "email_change_requests", user_id=alice["_id"]) == []


def test_email_change_expired_code_rejected(client, db, mailer):
    alice = _seed(db)
    headers = _headers(alice)
    client.post("/api/me/email-change/start", json={"new_email": "new@example.com", "password": PASSWORD}, headers=headers)
    _, code = mailer.sent[0]
    pending = _find(db, "email_change_requests", user_id=alice["_id"])[0]
    pending["expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=1)
    resp = client.post("/api/me/email-change/verify", json={"code": code}, headers=headers)
    assert resp.status_code == 401
    assert _find(db, "email_change_requests", user_id=alice["_id"]) == []
    assert _find(db, "users", _id=alice["_id"])[0]["email"] == "alice@example.com"


def test_email_change_attempts_exhausted_after_three_wrong(client, db, mailer):
    alice = _seed(db)
    headers = _headers(alice)
    client.post("/api/me/email-change/start", json={"new_email": "new@example.com", "password": PASSWORD}, headers=headers)
    _, code = mailer.sent[0]
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(3):
        resp = client.post("/api/me/email-change/verify", json={"code": wrong}, headers=headers)
        assert resp.status_code == 401
    # Phase 2: exhausted record retained with attempts saturated and the
    # resend cooldown restarted (deletion allowed immediate reissue).
    retained = _find(db, "email_change_requests", user_id=alice["_id"])
    assert len(retained) == 1
    assert retained[0]["attempts"] == 3
    resp = client.post("/api/me/email-change/verify", json={"code": code}, headers=headers)
    assert resp.status_code == 401
    assert _find(db, "users", _id=alice["_id"])[0]["email"] == "alice@example.com"


def test_email_change_resend_cooldown_sends_once(client, db, mailer):
    alice = _seed(db)
    headers = _headers(alice)
    for _ in range(2):
        resp = client.post(
            "/api/me/email-change/start", json={"new_email": "new@example.com", "password": PASSWORD}, headers=headers
        )
        assert resp.status_code == 200
    assert len(mailer.sent) == 1


def test_email_change_concurrent_start_sends_one_code(monkeypatch, db, mailer):
    alice = _seed(db)
    monkeypatch.setattr(account_module, "get_collection", lambda name: db.get_collection(name))
    monkeypatch.setattr(account_module, "get_system_mailer", lambda _settings: mailer)
    current_user = AuthenticatedUser(
        id=alice["_id"],
        username=alice["username"],
        email=alice["email"],
        role="user",
    )
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(settings=make_settings()))
    )
    real_changes = db.get_collection("email_change_requests")
    both_ready = asyncio.Event()
    entered = 0

    class RacingChanges:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

        async def insert_one(self, document: Any, *args: Any, **kwargs: Any) -> Any:
            nonlocal entered
            entered += 1
            if entered == 2:
                both_ready.set()
            await both_ready.wait()
            # Model the unique (user_id) index that the real collection has.
            if real_changes.documents:
                raise DuplicateKeyError("duplicate pending email change")
            return await real_changes.insert_one(document, *args, **kwargs)

    def racing_get_collection(name: str) -> Any:
        collection = db.get_collection(name)
        return RacingChanges(collection) if name == "email_change_requests" else collection

    monkeypatch.setattr(account_module, "get_collection", racing_get_collection)

    async def exercise() -> list[Any]:
        payload = account_module.StartEmailChangeRequest(new_email="new@example.com", password=PASSWORD)
        return await asyncio.gather(
            account_module.start_email_change(payload, request, current_user),
            account_module.start_email_change(payload, request, current_user),
        )

    results = asyncio.run(exercise())
    assert [r.status for r in results] == ["accepted", "accepted"]
    assert len(real_changes.documents) == 1
    assert len(mailer.sent) == 1


def test_email_change_concurrent_verify_replaces_email_once(monkeypatch, db):
    alice = _seed(db)
    settings = make_settings()
    code = "123456"
    db.get_collection("email_change_requests").documents.append(
        {
            "_id": ObjectId(),
            "user_id": alice["_id"],
            "new_email": "new@example.com",
            "code_hash": account_module.hash_otp(code, account_module._hash_key(settings)),
            "delivery_status": "delivered",
            "attempts": 0,
            "created_at": datetime.now(timezone.utc),
            "last_sent_at": datetime.now(timezone.utc),
            "expires_at": datetime.now(timezone.utc) + timedelta(minutes=5),
        }
    )
    current_user = AuthenticatedUser(
        id=alice["_id"],
        username=alice["username"],
        email=alice["email"],
        role="user",
    )
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(settings=settings))
    )
    monkeypatch.setattr(account_module, "_revoke_presented_token", lambda _request: None)
    real_changes = db.get_collection("email_change_requests")
    both_ready = asyncio.Event()
    entered = 0

    class RacingChanges:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

        async def find_one_and_update(self, *args: Any, **kwargs: Any) -> Any:
            nonlocal entered
            entered += 1
            if entered == 2:
                both_ready.set()
            await both_ready.wait()
            return await real_changes.find_one_and_update(*args, **kwargs)

    def racing_get_collection(name: str) -> Any:
        collection = db.get_collection(name)
        return RacingChanges(collection) if name == "email_change_requests" else collection

    monkeypatch.setattr(account_module, "get_collection", racing_get_collection)

    async def exercise() -> list[Any]:
        payload = account_module.VerifyEmailChangeRequest(code=code)
        return await asyncio.gather(
            account_module.verify_email_change(payload, request, current_user),
            account_module.verify_email_change(payload, request, current_user),
            return_exceptions=True,
        )

    results = asyncio.run(exercise())
    successes = [r for r in results if isinstance(r, account_module.EmailChangeResponse)]
    failures = [r for r in results if isinstance(r, ApiError)]
    assert len(successes) == 1
    assert len(failures) == 1
    assert failures[0].code in {"invalid_code", "email_in_use"}
    stored = _find(db, "users", _id=alice["_id"])[0]
    assert stored["email"] == "new@example.com"
    assert stored["token_version"] == 1
    assert _find(db, "email_change_requests", user_id=alice["_id"]) == []


# ---------------------------------------------------------------------------
# Account deletion
# ---------------------------------------------------------------------------


def _seed_account_data(db: FakeDatabase, alice: dict[str, Any], bob: dict[str, Any]) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    a1, a2 = ObjectId(), ObjectId()
    b1 = ObjectId()
    db.get_collection("monitors").documents += [
        {"_id": a1, "user_id": alice["_id"], "name": "A1", "agent_key_hash": "hash-a1"},
        {"_id": a2, "user_id": alice["_id"], "name": "A2"},
        {"_id": b1, "user_id": bob["_id"], "name": "B1"},
    ]
    db.get_collection("incidents").documents += [
        {"_id": ObjectId(), "user_id": alice["_id"], "monitor_id": a1, "status": "RESOLVED"},
        {"_id": ObjectId(), "user_id": bob["_id"], "monitor_id": b1, "status": "OPEN"},
    ]
    db.get_collection("notifications").documents += [
        {"_id": ObjectId(), "user_id": alice["_id"], "status": "sent"},
        {"_id": ObjectId(), "user_id": bob["_id"], "status": "sent"},
    ]
    for coll in ("ping_logs", "agent_metrics", "monitor_daily_stats"):
        db.get_collection(coll).documents += [
            {"_id": ObjectId(), "monitor_id": a1},
            {"_id": ObjectId(), "monitor_id": b1},
        ]
    db.get_collection("remediation_policies").documents += [
        {"_id": ObjectId(), "user_id": alice["_id"], "monitor_id": a1, "enabled": True},
        {"_id": ObjectId(), "user_id": bob["_id"], "monitor_id": b1, "enabled": True},
    ]
    db.get_collection("remediation_cooldowns").documents += [
        {"_id": ObjectId(), "monitor_id": a1},
        {"_id": ObjectId(), "monitor_id": b1},
    ]
    db.get_collection("remediation_executions").documents += [
        {
            "_id": ObjectId(), "user_id": alice["_id"], "monitor_id": a1,
            "state": "SUCCEEDED", "approved_by": alice["_id"], "envelope": {"sig": "keep-me"},
        },
        {
            "_id": ObjectId(), "user_id": alice["_id"], "monitor_id": a1,
            "state": "VERIFICATION_PENDING", "envelope": {"sig": "keep-me-2"},
        },
        {
            "_id": ObjectId(), "user_id": bob["_id"], "monitor_id": b1,
            "state": "SUCCEEDED", "envelope": {"sig": "bob-keep"},
        },
    ]
    db.get_collection("otp_codes").documents.append({"_id": ObjectId(), "email": alice["email"]})
    db.get_collection("email_change_requests").documents.append(
        {"_id": ObjectId(), "user_id": alice["_id"], "new_email": "x@example.com"}
    )
    return {"a1": a1, "a2": a2, "b1": b1}


def test_delete_account_success_full_owner_cleanup(client, db):
    alice = _seed(db)
    bob = _seed(db, username="bob", email="bob@example.com")
    _seed_account_data(db, alice, bob)
    headers = _headers(alice)

    resp = client.post(
        "/api/me/delete",
        json={"password": PASSWORD, "confirmation": "DELETE"},
        headers=headers,
    )
    assert resp.status_code == 204, resp.text

    assert _find(db, "users", _id=alice["_id"]) == []
    assert _find(db, "monitors", user_id=alice["_id"]) == []
    assert _find(db, "incidents", user_id=alice["_id"]) == []
    assert _find(db, "notifications", user_id=alice["_id"]) == []
    assert _find(db, "remediation_policies", user_id=alice["_id"]) == []
    assert _find(db, "email_change_requests", user_id=alice["_id"]) == []
    assert _find(db, "otp_codes", email=alice["email"]) == []
    monitor_ids = [m["_id"] for m in db.get_collection("monitors").documents]
    for coll in ("ping_logs", "agent_metrics", "monitor_daily_stats"):
        remaining = [d["monitor_id"] for d in db.get_collection(coll).documents]
        assert all(mid in monitor_ids for mid in remaining), coll
    assert all(c["monitor_id"] in monitor_ids for c in db.get_collection("remediation_cooldowns").documents)

    # Audit executions preserved but anonymized; signed payload intact.
    kept = _find(db, "remediation_executions", user_id=TOMBSTONE_USER_ID)
    assert len(kept) == 2
    assert all("approved_by" not in d for d in kept)
    assert {d["envelope"]["sig"] for d in kept} == {"keep-me", "keep-me-2"}

    # Bob's data fully intact.
    assert len(_find(db, "users", _id=bob["_id"])) == 1
    assert len(_find(db, "monitors", user_id=bob["_id"])) == 1
    assert len(_find(db, "remediation_executions", user_id=bob["_id"])) == 1
    assert _find(db, "remediation_executions", user_id=bob["_id"])[0]["envelope"] == {"sig": "bob-keep"}

    # Deleted account cannot authenticate with old token or credentials.
    assert client.get("/api/me", headers=headers).status_code == 401
    assert _login(client, "alice", PASSWORD).status_code == 401


def test_delete_account_post_commit_cleanup_removes_raced_monitor_artifacts(
    client, db, monkeypatch
):
    alice = _seed(db)
    bob = _seed(db, username="bob", email="bob@example.com")
    ids = _seed_account_data(db, alice, bob)

    late_monitor_id = ObjectId()

    async def _transactional(callback: Any) -> Any:
        result = await callback(FakeSession())
        # An already-authorized request lands after the transaction's
        # owner-scoped delete but before commit returns.
        db.get_collection("agent_metrics").documents.append(
            {"_id": ObjectId(), "monitor_id": ids["a1"], "late": True}
        )
        db.get_collection("monitors").documents.append(
            {"_id": late_monitor_id, "user_id": alice["_id"], "agent_key_hash": "late-key"}
        )
        db.get_collection("agent_metrics").documents.append(
            {"_id": ObjectId(), "monitor_id": late_monitor_id, "late": True}
        )
        return result

    monkeypatch.setattr(account_module, "run_in_transaction", _transactional)
    resp = client.post(
        "/api/me/delete",
        json={"password": PASSWORD, "confirmation": "DELETE"},
        headers=_headers(alice),
    )
    assert resp.status_code == 204, resp.text
    assert [
        d for d in db.get_collection("agent_metrics").documents
        if d.get("monitor_id") == ids["a1"]
    ] == []
    assert _find(db, "monitors", _id=late_monitor_id) == []
    assert [
        d for d in db.get_collection("agent_metrics").documents
        if d.get("monitor_id") == late_monitor_id
    ] == []
    # Unrelated owner's telemetry is untouched.
    assert [
        d for d in db.get_collection("agent_metrics").documents
        if d.get("monitor_id") == ids["b1"]
    ]


def test_delete_account_wrong_password_and_confirmation(client, db):
    alice = _seed(db)
    headers = _headers(alice)
    wrong_pw = client.post(
        "/api/me/delete", json={"password": "nope nope nope", "confirmation": "DELETE"}, headers=headers
    )
    assert wrong_pw.status_code == 401
    wrong_conf = client.post(
        "/api/me/delete", json={"password": PASSWORD, "confirmation": "delete"}, headers=headers
    )
    assert wrong_conf.status_code == 422
    assert wrong_conf.json()["error"]["code"] == "confirmation_mismatch"
    assert len(_find(db, "users", _id=alice["_id"])) == 1


def test_delete_account_rejects_client_supplied_user_id(client, db):
    alice = _seed(db)
    bob = _seed(db, username="bob", email="bob@example.com")
    resp = client.post(
        "/api/me/delete",
        json={"password": PASSWORD, "confirmation": "DELETE", "user_id": str(bob["_id"])},
        headers=_headers(alice),
    )
    assert resp.status_code == 422
    assert len(_find(db, "users", _id=bob["_id"])) == 1
    assert len(_find(db, "users", _id=alice["_id"])) == 1


def test_delete_account_blocked_by_active_remediation(client, db):
    alice = _seed(db)
    bob = _seed(db, username="bob", email="bob@example.com")
    ids = _seed_account_data(db, alice, bob)
    db.get_collection("remediation_executions").documents.append(
        {"_id": ObjectId(), "user_id": alice["_id"], "monitor_id": ids["a1"], "state": "RUNNING"}
    )
    resp = client.post(
        "/api/me/delete",
        json={"password": PASSWORD, "confirmation": "DELETE"},
        headers=_headers(alice),
    )
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "remediation_active"
    # Account and data preserved untouched.
    assert len(_find(db, "users", _id=alice["_id"])) == 1
    assert len(_find(db, "monitors", user_id=alice["_id"])) == 2
    assert _login(client, "alice", PASSWORD).status_code == 200


def test_delete_account_blocked_by_pending_approval(client, db):
    alice = _seed(db)
    bob = _seed(db, username="bob", email="bob@example.com")
    ids = _seed_account_data(db, alice, bob)
    db.get_collection("remediation_executions").documents.append(
        {
            "_id": ObjectId(),
            "user_id": alice["_id"],
            "monitor_id": ids["a1"],
            "state": "AWAITING_APPROVAL",
            "lease_expires_at": None,
        }
    )
    resp = client.post(
        "/api/me/delete",
        json={"password": PASSWORD, "confirmation": "DELETE"},
        headers=_headers(alice),
    )
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "remediation_active"
    assert len(_find(db, "users", _id=alice["_id"])) == 1
    assert len(_find(db, "monitors", user_id=alice["_id"])) == 2


def test_delete_account_blocked_by_live_lease_even_in_terminal_state(client, db):
    alice = _seed(db)
    bob = _seed(db, username="bob", email="bob@example.com")
    ids = _seed_account_data(db, alice, bob)
    db.get_collection("remediation_executions").documents.append(
        {
            "_id": ObjectId(),
            "user_id": alice["_id"],
            "monitor_id": ids["a1"],
            "state": "SUCCEEDED",
            "lease_expires_at": datetime.now(timezone.utc) + timedelta(minutes=2),
        }
    )
    resp = client.post(
        "/api/me/delete",
        json={"password": PASSWORD, "confirmation": "DELETE"},
        headers=_headers(alice),
    )
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "remediation_active"


def test_delete_account_allows_terminal_unknown_outcome_and_fences_future_leases(client, db):
    alice = _seed(db)
    bob = _seed(db, username="bob", email="bob@example.com")
    ids = _seed_account_data(db, alice, bob)
    timed_out_id = ObjectId()
    db.get_collection("remediation_executions").documents.append(
        {
            "_id": timed_out_id,
            "user_id": alice["_id"],
            "monitor_id": ids["a1"],
            "state": "TIMED_OUT",
            "execution_result": "timed_out",
            "recovery_result": "unknown",
            "envelope": {"sig": "unknown-outcome-envelope"},
        }
    )
    resp = client.post(
        "/api/me/delete",
        json={"password": PASSWORD, "confirmation": "DELETE"},
        headers=_headers(alice),
    )
    assert resp.status_code == 204, resp.text

    kept = _find(db, "remediation_executions", user_id=TOMBSTONE_USER_ID)
    timed_out = next(d for d in kept if d["_id"] == timed_out_id)
    assert timed_out["state"] == "TIMED_OUT"
    assert timed_out["recovery_result"] == "unknown"
    assert timed_out["envelope"] == {"sig": "unknown-outcome-envelope"}
    assert isinstance(timed_out["account_deleted_at"], datetime)
    assert "approved_by" not in timed_out

    # Agent key hash lived on the deleted monitor document.
    assert _find(db, "monitors", agent_key_hash="hash-a1") == []


def test_remediation_lease_acquisition_refuses_tombstoned_owner(monkeypatch, db):
    execution_id = ObjectId()
    db.get_collection("remediation_executions").documents.append(
        {
            "_id": execution_id,
            "user_id": TOMBSTONE_USER_ID,
            "state": "PENDING",
            "fencing_token": 0,
            "lease_expires_at": None,
            "account_deleted_at": datetime.now(timezone.utc),
        }
    )
    monkeypatch.setattr(
        remediation_module, "get_collection", lambda name: db.get_collection(name)
    )
    assert asyncio.run(remediation_module.acquire_lease(execution_id, "worker")) is None
    assert db.get_collection("remediation_executions").documents[0]["fencing_token"] == 0


def test_delete_account_requires_confirmation_field(client, db):
    alice = _seed(db)
    resp = client.post(
        "/api/me/delete",
        json={"password": PASSWORD},
        headers=_headers(alice),
    )
    assert resp.status_code == 422
    assert len(_find(db, "users", _id=alice["_id"])) == 1


def test_delete_account_rolls_back_when_credentials_change_concurrently(client, db, monkeypatch):
    alice = _seed(db)
    bob = _seed(db, username="bob", email="bob@example.com")
    _seed_account_data(db, alice, bob)
    concurrent_password = "concurrently changed password"

    async def _transactional(callback: Any) -> Any:
        # Simulate a competing session committing a password change after
        # this request verified the old password but before its transaction's
        # final compare-and-set guard.
        stored = _find(db, "users", _id=alice["_id"])[0]
        stored["password_hash"] = hash_password(concurrent_password)
        stored["token_version"] = 1
        snapshot = copy.deepcopy(db.collections)
        try:
            return await callback(FakeSession())
        except Exception:
            db.collections = snapshot
            raise

    monkeypatch.setattr(account_module, "run_in_transaction", _transactional)
    resp = client.post(
        "/api/me/delete",
        json={"password": PASSWORD, "confirmation": "DELETE"},
        headers=_headers(alice),
    )
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "account_changed"
    # Whole transaction rolled back; the concurrent credential remains.
    assert len(_find(db, "users", _id=alice["_id"])) == 1
    assert len(_find(db, "monitors", user_id=alice["_id"])) == 2
    assert _login(client, "alice", concurrent_password).status_code == 200
    assert _login(client, "alice", PASSWORD).status_code == 401


def test_delete_account_repeat_after_success_unauthorized(client, db):
    alice = _seed(db)
    headers = _headers(alice)
    first = client.post(
        "/api/me/delete", json={"password": PASSWORD, "confirmation": "DELETE"}, headers=headers
    )
    assert first.status_code == 204
    second = client.post(
        "/api/me/delete", json={"password": PASSWORD, "confirmation": "DELETE"}, headers=headers
    )
    assert second.status_code == 401


def test_delete_account_reregister_same_identity_gets_fresh_account(client, db):
    alice = _seed(db)
    old_id = alice["_id"]
    resp = client.post(
        "/api/me/delete",
        json={"password": PASSWORD, "confirmation": "DELETE"},
        headers=_headers(alice),
    )
    assert resp.status_code == 204
    again = client.post(
        "/api/auth/register",
        json={"username": "alice", "email": "alice@example.com", "password": PASSWORD},
    )
    assert again.status_code == 201
    assert again.json()["id"] != str(old_id)


def test_delete_account_transaction_rollback_on_failure(client, db, monkeypatch):
    alice = _seed(db)
    bob = _seed(db, username="bob", email="bob@example.com")
    _seed_account_data(db, alice, bob)

    async def _transactional(callback: Any) -> Any:
        snapshot = copy.deepcopy(db.collections)
        try:
            return await callback(FakeSession())
        except Exception:
            db.collections = snapshot
            raise

    monkeypatch.setattr(account_module, "run_in_transaction", _transactional)

    real_collection = db.get_collection

    class _ExplodingMonitors:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

        async def delete_many(self, query: Any, *args: Any, **kwargs: Any) -> Any:
            raise PyMongoError("simulated failure")

    def exploding_get(name: str) -> Any:
        coll = real_collection(name)
        return _ExplodingMonitors(coll) if name == "monitors" else coll

    monkeypatch.setattr(account_module, "get_collection", exploding_get)

    resp = client.post(
        "/api/me/delete",
        json={"password": PASSWORD, "confirmation": "DELETE"},
        headers=_headers(alice),
    )
    assert resp.status_code == 503
    # Rollback: every record is back exactly as seeded.
    assert len(_find(db, "users", _id=alice["_id"])) == 1
    assert len(_find(db, "monitors", user_id=alice["_id"])) == 2
    assert len(_find(db, "incidents", user_id=alice["_id"])) == 1
    assert len(_find(db, "notifications", user_id=alice["_id"])) == 1
    assert len(_find(db, "remediation_policies", user_id=alice["_id"])) == 1
    assert _login(client, "alice", PASSWORD).status_code == 200


# ---------------------------------------------------------------------------
# Phase 1 audit regressions: email-change step-up and delivery gate
# ---------------------------------------------------------------------------


def test_email_change_start_requires_current_password(client, db, mailer):
    alice = _seed(db)
    headers = _headers(alice)

    wrong = client.post(
        "/api/me/email-change/start",
        json={"new_email": "new@example.com", "password": "not the password"},
        headers=headers,
    )
    assert wrong.status_code == 401
    assert wrong.json()["error"]["code"] == "invalid_credentials"

    missing = client.post(
        "/api/me/email-change/start",
        json={"new_email": "new@example.com"},
        headers=headers,
    )
    assert missing.status_code == 422

    # Neither attempt stored a code or sent mail: a stolen bearer token
    # alone must not be able to start identity rebinding.
    assert _find(db, "email_change_requests", user_id=alice["_id"]) == []
    assert mailer.sent == []
    assert _find(db, "users", _id=alice["_id"])[0]["email"] == "alice@example.com"


def test_email_change_pending_code_is_not_verifiable(client, db):
    alice = _seed(db)
    code = "654321"
    db.get_collection("email_change_requests").documents.append(
        {
            "_id": ObjectId(),
            "user_id": alice["_id"],
            "new_email": "new@example.com",
            "code_hash": account_module.hash_otp(
                code, account_module._hash_key(make_settings())
            ),
            "delivery_status": "pending",
            "attempts": 0,
            "created_at": datetime.now(timezone.utc),
            "last_sent_at": datetime.now(timezone.utc),
            "expires_at": datetime.now(timezone.utc) + timedelta(minutes=5),
        }
    )

    resp = client.post(
        "/api/me/email-change/verify", json={"code": code}, headers=_headers(alice)
    )

    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "invalid_code"
    assert _find(db, "users", _id=alice["_id"])[0]["email"] == "alice@example.com"


def test_email_change_failed_delivery_leaves_no_usable_code(client, db, monkeypatch):
    alice = _seed(db)

    class FailingMailer:
        async def send_otp_email(self, recipient: str, code: str) -> None:
            raise account_module.MailDeliveryError("smtp down", code="smtp_error")

    monkeypatch.setattr(account_module, "get_system_mailer", lambda _settings: FailingMailer())

    resp = client.post(
        "/api/me/email-change/start",
        json={"new_email": "new@example.com", "password": PASSWORD},
        headers=_headers(alice),
    )

    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "email_unavailable"
    remaining = _find(db, "email_change_requests", user_id=alice["_id"])
    # The undelivered code is removed (or, failing that, not delivered):
    # in no case may a verifiable credential survive.
    assert all(doc.get("delivery_status") != "delivered" for doc in remaining)
    assert _find(db, "users", _id=alice["_id"])[0]["email"] == "alice@example.com"
