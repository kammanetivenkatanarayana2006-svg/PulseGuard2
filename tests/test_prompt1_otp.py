"""OTP + system mailer tests (mocked mail, fake collections, no email sent)."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

import pytest
from bson import ObjectId
from fastapi.testclient import TestClient
from pydantic import ValidationError
from pymongo.errors import DuplicateKeyError, PyMongoError

import backend.auth as auth_module
import backend.otp as otp_module
from backend.config import Settings
from backend.errors import ApiError
from backend.mailer import (
    ConsoleMailer,
    MailDeliveryError,
    SmtpSystemMailer,
    UnavailableMailer,
    get_system_mailer,
)
from backend.main import create_app
from backend.rate_limit import AUTH_RATE_LIMIT, rule_for_path
from backend.security import decode_access_token, hash_password
from fake_db import FakeDatabase

FAKE_MONGODB_URI = "mongodb://user:fake-test-secret@127.0.0.1:27017"
FAKE_JWT_SECRET = "test-jwt-secret-for-foundation-tests-32"


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "app_env": "test",
        "mongodb_uri": FAKE_MONGODB_URI,
        "jwt_secret": FAKE_JWT_SECRET,
        # Pin explicitly: a developer-local backend/.env may legitimately
        # enable the console fallback, and Settings() would otherwise
        # inherit it via the dotenv source, breaking mailer-selection
        # tests that assume "no fallback unless requested".
        "otp_console_fallback": False,
    }
    values.update(overrides)
    return Settings(**values)


class RecordingMailer:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def send_otp_email(self, recipient: str, code: str) -> None:
        self.sent.append((recipient, code))


async def _noop(_scheduler: Any) -> None:
    return None


async def _noop_register(_scheduler: Any, _settings: Any) -> None:
    return None


@pytest.fixture
def otp_db() -> FakeDatabase:
    return FakeDatabase()


@pytest.fixture
def mailer() -> RecordingMailer:
    return RecordingMailer()


@pytest.fixture
def client(
    monkeypatch: pytest.MonkeyPatch,
    otp_db: FakeDatabase,
    mailer: RecordingMailer,
) -> Iterator[TestClient]:
    def fake_get_collection(name: str):
        return otp_db.get_collection(name)

    monkeypatch.setattr(auth_module, "get_collection", fake_get_collection)
    monkeypatch.setattr(otp_module, "get_collection", fake_get_collection)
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
        notification_job_registrar=_noop_register,
    )
    with TestClient(app) as test_client:
        yield test_client


def _add_user(db: FakeDatabase, email: str = "alice@example.com") -> ObjectId:
    user_id = ObjectId()
    now = datetime.now(timezone.utc)
    db.get_collection("users").documents.append(
        {
            "_id": user_id,
            "username": "alice",
            "email": email,
            "password_hash": "$argon2id$unused",
            "role": "user",
            "status_page_public": False,
            "created_at": now,
            "updated_at": now,
        }
    )
    return user_id


def _send(client: TestClient, email: str = "alice@example.com"):
    return client.post("/api/auth/send-otp", json={"email": email})


def test_valid_otp_flow_issues_jwt_and_consumes_code(client, otp_db, mailer):
    user_id = _add_user(otp_db)
    response = _send(client, "  Alice@Example.COM ")
    assert response.status_code == 200
    assert response.json() == {"status": "accepted"}
    assert len(mailer.sent) == 1
    recipient, code = mailer.sent[0]
    assert recipient == "alice@example.com"
    assert len(code) == 6 and code.isdigit()
    assert code not in response.text

    stored = otp_db.get_collection("otp_codes").documents
    assert len(stored) == 1
    assert stored[0]["code_hash"] != code
    assert stored[0]["attempts"] == 0

    verify = client.post(
        "/api/auth/verify-otp", json={"email": "alice@example.com", "code": code}
    )
    assert verify.status_code == 200
    body = verify.json()
    assert set(body) == {"access_token", "token_type", "expires_in"}
    claims = decode_access_token(body["access_token"], make_settings())
    assert claims.subject == str(user_id)
    # Consumed: reuse fails and the document is gone.
    assert otp_db.get_collection("otp_codes").documents == []
    again = client.post(
        "/api/auth/verify-otp", json={"email": "alice@example.com", "code": code}
    )
    assert again.status_code == 401
    assert "access_token" not in again.text


def test_otp_flow_does_not_log_code(
    monkeypatch: pytest.MonkeyPatch,
    otp_db: FakeDatabase,
    mailer: RecordingMailer,
    caplog: pytest.LogCaptureFixture,
):
    monkeypatch.setattr(otp_module, "get_collection", lambda name: otp_db.get_collection(name))
    _add_user(otp_db)
    with caplog.at_level(logging.INFO):
        asyncio.run(
            otp_module.send_otp_for_email(
                "alice@example.com", make_settings(), mailer=mailer
            )
        )
    assert len(mailer.sent) == 1
    assert mailer.sent[0][1] not in caplog.text


def test_unknown_email_same_public_response_and_no_mail(client, otp_db, mailer):
    known_response = None
    _add_user(otp_db)
    known_response = _send(client, "alice@example.com")
    unknown_response = _send(client, "nobody@example.com")
    assert unknown_response.status_code == known_response.status_code == 200
    assert unknown_response.json() == known_response.json() == {"status": "accepted"}
    assert [r for r, _ in mailer.sent] == ["alice@example.com"]
    emails = [d["email"] for d in otp_db.get_collection("otp_codes").documents]
    assert emails == ["alice@example.com"]


def test_incorrect_otp_counts_attempts_and_locks_after_three(client, otp_db, mailer):
    _add_user(otp_db)
    _send(client)
    _recipient, code = mailer.sent[0]
    wrong = "000000" if code != "000000" else "111111"
    for expected_attempts in (1, 2):
        resp = client.post(
            "/api/auth/verify-otp", json={"email": "alice@example.com", "code": wrong}
        )
        assert resp.status_code == 401
        assert resp.json()["error"]["code"] == "invalid_otp"
        assert "access_token" not in resp.text
        assert otp_db.get_collection("otp_codes").documents[0]["attempts"] == expected_attempts
    # Third wrong attempt exhausts the code. Phase 2: the saturated
    # record is retained (attempts at the cap) with its resend cooldown
    # restarted, instead of being deleted — deletion let an immediate
    # resend mint fresh attempts and bypass the cooldown.
    resp = client.post(
        "/api/auth/verify-otp", json={"email": "alice@example.com", "code": wrong}
    )
    assert resp.status_code == 401
    retained = otp_db.get_collection("otp_codes").documents
    assert len(retained) == 1
    assert retained[0]["attempts"] == otp_module.OTP_MAX_ATTEMPTS
    # ...so even the correct code can no longer be used.
    resp = client.post(
        "/api/auth/verify-otp", json={"email": "alice@example.com", "code": code}
    )
    assert resp.status_code == 401


def test_expired_otp_rejected_and_removed(client, otp_db, mailer):
    _add_user(otp_db)
    _send(client)
    _recipient, code = mailer.sent[0]
    otp_db.get_collection("otp_codes").documents[0]["expires_at"] = (
        datetime.now(timezone.utc) - timedelta(seconds=1)
    )
    resp = client.post(
        "/api/auth/verify-otp", json={"email": "alice@example.com", "code": code}
    )
    assert resp.status_code == 401
    assert otp_db.get_collection("otp_codes").documents == []


def test_resend_cooldown_keeps_original_code(client, otp_db, mailer):
    _add_user(otp_db)
    _send(client)
    first_code = mailer.sent[0][1]
    _send(client)  # within 30s: accepted publicly, nothing new sent
    assert len(mailer.sent) == 1
    verify = client.post(
        "/api/auth/verify-otp", json={"email": "alice@example.com", "code": first_code}
    )
    assert verify.status_code == 200


def test_mail_failure_does_not_delete_newer_concurrent_code(
    monkeypatch: pytest.MonkeyPatch, otp_db: FakeDatabase
):
    monkeypatch.setattr(otp_module, "get_collection", lambda name: otp_db.get_collection(name))
    _add_user(otp_db)
    settings = make_settings()
    now = datetime.now(timezone.utc)
    otp_db.get_collection("otp_codes").documents.append(
        {
            "_id": ObjectId(),
            "email": "alice@example.com",
            "code_hash": otp_module.hash_otp("000000", otp_module._hash_key(settings)),
            "attempts": 0,
            "created_at": now - timedelta(minutes=2),
            "last_sent_at": now - timedelta(minutes=2),
            "expires_at": now + timedelta(minutes=3),
        }
    )

    class BlockingFailingMailer:
        def __init__(self) -> None:
            self.sent: list[str] = []
            self.entered = asyncio.Event()
            self.release = asyncio.Event()

        async def send_otp_email(self, recipient: str, code: str) -> None:
            del recipient
            self.sent.append(code)
            if len(self.sent) == 1:
                self.entered.set()
                await self.release.wait()
                raise MailDeliveryError("simulated delivery failure")

    blocking = BlockingFailingMailer()

    async def exercise() -> None:
        first = asyncio.create_task(
            otp_module.send_otp_for_email("alice@example.com", settings, mailer=blocking)
        )
        await blocking.entered.wait()
        # A second send after the cooldown replaces the first code.
        await otp_module.send_otp_for_email(
            "alice@example.com",
            settings,
            mailer=blocking,
            now=now + timedelta(seconds=31),
        )
        blocking.release.set()
        with pytest.raises(ApiError) as info:
            await first
        assert info.value.code == "email_unavailable"

    asyncio.run(exercise())
    assert len(blocking.sent) == 2
    stored = otp_db.get_collection("otp_codes").documents[0]
    assert otp_module.otp_matches(
        blocking.sent[1], stored["code_hash"], otp_module._hash_key(settings)
    )


def test_concurrent_first_time_sends_race_on_unique_id(
    monkeypatch: pytest.MonkeyPatch, otp_db: FakeDatabase, mailer: RecordingMailer
):
    _add_user(otp_db)
    settings = make_settings()
    real_codes = otp_db.get_collection("otp_codes")
    both_ready = asyncio.Event()
    entered = 0

    class RacingCodes:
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
            if any(d.get("_id") == document.get("_id") for d in real_codes.documents):
                raise DuplicateKeyError("duplicate OTP _id")
            return await real_codes.insert_one(document, *args, **kwargs)

    def racing_get_collection(name: str) -> Any:
        collection = otp_db.get_collection(name)
        return RacingCodes(collection) if name == "otp_codes" else collection

    monkeypatch.setattr(otp_module, "get_collection", racing_get_collection)

    async def exercise() -> None:
        await asyncio.gather(
            otp_module.send_otp_for_email("alice@example.com", settings, mailer=mailer),
            otp_module.send_otp_for_email("alice@example.com", settings, mailer=mailer),
        )

    asyncio.run(exercise())
    assert len(real_codes.documents) == 1
    assert len(mailer.sent) == 1
    assert otp_module.otp_matches(
        mailer.sent[0][1],
        real_codes.documents[0]["code_hash"],
        otp_module._hash_key(settings),
    )


def test_concurrent_resend_compare_and_set_sends_once(
    monkeypatch: pytest.MonkeyPatch, otp_db: FakeDatabase, mailer: RecordingMailer
):
    _add_user(otp_db)
    settings = make_settings()
    now = datetime.now(timezone.utc)
    real_codes = otp_db.get_collection("otp_codes")
    real_codes.documents.append(
        {
            "_id": ObjectId(),
            "email": "alice@example.com",
            "code_hash": otp_module.hash_otp("000000", otp_module._hash_key(settings)),
            "attempts": 0,
            "created_at": now - timedelta(minutes=2),
            "last_sent_at": now - timedelta(minutes=2),
            "expires_at": now + timedelta(minutes=3),
        }
    )
    both_ready = asyncio.Event()
    entered = 0

    class RacingCodes:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

        async def update_one(self, *args: Any, **kwargs: Any) -> Any:
            nonlocal entered
            entered += 1
            if entered == 2:
                both_ready.set()
            await both_ready.wait()
            return await real_codes.update_one(*args, **kwargs)

    def racing_get_collection(name: str) -> Any:
        collection = otp_db.get_collection(name)
        return RacingCodes(collection) if name == "otp_codes" else collection

    monkeypatch.setattr(otp_module, "get_collection", racing_get_collection)

    async def exercise() -> None:
        await asyncio.gather(
            otp_module.send_otp_for_email("alice@example.com", settings, mailer=mailer, now=now),
            otp_module.send_otp_for_email("alice@example.com", settings, mailer=mailer, now=now),
        )

    asyncio.run(exercise())
    assert len(mailer.sent) == 1
    assert otp_module.otp_matches(
        mailer.sent[0][1],
        real_codes.documents[0]["code_hash"],
        otp_module._hash_key(settings),
    )


def test_resend_after_cooldown_sends_new_code(client, otp_db, mailer):
    _add_user(otp_db)
    _send(client)
    stored = otp_db.get_collection("otp_codes").documents[0]
    stored["last_sent_at"] = datetime.now(timezone.utc) - timedelta(seconds=31)
    stored["created_at"] = stored["last_sent_at"]
    _send(client)
    assert len(mailer.sent) == 2
    assert otp_db.get_collection("otp_codes").documents[0]["attempts"] == 0


def test_malformed_code_rejected_by_schema(client, otp_db, mailer):
    _add_user(otp_db)
    _send(client)
    for bad in ("12345", "1234567", "abcdef", 123456):
        resp = client.post(
            "/api/auth/verify-otp", json={"email": "alice@example.com", "code": bad}
        )
        assert resp.status_code == 422
    # Schema rejections must not consume attempts.
    assert otp_db.get_collection("otp_codes").documents[0]["attempts"] == 0


def test_concurrent_correct_verifications_only_one_succeeds(
    monkeypatch: pytest.MonkeyPatch, otp_db: FakeDatabase, mailer: RecordingMailer
):
    def fake_get_collection(name: str):
        return otp_db.get_collection(name)

    monkeypatch.setattr(auth_module, "get_collection", fake_get_collection)
    monkeypatch.setattr(otp_module, "get_collection", fake_get_collection)
    _add_user(otp_db)
    settings = make_settings()
    asyncio.run(otp_module.send_otp_for_email("alice@example.com", settings, mailer=mailer))
    code = mailer.sent[0][1]

    async def race():
        return await asyncio.gather(
            *(
                otp_module.verify_otp_for_email("alice@example.com", code, settings)
                for _ in range(3)
            ),
            return_exceptions=True,
        )

    results = asyncio.run(race())
    successes = [r for r in results if not isinstance(r, Exception)]
    failures = [r for r in results if isinstance(r, ApiError)]
    assert len(successes) == 1
    assert len(failures) == 2
    assert otp_db.get_collection("otp_codes").documents == []


def test_production_console_fallback_disabled_in_settings():
    with pytest.raises(ValidationError):
        make_settings(
            app_env="production",
            mongodb_uri=FAKE_MONGODB_URI,
            jwt_secret=FAKE_JWT_SECRET,
            secret_encryption_keys=None,
            otp_console_fallback=True,
        )


def test_console_mailer_refused_in_production_and_unconfigured():
    import base64

    prod = make_settings(
        app_env="production",
        mongodb_uri=FAKE_MONGODB_URI,
        jwt_secret=FAKE_JWT_SECRET,
        secret_encryption_keys=base64.b64encode(b"m" * 32).decode("ascii"),
        single_instance_attested=True,
        cors_allow_origins="https://app.example.com",
    )
    with pytest.raises(MailDeliveryError):
        ConsoleMailer(prod)
    dev_without_flag = make_settings()
    with pytest.raises(MailDeliveryError):
        ConsoleMailer(dev_without_flag)


def test_unavailable_mailer_and_fallback_selection():
    settings = make_settings()  # no system SMTP, no console fallback
    mailer_obj = get_system_mailer(settings)
    assert isinstance(mailer_obj, UnavailableMailer)
    with pytest.raises(MailDeliveryError):
        asyncio.run(mailer_obj.send_otp_email("a@example.com", "123456"))


def test_development_console_fallback_selects_console_mailer():
    assert isinstance(
        get_system_mailer(make_settings(otp_console_fallback=True)), ConsoleMailer
    )


def test_complete_smtp_configuration_selects_smtp_mailer():
    settings = make_settings(
        system_smtp_host="smtp.example.test",
        system_smtp_port=587,
        system_smtp_username="qa-user",
        system_smtp_password="not-a-real-credential",
        system_smtp_from="qa@example.test",
        system_smtp_use_tls=True,
    )
    assert isinstance(get_system_mailer(settings), SmtpSystemMailer)


def test_incomplete_smtp_configuration_fails_safely():
    settings = make_settings(system_smtp_host="smtp.example.test")
    mailer_obj = get_system_mailer(settings)
    assert isinstance(mailer_obj, UnavailableMailer)
    with pytest.raises(MailDeliveryError):
        asyncio.run(mailer_obj.send_otp_email("a@example.com", "123456"))


def test_production_never_falls_back_to_console():
    import base64

    settings = make_settings(
        app_env="production",
        mongodb_uri=FAKE_MONGODB_URI,
        jwt_secret=FAKE_JWT_SECRET,
        secret_encryption_keys=base64.b64encode(b"m" * 32).decode("ascii"),
        single_instance_attested=True,
        otp_console_fallback=False,
        cors_allow_origins="https://app.example.com",
    )
    assert isinstance(get_system_mailer(settings), UnavailableMailer)


def test_otp_endpoints_use_auth_rate_limit_rule():
    assert rule_for_path("/api/auth/send-otp") == ("auth", AUTH_RATE_LIMIT)
    assert rule_for_path("/api/auth/verify-otp") == ("auth", AUTH_RATE_LIMIT)


def test_generate_otp_format():
    for _ in range(50):
        code = otp_module.generate_otp()
        assert len(code) == 6 and code.isdigit()


# --------------------------------------------------------------- AUD-004


class _FailingMailer:
    """Deterministic SMTP failure with non-public diagnostic text."""

    def __init__(self, *, code: str = "smtp_error", message: str = "SMTP failure: secret-smtp-detail") -> None:
        self.code = code
        self.message = message
        self.sent: list[tuple[str, str]] = []

    async def send_otp_email(self, recipient: str, code: str) -> None:
        self.sent.append((recipient, code))
        raise MailDeliveryError(self.message, code=self.code)


def test_aud004_public_response_identical_across_account_and_smtp_outcomes(
    client, otp_db, mailer, monkeypatch
):
    _add_user(otp_db)
    baseline = _send(client, "never-existed@example.com")
    assert baseline.status_code == 200 and baseline.json() == {"status": "accepted"}

    responses = [_send(client, "alice@example.com")]
    assert len(mailer.sent) == 1
    otp_db.get_collection("otp_codes").documents.clear()

    for mailer_code in ("smtp_error", "smtp_error", "delivery_outcome_unknown"):
        failing = _FailingMailer(
            code=mailer_code,
            message=f"SMTP transport failure: secret-smtp-detail-{mailer_code}",
        )
        monkeypatch.setattr(otp_module, "get_system_mailer", lambda _settings, f=failing: f)
        responses.append(_send(client, "alice@example.com"))
        otp_db.get_collection("otp_codes").documents.clear()

    responses.append(_send(client, "unknown@example.com"))

    for response in responses:
        assert response.status_code == baseline.status_code == 200
        assert response.json() == baseline.json() == {"status": "accepted"}
        assert response.text == baseline.text
        lowered = response.text.lower()
        for forbidden in ("email_unavailable", "smtp", "auth", "not found", "secret-smtp-detail"):
            assert forbidden not in lowered
    assert otp_db.get_collection("otp_codes").documents == []


@pytest.mark.parametrize(
    "mailer_code,label",
    [
        ("smtp_error", "connection refused"),
        ("smtp_error", "authentication failed"),
        ("delivery_outcome_unknown", "timeout while dispatching"),
    ],
)
def test_aud004_smtp_failure_generic_response_cleanup_and_logging(
    client, otp_db, monkeypatch, caplog, mailer_code, label
):
    _add_user(otp_db)
    failing = _FailingMailer(
        code=mailer_code,
        message=f"SMTP {label}: secret-password",
    )
    monkeypatch.setattr(otp_module, "get_system_mailer", lambda _settings: failing)

    with caplog.at_level(logging.INFO):
        response = _send(client)

    assert response.status_code == 200
    assert response.json() == {"status": "accepted"}
    assert "secret-password" not in response.text
    assert "email_unavailable" not in response.text
    assert len(failing.sent) == 1
    attempted_code = failing.sent[0][1]

    # The undelivered code must not remain usable.
    assert otp_db.get_collection("otp_codes").documents == []
    verify = client.post(
        "/api/auth/verify-otp",
        json={"email": "alice@example.com", "code": attempted_code},
    )
    assert verify.status_code == 401
    assert verify.json()["error"]["code"] == "invalid_otp"

    assert f"mailer_code={mailer_code}" in caplog.text
    assert attempted_code not in caplog.text
    assert "secret-password" not in caplog.text
    assert "alice@example.com" not in caplog.text


def test_aud004_nonexistent_and_deleted_account_responses(client, otp_db, mailer):
    unknown = _send(client, "never-existed@example.com")
    _add_user(otp_db, "deleted@example.com")
    otp_db.get_collection("users").documents.clear()  # account deleted
    deleted = _send(client, "deleted@example.com")

    assert unknown.status_code == deleted.status_code == 200
    assert unknown.json() == deleted.json() == {"status": "accepted"}
    assert unknown.text == deleted.text
    assert mailer.sent == []
    assert otp_db.get_collection("otp_codes").documents == []


def test_aud004_rate_limit_applies_to_nonexistent_accounts(client):
    for i in range(AUTH_RATE_LIMIT.limit):
        assert _send(client, f"unknown{i}@example.com").status_code == 200
    limited = _send(client, "one-more@example.com")
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "rate_limit_exceeded"
    assert "Retry-After" in limited.headers


def test_aud004_rate_limit_applies_to_smtp_failures(client, otp_db, monkeypatch):
    _add_user(otp_db)
    failing = _FailingMailer()
    monkeypatch.setattr(otp_module, "get_system_mailer", lambda _settings: failing)

    for _ in range(AUTH_RATE_LIMIT.limit):
        assert _send(client).status_code == 200
        otp_db.get_collection("otp_codes").documents.clear()
    assert len(failing.sent) == AUTH_RATE_LIMIT.limit

    limited = _send(client)
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "rate_limit_exceeded"


def test_aud004_malformed_request_validation_unchanged(client, otp_db):
    _add_user(otp_db)
    bad_email = client.post("/api/auth/send-otp", json={"email": "not-an-email"})
    extra_field = client.post(
        "/api/auth/send-otp", json={"email": "unknown@example.com", "extra": True}
    )
    assert bad_email.status_code == extra_field.status_code == 422
    assert bad_email.json()["error"]["code"] == extra_field.json()["error"]["code"] == "validation_failed"


def test_aud004_global_database_failure_consistent_across_accounts(
    client, otp_db, monkeypatch
):
    _add_user(otp_db)
    users = otp_db.get_collection("users")

    async def failing_find(*args: Any, **kwargs: Any) -> Any:
        raise PyMongoError("database down secret-marker")

    monkeypatch.setattr(users, "find_one", failing_find)
    known = _send(client, "alice@example.com")
    unknown = _send(client, "unknown@example.com")

    assert known.status_code == unknown.status_code == 503
    assert known.json() == unknown.json()
    assert known.json()["error"]["code"] == "database_unavailable"
    assert "database down secret-marker" not in known.text


def test_aud004_missing_signing_key_fails_globally_not_by_account(
    monkeypatch: pytest.MonkeyPatch, otp_db: FakeDatabase
):
    monkeypatch.setattr(otp_module, "get_collection", lambda name: otp_db.get_collection(name))
    _add_user(otp_db)

    class BrokenSettings:
        jwt_secret = None

    errors = []
    for email in ("alice@example.com", "unknown@example.com"):
        with pytest.raises(ApiError) as excinfo:
            asyncio.run(otp_module.send_otp_for_email(email, BrokenSettings()))
        errors.append((excinfo.value.status_code, excinfo.value.code))
    assert errors == [(500, "internal_error"), (500, "internal_error")]


def test_aud004_successful_delivery_verification_and_expiry_preserved(
    client, otp_db, mailer
):
    _add_user(otp_db)
    assert _send(client).json() == {"status": "accepted"}
    assert len(mailer.sent) == 1
    recipient, code = mailer.sent[0]
    assert recipient == "alice@example.com"
    stored = otp_db.get_collection("otp_codes").documents[0]
    assert stored["code_hash"] != code and stored["attempts"] == 0

    verify = client.post(
        "/api/auth/verify-otp", json={"email": "alice@example.com", "code": code}
    )
    assert verify.status_code == 200 and "access_token" in verify.json()
    assert otp_db.get_collection("otp_codes").documents == []

    assert _send(client).status_code == 200
    _, code2 = mailer.sent[1]
    otp_db.get_collection("otp_codes").documents[0]["expires_at"] = (
        datetime.now(timezone.utc) - timedelta(seconds=1)
    )
    expired = client.post(
        "/api/auth/verify-otp", json={"email": "alice@example.com", "code": code2}
    )
    assert expired.status_code == 401
    assert otp_db.get_collection("otp_codes").documents == []


def test_aud004_login_flow_unchanged(client, otp_db):
    _add_user(otp_db)
    otp_db.get_collection("users").documents[0]["password_hash"] = hash_password(
        "correct-horse-battery"
    )
    ok = client.post(
        "/api/auth/login",
        json={"identifier": "alice@example.com", "password": "correct-horse-battery"},
    )
    assert ok.status_code == 200 and "access_token" in ok.json()
    bad = client.post(
        "/api/auth/login",
        json={"identifier": "alice@example.com", "password": "wrong-password"},
    )
    assert bad.status_code == 401


# --------------------------- AUD-004 final hardening: cleanup failure safety


class _BrokenCodes:
    """Injects deterministic database failures on specific OTP operations."""

    def __init__(
        self,
        inner: Any,
        *,
        fail_delete_pending: bool = False,
        fail_mark_failed: bool = False,
        fail_mark_delivered: bool = False,
        fail_insert: bool = False,
    ) -> None:
        self._inner = inner
        self._fail_delete_pending = fail_delete_pending
        self._fail_mark_failed = fail_mark_failed
        self._fail_mark_delivered = fail_mark_delivered
        self._fail_insert = fail_insert

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def insert_one(self, *args: Any, **kwargs: Any) -> Any:
        if self._fail_insert:
            raise PyMongoError("insert down secret-db-detail")
        return await self._inner.insert_one(*args, **kwargs)

    async def delete_one(self, query: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        if self._fail_delete_pending and query.get("delivery_status") == otp_module.OTP_DELIVERY_PENDING:
            raise PyMongoError("cleanup down secret-db-detail")
        return await self._inner.delete_one(query, *args, **kwargs)

    async def update_one(
        self, query: dict[str, Any], update: dict[str, Any], *args: Any, **kwargs: Any
    ) -> Any:
        status = (update.get("$set") or {}).get("delivery_status")
        if self._fail_mark_failed and status == otp_module.OTP_DELIVERY_FAILED:
            raise PyMongoError("failed-status down secret-db-detail")
        if self._fail_mark_delivered and status == otp_module.OTP_DELIVERY_DELIVERED:
            raise PyMongoError("delivered-status down secret-db-detail")
        return await self._inner.update_one(query, update, *args, **kwargs)


@pytest.mark.parametrize(
    "mailer_code,label",
    [
        ("smtp_error", "connection refused"),
        ("smtp_error", "authentication failed"),
        ("delivery_outcome_unknown", "timeout while dispatching"),
    ],
)
def test_aud004_hardening_cleanup_failure_leaves_unverifiable_pending_otp(
    client, otp_db, monkeypatch, caplog, mailer_code, label
):
    _add_user(otp_db)
    unknown_response = _send(client, "unknown@example.com")
    otp_db.get_collection("otp_codes").documents.clear()

    failing = _FailingMailer(
        code=mailer_code,
        message=f"SMTP {label}: secret-smtp-detail",
    )
    monkeypatch.setattr(otp_module, "get_system_mailer", lambda _settings: failing)
    real_codes = otp_db.get_collection("otp_codes")
    broken = _BrokenCodes(
        real_codes,
        fail_delete_pending=True,
        fail_mark_failed=True,
    )
    monkeypatch.setattr(
        otp_module,
        "get_collection",
        lambda name: broken if name == "otp_codes" else otp_db.get_collection(name),
    )

    with caplog.at_level(logging.INFO):
        response = _send(client)

    assert response.status_code == unknown_response.status_code == 200
    assert response.json() == unknown_response.json() == {"status": "accepted"}
    assert response.text == unknown_response.text
    assert "secret-smtp-detail" not in response.text
    assert "secret-db-detail" not in response.text
    assert "email_unavailable" not in response.text

    assert len(failing.sent) == 1
    attempted_code = failing.sent[0][1]
    # Cleanup failed at both stages, yet the residual record is never delivered.
    assert len(real_codes.documents) == 1
    assert real_codes.documents[0]["delivery_status"] == otp_module.OTP_DELIVERY_PENDING
    assert real_codes.documents[0]["attempts"] == 0

    verify = client.post(
        "/api/auth/verify-otp",
        json={"email": "alice@example.com", "code": attempted_code},
    )
    assert verify.status_code == 401
    assert verify.json()["error"]["code"] == "invalid_otp"
    assert "access_token" not in verify.text
    assert real_codes.documents[0]["attempts"] == 0
    assert attempted_code not in caplog.text
    assert "secret-smtp-detail" not in caplog.text
    assert "secret-db-detail" not in caplog.text
    assert f"mailer_code={mailer_code}" in caplog.text


def test_aud004_hardening_cleanup_delete_fails_but_status_marked_failed(
    client, otp_db, monkeypatch
):
    _add_user(otp_db)
    failing = _FailingMailer()
    monkeypatch.setattr(otp_module, "get_system_mailer", lambda _settings: failing)
    real_codes = otp_db.get_collection("otp_codes")
    broken = _BrokenCodes(real_codes, fail_delete_pending=True)
    monkeypatch.setattr(
        otp_module,
        "get_collection",
        lambda name: broken if name == "otp_codes" else otp_db.get_collection(name),
    )

    assert _send(client).status_code == 200
    attempted_code = failing.sent[0][1]
    assert len(real_codes.documents) == 1
    assert real_codes.documents[0]["delivery_status"] == otp_module.OTP_DELIVERY_FAILED

    verify = client.post(
        "/api/auth/verify-otp",
        json={"email": "alice@example.com", "code": attempted_code},
    )
    assert verify.status_code == 401
    assert "access_token" not in verify.text


def test_aud004_hardening_cleanup_success_removes_failed_otp(client, otp_db, monkeypatch):
    _add_user(otp_db)
    failing = _FailingMailer()
    monkeypatch.setattr(otp_module, "get_system_mailer", lambda _settings: failing)

    assert _send(client).status_code == 200
    assert otp_db.get_collection("otp_codes").documents == []
    verify = client.post(
        "/api/auth/verify-otp",
        json={"email": "alice@example.com", "code": failing.sent[0][1]},
    )
    assert verify.status_code == 401


def test_aud004_hardening_verification_status_gate(client, otp_db):
    _add_user(otp_db)
    settings = make_settings()
    key = otp_module._hash_key(settings)
    coll = otp_db.get_collection("otp_codes")
    now = datetime.now(timezone.utc)

    def _insert(status: Any, code: str) -> None:
        doc: dict[str, Any] = {
            "_id": ObjectId(),
            "email": "alice@example.com",
            "code_hash": otp_module.hash_otp(code, key),
            "attempts": 0,
            "created_at": now,
            "last_sent_at": now,
            "expires_at": now + timedelta(minutes=5),
        }
        if status is not None:
            doc["delivery_status"] = status
        coll.documents.append(doc)

    _insert(otp_module.OTP_DELIVERY_PENDING, "111111")
    pending = client.post(
        "/api/auth/verify-otp", json={"email": "alice@example.com", "code": "111111"}
    )
    assert pending.status_code == 401
    assert pending.json()["error"]["code"] == "invalid_otp"
    assert coll.documents[0]["attempts"] == 0

    coll.documents.clear()
    _insert(otp_module.OTP_DELIVERY_FAILED, "222222")
    failed = client.post(
        "/api/auth/verify-otp", json={"email": "alice@example.com", "code": "222222"}
    )
    assert failed.status_code == 401
    assert coll.documents[0]["attempts"] == 0

    coll.documents.clear()
    _insert(otp_module.OTP_DELIVERY_DELIVERED, "333333")
    delivered = client.post(
        "/api/auth/verify-otp", json={"email": "alice@example.com", "code": "333333"}
    )
    assert delivered.status_code == 200 and "access_token" in delivered.json()
    assert coll.documents == []


def test_aud004_hardening_legacy_record_rejected_and_resend_recovers(
    client, otp_db, mailer
):
    _add_user(otp_db)
    settings = make_settings()
    now = datetime.now(timezone.utc)
    coll = otp_db.get_collection("otp_codes")
    coll.documents.append({
        "_id": ObjectId(),
        "email": "alice@example.com",
        "code_hash": otp_module.hash_otp("444444", otp_module._hash_key(settings)),
        "attempts": 0,
        "created_at": now,
        "last_sent_at": now,
        "expires_at": now + timedelta(minutes=5),
    })

    legacy = client.post(
        "/api/auth/verify-otp", json={"email": "alice@example.com", "code": "444444"}
    )
    assert legacy.status_code == 401
    assert coll.documents[0]["attempts"] == 0

    # Legacy records lack delivery status and do not enforce cooldown; a
    # fresh send immediately replaces it with a verifiable delivered code.
    assert _send(client).status_code == 200
    assert len(mailer.sent) == 1
    assert len(coll.documents) == 1
    assert coll.documents[0]["delivery_status"] == otp_module.OTP_DELIVERY_DELIVERED
    fresh = client.post(
        "/api/auth/verify-otp",
        json={"email": "alice@example.com", "code": mailer.sent[0][1]},
    )
    assert fresh.status_code == 200 and "access_token" in fresh.json()


def test_aud004_hardening_delivered_status_confirmation_failure_invalidates_code(
    client, otp_db, monkeypatch, mailer
):
    _add_user(otp_db)
    unknown_response = _send(client, "unknown@example.com")
    otp_db.get_collection("otp_codes").documents.clear()

    real_codes = otp_db.get_collection("otp_codes")
    monkeypatch.setattr(
        otp_module,
        "get_collection",
        lambda name: _BrokenCodes(real_codes, fail_mark_delivered=True)
        if name == "otp_codes"
        else otp_db.get_collection(name),
    )

    response = _send(client)
    assert response.status_code == unknown_response.status_code == 200
    assert response.json() == unknown_response.json() == {"status": "accepted"}
    assert len(mailer.sent) == 1
    attempted_code = mailer.sent[0][1]
    assert real_codes.documents == []
    verify = client.post(
        "/api/auth/verify-otp",
        json={"email": "alice@example.com", "code": attempted_code},
    )
    assert verify.status_code == 401


def test_aud004_hardening_otp_creation_db_failure(client, otp_db, monkeypatch, mailer):
    _add_user(otp_db)
    real_codes = otp_db.get_collection("otp_codes")
    monkeypatch.setattr(
        otp_module,
        "get_collection",
        lambda name: _BrokenCodes(real_codes, fail_insert=True)
        if name == "otp_codes"
        else otp_db.get_collection(name),
    )

    response = _send(client)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "database_unavailable"
    assert "secret-db-detail" not in response.text
    assert mailer.sent == []
    assert real_codes.documents == []


def test_aud004_hardening_verification_db_failure(client, otp_db, monkeypatch, mailer):
    _add_user(otp_db)
    _send(client)
    code = mailer.sent[0][1]
    real_codes = otp_db.get_collection("otp_codes")

    async def failing_find(*args: Any, **kwargs: Any) -> Any:
        raise PyMongoError("verify read down secret-db-detail")

    monkeypatch.setattr(real_codes, "find_one", failing_find)
    verify = client.post(
        "/api/auth/verify-otp", json={"email": "alice@example.com", "code": code}
    )
    assert verify.status_code == 503
    assert verify.json()["error"]["code"] == "database_unavailable"
    assert "secret-db-detail" not in verify.text
    assert "access_token" not in verify.text


def test_aud004_hardening_stale_cleanup_cannot_invalidate_newer_delivered_otp(
    monkeypatch: pytest.MonkeyPatch, otp_db: FakeDatabase, mailer: RecordingMailer
):
    monkeypatch.setattr(otp_module, "get_collection", lambda name: otp_db.get_collection(name))
    _add_user(otp_db)
    settings = make_settings()
    now = datetime.now(timezone.utc)

    class BlockingFailingMailer:
        def __init__(self) -> None:
            self.entered = asyncio.Event()
            self.release = asyncio.Event()
            self.codes: list[str] = []

        async def send_otp_email(self, recipient: str, code: str) -> None:
            del recipient
            self.codes.append(code)
            self.entered.set()
            await self.release.wait()
            raise MailDeliveryError("connection refused", code="smtp_error")

    blocking = BlockingFailingMailer()

    async def exercise() -> None:
        first = asyncio.create_task(
            otp_module.send_otp_for_email("alice@example.com", settings, mailer=blocking, now=now)
        )
        await asyncio.wait_for(blocking.entered.wait(), timeout=1)
        # Newer resend after cooldown succeeds and is marked delivered.
        await otp_module.send_otp_for_email(
            "alice@example.com", settings, mailer=mailer, now=now + timedelta(seconds=31)
        )
        blocking.release.set()
        with pytest.raises(ApiError) as excinfo:
            await first
        assert excinfo.value.code == "email_unavailable"

    asyncio.run(exercise())
    stored = otp_db.get_collection("otp_codes").documents[0]
    assert stored["delivery_status"] == otp_module.OTP_DELIVERY_DELIVERED
    assert otp_module.otp_matches(
        mailer.sent[0][1], stored["code_hash"], otp_module._hash_key(settings)
    )

    async def verify_newer() -> Any:
        return await otp_module.verify_otp_for_email(
            "alice@example.com", mailer.sent[0][1], settings, now=now + timedelta(seconds=32)
        )

    assert asyncio.run(verify_newer()).token_type == "Bearer"
    assert otp_db.get_collection("otp_codes").documents == []


def test_aud004_hardening_stale_delivery_confirmation_cannot_touch_newer_otp(
    monkeypatch: pytest.MonkeyPatch, otp_db: FakeDatabase, mailer: RecordingMailer
):
    monkeypatch.setattr(otp_module, "get_collection", lambda name: otp_db.get_collection(name))
    _add_user(otp_db)
    settings = make_settings()
    now = datetime.now(timezone.utc)

    class SlowSuccessMailer:
        def __init__(self) -> None:
            self.entered = asyncio.Event()
            self.release = asyncio.Event()
            self.code = ""

        async def send_otp_email(self, recipient: str, code: str) -> None:
            del recipient
            self.code = code
            self.entered.set()
            await self.release.wait()

    slow = SlowSuccessMailer()

    async def exercise() -> None:
        first = asyncio.create_task(
            otp_module.send_otp_for_email("alice@example.com", settings, mailer=slow, now=now)
        )
        await asyncio.wait_for(slow.entered.wait(), timeout=1)
        await otp_module.send_otp_for_email(
            "alice@example.com", settings, mailer=mailer, now=now + timedelta(seconds=31)
        )
        slow.release.set()
        with pytest.raises(ApiError) as excinfo:
            await first
        assert excinfo.value.code == "email_unavailable"

    asyncio.run(exercise())
    stored = otp_db.get_collection("otp_codes").documents[0]
    assert stored["delivery_status"] == otp_module.OTP_DELIVERY_DELIVERED
    assert otp_module.otp_matches(
        mailer.sent[0][1], stored["code_hash"], otp_module._hash_key(settings)
    )
    token = asyncio.run(
        otp_module.verify_otp_for_email(
            "alice@example.com", mailer.sent[0][1], settings, now=now + timedelta(seconds=32)
        )
    )
    assert token.token_type == "Bearer"


def test_aud004_hardening_concurrent_resend_and_stale_cleanup_safety(
    monkeypatch: pytest.MonkeyPatch, otp_db: FakeDatabase, mailer: RecordingMailer
):
    _add_user(otp_db)
    settings = make_settings()
    now = datetime.now(timezone.utc)
    real_codes = otp_db.get_collection("otp_codes")
    real_codes.documents.append({
        "_id": ObjectId(),
        "email": "alice@example.com",
        "code_hash": otp_module.hash_otp("000000", otp_module._hash_key(settings)),
        "delivery_status": otp_module.OTP_DELIVERY_DELIVERED,
        "attempts": 0,
        "created_at": now - timedelta(minutes=2),
        "last_sent_at": now - timedelta(minutes=2),
        "expires_at": now + timedelta(minutes=3),
    })
    both_ready = asyncio.Event()
    entered = {"n": 0}

    class RacingCodes:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

        async def update_one(self, *args: Any, **kwargs: Any) -> Any:
            entered["n"] += 1
            if entered["n"] == 2:
                both_ready.set()
            await asyncio.wait_for(both_ready.wait(), timeout=1)
            return await self._inner.update_one(*args, **kwargs)

    monkeypatch.setattr(
        otp_module,
        "get_collection",
        lambda name: RacingCodes(real_codes) if name == "otp_codes" else otp_db.get_collection(name),
    )

    async def exercise() -> None:
        results = await asyncio.gather(
            otp_module.send_otp_for_email(
                "alice@example.com", settings, mailer=mailer, now=now
            ),
            otp_module.send_otp_for_email(
                "alice@example.com", settings, mailer=mailer, now=now
            ),
            return_exceptions=True,
        )
        assert results == [None, None]

    asyncio.run(exercise())
    # Compare-and-set ensures only the winning request mails and marks delivered.
    assert len(mailer.sent) == 1
    assert len(real_codes.documents) == 1
    stored = real_codes.documents[0]
    assert stored["delivery_status"] == otp_module.OTP_DELIVERY_DELIVERED
    assert otp_module.otp_matches(
        mailer.sent[0][1], stored["code_hash"], otp_module._hash_key(settings)
    )

    async def stale_cleanup_attempt() -> tuple[Any, Any]:
        stale = {
            "_id": stored["_id"],
            "code_hash": "stale-code-hash",
            "delivery_status": otp_module.OTP_DELIVERY_PENDING,
        }
        deleted = await real_codes.delete_one(stale)
        updated = await real_codes.update_one(
            stale, {"$set": {"delivery_status": otp_module.OTP_DELIVERY_FAILED}}
        )
        return deleted, updated

    deleted, updated = asyncio.run(stale_cleanup_attempt())
    assert deleted.deleted_count == 0 and updated.matched_count == 0
    assert real_codes.documents[0]["delivery_status"] == otp_module.OTP_DELIVERY_DELIVERED

    token = asyncio.run(
        otp_module.verify_otp_for_email(
            "alice@example.com", mailer.sent[0][1], settings, now=now + timedelta(seconds=1)
        )
    )
    assert token.token_type == "Bearer"


def test_aud004_hardening_expiry_and_attempt_limits_unchanged(
    client, otp_db, mailer
):
    _add_user(otp_db)
    assert _send(client).status_code == 200
    code = mailer.sent[0][1]
    otp_db.get_collection("otp_codes").documents[0]["expires_at"] = (
        datetime.now(timezone.utc) - timedelta(seconds=1)
    )
    assert client.post(
        "/api/auth/verify-otp", json={"email": "alice@example.com", "code": code}
    ).status_code == 401
    assert otp_db.get_collection("otp_codes").documents == []

    otp_db.get_collection("otp_codes").documents.clear()
    assert _send(client).status_code == 200
    code = mailer.sent[1][1]
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(otp_module.OTP_MAX_ATTEMPTS):
        assert client.post(
            "/api/auth/verify-otp", json={"email": "alice@example.com", "code": wrong}
        ).status_code == 401
    # Phase 2: exhausted record retained (saturated, cooldown restarted)
    # rather than deleted; the correct code is still refused below.
    retained = otp_db.get_collection("otp_codes").documents
    assert len(retained) == 1
    assert retained[0]["attempts"] == otp_module.OTP_MAX_ATTEMPTS
    assert client.post(
        "/api/auth/verify-otp", json={"email": "alice@example.com", "code": code}
    ).status_code == 401


def test_aud004_hardening_public_rate_limits_and_login_preserved(
    client, otp_db, monkeypatch
):
    _add_user(otp_db)
    otp_db.get_collection("users").documents[0]["password_hash"] = hash_password(
        "correct-horse-battery"
    )
    baseline = _send(client, "unknown@example.com")
    assert baseline.status_code == 200
    ok = client.post(
        "/api/auth/login",
        json={"identifier": "alice@example.com", "password": "correct-horse-battery"},
    )
    assert ok.status_code == 200 and "access_token" in ok.json()

    broken = _BrokenCodes(
        otp_db.get_collection("otp_codes"),
        fail_delete_pending=True,
        fail_mark_failed=True,
    )
    failing = _FailingMailer(message="SMTP failure: secret-smtp-detail")
    monkeypatch.setattr(otp_module, "get_system_mailer", lambda _settings: failing)
    monkeypatch.setattr(
        otp_module,
        "get_collection",
        lambda name: broken if name == "otp_codes" else otp_db.get_collection(name),
    )

    responses = []
    for i in range(AUTH_RATE_LIMIT.limit - 2):
        if i % 2 == 0:
            responses.append(_send(client, "alice@example.com"))
        else:
            responses.append(_send(client, f"unknown{i}@example.com"))
    for response in responses:
        assert response.status_code == baseline.status_code == 200
        assert response.json() == baseline.json() == {"status": "accepted"}
        assert "secret-smtp-detail" not in response.text
        assert "secret-db-detail" not in response.text

    limited = _send(client, "one-more@example.com")
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "rate_limit_exceeded"


# ---------------------------------------------------------------------------
# Phase 2 abuse-resistance regressions
# ---------------------------------------------------------------------------


def test_otp_exhaustion_does_not_bypass_resend_cooldown(client, otp_db, mailer):
    _add_user(otp_db)
    assert _send(client).status_code == 200
    code = mailer.sent[0][1]
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(otp_module.OTP_MAX_ATTEMPTS):
        assert client.post(
            "/api/auth/verify-otp", json={"email": "alice@example.com", "code": wrong}
        ).status_code == 401

    # Immediate resend: accepted shape, but no new mail while the
    # restarted cooldown runs (Phase 2 retained-record rule).
    before = len(mailer.sent)
    assert _send(client).status_code == 200
    assert len(mailer.sent) == before

    # After the cooldown window passes (simulated by aging last_sent_at),
    # a fresh code is issued normally.
    otp_db.get_collection("otp_codes").documents[0]["last_sent_at"] = (
        datetime.now(timezone.utc) - timedelta(seconds=31)
    )
    assert _send(client).status_code == 200
    assert len(mailer.sent) == before + 1


def test_otp_per_email_send_budget_suppresses_mail(otp_db, mailer, monkeypatch):
    # Direct internal calls with an explicit limiter isolate the
    # per-email budget from the per-IP auth bucket: advancing `now`
    # past each 30s cooldown would otherwise allow unbounded issuance.
    from backend.rate_limit import RateLimiter

    _add_user(otp_db)

    def fake_get_collection(name: str):
        return otp_db.get_collection(name)

    monkeypatch.setattr(otp_module, "get_collection", fake_get_collection)
    settings = make_settings()
    limiter = RateLimiter()
    start = datetime.now(timezone.utc)
    for i in range(10):
        asyncio.run(
            otp_module.send_otp_for_email(
                "alice@example.com",
                settings,
                mailer=mailer,
                now=start + timedelta(seconds=61 * i),
                rate_limiter=limiter,
            )
        )
    assert len(mailer.sent) == 10

    # 11th issuance within the hour is silently suppressed (no mail),
    # even though its cooldown has also elapsed.
    asyncio.run(
        otp_module.send_otp_for_email(
            "alice@example.com",
            settings,
            mailer=mailer,
            now=start + timedelta(seconds=61 * 10),
            rate_limiter=limiter,
        )
    )
    assert len(mailer.sent) == 10
