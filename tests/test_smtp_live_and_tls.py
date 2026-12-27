"""SMTP live-test gating + implicit-TLS (port 465) mailer tests.

No real email is ever sent by these tests: the live mechanism is
verified to refuse without opt-in/recipient, and the 465 path runs
against a fake SMTP_SSL class.
"""

from __future__ import annotations

import asyncio
import smtplib
from typing import Any

import pytest

import backend.mailer as mailer_module
import backend.smtp_live_test as live
from backend.config import Settings
from backend.mailer import SmtpSystemMailer


def _settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "app_env": "test",
        "mongodb_uri": "mongodb://user:fake@127.0.0.1:27017",
        "jwt_secret": "test-jwt-secret-for-foundation-tests-32",
        "system_smtp_host": "smtp.example.com",
        "system_smtp_port": 587,
        "system_smtp_username": "sender@example.com",
        "system_smtp_password": "not-a-real-password",
        "system_smtp_from": "sender@example.com",
        "system_smtp_use_tls": True,
    }
    values.update(overrides)
    return Settings(**values)


class _FakeSMTPSSL:
    instances: list["_FakeSMTPSSL"] = []

    def __init__(self, host, port, timeout=None, context=None):
        self.host, self.port, self.timeout, self.context = host, port, timeout, context
        self.events: list[str] = []
        _FakeSMTPSSL.instances.append(self)

    def starttls(self, context=None):  # pragma: no cover - must not be called
        self.events.append("starttls")

    def login(self, username, password):
        self.events.append("login")

    def send_message(self, message):
        self.events.append("send")

    def quit(self):
        self.events.append("quit")


def test_port_465_uses_implicit_tls_without_starttls(monkeypatch):
    _FakeSMTPSSL.instances.clear()
    monkeypatch.setattr(smtplib, "SMTP_SSL", _FakeSMTPSSL)
    mailer = SmtpSystemMailer(_settings(system_smtp_port=465))
    from email.message import EmailMessage

    message = EmailMessage()
    message["Subject"] = "t"
    message.set_content("body")
    asyncio.run(mailer.send_message(message))
    assert len(_FakeSMTPSSL.instances) == 1
    server = _FakeSMTPSSL.instances[0]
    assert server.port == 465
    assert server.context is not None and server.context.check_hostname is True
    assert server.events == ["login", "send", "quit"]


def test_live_test_blocked_without_opt_in(monkeypatch, capsys):
    def _boom(*a, **k):  # pragma: no cover - must never construct
        raise AssertionError("mailer must not be constructed when blocked")

    monkeypatch.setattr(live, "_load_local_env", lambda: None)
    monkeypatch.setattr("backend.mailer.SmtpSystemMailer", _boom)
    for env in (
        {},
        {live.OPT_IN_ENV: "1"},
        {live.RECIPIENT_ENV: "owner@example.com"},
        {live.OPT_IN_ENV: "true", live.RECIPIENT_ENV: "owner@example.com"},
    ):
        monkeypatch.setattr("os.environ", {**env}, raising=False) if False else None
        # validate directly (main reads os.environ; patch via monkeypatch.setenv)
        for key in (live.OPT_IN_ENV, live.RECIPIENT_ENV):
            monkeypatch.delenv(key, raising=False)
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        assert live.main([]) == 2
    out = capsys.readouterr().out
    assert "BLOCKED" in out


def test_live_test_run_once_uses_safe_metadata_only():
    sent: list[Any] = []

    class FakeMailer:
        sender = "sender@example.com"

        async def send_message(self, message):
            sent.append(message)

    metadata = asyncio.run(
        live.run_once(_settings(), "owner@example.com", mailer=FakeMailer())
    )
    assert metadata["accepted"] is True
    assert metadata["recipient_domain"] == "example.com"
    assert metadata["tls_mode"] == "starttls"
    assert "owner@example.com" not in str(metadata)
    assert len(sent) == 1
    assert "PulseGuard SMTP test" in sent[0]["Subject"]
    # No codes/credentials in the harmless test body.
    body = sent[0].get_content()
    assert "password" not in body.lower().replace("no codes, links, or credentials", "")


def test_live_test_run_once_reports_sanitized_failure():
    class FailingMailer:
        sender = "sender@example.com"

        async def send_message(self, message):
            from backend.mailer import MailDeliveryError

            raise MailDeliveryError("535 auth failed for secret-user", code="smtp_error")

    metadata = asyncio.run(
        live.run_once(_settings(system_smtp_port=465), "owner@example.com", mailer=FailingMailer())
    )
    assert metadata["accepted"] is False
    assert metadata["error_category"] == "smtp_error"
    assert metadata["tls_mode"] == "implicit-tls"
    assert "secret-user" not in str(metadata)
