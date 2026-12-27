"""Welcome / welcome-back login email tests (mocked mail, in-memory DB).

No real SMTP or MongoDB connection is used. The shared ``FakeDatabase``
double models single-document atomicity for ``find_one_and_update`` and
upsert-by-``_id``, which is what first-login detection and delivery
deduplication rely on.
"""

from __future__ import annotations

import asyncio
import logging
import smtplib
import time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any, Iterator, Optional

import pytest
from bson import ObjectId
from fastapi.testclient import TestClient
from pydantic import ValidationError
from pymongo.errors import PyMongoError

import backend.account as account_module
import backend.auth as auth_module
import backend.login_email as login_email_module
import backend.otp as otp_module
from backend.config import Settings
from backend.login_email import (
    LOGIN_EMAIL_MAX_ATTEMPTS,
    LOGIN_EMAIL_RETRY_JOB_ID,
    LOGIN_EMAIL_RETRY_POLL_SECONDS,
    WELCOME_BACK_SUBJECT,
    WELCOME_SUBJECT,
    register_login_email_retry_job,
    render_welcome_back_email,
    render_welcome_email,
    resolve_app_base_url,
    retry_delay_seconds,
    retry_failed_login_notifications,
    send_login_notification,
)
from backend.main import create_app
from backend.mailer import MailDeliveryError, UnavailableMailer, get_system_mailer
from backend.security import hash_password
from fake_db import FakeCollection, FakeDatabase

FAKE_MONGODB_URI = "mongodb://user:fake-test-secret@127.0.0.1:27017"
FAKE_JWT_SECRET = "test-jwt-secret-for-foundation-tests-32"
APP_URL = "https://app.pulseguard.test"
PASSWORD = "correct horse battery staple"


def make_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "app_env": "test",
        "mongodb_uri": FAKE_MONGODB_URI,
        "jwt_secret": FAKE_JWT_SECRET,
        "otp_console_fallback": False,
        "cors_allow_origins": "https://app.example.com",
        "app_base_url": APP_URL,
        "system_smtp_host": "",
        "system_smtp_username": "",
        "system_smtp_password": "",
        "system_smtp_from": "",
    }
    values.update(overrides)
    return Settings(**values)


class RecordingMailer:
    """Fake system mailer that records full EmailMessages and OTP sends."""

    sender = "PulseGuard <no-reply@pulseguard.test>"

    def __init__(self) -> None:
        self.messages: list[EmailMessage] = []
        self.otp_sent: list[tuple[str, str]] = []
        self.message_hook: Any = None
        self.otp_hook: Any = None

    async def send_otp_email(self, recipient: str, code: str) -> None:
        if self.otp_hook is not None:
            await self.otp_hook(recipient, code)
        self.otp_sent.append((recipient, code))

    async def send_message(self, message: EmailMessage) -> None:
        if self.message_hook is not None:
            await self.message_hook(message)
        self.messages.append(message)

    def login_subjects(self) -> list[str]:
        return [str(message["Subject"]) for message in self.messages]

    def html_bodies(self) -> list[str]:
        return [
            message.get_body(preferencelist=("html",)).get_content()
            for message in self.messages
        ]

    def text_bodies(self) -> list[str]:
        return [
            message.get_body(preferencelist=("plain",)).get_content()
            for message in self.messages
        ]


async def _noop(_scheduler: Any) -> None:
    return None


async def _noop_register(_scheduler: Any, _settings: Any) -> None:
    return None


@pytest.fixture
def db() -> FakeDatabase:
    return FakeDatabase()


@pytest.fixture
def mailer() -> RecordingMailer:
    return RecordingMailer()


@pytest.fixture
def client(
    monkeypatch: pytest.MonkeyPatch,
    db: FakeDatabase,
    mailer: RecordingMailer,
) -> Iterator[TestClient]:
    def fake_get_collection(name: str) -> Any:
        return db.get_collection(name)

    monkeypatch.setattr(auth_module, "get_collection", fake_get_collection)
    monkeypatch.setattr(otp_module, "get_collection", fake_get_collection)
    monkeypatch.setattr(account_module, "get_collection", fake_get_collection)
    monkeypatch.setattr(login_email_module, "get_collection", fake_get_collection)
    monkeypatch.setattr(otp_module, "get_system_mailer", lambda _settings: mailer)
    monkeypatch.setattr(login_email_module, "get_system_mailer", lambda _settings: mailer)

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


def _seed_user(
    db: FakeDatabase,
    *,
    username: str = "alice",
    email: str = "alice@example.com",
    password: str = PASSWORD,
    include_first_login_field: bool = True,
    extra: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    user_id = ObjectId()
    now = datetime.now(timezone.utc)
    document: dict[str, Any] = {
        "_id": user_id,
        "username": username,
        "email": email,
        "password_hash": hash_password(password),
        "role": "user",
        "status_page_public": False,
        "created_at": now,
        "updated_at": now,
    }
    if include_first_login_field:
        document["first_login_at"] = None
    if extra:
        document.update(extra)
    db.get_collection("users").documents.append(document)
    return document


def _login(client: TestClient, identifier: str = "alice", password: str = PASSWORD) -> Any:
    return client.post(
        "/api/auth/login",
        json={"identifier": identifier, "password": password},
    )


def _register(client: TestClient, **overrides: Any) -> Any:
    payload: dict[str, Any] = {
        "username": "newbie",
        "email": "newbie@example.com",
        "password": PASSWORD,
    }
    payload.update(overrides)
    return client.post("/api/auth/register", json=payload)


def _user_doc(db: FakeDatabase, user_id: Any) -> dict[str, Any]:
    for document in db.get_collection("users").documents:
        if document.get("_id") == user_id:
            return document
    raise AssertionError("user missing")


# ---------------------------------------------------------------------------
# Templates and application URL configuration
# ---------------------------------------------------------------------------


def test_welcome_email_template_branding_features_links_and_plain_text() -> None:
    subject, html_body, text_body = render_welcome_email(
        "alice", APP_URL, now=datetime(2026, 12, 26, tzinfo=timezone.utc)
    )
    assert subject == WELCOME_SUBJECT == "Welcome to PulseGuard — Your Monitoring Platform Starts Here!"

    for snippet in (
        'lang="en"',
        'name="viewport"',
        "@media only screen and (max-width:480px)",
        "PulseGuard",
        "Monitor &middot; Detect &middot; Alert &middot; Recover",
        "Welcome to PulseGuard!",
        "Hi alice,",
        "Real-time monitoring",
        "Incidents &amp; notifications",
        "Dashboard &amp; analytics",
        "AIOps insights",
        "SLA &amp; remediation",
        "Agent telemetry &amp; security",
        "Getting started",
        "Add your first monitor",
        "Connect notifications",
        "Explore your insights",
        "Review your account",
        f'href="{APP_URL}/dashboard"',
        "Open PulseGuard",
        "Security reminder",
        "PulseGuard will never ask for your password or a verification code by email.",
        f"&copy; 2026 PulseGuard. All rights reserved.",
        "background-color:#04060a",
        "border-radius:18px",
    ):
        assert snippet in html_body, f"missing from HTML: {snippet}"
    # No development URL or sensitive placeholder is embedded.
    assert "localhost" not in html_body.lower()
    assert "127.0.0.1" not in html_body

    for snippet in (
        "PULSEGUARD",
        "Monitor · Detect · Alert · Recover",
        "Welcome to PulseGuard!",
        "Hi alice,",
        "Real-time monitoring:",
        "Incidents & notifications:",
        "AIOps insights:",
        "GETTING STARTED",
        "1. Add your first monitor:",
        f"Open PulseGuard: {APP_URL}/dashboard",
        "SECURITY REMINDER",
        "© 2026 PulseGuard. All rights reserved.",
    ):
        assert snippet in text_body, f"missing from plain text: {snippet}"


def test_welcome_back_email_template_mentions_monitoring_incidents_and_aiops() -> None:
    subject, html_body, text_body = render_welcome_back_email(
        "bob", APP_URL, now=datetime(2026, 3, 1, tzinfo=timezone.utc)
    )
    assert subject == WELCOME_BACK_SUBJECT == "Welcome Back to PulseGuard!"
    for snippet in (
        "Welcome back!",
        "Hi bob,",
        "Welcome back to PulseGuard!",
        "Monitor services",
        "Investigate incidents",
        "Explore AIOps insights",
        f'href="{APP_URL}/dashboard"',
        "Open your dashboard",
        "Security reminder",
        "&copy; 2026 PulseGuard. All rights reserved.",
    ):
        assert snippet in html_body, f"missing from HTML: {snippet}"
    # The welcome-only "Getting started" block is not repeated.
    assert "Getting started" not in html_body
    for snippet in (
        "Welcome back!",
        "Hi bob,",
        "monitor your services, investigate incidents, and explore AIOps insights.",
        "Monitor services:",
        "Investigate incidents:",
        "Explore AIOps insights:",
        f"Open your dashboard: {APP_URL}/dashboard",
        "SECURITY REMINDER",
        "© 2026 PulseGuard. All rights reserved.",
    ):
        assert snippet in text_body, f"missing from plain text: {snippet}"


def test_local_development_base_url_with_trailing_slash_generates_clean_dashboard_links() -> None:
    settings = make_settings(app_env="development", app_base_url="http://localhost:5173/")
    base_url = resolve_app_base_url(settings)
    assert base_url == "http://localhost:5173"

    for render in (render_welcome_email, render_welcome_back_email):
        _subject, html_body, text_body = render("alice", base_url)
        assert f'href="{base_url}/dashboard"' in html_body
        assert f"{base_url}/dashboard" in text_body
        combined = html_body + text_body
        # No duplicated slash and never the default backend API origin.
        assert f"{base_url}//" not in combined
        assert ":8000" not in combined
        assert "app.pulseguard" not in combined


def test_username_is_html_escaped_and_header_safe() -> None:
    subject, html_body, text_body = render_welcome_email(
        'eve</div><script>alert("x")</script>\r\nBcc: attacker@example.com', APP_URL
    )
    assert "<script>alert" not in html_body
    assert "&lt;script&gt;" in html_body
    assert "\r\n" not in text_body
    # Greeting stays on a single line: injected lines collapse into the name.
    greeting = [line for line in text_body.splitlines() if line.startswith("Hi ")][0]
    assert "\r" not in greeting and "\n" not in greeting
    assert subject == WELCOME_SUBJECT


def test_non_string_username_falls_back_to_neutral_greeting() -> None:
    _subject, html_body, text_body = render_welcome_email(None, APP_URL)
    assert "Hi there," in html_body
    assert "Hi there," in text_body


@pytest.mark.parametrize(
    "raw,expected",
    [
        (f"{APP_URL}/", APP_URL),
        (f"{APP_URL}/pulseguard/", f"{APP_URL}/pulseguard"),
        ("  https://app.example.com  ", "https://app.example.com"),
        ("http://localhost:5173", "http://localhost:5173"),  # allowed in non-production
    ],
)
def test_resolve_app_base_url_normalizes_valid_values(raw: str, expected: str) -> None:
    settings = make_settings(app_base_url=raw)
    assert resolve_app_base_url(settings) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "app.example.com",
        "ftp://app.example.com",
        "javascript:alert(1)",
        "https://user:secret@app.example.com",
        "https://app.example.com/?next=/dashboard",
        "https://app.example.com/#frag",
        "https://app.example.com\nBcc: x@example.com",
    ],
)
def test_settings_reject_malformed_app_base_urls(raw: str) -> None:
    with pytest.raises(ValidationError):
        make_settings(app_base_url=raw)


