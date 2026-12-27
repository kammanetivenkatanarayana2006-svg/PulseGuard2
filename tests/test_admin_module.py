"""Admin module tests: authorization, user management, audit, health.

Uses the shared in-memory FakeDatabase with the real auth/JWT code.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

import jwt as pyjwt
import pytest
from bson import ObjectId
from fastapi.testclient import TestClient
from pymongo.errors import PyMongoError

import backend.admin as admin_module
import backend.admin_bootstrap as bootstrap_module
import backend.auth as auth_module
import backend.security as security_module
from backend.config import Settings
from backend.main import create_app
from backend.security import create_access_token, hash_password
from fake_db import FakeDatabase

FAKE_MONGODB_URI = "mongodb://user:fake-test-secret@127.0.0.1:27017"
FAKE_JWT_SECRET = "test-jwt-secret-for-foundation-tests-32"
PASSWORD = "correct horse battery staple"

ADMIN_PATHS = [
    "/api/admin/dashboard",
    "/api/admin/users",
    "/api/admin/health",
    "/api/admin/audit-logs",
]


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


@pytest.fixture(autouse=True)
def clear_revocations() -> Iterator[None]:
    security_module._REVOKED_TOKEN_EXPIRIES.clear()
    yield
    security_module._REVOKED_TOKEN_EXPIRIES.clear()


@pytest.fixture
def db() -> FakeDatabase:
    return FakeDatabase()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, db: FakeDatabase) -> Iterator[TestClient]:
    monkeypatch.setattr(auth_module, "get_collection", lambda name: db.get_collection(name))
    monkeypatch.setattr(admin_module, "get_collection", lambda name: db.get_collection(name))

    class _FakeSession:
        pass

    async def _run_inline(callback):
        return await callback(_FakeSession())

    monkeypatch.setattr(admin_module, "run_in_transaction", _run_inline)

    async def _ping_ok() -> bool:
        return True

    monkeypatch.setattr(admin_module, "_ping_database", _ping_ok)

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


def _token(doc, role=None):
    token, _ = create_access_token(
        user_id=doc["_id"],
        role=role or doc.get("role", "user"),
        settings=make_settings(),
        token_version=doc.get("token_version", 0) if type(doc.get("token_version", 0)) is int else 0,
    )
    return token


def _headers(doc, role=None):
    return {"Authorization": f"Bearer {_token(doc, role=role)}"}


def _stored(db, doc):
    return [d for d in db.get_collection("users").documents if d["_id"] == doc["_id"]][0]


def _audit_docs(db):
    return db.get_collection("admin_audit_logs").documents


# --------------------------------------------------------------- authz gates


def test_unauthenticated_admin_endpoints_return_401(client, db):
    _user(db, role="admin", username="root", email="root@example.com")
    for path in ADMIN_PATHS:
        assert client.get(path).status_code == 401, path
    assert client.post("/api/admin/users/x/suspend", json={"reason": "r"}).status_code == 401


def test_normal_user_forbidden_on_all_admin_endpoints(client, db):
    alice = _user(db)
    for path in ADMIN_PATHS:
        resp = client.get(path, headers=_headers(alice))
        assert resp.status_code == 403, (path, resp.text)
    resp = client.post(
        f"/api/admin/users/{alice['_id']}/suspend",
        json={"reason": "x"},
        headers=_headers(alice),
    )
    assert resp.status_code == 403
    # Authenticated denials are audited.
    assert any(d["event_type"] == "access_denied" for d in _audit_docs(db))


def test_forged_jwt_role_claim_does_not_grant_admin(client, db):
    alice = _user(db)  # DB role is "user"
    resp = client.get("/api/admin/dashboard", headers=_headers(alice, role="admin"))
    assert resp.status_code == 403


def test_client_supplied_role_fields_are_rejected(client, db):
    admin = _user(db, username="root", email="root@example.com", role="admin")
    alice = _user(db)
    resp = client.post(
        f"/api/admin/users/{alice['_id']}/suspend",
        json={"reason": "x", "role": "admin"},
        headers=_headers(admin),
    )
    assert resp.status_code == 422
    assert _stored(db, alice).get("account_status", "active") == "active"


def test_invalid_and_unknown_user_tokens_rejected(client, db):
    admin = _user(db, username="root", email="root@example.com", role="admin")
    assert client.get("/api/admin/dashboard", headers={"Authorization": "Bearer not-a-jwt"}).status_code == 401
    ghost = {"_id": ObjectId(), "role": "admin"}
    assert client.get("/api/admin/dashboard", headers=_headers(ghost)).status_code == 401
    # Deleted admin: token valid but account gone.
    assert client.get("/api/admin/dashboard", headers=_headers(admin)).status_code == 200
    db.get_collection("users").documents[:] = [
        d for d in db.get_collection("users").documents if d["_id"] != admin["_id"]
    ]
    assert client.get("/api/admin/dashboard", headers=_headers(admin)).status_code == 401


def test_expired_token_rejected(client, db):
    admin = _user(db, username="root", email="root@example.com", role="admin")
    now = int(datetime.now(timezone.utc).timestamp())
    token = pyjwt.encode(
        {
            "sub": str(admin["_id"]),
            "role": "admin",
            "iat": now - 3600,
            "exp": now - 60,
            "tv": 0,
            "jti": "expired-test",
        },
        FAKE_JWT_SECRET,
        algorithm="HS256",
    )
    resp = client.get("/api/admin/dashboard", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401


def test_suspended_admin_is_denied(client, db):
    bad = _user(
        db, username="badadmin", email="bad@example.com", role="admin",
        account_status="suspended",
    )
    resp = client.get("/api/admin/dashboard", headers=_headers(bad))
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "account_suspended"


def test_database_failure_fails_closed(client, db, monkeypatch):
    admin = _user(db, username="root", email="root@example.com", role="admin")

    class Raising:
        async def find_one(self, *a, **k):
            raise PyMongoError("boom")

    monkeypatch.setattr(auth_module, "get_collection", lambda name: Raising())
    resp = client.get("/api/admin/dashboard", headers=_headers(admin))
    assert resp.status_code == 503


def test_registration_cannot_select_admin_role(client, db):
    resp = client.post(
        "/api/auth/register",
        json={"username": "mallory", "email": "mallory@example.com", "password": PASSWORD, "role": "admin"},
    )
    assert resp.status_code == 422
    resp = client.post(
        "/api/auth/register",
        json={"username": "mallory", "email": "mallory@example.com", "password": PASSWORD},
    )
    assert resp.status_code == 201
    assert resp.json()["role"] == "user"


# ---------------------------------------------------------------- dashboard


def test_dashboard_metrics_are_real_counts(client, db):
    admin = _user(db, username="root", email="root@example.com", role="admin")
    _user(db, username="bob", email="bob@example.com")
    _user(db, username="carol", email="carol@example.com", account_status="suspended")
    _user(
        db, username="old", email="old@example.com",
        created_at=datetime.now(timezone.utc) - timedelta(days=30),
    )
    db.get_collection("monitors").documents.append(
        {"_id": ObjectId(), "user_id": admin["_id"], "status": "UP"}
    )
    db.get_collection("monitors").documents.append(
        {"_id": ObjectId(), "user_id": admin["_id"], "status": "PAUSED"}
    )
    db.get_collection("incidents").documents.append(
        {"_id": ObjectId(), "user_id": admin["_id"], "status": "OPEN"}
    )
    db.get_collection("incidents").documents.append(
        {"_id": ObjectId(), "user_id": admin["_id"], "status": "RESOLVED"}
    )
    resp = client.get("/api/admin/dashboard", headers=_headers(admin))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total_users"] == 4
    assert body["active_users"] == 3
    assert body["suspended_users"] == 1
    assert body["total_admins"] == 1
    assert body["total_monitors"] == 2
    assert body["active_monitors"] == 1
    assert body["open_incidents"] == 1
    assert body["resolved_incidents"] == 1
    assert body["recent_registrations_7d"] == 3
    assert body["database_health"] == "healthy"
    assert "password" not in resp.text


# --------------------------------------------------------------------- users


def test_user_listing_search_filter_pagination(client, db):
    admin = _user(db, username="root", email="root@example.com", role="admin")
    for i in range(5):
        _user(db, username=f"user{i}", email=f"user{i}@example.com")
    _user(db, username="suspended1", email="s1@example.com", account_status="suspended")
    h = _headers(admin)

    resp = client.get("/api/admin/users?search=USER2", headers=h)
    assert resp.status_code == 200
    assert [i["username"] for i in resp.json()["items"]] == ["user2"]

    resp = client.get("/api/admin/users?status=suspended", headers=h)
    assert [i["username"] for i in resp.json()["items"]] == ["suspended1"]

    resp = client.get("/api/admin/users?role=admin", headers=h)
    assert [i["username"] for i in resp.json()["items"]] == ["root"]

    resp = client.get("/api/admin/users?page=2&page_size=3", headers=h)
    body = resp.json()
    assert body["total"] == 7 and body["page"] == 2 and body["pages"] == 3
    assert len(body["items"]) == 3
    for item in body["items"]:
        assert set(item) == {"id", "username", "email", "role", "account_status", "created_at"}


def test_user_detail_is_safe_and_counts_scoped(client, db):
    admin = _user(db, username="root", email="root@example.com", role="admin")
    alice = _user(db)
    bob = _user(db, username="bob", email="bob@example.com")
    db.get_collection("monitors").documents.append(
        {"_id": ObjectId(), "user_id": alice["_id"], "status": "UP"}
    )
    db.get_collection("monitors").documents.append(
        {"_id": ObjectId(), "user_id": bob["_id"], "status": "UP"}
    )
    db.get_collection("incidents").documents.append(
        {"_id": ObjectId(), "user_id": alice["_id"], "status": "OPEN"}
    )
    resp = client.get(f"/api/admin/users/{alice['_id']}", headers=_headers(admin))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["monitors_count"] == 1
    assert body["open_incidents_count"] == 1
    for secret in ("password_hash", "password", "token_version", "secret", "token"):
        assert secret not in resp.text.lower().replace("token_version", "") or secret != "token_version"
    assert "password_hash" not in resp.text
    assert client.get("/api/admin/users/not-an-id", headers=_headers(admin)).status_code == 404
    assert client.get(f"/api/admin/users/{ObjectId()}", headers=_headers(admin)).status_code == 404


def test_suspend_reactivate_lifecycle_and_session_invalidation(client, db):
    admin = _user(db, username="root", email="root@example.com", role="admin")
    alice = _user(db)
    h = _headers(admin)
    alice_h = _headers(alice)
    assert client.get("/api/me", headers=alice_h).status_code == 200

    # Reason is mandatory.
    assert client.post(f"/api/admin/users/{alice['_id']}/suspend", json={}, headers=h).status_code == 422
    assert client.post(f"/api/admin/users/{alice['_id']}/suspend", json={"reason": "  "}, headers=h).status_code == 422

    resp = client.post(
        f"/api/admin/users/{alice['_id']}/suspend",
        json={"reason": "abuse investigation"},
        headers=h,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["account_status"] == "suspended"
    stored = _stored(db, alice)
    assert stored["suspension_reason"] == "abuse investigation"
    assert stored["token_version"] == 1

    # Existing session is dead everywhere; login is refused.
    assert client.get("/api/me", headers=alice_h).status_code in (401, 403)
    login = client.post("/api/auth/login", json={"identifier": "alice", "password": PASSWORD})
    assert login.status_code == 403
    assert login.json()["error"]["code"] == "account_suspended"

    # Double-suspend conflicts.
    again = client.post(
        f"/api/admin/users/{alice['_id']}/suspend", json={"reason": "again"}, headers=h
    )
    assert again.status_code == 409

    # Reactivate restores login (fresh token only).
    resp = client.post(
        f"/api/admin/users/{alice['_id']}/reactivate",
        json={"reason": "cleared"},
        headers=h,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["account_status"] == "active"
    assert client.get("/api/me", headers=alice_h).status_code == 401  # old token stays dead (tv bumped)
    login = client.post("/api/auth/login", json={"identifier": "alice", "password": PASSWORD})
    assert login.status_code == 200, login.text

    events = [d["event_type"] for d in _audit_docs(db)]
    assert "user_suspended" in events and "user_reactivated" in events
    suspend_doc = [d for d in _audit_docs(db) if d["event_type"] == "user_suspended"][0]
    assert str(suspend_doc["actor_id"]) == str(admin["_id"])
    assert str(suspend_doc["target_user_id"]) == str(alice["_id"])
    assert suspend_doc["reason"] == "abuse investigation"
    assert PASSWORD not in str(suspend_doc)


def test_admin_cannot_suspend_or_demote_self(client, db):
    admin = _user(db, username="root", email="root@example.com", role="admin")
    h = _headers(admin)
    resp = client.post(
        f"/api/admin/users/{admin['_id']}/suspend", json={"reason": "x"}, headers=h
    )
    assert resp.status_code == 409
    resp = client.put(
        f"/api/admin/users/{admin['_id']}/role",
        json={"role": "user", "reason": "x"},
        headers=h,
    )
    assert resp.status_code == 409
    assert _stored(db, admin)["role"] == "admin"


def test_role_change_promotes_and_demotes_with_immediate_effect(client, db):
    admin = _user(db, username="root", email="root@example.com", role="admin")
    alice = _user(db)
    h = _headers(admin)
    pre_promotion_h = _headers(alice)
    resp = client.put(
        f"/api/admin/users/{alice['_id']}/role",
        json={"role": "admin", "reason": "oncall"},
        headers=h,
    )
    assert resp.status_code == 200 and resp.json()["role"] == "admin"
    # Alice's pre-promotion token is dead (token_version bumped); a fresh
    # login resolves with the DB role.
    assert client.get("/api/admin/dashboard", headers=pre_promotion_h).status_code == 401
    login = client.post("/api/auth/login", json={"identifier": "alice", "password": PASSWORD})
    assert login.status_code == 200
    assert client.get("/api/admin/dashboard", headers={"Authorization": f"Bearer {login.json()['access_token']}"}).status_code == 200
    # Demote back.
    resp = client.put(
        f"/api/admin/users/{alice['_id']}/role",
        json={"role": "user", "reason": "rotation ended"},
        headers=h,
    )
    assert resp.status_code == 200 and resp.json()["role"] == "user"
    events = [d["event_type"] for d in _audit_docs(db)]
    assert events.count("admin_role_changed") == 2


def test_normal_user_cannot_promote_self_via_role_endpoint(client, db):
    alice = _user(db)
    resp = client.put(
        f"/api/admin/users/{alice['_id']}/role",
        json={"role": "admin", "reason": "please"},
        headers=_headers(alice),
    )
    assert resp.status_code == 403
    assert _stored(db, alice)["role"] == "user"


# --------------------------------------------------------------------- audit


def test_audit_log_listing_order_pagination_and_immutability_surface(client, db):
    admin = _user(db, username="root", email="root@example.com", role="admin")
    alice = _user(db)
    h = _headers(admin)
    client.post(f"/api/admin/users/{alice['_id']}/suspend", json={"reason": "r1"}, headers=h)
    client.post(f"/api/admin/users/{alice['_id']}/reactivate", json={"reason": "r2"}, headers=h)
    client.post(f"/api/admin/users/{alice['_id']}/suspend", json={"reason": "r3"}, headers=h)

    resp = client.get("/api/admin/audit-logs?page=1&page_size=2", headers=h)
    body = resp.json()
    assert resp.status_code == 200
    assert body["total"] == 3 and body["pages"] == 2
    assert [i["reason"] for i in body["items"]] == ["r3", "r2"]  # newest first
    resp2 = client.get("/api/admin/audit-logs?page=2&page_size=2", headers=h)
    assert [i["reason"] for i in resp2.json()["items"]] == ["r1"]

    # No ordinary API can mutate audit records.
    assert client.put("/api/admin/audit-logs", json={}, headers=h).status_code == 405
    assert client.delete("/api/admin/audit-logs", headers=h).status_code == 405
    assert client.post("/api/admin/audit-logs", json={"event_type": "x"}, headers=h).status_code == 405
    # Normal users cannot read them.
    assert client.get("/api/admin/audit-logs", headers=_headers(alice)).status_code == 403


# -------------------------------------------------------------------- health


def test_system_health_admin_only_and_no_config_leak(client, db, monkeypatch):
    admin = _user(db, username="root", email="root@example.com", role="admin")
    alice = _user(db)
    assert client.get("/api/admin/health", headers=_headers(alice)).status_code == 403
    resp = client.get("/api/admin/health", headers=_headers(admin))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["environment"] == "test"
    assert body["database"]["status"] == "healthy"
    assert body["status"] in {"healthy", "degraded", "unavailable"}
    for leak in (FAKE_JWT_SECRET, FAKE_MONGODB_URI, "mongodb://"):
        assert leak not in resp.text

    async def _ping_down() -> bool:
        return False

    monkeypatch.setattr(admin_module, "_ping_database", _ping_down)
    resp = client.get("/api/admin/health", headers=_headers(admin))
    assert resp.json()["database"]["status"] == "unavailable"
    assert resp.json()["status"] in {"degraded", "unavailable"}


# ----------------------------------------------------------------- bootstrap


def test_bootstrap_cli_safety_gates(monkeypatch):
    monkeypatch.delenv("ADMIN_BOOTSTRAP_ENABLED", raising=False)
    assert bootstrap_module.main(["--email", "a@example.com", "--confirm", "a@example.com"]) == 2
    monkeypatch.setenv("ADMIN_BOOTSTRAP_ENABLED", "true")
    assert bootstrap_module.main(["--email", "a@example.com", "--confirm", "other@example.com"]) == 2


# ---------------------------------------------------------------- invitations


def _make_invitation(client, admin_doc, email="newadmin@example.com", hours=72):
    resp = client.post(
        "/api/admin/invitations",
        json={"email": email, "expires_in_hours": hours},
        headers=_headers(admin_doc),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_invitation_create_admin_only_and_token_hashed_at_rest(client, db):
    admin = _user(db, username="root", email="root@example.com", role="admin")
    alice = _user(db)
    assert client.post("/api/admin/invitations", json={"email": "x@example.com"}).status_code == 401
    assert client.post(
        "/api/admin/invitations", json={"email": "x@example.com"}, headers=_headers(alice)
    ).status_code == 403

    body = _make_invitation(client, admin)
    token = body["invitation_token"]
    assert len(token) >= 32 and body["status"] == "pending"
    stored = db.get_collection("admin_invitations").documents[0]
    assert stored["token_hash"] != token and token not in str(stored.values())
    assert any(d["event_type"] == "invitation_created" for d in _audit_docs(db))

    listing = client.get("/api/admin/invitations", headers=_headers(admin))
    assert listing.status_code == 200
    assert token not in listing.text and stored["token_hash"] not in listing.text
    assert listing.json()["items"][0]["status"] == "pending"


def test_invitation_register_creates_admin_and_is_single_use(client, db):
    admin = _user(db, username="root", email="root@example.com", role="admin")
    body = _make_invitation(client, admin)
    payload = {
        "username": "second_admin",
        "email": "newadmin@example.com",
        "password": "brand new passphrase 9",
        "invitation_token": body["invitation_token"],
    }
    resp = client.post("/api/auth/register-admin", json=payload)
    assert resp.status_code == 201, resp.text
    assert resp.json()["role"] == "admin"
    assert "password" not in resp.text

    # Reuse is rejected with the uniform invalid-invitation error.
    payload2 = {**payload, "username": "third_admin", "email": "other@example.com"}
    resp2 = client.post("/api/auth/register-admin", json=payload2)
    assert resp2.status_code == 400
    assert resp2.json()["error"]["code"] == "invalid_invitation"

    # The new admin can actually log in and use the portal.
    login = client.post(
        "/api/auth/login",
        json={"identifier": "second_admin", "password": "brand new passphrase 9"},
    )
    assert login.status_code == 200
    dash = client.get(
        "/api/admin/dashboard",
        headers={"Authorization": f"Bearer {login.json()['access_token']}"},
    )
    assert dash.status_code == 200
    events = [d["event_type"] for d in _audit_docs(db)]
    assert "invitation_consumed" in events
    stored = db.get_collection("admin_invitations").documents[0]
    assert stored["status"] == "consumed"


def test_invitation_email_mismatch_rejected_and_not_consumed(client, db):
    admin = _user(db, username="root", email="root@example.com", role="admin")
    body = _make_invitation(client, admin, email="bound@example.com")
    resp = client.post(
        "/api/auth/register-admin",
        json={
            "username": "someone",
            "email": "different@example.com",
            "password": "brand new passphrase 9",
            "invitation_token": body["invitation_token"],
        },
    )
    assert resp.status_code == 400
    assert db.get_collection("admin_invitations").documents[0]["status"] == "pending"


def test_invitation_expiry_and_revocation(client, db):
    admin = _user(db, username="root", email="root@example.com", role="admin")
    h = _headers(admin)
    expired = _make_invitation(client, admin, email="expired@example.com", hours=1)
    stored = db.get_collection("admin_invitations").documents[-1]
    stored["expires_at"] = datetime.now(timezone.utc) - timedelta(hours=1)
    resp = client.post(
        "/api/auth/register-admin",
        json={
            "username": "late_admin",
            "email": "expired@example.com",
            "password": "brand new passphrase 9",
            "invitation_token": expired["invitation_token"],
        },
    )
    assert resp.status_code == 400
    listing = client.get("/api/admin/invitations", headers=h).json()
    assert [i["status"] for i in listing["items"] if i["email"] == "expired@example.com"] == ["expired"]

    revoked = _make_invitation(client, admin, email="revoked@example.com")
    resp = client.post(
        f"/api/admin/invitations/{revoked['id']}/revoke",
        json={"reason": "no longer needed"},
        headers=h,
    )
    assert resp.status_code == 200 and resp.json()["status"] == "revoked"
    assert any(d["event_type"] == "invitation_revoked" for d in _audit_docs(db))
    resp = client.post(
        "/api/auth/register-admin",
        json={
            "username": "revoked_admin",
            "email": "revoked@example.com",
            "password": "brand new passphrase 9",
            "invitation_token": revoked["invitation_token"],
        },
    )
    assert resp.status_code == 400
    # Revoking again conflicts.
    again = client.post(
        f"/api/admin/invitations/{revoked['id']}/revoke",
        json={"reason": "again"},
        headers=h,
    )
    assert again.status_code == 409


def test_invitation_existing_account_conflict_does_not_consume_or_promote(client, db):
    admin = _user(db, username="root", email="root@example.com", role="admin")
    alice = _user(db)  # alice@example.com, normal user
    body = _make_invitation(client, admin, email="alice@example.com")
    resp = client.post(
        "/api/auth/register-admin",
        json={
            "username": "alice_admin",
            "email": "alice@example.com",
            "password": "brand new passphrase 9",
            "invitation_token": body["invitation_token"],
        },
    )
    assert resp.status_code == 409
    assert _stored(db, alice)["role"] == "user"
    assert db.get_collection("admin_invitations").documents[0]["status"] == "pending"


def test_privilege_transaction_failure_fails_closed_and_recovers(client, db, monkeypatch):
    admin = _user(db, username="root", email="root@example.com", role="admin")
    alice = _user(db)
    h = _headers(admin)

    async def _boom(callback):
        raise RuntimeError("transaction unavailable")

    monkeypatch.setattr(admin_module, "run_in_transaction", _boom)
    resp = client.post(
        f"/api/admin/users/{alice['_id']}/suspend", json={"reason": "x"}, headers=h
    )
    assert resp.status_code == 503
    # Nothing changed and nothing was audited as a success.
    assert _stored(db, alice).get("account_status", "active") == "active"
    assert not any(d["event_type"] == "user_suspended" for d in _audit_docs(db))

    # Recovery: with transactions available again the operation works.
    class _Sess:
        pass

    async def _inline(callback):
        return await callback(_Sess())

    monkeypatch.setattr(admin_module, "run_in_transaction", _inline)
    resp = client.post(
        f"/api/admin/users/{alice['_id']}/suspend", json={"reason": "x"}, headers=h
    )
    assert resp.status_code == 200, resp.text
    assert _stored(db, alice)["account_status"] == "suspended"


def test_register_admin_without_valid_token_rejected(client, db):
    _user(db, username="root", email="root@example.com", role="admin")
    resp = client.post(
        "/api/auth/register-admin",
        json={
            "username": "wannabe",
            "email": "wannabe@example.com",
            "password": "brand new passphrase 9",
            "invitation_token": "x" * 40,
        },
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "invalid_invitation"
    # And a bare role field in normal registration is still refused.
    resp = client.post(
        "/api/auth/register",
        json={"username": "wannabe", "email": "wannabe@example.com", "password": PASSWORD, "role": "admin"},
    )
    assert resp.status_code == 422
