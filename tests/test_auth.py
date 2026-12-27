"""Focused authentication tests using a fake in-memory users collection.

Password hashing and JWT creation/verification use the real
implementations. Database lifecycle functions are injected fakes, so
no MongoDB connection is required.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator, Optional

import hashlib

import jwt as pyjwt
import pytest
from bson import ObjectId
from fastapi.testclient import TestClient
from pymongo.errors import DuplicateKeyError

import backend.auth as auth_module
from backend.config import Settings
from backend.errors import ApiError
from backend.main import create_app


async def _noop_reconcile(_scheduler: Any) -> None:
    return None


async def _noop_register(_scheduler: Any, _settings: Any) -> None:
    return None
from argon2 import PasswordHasher
from argon2.low_level import Type

import backend.security as security_module
from backend.security import (
    create_access_token,
    decode_access_token,
    hash_password,
    is_token_revoked,
    is_usable_password_hash,
    revoke_token,
    verify_password,
)

FAKE_MONGODB_URI = "mongodb://user:fake-test-secret@127.0.0.1:27017"
FAKE_JWT_SECRET = "test-jwt-secret-for-foundation-tests-32"
PASSWORD = "correct horse battery staple"


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "app_env": "test",
        "mongodb_uri": FAKE_MONGODB_URI,
        "jwt_secret": FAKE_JWT_SECRET,
    }
    values.update(overrides)
    return Settings(**values)


@pytest.fixture(autouse=True)
def clear_token_revocations() -> Iterator[None]:
    security_module._REVOKED_TOKEN_EXPIRIES.clear()
    yield
    security_module._REVOKED_TOKEN_EXPIRIES.clear()


class _InsertResult:
    def __init__(self, inserted_id: ObjectId) -> None:
        self.inserted_id = inserted_id


class FakeUsersCollection:
    """Minimal async collection double for the documented user queries."""

    def __init__(
        self,
        documents: Optional[list[dict[str, Any]]] = None,
        *,
        duplicate_on_insert: bool = False,
    ) -> None:
        self.documents = [dict(document) for document in documents or []]
        self.duplicate_on_insert = duplicate_on_insert

    def _matches(self, document: dict[str, Any], query: dict[str, Any]) -> bool:
        if "$or" in query:
            return any(self._matches(document, clause) for clause in query["$or"])
        return all(document.get(key) == value for key, value in query.items())

    async def find_one(self, query: dict[str, Any]) -> Optional[dict[str, Any]]:
        for document in self.documents:
            if self._matches(document, query):
                return dict(document)
        return None

    async def insert_one(self, document: dict[str, Any]) -> _InsertResult:
        if self.duplicate_on_insert:
            raise DuplicateKeyError("duplicate key")
        for existing in self.documents:
            if existing.get("username") == document.get("username") or existing.get("email") == document.get("email"):
                raise DuplicateKeyError("duplicate key")
        stored = dict(document)
        stored["_id"] = ObjectId()
        self.documents.append(stored)
        return _InsertResult(stored["_id"])

    async def find_one_and_update(
        self,
        query: dict[str, Any],
        update: dict[str, Any],
        *args: Any,
        **kwargs: Any,
    ) -> Optional[dict[str, Any]]:
        """Minimal atomic update used by the first-login claim."""
        del args
        for document in self.documents:
            if self._matches(document, query):
                before = dict(document)
                document.update(update.get("$set", {}))
                return dict(document) if kwargs.get("return_document") == 1 else before
        return None


@pytest.fixture
def fake_users() -> FakeUsersCollection:
    return FakeUsersCollection()


@pytest.fixture
def auth_client(
    monkeypatch: pytest.MonkeyPatch,
    fake_users: FakeUsersCollection,
) -> Iterator[TestClient]:
    monkeypatch.setattr(auth_module, "get_collection", lambda _name: fake_users)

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
    with TestClient(app) as client:
        yield client


def _register_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "username": "alice",
        "email": "alice@example.com",
        "password": PASSWORD,
    }
    payload.update(overrides)
    return payload


def _stored_user(
    *,
    username: str = "alice",
    email: str = "alice@example.com",
    password: str = PASSWORD,
    user_id: Optional[ObjectId] = None,
) -> dict[str, Any]:
    return {
        "_id": user_id or ObjectId(),
        "username": username,
        "email": email,
        "password_hash": hash_password(password),
        "role": "user",
        "status_page_public": False,
        "created_at": datetime.now(timezone.utc),
        "updated_at": datetime.now(timezone.utc),
    }


def test_registration_normalizes_email_hashes_password_and_hides_secrets(
    auth_client: TestClient,
    fake_users: FakeUsersCollection,
) -> None:
    response = auth_client.post(
        "/api/auth/register",
        json=_register_payload(email="  Alice@Example.COM  "),
    )

    assert response.status_code == 201
    body = response.json()
    assert set(body) == {"id", "username", "email", "role", "status_page_public"}
    assert body["username"] == "alice"
    assert body["email"] == "alice@example.com"
    assert body["role"] == "user"
    assert body["status_page_public"] is False

    assert len(fake_users.documents) == 1
    stored = fake_users.documents[0]
    assert stored["email"] == "alice@example.com"
    assert stored["password_hash"].startswith("$argon2id$")
    assert PASSWORD not in stored["password_hash"]
    assert verify_password(PASSWORD, stored["password_hash"]) is True
    assert stored["password_hash"] not in response.text
    assert PASSWORD not in response.text


def test_registration_rejects_duplicate_normalized_email(
    auth_client: TestClient,
    fake_users: FakeUsersCollection,
) -> None:
    fake_users.documents.append(_stored_user())

    response = auth_client.post(
        "/api/auth/register",
        json=_register_payload(username="bob", email="ALICE@example.com"),
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "username_or_email_taken"
    assert len(fake_users.documents) == 1


def test_registration_rejects_duplicate_username(
    auth_client: TestClient,
    fake_users: FakeUsersCollection,
) -> None:
    fake_users.documents.append(_stored_user())

    response = auth_client.post(
        "/api/auth/register",
        json=_register_payload(email="bob@example.com"),
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "username_or_email_taken"
    assert len(fake_users.documents) == 1


def test_registration_duplicate_key_race_returns_generic_conflict(
    auth_client: TestClient,
    fake_users: FakeUsersCollection,
) -> None:
    fake_users.duplicate_on_insert = True

    response = auth_client.post("/api/auth/register", json=_register_payload())

    assert response.status_code == 409
    assert response.json() == {
        "error": {
            "code": "username_or_email_taken",
            "message": "Username or email is already in use.",
        }
    }
    assert fake_users.documents == []


@pytest.mark.parametrize(
    "payload",
    [
        {"username": "ab", "email": "alice@example.com", "password": PASSWORD},
        {"username": "alice!", "email": "alice@example.com", "password": PASSWORD},
        {"username": "alice", "email": "not-an-email", "password": PASSWORD},
        {"username": "alice", "email": "alice@example.com", "password": "short"},
        {
            "username": "alice",
            "email": "alice@example.com",
            "password": PASSWORD,
            "role": "admin",
        },
    ],
)
def test_registration_rejects_invalid_or_privileged_input(
    auth_client: TestClient,
    fake_users: FakeUsersCollection,
    payload: dict[str, Any],
) -> None:
    response = auth_client.post("/api/auth/register", json=payload)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_failed"
    assert PASSWORD not in response.text
    assert fake_users.documents == []


def test_login_success_by_email_and_username(auth_client: TestClient, fake_users: FakeUsersCollection) -> None:
    fake_users.documents.append(_stored_user())

    for identifier in ("ALICE@example.com", "alice"):
        response = auth_client.post(
            "/api/auth/login",
            json={"identifier": identifier, "password": PASSWORD},
        )
        assert response.status_code == 200
        body = response.json()
        assert set(body) == {"access_token", "token_type", "expires_in"}
        assert body["token_type"] == "Bearer"
        assert body["expires_in"] == 900
        claims = decode_access_token(body["access_token"], make_settings())
        assert claims.subject == str(fake_users.documents[0]["_id"])
        assert claims.role == "user"


def test_login_failures_are_generic(auth_client: TestClient, fake_users: FakeUsersCollection) -> None:
    fake_users.documents.append(_stored_user())

    wrong_password = auth_client.post(
        "/api/auth/login",
        json={"identifier": "alice@example.com", "password": "wrong password value"},
    )
    unknown_account = auth_client.post(
        "/api/auth/login",
        json={"identifier": "missing@example.com", "password": "wrong password value"},
    )

    assert wrong_password.status_code == 401
    assert unknown_account.status_code == 401
    assert wrong_password.json() == unknown_account.json()
    assert wrong_password.json()["error"]["code"] == "invalid_credentials"
    assert fake_users.documents[0]["password_hash"] not in wrong_password.text


def test_password_hashing_uses_argon2id_and_rejects_bad_hashes() -> None:
    encoded = hash_password(PASSWORD)

    assert encoded.startswith("$argon2id$")
    assert verify_password(PASSWORD, encoded) is True
    assert verify_password("not the password", encoded) is False
    assert verify_password(PASSWORD, "not-a-valid-hash") is False


def test_jwt_generation_and_verification_round_trip() -> None:
    settings = make_settings()
    user_id = ObjectId()

    token, expires_in = create_access_token(user_id=user_id, role="user", settings=settings)
    claims = decode_access_token(token, settings)
    decoded = pyjwt.decode(token, FAKE_JWT_SECRET, algorithms=["HS256"])

    assert expires_in == 900
    assert claims.subject == str(user_id)
    assert claims.role == "user"
    assert decoded["exp"] - decoded["iat"] == 900


def test_expired_token_is_rejected_with_token_expired() -> None:
    now = datetime.now(timezone.utc)
    token = pyjwt.encode(
        {
            "sub": str(ObjectId()),
            "role": "user",
            "iat": now - timedelta(minutes=2),
            "exp": now - timedelta(minutes=1),
        },
        FAKE_JWT_SECRET,
        algorithm="HS256",
    )

    with pytest.raises(ApiError) as exc_info:
        decode_access_token(token, make_settings())

    assert exc_info.value.status_code == 401
    assert exc_info.value.code == "token_expired"


def test_invalid_signature_malformed_and_missing_claim_tokens_are_rejected() -> None:
    settings = make_settings()
    other_settings = make_settings(jwt_secret="other-test-secret-for-foundation-tests-32")
    wrong_signature_token, _ = create_access_token(
        user_id=ObjectId(), role="user", settings=other_settings
    )
    now = datetime.now(timezone.utc)
    missing_claims_token = pyjwt.encode(
        {"sub": str(ObjectId())},
        FAKE_JWT_SECRET,
        algorithm="HS256",
    )

    for token in (wrong_signature_token, "not-a-jwt", missing_claims_token):
        with pytest.raises(ApiError) as exc_info:
            decode_access_token(token, settings)
        assert exc_info.value.code == "invalid_token"


def test_unsupported_token_algorithm_is_rejected() -> None:
    now = datetime.now(timezone.utc)
    token = pyjwt.encode(
        {
            "sub": str(ObjectId()),
            "role": "user",
            "iat": now,
            "exp": now + timedelta(minutes=15),
        },
        FAKE_JWT_SECRET,
        algorithm="HS384",
    )

    with pytest.raises(ApiError) as exc_info:
        decode_access_token(token, make_settings())

    assert exc_info.value.code == "invalid_token"


def test_current_user_success_and_sensitive_fields_hidden(
    auth_client: TestClient,
    fake_users: FakeUsersCollection,
) -> None:
    user = _stored_user()
    user["notification_settings"] = {"smtp": {"password": "must-not-leak"}}
    fake_users.documents.append(user)
    token, _ = create_access_token(user_id=user["_id"], role="user", settings=make_settings())

    response = auth_client.get("/api/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert response.json() == {
        "id": str(user["_id"]),
        "username": "alice",
        "email": "alice@example.com",
        "role": "user",
        "status_page_public": False,
    }
    assert user["password_hash"] not in response.text
    assert "must-not-leak" not in response.text
    assert "notification_settings" not in response.text


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer"},
        {"Authorization": "Basic abc123"},
        {"Authorization": "Bearer not-a-jwt"},
    ],
)
def test_current_user_rejects_missing_or_malformed_bearer_token(
    auth_client: TestClient,
    headers: dict[str, str],
) -> None:
    response = auth_client.get("/api/me", headers=headers)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_token"


def test_current_user_rejects_token_for_nonexistent_user(auth_client: TestClient) -> None:
    token, _ = create_access_token(user_id=ObjectId(), role="user", settings=make_settings())

    response = auth_client.get("/api/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_token"


def test_current_user_rejects_token_without_objectid_subject(auth_client: TestClient) -> None:
    now = datetime.now(timezone.utc)
    token = pyjwt.encode(
        {
            "sub": "not-an-object-id",
            "role": "user",
            "iat": now,
            "exp": now + timedelta(minutes=15),
        },
        FAKE_JWT_SECRET,
        algorithm="HS256",
    )

    response = auth_client.get("/api/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_token"


def _craft_token(user_id: ObjectId, *, issued_at: datetime, expires_at: datetime) -> str:
    return pyjwt.encode(
        {
            "sub": str(user_id),
            "role": "user",
            "iat": issued_at,
            "exp": expires_at,
        },
        FAKE_JWT_SECRET,
        algorithm="HS256",
    )


def test_logout_revokes_presented_token_but_not_a_different_token(
    auth_client: TestClient,
    fake_users: FakeUsersCollection,
) -> None:
    user = _stored_user()
    fake_users.documents.append(user)
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(minutes=15)
    revoked_token = _craft_token(user["_id"], issued_at=now, expires_at=expires_at)
    other_token = _craft_token(user["_id"], issued_at=now - timedelta(seconds=10), expires_at=expires_at)
    assert revoked_token != other_token

    logout_response = auth_client.post(
        "/api/auth/logout", headers={"Authorization": f"Bearer {revoked_token}"}
    )
    assert logout_response.status_code == 204
    assert logout_response.content == b""

    rejected = auth_client.get("/api/me", headers={"Authorization": f"Bearer {revoked_token}"})
    assert rejected.status_code == 401
    assert rejected.json()["error"]["code"] == "invalid_token"

    accepted = auth_client.get("/api/me", headers={"Authorization": f"Bearer {other_token}"})
    assert accepted.status_code == 200
    assert accepted.json()["id"] == str(user["_id"])

    digest = hashlib.sha256(revoked_token.encode("utf-8")).hexdigest()
    assert digest in security_module._REVOKED_TOKEN_EXPIRIES
    assert revoked_token not in security_module._REVOKED_TOKEN_EXPIRIES


@pytest.mark.parametrize(
    "headers,expected_code",
    [
        ({}, "invalid_token"),
        ({"Authorization": "Basic abc123"}, "invalid_token"),
        ({"Authorization": "Bearer not-a-jwt"}, "invalid_token"),
    ],
)
def test_logout_rejects_missing_or_malformed_token(
    auth_client: TestClient,
    headers: dict[str, str],
    expected_code: str,
) -> None:
    response = auth_client.post("/api/auth/logout", headers=headers)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == expected_code


def test_logout_rejects_expired_token_with_token_expired(auth_client: TestClient) -> None:
    now = datetime.now(timezone.utc)
    expired_token = _craft_token(
        ObjectId(),
        issued_at=now - timedelta(minutes=2),
        expires_at=now - timedelta(minutes=1),
    )

    response = auth_client.post(
        "/api/auth/logout", headers={"Authorization": f"Bearer {expired_token}"}
    )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "token_expired"


def test_repeated_and_concurrent_revocation_is_idempotent(
    auth_client: TestClient,
    fake_users: FakeUsersCollection,
) -> None:
    user = _stored_user()
    fake_users.documents.append(user)
    token, _ = create_access_token(user_id=user["_id"], role="user", settings=make_settings())

    first = auth_client.post("/api/auth/logout", headers={"Authorization": f"Bearer {token}"})
    second = auth_client.post("/api/auth/logout", headers={"Authorization": f"Bearer {token}"})
    assert first.status_code == 204
    assert second.status_code == 204

    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(
            executor.map(lambda _index: revoke_token(token, make_settings()), range(8))
        )
    assert results == [None] * 8
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    assert list(security_module._REVOKED_TOKEN_EXPIRIES).count(digest) == 1
    assert is_token_revoked(token) is True


def test_revocation_entries_expire_and_are_pruned() -> None:
    expired_digest = hashlib.sha256(b"expired-token").hexdigest()
    past = int((datetime.now(timezone.utc) - timedelta(seconds=1)).timestamp())
    security_module._REVOKED_TOKEN_EXPIRIES[expired_digest] = past

    assert is_token_revoked("expired-token") is False
    assert expired_digest not in security_module._REVOKED_TOKEN_EXPIRIES

    security_module._REVOKED_TOKEN_EXPIRIES[expired_digest] = past
    valid_token, _ = create_access_token(
        user_id=ObjectId(), role="user", settings=make_settings()
    )
    revoke_token(valid_token, make_settings())
    valid_digest = hashlib.sha256(valid_token.encode("utf-8")).hexdigest()
    assert expired_digest not in security_module._REVOKED_TOKEN_EXPIRIES
    assert valid_digest in security_module._REVOKED_TOKEN_EXPIRIES


@pytest.mark.parametrize("stored_hash", ["__missing__", None, 123, "not-a-hash"])
def test_login_with_unusable_stored_hash_matches_generic_failure(
    auth_client: TestClient,
    fake_users: FakeUsersCollection,
    stored_hash: object,
) -> None:
    user = _stored_user()
    if stored_hash == "__missing__":
        del user["password_hash"]
    else:
        user["password_hash"] = stored_hash
    fake_users.documents.append(user)

    malformed = auth_client.post(
        "/api/auth/login",
        json={"identifier": "alice@example.com", "password": PASSWORD},
    )
    unknown = auth_client.post(
        "/api/auth/login",
        json={"identifier": "missing@example.com", "password": PASSWORD},
    )

    assert malformed.status_code == 401
    assert malformed.json() == unknown.json()
    assert malformed.json()["error"]["code"] == "invalid_credentials"


DUMMY_PASSWORD = "pulseguard-timing-dummy-password"


@pytest.mark.parametrize("stored_hash", ["__missing__", None, 123, "not-a-hash"])
def test_dummy_password_does_not_authenticate_unusable_stored_hash(
    auth_client: TestClient,
    fake_users: FakeUsersCollection,
    stored_hash: object,
) -> None:
    user = _stored_user()
    if stored_hash == "__missing__":
        del user["password_hash"]
    else:
        user["password_hash"] = stored_hash
    fake_users.documents.append(user)

    response = auth_client.post(
        "/api/auth/login",
        json={"identifier": "alice@example.com", "password": DUMMY_PASSWORD},
    )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_credentials"


def test_dummy_password_does_not_authenticate_unknown_account(auth_client: TestClient) -> None:
    response = auth_client.post(
        "/api/auth/login",
        json={"identifier": "missing@example.com", "password": DUMMY_PASSWORD},
    )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_credentials"


@pytest.mark.parametrize("stored_role", [[], 123, None])
def test_login_with_malformed_stored_role_is_generic_failure(
    auth_client: TestClient,
    fake_users: FakeUsersCollection,
    stored_role: object,
) -> None:
    user = _stored_user()
    user["role"] = stored_role
    fake_users.documents.append(user)

    response = auth_client.post(
        "/api/auth/login",
        json={"identifier": "alice@example.com", "password": PASSWORD},
    )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_credentials"


def test_is_usable_password_hash_accepts_only_argon2id() -> None:
    valid_argon2id = hash_password(PASSWORD)
    argon2i_hash = PasswordHasher(type=Type.I).hash(PASSWORD)

    assert valid_argon2id.startswith("$argon2id$")
    assert argon2i_hash.startswith("$argon2i$")
    assert is_usable_password_hash(valid_argon2id) is True
    assert is_usable_password_hash(argon2i_hash) is False
    assert is_usable_password_hash("not-a-hash") is False
    assert is_usable_password_hash("$argon2id$garbage") is False
    assert is_usable_password_hash(None) is False
    assert is_usable_password_hash(123) is False
    assert is_usable_password_hash(b"$argon2id$garbage") is False


@pytest.mark.parametrize(
    "claim_overrides",
    [
        {"role": ["user"]},
        {"role": 123},
        {"exp": True},
        {"exp": "9999999999"},
        {"exp": 4102444800.0},
    ],
)
def test_decode_rejects_malformed_role_and_expiration_claim_types(
    claim_overrides: dict[str, object],
) -> None:
    now = datetime.now(timezone.utc)
    payload: dict[str, object] = {
        "sub": str(ObjectId()),
        "role": "user",
        "iat": now,
        "exp": now + timedelta(minutes=15),
    }
    payload.update(claim_overrides)
    token = pyjwt.encode(payload, FAKE_JWT_SECRET, algorithm="HS256")

    with pytest.raises(ApiError) as exc_info:
        decode_access_token(token, make_settings())

    assert exc_info.value.status_code == 401
    assert exc_info.value.code == "invalid_token"


# ---------------------------------------------------------------------------
# Phase 1 audit regressions
# ---------------------------------------------------------------------------


def test_two_tokens_issued_same_second_are_distinct_and_revocable_independently() -> None:
    settings = make_settings()
    user_id = ObjectId()
    first, _ = create_access_token(user_id=user_id, role="user", settings=settings)
    second, _ = create_access_token(user_id=user_id, role="user", settings=settings)

    # Per-token ``jti``: logout + immediate re-login must not reissue
    # the identical (now revoked) token string.
    assert first != second
    revoke_token(first, settings)
    assert is_token_revoked(first) is True
    assert is_token_revoked(second) is False
    assert decode_access_token(second, settings).subject == str(user_id)


def test_current_user_role_comes_from_database_not_token_claims(
    auth_client: TestClient,
    fake_users: FakeUsersCollection,
) -> None:
    stored = _stored_user()
    fake_users.documents.append(stored)
    # Token claims "admin" but the database record says "user": the
    # database is authoritative, so /api/me must report "user".
    token, _ = create_access_token(
        user_id=stored["_id"], role="admin", settings=make_settings()
    )

    response = auth_client.get("/api/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert response.json()["role"] == "user"


def test_login_fails_closed_for_non_integer_stored_token_version(
    auth_client: TestClient,
    fake_users: FakeUsersCollection,
) -> None:
    stored = _stored_user()
    stored["token_version"] = "not-an-int"
    fake_users.documents.append(stored)

    response = auth_client.post(
        "/api/auth/login", json={"identifier": "alice", "password": PASSWORD}
    )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_credentials"


def test_register_and_login_reject_overlong_passwords(
    auth_client: TestClient,
    fake_users: FakeUsersCollection,
) -> None:
    overlong = "x" * 1025
    register = auth_client.post(
        "/api/auth/register", json=_register_payload(password=overlong)
    )
    assert register.status_code == 422
    assert fake_users.documents == []

    fake_users.documents.append(_stored_user())
    login = auth_client.post(
        "/api/auth/login", json={"identifier": "alice", "password": overlong}
    )
    assert login.status_code == 422


def test_login_account_failure_budget_blocks_across_identifiers_and_ips(
    auth_client: TestClient,
    fake_users: FakeUsersCollection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Phase 2: rotating source IPs or switching username<->email must
    not reset the per-account failure budget (keyed by resolved user)."""
    import itertools

    import backend.main as main_module
    from backend.rate_limit import ACCOUNT_LOGIN_FAILURE_LIMIT

    fake_users.documents.append(_stored_user())
    counter = itertools.count(1)

    def rotating_identity(request: Any, *, trusted_proxy_cidrs: Any = ()) -> str:
        n = next(counter)
        return f"10.{(n >> 16) & 255}.{(n >> 8) & 255}.{n & 255}"

    monkeypatch.setattr(main_module, "client_identity", rotating_identity)

    identifiers = ["alice", "alice@example.com"]
    for i in range(ACCOUNT_LOGIN_FAILURE_LIMIT.limit):
        response = auth_client.post(
            "/api/auth/login",
            json={"identifier": identifiers[i % 2], "password": "wrong password"},
        )
        assert response.status_code == 401, response.text

    # Budget exhausted: even the correct password is now delayed (429),
    # from yet another source IP and either identifier form.
    blocked = auth_client.post(
        "/api/auth/login", json={"identifier": "alice", "password": PASSWORD}
    )
    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "rate_limit_exceeded"
    assert blocked.headers.get("retry-after")