@pytest.mark.parametrize("raw", ["", "   ", None])
def test_blank_app_base_url_is_unset_not_an_error(raw: Optional[str]) -> None:
    assert make_settings(app_base_url=raw).app_base_url is None


def test_production_rejects_loopback_base_url_and_unavailable_url_fails_safe() -> None:
    production_base: dict[str, Any] = {
        "app_env": "production",
        "mongodb_uri": FAKE_MONGODB_URI,
        "jwt_secret": FAKE_JWT_SECRET,
        "single_instance_attested": True,
    }
    import base64

    production_base["secret_encryption_keys"] = base64.b64encode(b"k" * 32).decode("ascii")
    for unsafe in (
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "https://LOCALHOST",
        "https://localhost.",
        "https://app.localhost",
        "https://127.0.0.2",
        "https://10.0.0.5",
        "https://192.168.1.10",
        "https://[::1]",
        "https://[::ffff:127.0.0.1]",
        "https://0.0.0.0",
        "http://app.example.com",  # plaintext HTTP rejected in production
    ):
        with pytest.raises(ValidationError):
            make_settings(**production_base, app_base_url=unsafe)
    production = make_settings(**production_base, app_base_url="https://app.example.com")
    assert resolve_app_base_url(production) == "https://app.example.com"
    # Defence in depth: the resolver also refuses unsafe production URLs
    # even if validation was bypassed via model_copy.
    for unsafe in (
        "http://localhost:5173",
        "https://localhost.",
        "https://10.0.0.5",
        "https://[::ffff:127.0.0.1]",
        "http://app.example.com",
    ):
        bypass = production.model_copy(update={"app_base_url": unsafe})
        assert resolve_app_base_url(bypass) is None


def test_missing_base_url_skips_email_and_does_not_consume_first_login(
    client: TestClient, db: FakeDatabase, mailer: RecordingMailer
) -> None:
    user = _seed_user(db)
    original_settings = client.app.state.settings
    # simulate a missing base URL at delivery time (fail safe)
    client.app.state.settings = make_settings(app_base_url=None)
    login = _login(client)
    assert login.status_code == 200
    assert mailer.messages == []
    assert _user_doc(db, user["_id"]).get("first_login_at") is None
    assert db.get_collection("login_notifications").documents == []

    # Once configuration is valid the account still gets its first welcome.
    client.app.state.settings = original_settings
    assert _login(client).status_code == 200
    assert mailer.login_subjects() == [WELCOME_SUBJECT]
    assert isinstance(_user_doc(db, user["_id"]).get("first_login_at"), datetime)


# ---------------------------------------------------------------------------
# First-login behaviour (password login)
# ---------------------------------------------------------------------------


def test_registration_does_not_authenticate_or_send_until_first_login(
    client: TestClient, db: FakeDatabase, mailer: RecordingMailer
) -> None:
    registered = _register(client)
    assert registered.status_code == 201
    body = registered.json()
    assert "access_token" not in body
    assert set(body) == {"id", "username", "email", "role", "status_page_public"}
    stored = db.get_collection("users").documents[0]
    assert stored["first_login_at"] is None
    assert mailer.messages == []
    assert db.get_collection("login_notifications").documents == []

    first_login = _login(client, "newbie", PASSWORD)
    assert first_login.status_code == 200
    assert set(first_login.json()) == {"access_token", "token_type", "expires_in"}
    assert mailer.login_subjects() == [WELCOME_SUBJECT]
    message = mailer.messages[0]
    assert message["To"] == "newbie@example.com"
    assert message["From"] == RecordingMailer.sender
    assert "Hi newbie," in mailer.html_bodies()[0]
    assert "Hi newbie," in mailer.text_bodies()[0]
    assert "Welcome to PulseGuard!" in mailer.html_bodies()[0]
    assert isinstance(_user_doc(db, stored["_id"]).get("first_login_at"), datetime)


