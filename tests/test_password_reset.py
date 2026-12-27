"""Password-reset tests: enumeration resistance, single-use, expiry,
session invalidation, suspended handling, OTP separation, SMTP failure.

Uses the shared in-memory FakeDatabase with real password hashing/JWT.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Iterator, Optional

import pytest
from bson import ObjectId
from fastapi.testclient import TestClient
from pymongo.errors import PyMongoError

import backend.admin as admin_module
import backend.auth as auth_module
import backend.otp as otp_module
import backend.password_reset as reset_module
import backend.security as security_module
from backend.config import Settings
from backend.main import create_app
from backend.security import create_access_token, hash_password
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
    }
    values.update(overrides)
    return Settings(**values)


async def _noop(*_args: Any) -> None:
    return None


class RecordingMailer:
    def __init__(self) -> None:
        self.reset_codes: list[tuple[str, str]] = []
        self.otp_codes: list[tuple[str, str]] = []
        self.fail = False

    async def send_password_reset_email(self, recipient: str, code: str) -> None:
        if self.fail:
            from backend.mailer import MailDeliveryError

            raise MailDeliveryError("smtp down", code="smtp_error")
        self.reset_codes.append((recipient, code))

    async def send_otp_email(self, recipient: str, code: str) -> None:
        if self.fail:
            from backend.mailer import MailDeliveryError

            raise MailDeliveryError("smtp down", code="smtp_error")
        self.otp_codes.append((recipient, code))


@pytest.fixture(autouse=True)
def clear_revocations() -> Iterator[None]:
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
def client(monkeypatch: pytest.MonkeyPatch, db: FakeDatabase, mailer: RecordingMailer) -> Iterator[TestClient]:
    monkeypatch.setattr(auth_module, "get_collection", lambda name: db.get_collection(name))
    monkeypatch.setattr(admin_module, "get_collection", lambda name: db.get_collection(name))
    monkeypatch.setattr(otp_module, "get_collection", lambda name: db.get_collection(name))
    monkeypatch.setattr(reset_module, "get_collection", lambda name: db.get_collection(name))
    monkeypatch.setattr(reset_module, "get_system_mailer", lambda _settings: mailer)
    monkeypatch.setattr(otp_module, "get_system_mailer", lambda _settings: mailer)

    async def initialize() -> None:
        return None

    async def shutdown() -> None:
        return None

    app = create_app(
        settings=make_settings(),
        database_initializer=initialize,
        database_shutdown=shutdown,
        monitor_jobs_reconciler=_noop,
        notification_job_registrar=_noop,
    )
    with TestClient(app) as test_client:
        yield test_client


def _user(db, username="alice", email="alice@example.com", role="user", **overrides):
    now = datetime.now(timezone.utc)
    doc = {
        "_id": ObjectId(),
        "username": username,
        "email": email,
        "password_hash": hash_password(PASSWORD),
        "role": role,
        "status_page_public": False,
        "created_at": now,
        "updated_at": now,
    }
    doc.update(overrides)
    db.get_collection("users").documents.append(doc)
    return doc


def _token(doc) -> str:
    token, _ = create_access_token(
        user_id=doc["_id"],
        role=doc.get("role", "user"),
        settings=make_settings(),
        token_version=doc.get("token_version", 0) if type(doc.get("token_version", 0)) is int else 0,
    )
    return token


def _login(client, identifier, password):
    return client.post("/api/auth/login", json={"identifier": identifier, "password": password})


def _forgot(client, email):
    return client.post("/api/auth/forgot-password", json={"email": email})


def _reset(client, email, code, new_password=NEW_PASSWORD):
    return client.post(
        "/api/auth/reset-password",
        json={"email": email, "code": code, "new_password": new_password},
    )


def test_forgot_password_generic_for_unknown_and_known(client, db, mailer):
    _user(db)
    unknown = _forgot(client, "ghost@example.com")
    known = _forgot(client, "alice@example.com")
    assert unknown.status_code == 200 and known.status_code == 200
    assert unknown.json() == known.json() == {"status": "accepted"}
    # Only the known account received mail / a stored code.
    assert [r for r, _ in mailer.reset_codes] == ["alice@example.com"]
    stored = db.get_collection("password_reset_codes").documents
    assert len(stored) == 1
    code = mailer.reset_codes[0][1]
    assert stored[0]["code_hash"] != code
    assert stored[0]["delivery_status"] == "delivered"


def test_reset_happy_path_invalidates_sessions_and_is_single_use(client, db, mailer):
    alice = _user(db)
    old_token = _token(alice)
    assert client.get("/api/me", headers={"Authorization": f"Bearer {old_token}"}).status_code == 200

    _forgot(client, "alice@example.com")
    code = mailer.reset_codes[0][1]
    resp = _reset(client, "alice@example.com", code)
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"status": "password_updated"}

    # Old password dead, new password works, old session dead.
    assert _login(client, "alice", PASSWORD).status_code == 401
    assert _login(client, "alice", NEW_PASSWORD).status_code == 200
    assert client.get("/api/me", headers={"Authorization": f"Bearer {old_token}"}).status_code == 401
    # Code is consumed and separate from the login-OTP collection.
    assert _reset(client, "alice@example.com", code).status_code == 401
    assert db.get_collection("password_reset_codes").documents == []


def test_reset_wrong_code_attempts_exhaust(client, db, mailer):
    _user(db)
    _forgot(client, "alice@example.com")
    code = mailer.reset_codes[0][1]
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(3):
        resp = _reset(client, "alice@example.com", wrong)
        assert resp.status_code == 401
        assert resp.json()["error"]["code"] == "invalid_reset_code"
    # Exhausted: even the correct code no longer works.
    assert _reset(client, "alice@example.com", code).status_code == 401
    assert _login(client, "alice", PASSWORD).status_code == 200


def test_reset_expired_code_rejected(client, db, mailer):
    _user(db)
    _forgot(client, "alice@example.com")
    code = mailer.reset_codes[0][1]
    stored = db.get_collection("password_reset_codes").documents[0]
    stored["expires_at"] = datetime.now(timezone.utc) - timedelta(minutes=1)
    assert _reset(client, "alice@example.com", code).status_code == 401
    assert _login(client, "alice", PASSWORD).status_code == 200


def test_reset_smtp_failure_is_generic_and_code_unusable(client, db, mailer):
    _user(db)
    mailer.fail = True
    resp = _forgot(client, "alice@example.com")
    assert resp.status_code == 200
    assert resp.json() == {"status": "accepted"}
    assert mailer.reset_codes == []
    # No verifiable code was left behind.
    assert _reset(client, "alice@example.com", "123456").status_code == 401
    assert _login(client, "alice", PASSWORD).status_code == 200


def test_reset_suspended_account_gets_no_code_and_cannot_reset(client, db, mailer):
    _user(db, account_status="suspended")
    resp = _forgot(client, "alice@example.com")
    assert resp.status_code == 200  # generic, indistinguishable
    assert mailer.reset_codes == []
    # Even a manually seeded delivered code cannot reset a suspended account.
    doc = _user(db, username="bob", email="bob@example.com", account_status="suspended")
    assert doc is not None
    mailer.reset_codes.append(("alice@example.com", "654321"))
    codes = db.get_collection("password_reset_codes")
    codes.documents.append(
        {
            "_id": "pwreset:alice@example.com",
            "email": "alice@example.com",
            "code_hash": __import__("backend.otp", fromlist=["hash_otp"]).hash_otp(
                "654321", FAKE_JWT_SECRET
            ),
            "delivery_status": "delivered",
            "attempts": 0,
            "created_at": datetime.now(timezone.utc),
            "last_sent_at": datetime.now(timezone.utc),
            "expires_at": datetime.now(timezone.utc) + timedelta(minutes=15),
        }
    )
    assert _reset(client, "alice@example.com", "654321").status_code == 401


def test_reset_separation_from_login_otp(client, db, mailer):
    _user(db)
    # Login OTP exists; it must not work as a reset code.
    assert client.post("/api/auth/send-otp", json={"email": "alice@example.com"}).status_code == 200
    assert len(mailer.otp_codes) == 1
    otp_code = mailer.otp_codes[0][1]
    assert _reset(client, "alice@example.com", otp_code).status_code == 401
    # And a reset code must not work as a login OTP.
    _forgot(client, "alice@example.com")
    reset_code = mailer.reset_codes[0][1]
    resp = client.post(
        "/api/auth/verify-otp", json={"email": "alice@example.com", "code": reset_code}
    )
    assert resp.status_code == 401
    # Login OTP still works for login.
    resp = client.post(
        "/api/auth/verify-otp", json={"email": "alice@example.com", "code": otp_code}
    )
    assert resp.status_code == 200


def test_reset_admin_account_works(client, db, mailer):
    _user(db, username="root", email="root@example.com", role="admin")
    _forgot(client, "root@example.com")
    code = mailer.reset_codes[0][1]
    assert _reset(client, "root@example.com", code, new_password="admin new passphrase 9").status_code == 200
    login = _login(client, "root", "admin new passphrase 9")
    assert login.status_code == 200
    dash = client.get(
        "/api/admin/dashboard",
        headers={"Authorization": f"Bearer {login.json()['access_token']}"},
    )
    assert dash.status_code == 200


def test_reset_db_failure_fails_closed(client, db, mailer, monkeypatch):
    _user(db)

    class RaisingUsers:
        async def find_one(self, *a, **k):
            raise PyMongoError("boom")

    real_get = reset_module.get_collection

    def flaky(name):
        return RaisingUsers() if name == "users" else real_get(name)

    monkeypatch.setattr(reset_module, "get_collection", flaky)
    resp = _forgot(client, "alice@example.com")
    assert resp.status_code == 503
    assert mailer.reset_codes == []
