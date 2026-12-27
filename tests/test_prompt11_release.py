"""Prompt 11 release-gap tests: mocked SMTP delivery (no real mail),
audit-retention documentation invariants, and remediation UI-related
backend regression checks already covered elsewhere.

SMTP staging verification: no dedicated staging mailbox/credentials are
available in this environment, so live delivery was NOT performed. These
tests exercise the real SmtpSystemMailer code path against a mocked
smtplib transport (connection, STARTTLS, auth, message construction,
failure and timeout handling) without sending email.
"""

from __future__ import annotations

import asyncio
import ssl
import time
from typing import Any

import pytest

import backend.mailer as mailer_module
from backend.config import Settings
from backend.mailer import MailDeliveryError, SmtpSystemMailer

FAKE_MONGODB_URI = "mongodb://user:fake-test-secret@127.0.0.1:27017"
FAKE_JWT_SECRET = "test-jwt-secret-for-foundation-tests-32"
SMTP_PASSWORD = "smtp-staging-password-secret"


def _settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "app_env": "test",
        "mongodb_uri": FAKE_MONGODB_URI,
        "jwt_secret": FAKE_JWT_SECRET,
        "system_smtp_host": "smtp.staging.invalid",
        "system_smtp_port": 587,
        "system_smtp_username": "staging-user",
        "system_smtp_password": SMTP_PASSWORD,
        "system_smtp_from": "no-reply@staging.invalid",
        "system_smtp_use_tls": True,
    }
    values.update(overrides)
    return Settings(**values)


class _FakeSmtp:
    instances: list["_FakeSmtp"] = []

    def __init__(self, host: str, port: int, timeout: float | None = None) -> None:
        self.host, self.port, self.timeout = host, port, timeout
        self.started_tls = False
        self.tls_context: ssl.SSLContext | None = None
        self.events: list[str] = []
        self.login_args: tuple[str, str] | None = None
        self.message: Any = None
        self.quit_called = False
        self.behaviour: str = "ok"
        _FakeSmtp.instances.append(self)

    def starttls(self, context: ssl.SSLContext | None = None) -> None:
        self.events.append("starttls")
        if self.behaviour == "starttls_fail":
            raise OSError("starttls rejected")
        self.started_tls = True
        self.tls_context = context

    def login(self, username: str, password: str) -> None:
        self.events.append("login")
        if self.behaviour == "login_fail":
            raise OSError(f"auth failed for {username}:{password}")  # deliberately noisy
        self.login_args = (username, password)

    def send_message(self, message: Any) -> None:
        if self.behaviour == "slow":
            time.sleep(0.5)
        if self.behaviour == "send_fail":
            raise OSError("connection reset")
        self.message = message

    def quit(self) -> None:
        self.quit_called = True


@pytest.fixture
def fake_smtp(monkeypatch: pytest.MonkeyPatch):
    _FakeSmtp.instances = []
    monkeypatch.setattr(mailer_module.smtplib, "SMTP", _FakeSmtp)
    return _FakeSmtp


def test_smtp_delivery_path_with_mocked_transport(fake_smtp):
    mailer = SmtpSystemMailer(_settings())
    asyncio.run(mailer.send_otp_email("staging@example.com", "123456"))
    server = fake_smtp.instances[0]
    assert server.host == "smtp.staging.invalid" and server.port == 587
    assert server.timeout == mailer_module.CONNECT_TIMEOUT_SECONDS
    assert server.started_tls is True
    assert isinstance(server.tls_context, ssl.SSLContext)
    assert server.tls_context.verify_mode == ssl.CERT_REQUIRED
    assert server.tls_context.check_hostname is True
    assert server.events[:2] == ["starttls", "login"]
    assert server.login_args == ("staging-user", SMTP_PASSWORD)
    assert server.message["Subject"] == "PulseGuard verification code"
    assert server.message["To"] == "staging@example.com"
    body = server.message.get_content()
    assert "123456" in body and "5 minutes" in body
    assert server.quit_called is True


def test_starttls_failure_prevents_authentication_and_is_safe(fake_smtp, monkeypatch):
    def failing_tls_factory(host, port, timeout=None):
        server = _FakeSmtp(host, port, timeout)
        server.behaviour = "starttls_fail"
        return server

    monkeypatch.setattr(mailer_module.smtplib, "SMTP", failing_tls_factory)
    mailer = SmtpSystemMailer(_settings())
    with pytest.raises(MailDeliveryError) as exc_info:
        asyncio.run(mailer.send_otp_email("staging@example.com", "123456"))
    server = fake_smtp.instances[0]
    assert server.events == ["starttls"]
    assert server.login_args is None
    assert server.message is None
    assert server.quit_called is True
    message = str(exc_info.value)
    for secret in (SMTP_PASSWORD, "staging-user", "smtp.staging.invalid", "123456"):
        assert secret not in message


def test_smtp_failure_is_safe_without_credential_leakage(fake_smtp, monkeypatch):
    def failing_factory(host, port, timeout=None):
        server = _FakeSmtp(host, port, timeout)
        server.behaviour = "login_fail"
        return server

    monkeypatch.setattr(mailer_module.smtplib, "SMTP", failing_factory)
    mailer = SmtpSystemMailer(_settings())
    with pytest.raises(MailDeliveryError) as exc_info:
        asyncio.run(mailer.send_otp_email("staging@example.com", "123456"))
    message = str(exc_info.value)
    for secret in (SMTP_PASSWORD, "staging-user", "smtp.staging.invalid", "123456"):
        assert secret not in message


def test_smtp_timeout_is_safe(fake_smtp, monkeypatch):
    def slow_factory(host, port, timeout=None):
        server = _FakeSmtp(host, port, timeout)
        server.behaviour = "slow"
        return server

    monkeypatch.setattr(mailer_module.smtplib, "SMTP", slow_factory)
    monkeypatch.setattr(mailer_module, "TOTAL_TIMEOUT_SECONDS", 0.05)
    mailer = SmtpSystemMailer(_settings())
    with pytest.raises(MailDeliveryError):
        asyncio.run(mailer.send_otp_email("staging@example.com", "123456"))


def test_smtp_send_failure_reports_unknown_outcome(fake_smtp, monkeypatch):
    def failing_send_factory(host, port, timeout=None):
        server = _FakeSmtp(host, port, timeout)
        server.behaviour = "send_fail"
        return server

    monkeypatch.setattr(mailer_module.smtplib, "SMTP", failing_send_factory)
    mailer = SmtpSystemMailer(_settings())
    with pytest.raises(MailDeliveryError) as exc_info:
        asyncio.run(mailer.send_otp_email("staging@example.com", "123456"))
    assert exc_info.value.code == "delivery_outcome_unknown"


def test_smtp_unconfigured_is_unavailable():
    from backend.mailer import UnavailableMailer, get_system_mailer
    assert isinstance(get_system_mailer(_settings(system_smtp_host=None)), UnavailableMailer)


def test_audit_retention_documented_no_ttl_added():
    """Retention policy is documented only; no automatic deletion exists."""
    from pathlib import Path
    doc = Path(__file__).resolve().parent.parent / "docs" / "SECURITY_OPERATIONS.md"
    assert doc.exists(), "audit-retention policy must be documented"
    text = doc.read_text(encoding="utf-8")
    for needle in ("remediation_executions", "notifications", "incidents", "retention"):
        assert needle in text