def test_new_user_gets_one_welcome_then_welcome_back_emails(
    client: TestClient, db: FakeDatabase, mailer: RecordingMailer
) -> None:
    user = _seed_user(db)

    first = _login(client, "alice@example.com")
    assert first.status_code == 200
    assert mailer.login_subjects() == [WELCOME_SUBJECT]
    first_login_at = _user_doc(db, user["_id"])["first_login_at"]
    assert isinstance(first_login_at, datetime)
    assert mailer.messages[0]["To"] == "alice@example.com"
    assert "Hi alice," in mailer.html_bodies()[0]
    assert f'href="{APP_URL}/dashboard"' in mailer.html_bodies()[0]

    second = _login(client, "alice")
    assert second.status_code == 200
    assert mailer.login_subjects() == [WELCOME_SUBJECT, WELCOME_BACK_SUBJECT]
    assert _user_doc(db, user["_id"])["first_login_at"] == first_login_at
    back_html = mailer.html_bodies()[1]
    assert "Welcome back!" in back_html
    assert "Hi alice," in back_html
    assert "Explore AIOps insights" in back_html
    assert "Open your dashboard" in back_html
    assert "Hi alice," in mailer.text_bodies()[1]

    third = _login(client, "alice@example.com")
    assert third.status_code == 200
    assert mailer.login_subjects() == [
        WELCOME_SUBJECT,
        WELCOME_BACK_SUBJECT,
        WELCOME_BACK_SUBJECT,
    ]
    records = db.get_collection("login_notifications").documents
    assert sorted(r["kind"] for r in records) == ["welcome", "welcome_back", "welcome_back"]
    assert all(r["status"] == "sent" and r["error"] is None for r in records)
    assert all("recipient" not in r for r in records)
    # Delivery records never store the email address or message body.
    serialized = repr(records)
    assert "alice@example.com" not in serialized
    assert "Welcome to PulseGuard!" not in serialized


def test_first_login_state_persists_in_database_across_a_new_app_instance(
    db: FakeDatabase, mailer: RecordingMailer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fresh app (simulating a restart) reads the persisted field."""

    def fake_get_collection(name: str) -> Any:
        return db.get_collection(name)

    monkeypatch.setattr(auth_module, "get_collection", fake_get_collection)
    monkeypatch.setattr(login_email_module, "get_collection", fake_get_collection)
    monkeypatch.setattr(login_email_module, "get_system_mailer", lambda _settings: mailer)
    user = _seed_user(db)

    async def initialize() -> None:
        return None

    async def shutdown() -> None:
        return None

    def build_app() -> Any:
        return create_app(
            settings=make_settings(),
            database_initializer=initialize,
            database_shutdown=shutdown,
            monitor_jobs_reconciler=_noop,
            notification_job_registrar=_noop_register,
        )

    with TestClient(build_app()) as first_client:
        assert _login(first_client).status_code == 200
    assert mailer.login_subjects() == [WELCOME_SUBJECT]
    persisted = _user_doc(db, user["_id"])["first_login_at"]
    assert isinstance(persisted, datetime)

    with TestClient(build_app()) as second_client:
        # A different in-process app still sees "already logged in".
        assert _login(second_client).status_code == 200
    assert mailer.login_subjects() == [WELCOME_SUBJECT, WELCOME_BACK_SUBJECT]
    assert _user_doc(db, user["_id"])["first_login_at"] == persisted


def test_existing_account_without_first_login_field_is_handled_safely(
    client: TestClient, db: FakeDatabase, mailer: RecordingMailer
) -> None:
    legacy = _seed_user(db, include_first_login_field=False)
    assert "first_login_at" not in legacy

    first = _login(client)
    assert first.status_code == 200
    assert mailer.login_subjects() == [WELCOME_SUBJECT]
    assert isinstance(_user_doc(db, legacy["_id"])["first_login_at"], datetime)

    second = _login(client)
    assert second.status_code == 200
    assert mailer.login_subjects() == [WELCOME_SUBJECT, WELCOME_BACK_SUBJECT]


def test_null_first_login_field_on_legacy_document_is_treated_as_never_logged_in(
    client: TestClient, db: FakeDatabase, mailer: RecordingMailer
) -> None:
    user = _seed_user(db, extra={"first_login_at": None})
    assert _login(client).status_code == 200
    assert mailer.login_subjects() == [WELCOME_SUBJECT]
    assert isinstance(_user_doc(db, user["_id"])["first_login_at"], datetime)


def test_failed_password_attempts_send_no_email_and_do_not_set_first_login(
    client: TestClient, db: FakeDatabase, mailer: RecordingMailer
) -> None:
    user = _seed_user(db)
    wrong = _login(client, "alice@example.com", "definitely wrong password")
    unknown = _login(client, "nobody@example.com", "definitely wrong password")
    assert wrong.status_code == 401
    assert unknown.status_code == 401
    assert wrong.json() == unknown.json()
    assert mailer.messages == []
    assert _user_doc(db, user["_id"])["first_login_at"] is None
    assert db.get_collection("login_notifications").documents == []

    # The same account still receives its welcome on the first real success.
    assert _login(client, "alice").status_code == 200
    assert mailer.login_subjects() == [WELCOME_SUBJECT]


def test_concurrent_first_logins_never_send_duplicate_welcome_emails(
    db: FakeDatabase, mailer: RecordingMailer
) -> None:
    user = _seed_user(db)
    settings = make_settings()

    async def race() -> list[Any]:
        return await asyncio.gather(
            *(
                send_login_notification(
                    user_id=user["_id"],
                    settings=settings,
                    users=db.get_collection("users"),
                    deliveries=db.get_collection("login_notifications"),
                    mailer=mailer,
                    event_id=f"concurrent-{index}",
                )
                for index in range(6)
            )
        )

    asyncio.run(race())
    subjects = mailer.login_subjects()
    assert subjects.count(WELCOME_SUBJECT) == 1
    assert subjects.count(WELCOME_BACK_SUBJECT) == 5
    records = db.get_collection("login_notifications").documents
    assert sum(1 for record in records if record["kind"] == "welcome") == 1
    assert _user_doc(db, user["_id"])["first_login_at"] is not None


def test_concurrent_welcome_claim_bypass_attempts_still_send_one_welcome(
    db: FakeDatabase, mailer: RecordingMailer
) -> None:
    """Even if every task were forced down the 'first login' branch, the
    deterministic delivery-record key allows only one welcome email."""
    user = _seed_user(db)
    settings = make_settings()
    users = db.get_collection("users")
    deliveries = db.get_collection("login_notifications")
    original = users.find_one_and_update

    async def always_first(query: Any, update: Any, *args: Any, **kwargs: Any) -> Any:
        result = await original({"_id": user["_id"]}, update, *args, **kwargs)
        # Force the next caller to also observe "never logged in".
        _user_doc(db, user["_id"])["first_login_at"] = None
        return result

    users.find_one_and_update = always_first  # type: ignore[method-assign]

    async def race() -> None:
        await asyncio.gather(
            *(
                send_login_notification(
                    user_id=user["_id"],
                    settings=settings,
                    users=users,
                    deliveries=deliveries,
                    mailer=mailer,
                    event_id=f"evt-{index}",
                )
                for index in range(4)
            )
        )

    asyncio.run(race())
    assert mailer.login_subjects() == [WELCOME_SUBJECT]
    assert len(deliveries.documents) == 1
    assert deliveries.documents[0]["_id"] == f"welcome:{user['_id']}"


def test_retried_delivery_task_with_same_event_id_does_not_duplicate(
    client: TestClient, db: FakeDatabase, mailer: RecordingMailer
) -> None:
    user = _seed_user(db)
    assert _login(client).status_code == 200  # welcome
    assert _login(client).status_code == 200  # first welcome-back
    assert mailer.login_subjects() == [WELCOME_SUBJECT, WELCOME_BACK_SUBJECT]

    settings = make_settings()
    kwargs: dict[str, Any] = {
        "user_id": user["_id"],
        "settings": settings,
        "users": db.get_collection("users"),
        "deliveries": db.get_collection("login_notifications"),
        "mailer": mailer,
        "event_id": "same-login-event",
    }
    first = asyncio.run(send_login_notification(**kwargs))
    retry = asyncio.run(send_login_notification(**kwargs))
    assert first is not None
    assert retry is None
    assert mailer.login_subjects().count(WELCOME_BACK_SUBJECT) == 2


# ---------------------------------------------------------------------------
# OTP login integration
# ---------------------------------------------------------------------------


def _request_otp_and_code(client: TestClient, mailer: RecordingMailer, email: str) -> str:
    before = len(mailer.otp_sent)
    response = client.post("/api/auth/send-otp", json={"email": email})
    assert response.status_code == 200
    assert response.json() == {"status": "accepted"}
    assert len(mailer.otp_sent) == before + 1
    return mailer.otp_sent[-1][1]


def test_otp_login_first_sends_welcome_and_subsequent_send_welcome_back(
    client: TestClient, db: FakeDatabase, mailer: RecordingMailer
) -> None:
    user = _seed_user(db, email="alice@example.com")
    code = _request_otp_and_code(client, mailer, "alice@example.com")
    assert mailer.messages == []  # sending a code is not a login

    verify = client.post(
        "/api/auth/verify-otp", json={"email": "alice@example.com", "code": code}
    )
    assert verify.status_code == 200
    assert set(verify.json()) == {"access_token", "token_type", "expires_in"}
    assert mailer.login_subjects() == [WELCOME_SUBJECT]
    assert mailer.messages[0]["To"] == "alice@example.com"
    assert "Hi alice," in mailer.html_bodies()[0]
    assert isinstance(_user_doc(db, user["_id"])["first_login_at"], datetime)
    # OTP code is never part of the login email.
    assert code not in mailer.html_bodies()[0]
    assert code not in mailer.text_bodies()[0]

    # cooldown record was consumed with the code; request a fresh one
    code2 = _request_otp_and_code(client, mailer, "alice@example.com")
    verify2 = client.post(
        "/api/auth/verify-otp", json={"email": "alice@example.com", "code": code2}
    )
    assert verify2.status_code == 200
    assert mailer.login_subjects() == [WELCOME_SUBJECT, WELCOME_BACK_SUBJECT]
    assert "Welcome back!" in mailer.html_bodies()[1]


def test_first_password_login_then_otp_login_sends_welcome_back(
    client: TestClient, db: FakeDatabase, mailer: RecordingMailer
) -> None:
    _seed_user(db, email="alice@example.com")
    assert _login(client).status_code == 200
    assert mailer.login_subjects() == [WELCOME_SUBJECT]

    code = _request_otp_and_code(client, mailer, "alice@example.com")
    verify = client.post(
        "/api/auth/verify-otp", json={"email": "alice@example.com", "code": code}
    )
    assert verify.status_code == 200
    assert mailer.login_subjects() == [WELCOME_SUBJECT, WELCOME_BACK_SUBJECT]


def test_invalid_and_expired_otps_send_no_email_and_leave_state_untouched(
    client: TestClient, db: FakeDatabase, mailer: RecordingMailer
) -> None:
    user = _seed_user(db, email="alice@example.com")
    code = _request_otp_and_code(client, mailer, "alice@example.com")
    assert mailer.messages == []
    wrong = "000000" if code != "000000" else "111111"
    bad = client.post(
        "/api/auth/verify-otp", json={"email": "alice@example.com", "code": wrong}
    )
    assert bad.status_code == 401
    assert mailer.messages == []
    assert _user_doc(db, user["_id"])["first_login_at"] is None

    # Expired code (even though marked delivered) is rejected with no email.
    codes = db.get_collection("otp_codes")
    codes.documents.clear()
    expired_code = "123456"
    codes.documents.append(
        {
            "_id": f"otp:alice@example.com",
            "email": "alice@example.com",
            "code_hash": otp_module.hash_otp(expired_code, otp_module._hash_key(make_settings())),
            "delivery_status": otp_module.OTP_DELIVERY_DELIVERED,
            "attempts": 0,
            "created_at": datetime.now(timezone.utc) - timedelta(minutes=10),
            "last_sent_at": datetime.now(timezone.utc) - timedelta(minutes=10),
            "expires_at": datetime.now(timezone.utc) - timedelta(minutes=5),
        }
    )
    expired = client.post(
        "/api/auth/verify-otp", json={"email": "alice@example.com", "code": expired_code}
    )
    assert expired.status_code == 401
    assert mailer.messages == []
    assert _user_doc(db, user["_id"])["first_login_at"] is None

    # A subsequent valid code still delivers the first-login welcome.
    fresh_code = _request_otp_and_code(client, mailer, "alice@example.com")
    ok = client.post(
        "/api/auth/verify-otp", json={"email": "alice@example.com", "code": fresh_code}
    )
    assert ok.status_code == 200
    assert mailer.login_subjects() == [WELCOME_SUBJECT]


def test_otp_login_does_not_resolve_recipient_from_request_body(
    client: TestClient, db: FakeDatabase, mailer: RecordingMailer
) -> None:
    _seed_user(db, username="alice", email="alice@example.com")
    # Extra fields on the verification body are rejected by the schema.
    code = _request_otp_and_code(client, mailer, "alice@example.com")
    tampered = client.post(
        "/api/auth/verify-otp",
        json={
            "email": "alice@example.com",
            "code": code,
            "email_to": "attacker@example.com",
            "notify_email": "attacker@example.com",
        },
    )
    assert tampered.status_code == 422
    assert mailer.messages == []
    # The untouched legitimate request still goes only to the stored address.
    ok = client.post(
        "/api/auth/verify-otp", json={"email": "alice@example.com", "code": code}
    )
    assert ok.status_code == 200
    assert [m["To"] for m in mailer.messages] == ["alice@example.com"]


def test_login_recipient_is_the_stored_verified_email_not_a_pending_change(
    client: TestClient, db: FakeDatabase, mailer: RecordingMailer
) -> None:
    user = _seed_user(db, email="alice@example.com")
    db.get_collection("email_change_requests").documents.append(
        {
            "_id": ObjectId(),
            "user_id": user["_id"],
            "new_email": "unverified-new@example.com",
            "delivery_status": "delivered",
            "expires_at": datetime.now(timezone.utc) + timedelta(minutes=5),
        }
    )
    # A login payload cannot redirect the notification address either.
    response = client.post(
        "/api/auth/login",
        json={
            "identifier": "alice",
            "password": PASSWORD,
            "email": "attacker@example.com",
        },
    )
    assert response.status_code == 422  # extra fields forbidden
    assert mailer.messages == []
    assert _login(client).status_code == 200
    assert [m["To"] for m in mailer.messages] == ["alice@example.com"]
    assert "unverified-new@example.com" not in repr(mailer.messages)


# ---------------------------------------------------------------------------
# Delivery failures, timeouts and deduplication
# ---------------------------------------------------------------------------


def test_smtp_failure_does_not_fail_login_and_logs_only_safe_codes(
    client: TestClient,
    db: FakeDatabase,
    mailer: RecordingMailer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    user = _seed_user(db)
    secret_detail = "smtp-secret-password-and-token"

    async def fail(_message: EmailMessage) -> None:
        raise MailDeliveryError(f"SMTP said: {secret_detail}", code="smtp_error")

    mailer.message_hook = fail
    with caplog.at_level(logging.INFO):
        response = _login(client)

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"access_token", "token_type", "expires_in"}
    assert body["access_token"]
    assert isinstance(_user_doc(db, user["_id"])["first_login_at"], datetime)

    text = caplog.text
    assert "kind=welcome" in text
    assert "mailer_code=smtp_error" in text
    for forbidden in (
        "alice@example.com",
        "alice",
        secret_detail,
        PASSWORD,
        body["access_token"],
        WELCOME_SUBJECT,
    ):
        assert forbidden not in text
    assert secret_detail not in response.text

    records = db.get_collection("login_notifications").documents
    assert len(records) == 1
    assert records[0]["kind"] == "welcome"
    assert records[0]["status"] == "failed"
    assert records[0]["error"] == "smtp_error"
    assert records[0]["sent_at"] is None
    assert isinstance(records[0]["next_attempt_at"], datetime)
    assert records[0]["attempts"] == 1

    # The next real login is correctly treated as a returning login.
    mailer.message_hook = None
    assert _login(client).status_code == 200
    assert mailer.login_subjects() == [WELCOME_BACK_SUBJECT]
    records = db.get_collection("login_notifications").documents
    assert sum(1 for r in records if r["kind"] == "welcome") == 1


def test_unavailable_mailer_skips_safely_without_affecting_login(
    client: TestClient, db: FakeDatabase, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    user = _seed_user(db)
    monkeypatch.setattr(
        login_email_module, "get_system_mailer", lambda _settings: UnavailableMailer()
    )
    with caplog.at_level(logging.INFO):
        response = _login(client)
    assert response.status_code == 200
    # Unconfigured mail must not burn the account's first-login welcome.
    assert _user_doc(db, user["_id"]).get("first_login_at") is None
    assert "mailer is not configured" in caplog.text
    assert "alice@example.com" not in caplog.text
    assert db.get_collection("login_notifications").documents == []


def test_unexpected_mailer_exception_is_contained_and_logged_without_details(
    client: TestClient, db: FakeDatabase, mailer: RecordingMailer, caplog: pytest.LogCaptureFixture
) -> None:
    user = _seed_user(db)

    async def boom(_message: EmailMessage) -> None:
        raise RuntimeError("secret-smtp-detail-should-not-leak")

    mailer.message_hook = boom
    with caplog.at_level(logging.INFO):
        response = _login(client)
    assert response.status_code == 200
    assert response.json()["token_type"] == "Bearer"
    assert "mailer_code=delivery_error" in caplog.text
    assert "kind=welcome" in caplog.text
    assert "secret-smtp-detail-should-not-leak" not in caplog.text
    assert "alice@example.com" not in caplog.text
    assert "secret-smtp-detail-should-not-leak" not in response.text
    assert isinstance(_user_doc(db, user["_id"])["first_login_at"], datetime)
    assert mailer.messages == []
    records = db.get_collection("login_notifications").documents
    assert records[0]["status"] == "failed"
    assert records[0]["error"] == "delivery_error"
    assert records[0]["next_attempt_at"] is None


def test_delivery_timeout_is_bounded_and_recorded(
    db: FakeDatabase, mailer: RecordingMailer, caplog: pytest.LogCaptureFixture
) -> None:
    _seed_user(db)
    user_doc = db.get_collection("users").documents[0]

    async def hang(_message: EmailMessage) -> None:
        await asyncio.sleep(30)

    mailer.message_hook = hang
    started = time.monotonic()
    with caplog.at_level(logging.INFO):
        result = asyncio.run(
            send_login_notification(
                user_id=user_doc["_id"],
                settings=make_settings(),
                users=db.get_collection("users"),
                deliveries=db.get_collection("login_notifications"),
                mailer=mailer,
                event_id="slow-login",
                timeout_seconds=0.15,
            )
        )
    elapsed = time.monotonic() - started
    assert result is not None
    assert elapsed < 2.0, f"timeout not bounded: {elapsed:.2f}s"
    assert "timed out" in caplog.text
    assert "alice@example.com" not in caplog.text
    records = db.get_collection("login_notifications").documents
    assert len(records) == 1
    assert records[0]["status"] == "failed"
    assert records[0]["error"] == "timeout"
    # Ambiguous timeout outcomes are never auto-retried (duplicate risk).
    assert records[0]["next_attempt_at"] is None
    # The same key cannot be retried into a duplicate after a timeout.
    mailer.message_hook = None
    retry = asyncio.run(
        send_login_notification(
            user_id=user_doc["_id"],
            settings=make_settings(),
            users=db.get_collection("users"),
            deliveries=db.get_collection("login_notifications"),
            mailer=mailer,
            event_id="slow-login",
            timeout_seconds=0.15,
        )
    )
    assert retry is None
    assert mailer.messages == []


def test_delivery_tracking_failure_fails_closed_without_sending(
    client: TestClient,
    db: FakeDatabase,
    mailer: RecordingMailer,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_user(db)

    class FailingDeliveries(FakeCollection):
        async def update_one(self, *args: Any, **kwargs: Any) -> Any:
            raise PyMongoError("secret-db-detail")

    failing = FailingDeliveries()
    base = auth_module.get_collection

    def routed(name: str) -> Any:
        if name == login_email_module.LOGIN_NOTIFICATIONS_COLLECTION:
            return failing
        return base(name)

    monkeypatch.setattr(auth_module, "get_collection", routed)
    with caplog.at_level(logging.INFO):
        response = _login(client)
    assert response.status_code == 200
    assert mailer.messages == []
    assert "delivery tracking unavailable" in caplog.text
    assert "alice@example.com" not in caplog.text
    assert "secret-db-detail" not in caplog.text


def test_account_lookup_failure_during_notification_never_breaks_login(
    db: FakeDatabase, mailer: RecordingMailer
) -> None:
    user = _seed_user(db)

    class BrokenUsers(FakeCollection):
        async def find_one(self, *args: Any, **kwargs: Any) -> Any:
            raise PyMongoError("database-secret")

    result = asyncio.run(
        send_login_notification(
            user_id=user["_id"],
            settings=make_settings(),
            users=BrokenUsers(),
            deliveries=db.get_collection("login_notifications"),
            mailer=mailer,
        )
    )
    assert result is None
    assert mailer.messages == []


def test_deleted_account_receives_no_login_email(
    db: FakeDatabase, mailer: RecordingMailer
) -> None:
    result = asyncio.run(
        send_login_notification(
            user_id=ObjectId(),
            settings=make_settings(),
            users=db.get_collection("users"),
            deliveries=db.get_collection("login_notifications"),
            mailer=mailer,
        )
    )
    assert result is None
    assert mailer.messages == []
    assert db.get_collection("login_notifications").documents == []


def test_malformed_or_injected_stored_email_is_not_used(
    db: FakeDatabase, mailer: RecordingMailer, caplog: pytest.LogCaptureFixture
) -> None:
    for bad_email in (
        "alice@example.com\r\nBcc: attacker@example.com",
        "alice@example.com, attacker@example.com",
        "not-an-email",
        "",
    ):
        db.get_collection("users").documents.clear()
        user = _seed_user(db, email="placeholder@example.com")
        user["email"] = bad_email
        with caplog.at_level(logging.INFO):
            result = asyncio.run(
                send_login_notification(
                    user_id=user["_id"],
                    settings=make_settings(),
                    users=db.get_collection("users"),
                    deliveries=db.get_collection("login_notifications"),
                    mailer=mailer,
                )
            )
        assert result is None
        assert mailer.messages == []
        assert "attacker@example.com" not in caplog.text
        assert "no valid account email" in caplog.text
        # Invalid recipient must not consume the account's first-login welcome.
        assert user.get("first_login_at") is None


def test_logout_and_token_revocation_still_work_with_login_emails_enabled(
    client: TestClient, db: FakeDatabase, mailer: RecordingMailer
) -> None:
    _seed_user(db)
    login = _login(client)
    assert login.status_code == 200
    token = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/me", headers=headers).status_code == 200
    logout = client.post("/api/auth/logout", headers=headers)
    assert logout.status_code == 204
    assert client.get("/api/me", headers=headers).status_code == 401
    assert mailer.login_subjects() == [WELCOME_SUBJECT]


def test_internal_otp_verification_without_background_tasks_still_issues_token(
    client: TestClient, db: FakeDatabase, mailer: RecordingMailer
) -> None:
    """verify_otp_for_email keeps its return contract for direct callers."""
    _seed_user(db, email="alice@example.com")
    settings = make_settings()
    asyncio.run(
        otp_module.send_otp_for_email("alice@example.com", settings, mailer=mailer)
    )
    code = mailer.otp_sent[0][1]
    result = asyncio.run(
        otp_module.verify_otp_for_email("alice@example.com", code, settings)
    )
    assert result.token_type == "Bearer"
    assert result.access_token
    # No background task was supplied, so no login email is scheduled.
    assert mailer.messages == []


# ---------------------------------------------------------------------------
# Deliverability headers and the real SmtpSystemMailer code path
# ---------------------------------------------------------------------------


def test_login_email_has_date_and_message_id_headers_without_recipient_leak() -> None:
    subject, html_body, text_body = render_welcome_email("alice", APP_URL)
    message = login_email_module._build_message(
        sender="PulseGuard <no-reply@pulseguard.test>",
        recipient="alice@example.com",
        subject=subject,
        html_body=html_body,
        text_body=text_body,
    )
    assert message["Date"]
    assert str(message["Message-ID"]).endswith("@pulseguard.test>")
    assert message["Auto-Submitted"] == "auto-generated"
    assert message["To"] == "alice@example.com"
    assert message.get_content_type() == "multipart/alternative"
    parts = [part.get_content_type() for part in message.walk()]
    assert "text/plain" in parts and "text/html" in parts


class _FakeSMTP:
    instances: list["_FakeSMTP"] = []
    fail_stage: Optional[str] = None

    def __init__(self, host: str, port: int, timeout: float) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self.starttls_context: Any = None
        self.login_args: Optional[tuple[str, str]] = None
        self.sent: list[EmailMessage] = []
        self.quit_called = False
        self.closed = False
        _FakeSMTP.instances.append(self)
        if _FakeSMTP.fail_stage == "connect":
            raise OSError("connection refused secret-host-detail")

    def starttls(self, context: Any = None) -> None:
        self.starttls_context = context
        if _FakeSMTP.fail_stage == "starttls":
            raise OSError("tls failure secret-detail")

    def login(self, username: str, password: str) -> None:
        self.login_args = (username, password)
        if _FakeSMTP.fail_stage == "login":
            raise smtplib.SMTPAuthenticationError(535, b"bad credentials secret")

    def send_message(self, message: EmailMessage) -> None:
        if _FakeSMTP.fail_stage == "send_smtp":
            raise smtplib.SMTPSenderRefused(550, b"rejected", "sender")
        if _FakeSMTP.fail_stage == "send_unknown":
            raise OSError("connection reset secret-detail")
        self.sent.append(message)

    def quit(self) -> None:
        self.quit_called = True


def _smtp_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "app_env": "test",
        "mongodb_uri": FAKE_MONGODB_URI,
        "jwt_secret": FAKE_JWT_SECRET,
        "otp_console_fallback": False,
        "app_base_url": APP_URL,
        "system_smtp_host": "smtp.pulseguard.test",
        "system_smtp_port": 587,
        "system_smtp_username": "mailer@pulseguard.test",
        "system_smtp_password": "smtp-secret-password",
        "system_smtp_from": "PulseGuard <no-reply@pulseguard.test>",
        "system_smtp_use_tls": True,
    }
    values.update(overrides)
    return Settings(**values)


def test_real_smtp_mailer_submits_welcome_email_over_starttls(
    db: FakeDatabase, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import backend.mailer as mailer_module

    _FakeSMTP.instances.clear()
    _FakeSMTP.fail_stage = None
    monkeypatch.setattr(mailer_module.smtplib, "SMTP", _FakeSMTP)
    user = _seed_user(db)
    settings = _smtp_settings()

    with caplog.at_level(logging.INFO):
        result = asyncio.run(
            send_login_notification(
                user_id=user["_id"],
                settings=settings,
                users=db.get_collection("users"),
                deliveries=db.get_collection("login_notifications"),
                mailer=get_system_mailer(settings),
                event_id="smtp-success",
            )
        )
    assert result is not None
    assert len(_FakeSMTP.instances) == 1
    connection = _FakeSMTP.instances[0]
    assert (connection.host, connection.port, connection.timeout) == (
        "smtp.pulseguard.test",
        587,
        5,
    )
    assert connection.starttls_context is not None
    assert connection.starttls_context.verify_mode == 2  # ssl.CERT_REQUIRED
    assert connection.starttls_context.check_hostname is True
    assert connection.login_args == ("mailer@pulseguard.test", "smtp-secret-password")
    assert connection.quit_called is True
    assert len(connection.sent) == 1
    message = connection.sent[0]
    assert message["To"] == "alice@example.com"
    assert message["From"] == "PulseGuard <no-reply@pulseguard.test>"
    assert message["Subject"] == WELCOME_SUBJECT
    assert message["Date"]
    assert str(message["Message-ID"]).endswith("@pulseguard.test>")
    html_body = message.get_body(preferencelist=("html",)).get_content()
    text_body = message.get_body(preferencelist=("plain",)).get_content()
    assert f'href="{APP_URL}/dashboard"' in html_body
    assert f"Open PulseGuard: {APP_URL}/dashboard" in text_body
    assert "smtp-secret-password" not in html_body + text_body

    records = db.get_collection("login_notifications").documents
    assert records[0]["status"] == "sent"
    assert records[0]["next_attempt_at"] is None
    # Safe logs: no credentials, recipient, subject or token.
    for forbidden in (
        "smtp-secret-password",
        "mailer@pulseguard.test",
        "alice@example.com",
        WELCOME_SUBJECT,
    ):
        assert forbidden not in caplog.text


@pytest.mark.parametrize(
    "stage,expected_error",
    [
        ("connect", "smtp_error"),
        ("starttls", "smtp_error"),
        ("login", "smtp_error"),
        ("send_smtp", "smtp_error"),
        ("send_unknown", "delivery_outcome_unknown"),
    ],
)
def test_real_smtp_mailer_failures_are_safely_classified(
    db: FakeDatabase,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    stage: str,
    expected_error: str,
) -> None:
    import backend.mailer as mailer_module

    _FakeSMTP.instances.clear()
    _FakeSMTP.fail_stage = stage
    monkeypatch.setattr(mailer_module.smtplib, "SMTP", _FakeSMTP)
    user = _seed_user(db)
    settings = _smtp_settings()
    try:
        with caplog.at_level(logging.INFO):
            result = asyncio.run(
                send_login_notification(
                    user_id=user["_id"],
                    settings=settings,
                    users=db.get_collection("users"),
                    deliveries=db.get_collection("login_notifications"),
                    mailer=get_system_mailer(settings),
                    event_id=f"stage-{stage}",
                )
            )
    finally:
        _FakeSMTP.fail_stage = None
    assert result is not None
    record = db.get_collection("login_notifications").documents[0]
    assert record["status"] == "failed"
    assert record["error"] == expected_error
    if expected_error == "smtp_error":
        assert isinstance(record["next_attempt_at"], datetime)
    else:
        assert record["next_attempt_at"] is None
    for forbidden in (
        "smtp-secret-password",
        "alice@example.com",
        "bad credentials secret",
        "secret-host-detail",
        "secret-detail",
    ):
        assert forbidden not in caplog.text


# ---------------------------------------------------------------------------
# Bounded persistent retry for definitive SMTP failures
# ---------------------------------------------------------------------------


def _seed_failed_welcome(
    db: FakeDatabase,
    *,
    error_code: str = "smtp_error",
    next_attempt_at: Optional[datetime] = None,
    attempts: int = 1,
    kind: str = "welcome",
    event_id: str = "evt-1",
) -> dict[str, Any]:
    user = _seed_user(db, extra={"first_login_at": datetime.now(timezone.utc)})
    now = datetime.now(timezone.utc)
    record = {
        "_id": f"welcome:{user['_id']}" if kind == "welcome" else f"login:{user['_id']}:{event_id}",
        "user_id": user["_id"],
        "event_id": event_id,
        "kind": kind,
        "status": "failed",
        "attempts": attempts,
        "error": error_code,
        "created_at": now,
        "sent_at": None,
        "completed_at": now,
        "last_attempt_at": now,
        "next_attempt_at": next_attempt_at if next_attempt_at is not None else now - timedelta(seconds=1),
        "lease_until": None,
    }
    db.get_collection("login_notifications").documents.append(record)
    return user


def test_retry_delay_is_bounded_exponential() -> None:
    assert retry_delay_seconds(1) == 60
    assert retry_delay_seconds(2) == 240
    assert retry_delay_seconds(3) == 960
    assert retry_delay_seconds(4) == 3600  # capped at LOGIN_EMAIL_RETRY_MAX_SECONDS
    assert retry_delay_seconds(5) == 3600
    assert retry_delay_seconds(50) == 3600
    assert LOGIN_EMAIL_MAX_ATTEMPTS == 4


def test_failed_welcome_is_retried_once_and_preserves_welcome_kind(
    db: FakeDatabase, mailer: RecordingMailer, caplog: pytest.LogCaptureFixture
) -> None:
    user = _seed_user(db)
    settings = make_settings()
    now = datetime.now(timezone.utc)

    async def fail(_message: EmailMessage) -> None:
        raise MailDeliveryError("secret smtp detail", code="smtp_error")

    mailer.message_hook = fail
    asyncio.run(
        send_login_notification(
            user_id=user["_id"],
            settings=settings,
            users=db.get_collection("users"),
            deliveries=db.get_collection("login_notifications"),
            mailer=mailer,
            event_id="evt-retry",
            now=now,
        )
    )
    record = db.get_collection("login_notifications").documents[0]
    assert record["kind"] == "welcome"
    assert record["status"] == "failed"
    assert isinstance(record["next_attempt_at"], datetime)
    assert record["attempts"] == 1
    assert mailer.messages == []

    # Not due yet: worker does nothing.
    mailer.message_hook = None
    assert (
        asyncio.run(
            retry_failed_login_notifications(
                settings,
                now=now + timedelta(seconds=30),
                users=db.get_collection("users"),
                deliveries=db.get_collection("login_notifications"),
                mailer=mailer,
            )
        )
        == 0
    )
    assert mailer.messages == []

    # Due: retry sends the Welcome email even though first_login_at is set.
    with caplog.at_level(logging.INFO):
        attempted = asyncio.run(
            retry_failed_login_notifications(
                settings,
                now=now + timedelta(seconds=61),
                users=db.get_collection("users"),
                deliveries=db.get_collection("login_notifications"),
                mailer=mailer,
            )
        )
    assert attempted == 1
    assert mailer.login_subjects() == [WELCOME_SUBJECT]
    assert mailer.messages[0]["To"] == "alice@example.com"
    record = db.get_collection("login_notifications").documents[0]
    assert record["status"] == "sent"
    assert record["error"] is None
    assert record["attempts"] == 2
    assert record["next_attempt_at"] is None
    assert isinstance(record["sent_at"], datetime)
    # Safe log; retry success did not duplicate or leak.
    assert "kind=welcome" in caplog.text
    assert "alice@example.com" not in caplog.text

    # A further poll cannot deliver it again.
    assert (
        asyncio.run(
            retry_failed_login_notifications(
                settings,
                now=now + timedelta(hours=2),
                users=db.get_collection("users"),
                deliveries=db.get_collection("login_notifications"),
                mailer=mailer,
            )
        )
        == 0
    )
    assert mailer.login_subjects() == [WELCOME_SUBJECT]


def test_retry_preserves_welcome_back_kind_and_event_dedupe(
    db: FakeDatabase, mailer: RecordingMailer
) -> None:
    _seed_failed_welcome(db, kind="welcome_back", event_id="evt-back")
    settings = make_settings()
    attempted = asyncio.run(
        retry_failed_login_notifications(
            settings,
            users=db.get_collection("users"),
            deliveries=db.get_collection("login_notifications"),
            mailer=mailer,
        )
    )
    assert attempted == 1
    assert mailer.login_subjects() == [WELCOME_BACK_SUBJECT]
    assert "Welcome back!" in mailer.html_bodies()[0]


def test_retries_are_bounded_then_stop_permanently(
    db: FakeDatabase, mailer: RecordingMailer
) -> None:
    _seed_failed_welcome(db, event_id="evt-bounded")
    settings = make_settings()

    async def fail(_message: EmailMessage) -> None:
        raise MailDeliveryError("refused", code="smtp_error")

    mailer.message_hook = fail
    base = datetime.now(timezone.utc) + timedelta(days=1)
    # Attempt 2 (initial was attempt 1) fails -> next delay 240s
    assert (
        asyncio.run(
            retry_failed_login_notifications(
                settings,
                now=base,
                users=db.get_collection("users"),
                deliveries=db.get_collection("login_notifications"),
                mailer=mailer,
            )
        )
        == 1
    )
    record = db.get_collection("login_notifications").documents[0]
    assert record["attempts"] == 2
    assert record["status"] == "failed"
    assert record["next_attempt_at"] == base + timedelta(seconds=240)
    # Not due before the delay.
    assert (
        asyncio.run(
            retry_failed_login_notifications(
                settings,
                now=base + timedelta(seconds=239),
                users=db.get_collection("users"),
                deliveries=db.get_collection("login_notifications"),
                mailer=mailer,
            )
        )
        == 0
    )
    # Attempt 3 fails -> delay 960s
    assert (
        asyncio.run(
            retry_failed_login_notifications(
                settings,
                now=base + timedelta(seconds=240),
                users=db.get_collection("users"),
                deliveries=db.get_collection("login_notifications"),
                mailer=mailer,
            )
        )
        == 1
    )
    record = db.get_collection("login_notifications").documents[0]
    assert record["attempts"] == 3
    assert record["next_attempt_at"] == base + timedelta(seconds=240 + 960)
    # Attempt 4 (max) fails -> terminal, no further retry scheduled.
    assert (
        asyncio.run(
            retry_failed_login_notifications(
                settings,
                now=base + timedelta(seconds=1200),
                users=db.get_collection("users"),
                deliveries=db.get_collection("login_notifications"),
                mailer=mailer,
            )
        )
        == 1
    )
    record = db.get_collection("login_notifications").documents[0]
    assert record["attempts"] == LOGIN_EMAIL_MAX_ATTEMPTS
    assert record["status"] == "failed"
    assert record["next_attempt_at"] is None
    assert (
        asyncio.run(
            retry_failed_login_notifications(
                settings,
                now=base + timedelta(days=30),
                users=db.get_collection("users"),
                deliveries=db.get_collection("login_notifications"),
                mailer=mailer,
            )
        )
        == 0
    )


def test_ambiguous_outcomes_are_never_retried(
    db: FakeDatabase, mailer: RecordingMailer
) -> None:
    for error_code in ("timeout", "delivery_outcome_unknown", "delivery_error"):
        db.get_collection("login_notifications").documents.clear()
        db.get_collection("users").documents.clear()
        _seed_failed_welcome(db, error_code=error_code, attempts=2)
        record = db.get_collection("login_notifications").documents[0]
        # Terminal ambiguity: no next_attempt_at is scheduled.
        record["next_attempt_at"] = None
        attempted = asyncio.run(
            retry_failed_login_notifications(
                make_settings(),
                users=db.get_collection("users"),
                deliveries=db.get_collection("login_notifications"),
                mailer=mailer,
            )
        )
        assert attempted == 0
        assert mailer.messages == []


def test_stale_inflight_claim_is_marked_unknown_and_not_resent(
    db: FakeDatabase, mailer: RecordingMailer
) -> None:
    _seed_failed_welcome(db, event_id="evt-stale")
    now = datetime.now(timezone.utc)
    record = db.get_collection("login_notifications").documents[0]
    record.update(
        {
            "status": "sending",
            "lease_until": now - timedelta(seconds=1),
            "attempts": 2,
        }
    )
    attempted = asyncio.run(
        retry_failed_login_notifications(
            make_settings(),
            now=now,
            users=db.get_collection("users"),
            deliveries=db.get_collection("login_notifications"),
            mailer=mailer,
        )
    )
    assert attempted == 0
    assert mailer.messages == []
    assert record["status"] == "failed"
    assert record["error"] == "delivery_outcome_unknown"
    assert record["next_attempt_at"] is None


def test_concurrent_retry_workers_claim_one_notification(
    db: FakeDatabase, mailer: RecordingMailer
) -> None:
    _seed_failed_welcome(db, event_id="evt-concurrent")
    settings = make_settings()

    async def slow_ok(_message: EmailMessage) -> None:
        await asyncio.sleep(0.05)

    mailer.message_hook = slow_ok

    async def race() -> list[int]:
        return await asyncio.gather(
            *(
                retry_failed_login_notifications(
                    settings,
                    users=db.get_collection("users"),
                    deliveries=db.get_collection("login_notifications"),
                    mailer=mailer,
                )
                for _ in range(5)
            )
        )

    results = asyncio.run(race())
    assert sum(results) == 1
    assert mailer.login_subjects() == [WELCOME_SUBJECT]


def test_retry_skips_deleted_account_and_invalid_recipient_without_resending(
    db: FakeDatabase, mailer: RecordingMailer
) -> None:
    user = _seed_failed_welcome(db, event_id="evt-deleted")
    db.get_collection("users").documents.clear()
    attempted = asyncio.run(
        retry_failed_login_notifications(
            make_settings(),
            users=db.get_collection("users"),
            deliveries=db.get_collection("login_notifications"),
            mailer=mailer,
        )
    )
    assert attempted == 1
    assert mailer.messages == []
    record = db.get_collection("login_notifications").documents[0]
    assert record["status"] == "failed"
    assert record["error"] == "account_unavailable"
    assert record["next_attempt_at"] is None

    # Invalid recipient is likewise permanent and not retried.
    db.get_collection("login_notifications").documents.clear()
    db.get_collection("users").documents.clear()
    _seed_failed_welcome(db, event_id="evt-bad-email")
    db.get_collection("users").documents[0]["email"] = "not-an-email"
    attempted = asyncio.run(
        retry_failed_login_notifications(
            make_settings(),
            users=db.get_collection("users"),
            deliveries=db.get_collection("login_notifications"),
            mailer=mailer,
        )
    )
    assert attempted == 1
    assert mailer.messages == []
    record = db.get_collection("login_notifications").documents[0]
    assert record["error"] == "recipient_unavailable"
    assert record["next_attempt_at"] is None


def test_retry_skips_when_base_url_or_mailer_unavailable_and_schedules_bounded_retry(
    db: FakeDatabase, mailer: RecordingMailer
) -> None:
    _seed_failed_welcome(db, event_id="evt-config")
    settings = make_settings(app_base_url=None)
    attempted = asyncio.run(
        retry_failed_login_notifications(
            settings,
            users=db.get_collection("users"),
            deliveries=db.get_collection("login_notifications"),
            mailer=mailer,
        )
    )
    assert attempted == 1
    assert mailer.messages == []
    record = db.get_collection("login_notifications").documents[0]
    assert record["error"] == "app_base_url_unavailable"
    assert isinstance(record["next_attempt_at"], datetime)

    # Next due attempt with mailer unavailable records a retryable failure.
    db.get_collection("login_notifications").documents.clear()
    _seed_failed_welcome(db, event_id="evt-config2")
    attempted = asyncio.run(
        retry_failed_login_notifications(
            make_settings(),
            users=db.get_collection("users"),
            deliveries=db.get_collection("login_notifications"),
            mailer=UnavailableMailer(),
        )
    )
    assert attempted == 1
    assert mailer.messages == []
    record = db.get_collection("login_notifications").documents[0]
    assert record["error"] == "mailer_unavailable"
    assert isinstance(record["next_attempt_at"], datetime)


def test_retry_database_claim_failure_never_raises(
    db: FakeDatabase, mailer: RecordingMailer, caplog: pytest.LogCaptureFixture
) -> None:
    class BrokenDeliveries(FakeCollection):
        async def update_many(self, *args: Any, **kwargs: Any) -> Any:
            raise PyMongoError("db-secret-detail")

    with caplog.at_level(logging.INFO):
        attempted = asyncio.run(
            retry_failed_login_notifications(
                make_settings(),
                users=db.get_collection("users"),
                deliveries=BrokenDeliveries(),
                mailer=mailer,
            )
        )
    assert attempted == 0
    assert "db-secret-detail" not in caplog.text

    class BrokenClaim(FakeCollection):
        async def update_many(self, *args: Any, **kwargs: Any) -> Any:
            return await super().update_many(*args, **kwargs)

        async def find_one_and_update(self, *args: Any, **kwargs: Any) -> Any:
            raise PyMongoError("claim-secret-detail")

    with caplog.at_level(logging.INFO):
        attempted = asyncio.run(
            retry_failed_login_notifications(
                make_settings(),
                users=db.get_collection("users"),
                deliveries=BrokenClaim(),
                mailer=mailer,
            )
        )
    assert attempted == 0
    assert "claim-secret-detail" not in caplog.text


def test_retry_after_smtp_failure_recovers_missed_welcome_and_no_duplicates(
    client: TestClient,
    db: FakeDatabase,
    mailer: RecordingMailer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end regression for the known limitation: a failed welcome is
    still recoverable via the persistent retry worker, while subsequent
    logins send welcome-back as usual."""

    async def fail(_message: EmailMessage) -> None:
        raise MailDeliveryError("smtp down", code="smtp_error")

    mailer.message_hook = fail
    _seed_user(db)
    assert _login(client).status_code == 200
    assert mailer.messages == []
    record = db.get_collection("login_notifications").documents[0]
    assert record["kind"] == "welcome"
    assert record["status"] == "failed"
    due = record["next_attempt_at"]
    assert isinstance(due, datetime)

    # Fix the mailer and let the retry worker run once at/after due time.
    mailer.message_hook = None
    monkeypatch.setattr(
        login_email_module, "get_collection", db.get_collection
    )
    attempted = asyncio.run(
        retry_failed_login_notifications(
            make_settings(),
            now=due + timedelta(seconds=1),
            users=db.get_collection("users"),
            deliveries=db.get_collection("login_notifications"),
            mailer=mailer,
        )
    )
    assert attempted == 1
    assert mailer.login_subjects() == [WELCOME_SUBJECT]
    assert db.get_collection("login_notifications").documents[0]["status"] == "sent"

    # Next genuine login still gets welcome-back; totals stay 1 welcome + 1 back.
    assert _login(client).status_code == 200
    assert mailer.login_subjects() == [WELCOME_SUBJECT, WELCOME_BACK_SUBJECT]
    assert _login(client).status_code == 200
    assert mailer.login_subjects().count(WELCOME_SUBJECT) == 1


def test_register_login_email_retry_job_is_idempotent() -> None:
    class FakeTrigger:
        def __init__(self, interval: timedelta) -> None:
            self.interval = interval

    class FakeJob:
        def __init__(self, seconds: int) -> None:
            self.trigger = FakeTrigger(timedelta(seconds=seconds))

    class FakeScheduler:
        def __init__(self) -> None:
            self.jobs: dict[str, FakeJob] = {}
            self.added: list[dict[str, Any]] = []
            self.rescheduled: list[tuple[str, int]] = []

        def get_job(self, job_id: str) -> Optional[FakeJob]:
            return self.jobs.get(job_id)

        def add_job(self, func: Any, trigger: str, **kwargs: Any) -> None:
            self.added.append({"func": func, "trigger": trigger, **kwargs})
            self.jobs[kwargs["id"]] = FakeJob(kwargs["seconds"])

        def reschedule_job(self, job_id: str, **kwargs: Any) -> None:
            self.rescheduled.append((job_id, kwargs["seconds"]))
            self.jobs[job_id] = FakeJob(kwargs["seconds"])

    scheduler = FakeScheduler()
    settings = make_settings()
    asyncio.run(register_login_email_retry_job(scheduler, settings))
    asyncio.run(register_login_email_retry_job(scheduler, settings))
    assert len(scheduler.added) == 1
    assert scheduler.added[0]["id"] == LOGIN_EMAIL_RETRY_JOB_ID
    assert scheduler.added[0]["seconds"] == LOGIN_EMAIL_RETRY_POLL_SECONDS
    assert scheduler.added[0]["func"] is retry_failed_login_notifications
    assert scheduler.added[0]["max_instances"] == 1
    assert scheduler.added[0]["coalesce"] is True
    # A changed interval is rescheduled in place; no duplicate job.
    scheduler.jobs[LOGIN_EMAIL_RETRY_JOB_ID] = FakeJob(10)
    asyncio.run(register_login_email_retry_job(scheduler, settings))
    assert len(scheduler.added) == 1
    assert scheduler.rescheduled == [
        (LOGIN_EMAIL_RETRY_JOB_ID, LOGIN_EMAIL_RETRY_POLL_SECONDS)
    ]
    # None scheduler is a safe no-op.
    asyncio.run(register_login_email_retry_job(None, settings))
