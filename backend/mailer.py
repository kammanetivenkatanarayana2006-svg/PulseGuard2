"""Centralized system mailer for all PulseGuard email delivery.

This module is the single SMTP implementation for OTP mail (sent before
a user is authenticated) and for incident-down/recovery notification
email. Configuration comes only from ``Settings`` system-SMTP fields
(``SecretStr`` password); per-user SMTP settings are legacy/optional
compatibility data and are never used to deliver email. Every
connection upgrades with STARTTLS using a verified default SSL context
(certificate chain and hostname verification) and authenticates only
after that upgrade succeeds.

Modes, in priority order:

1. Console fallback — only when ``otp_console_fallback`` is explicitly
   enabled **and** the environment is not production. The one-time
   code is logged for local development; codes are never returned over
   HTTP and never logged in production. Incident notification email
   never uses this mode.
2. System SMTP — when host/username/password/from are all configured.
3. Unavailable — raises :class:`MailDeliveryError`; callers map it to
   a safe 503 without leaking configuration details.
"""

from __future__ import annotations

import asyncio
import logging
import smtplib
import ssl
from email.message import EmailMessage
from typing import Any, Optional

logger = logging.getLogger("backend.mailer")

CONNECT_TIMEOUT_SECONDS = 5
TOTAL_TIMEOUT_SECONDS = 10


# Definitive SMTP refusals: the server answered with a rejection code
# (sender/recipient envelope rejection or a DATA refusal). These prove
# the message was not accepted, so they are known failures, never
# ``delivery_outcome_unknown``. ``SMTPRecipientsRefused`` is not a
# subclass of ``SMTPResponseException``, so it is listed explicitly;
# ``SMTPSenderRefused`` and ``SMTPDataError`` already subclass it.
_DEFINITIVE_SMTP_REJECTION = (
    smtplib.SMTPResponseException,
    smtplib.SMTPRecipientsRefused,
)


def _verified_ssl_context() -> ssl.SSLContext:
    """Default context with certificate and hostname verification on."""
    context = ssl.create_default_context()
    if context.verify_mode != ssl.CERT_REQUIRED or not context.check_hostname:
        raise MailDeliveryError("email delivery failed", code="smtp_error")
    return context


class MailDeliveryError(Exception):
    """Safe mail failure; carries no credentials or destinations."""

    def __init__(
        self,
        message: str = "email delivery failed",
        *,
        code: str = "email_delivery_failed",
    ) -> None:
        super().__init__(message)
        self.code = code


class ConsoleMailer:
    """Development-only OTP delivery to the server log."""

    name = "console"

    def __init__(self, settings: Any) -> None:
        if getattr(settings, "app_env", None) == "production":
            raise MailDeliveryError("console mailer is unavailable")
        if not getattr(settings, "otp_console_fallback", False):
            raise MailDeliveryError("console mailer is unavailable")

    async def send_otp_email(self, recipient: str, code: str) -> None:
        # Development only (guarded at construction): the recipient is
        # a one-time-code destination, the code itself is the payload
        # a local developer needs. Passwords/credentials are never
        # logged here, and this path is unreachable in production.
        logger.info("OTP console fallback: to=%s code=%s", recipient, code)

    async def send_password_reset_email(self, recipient: str, code: str) -> None:
        # Development-only console fallback, same guard as OTP above.
        logger.info("Password reset console fallback: to=%s code=%s", recipient, code)

    async def send_message(self, message: EmailMessage) -> None:
        # The console fallback exists only for local OTP codes. Login
        # notification emails are never written to the server log; report
        # them as undeliverable so the caller records a safe failure code.
        del message
        raise MailDeliveryError(
            "console mailer does not deliver system messages", code="smtp_error"
        )


class SmtpSystemMailer:
    name = "smtp"

    def __init__(self, settings: Any) -> None:
        password = getattr(settings, "system_smtp_password", None)
        self._host = getattr(settings, "system_smtp_host", None)
        self._port = getattr(settings, "system_smtp_port", 587)
        self._username = getattr(settings, "system_smtp_username", None)
        self._password = password.get_secret_value() if hasattr(password, "get_secret_value") else password
        self._sender = getattr(settings, "system_smtp_from", None)
        # Retained for settings compatibility only: verified STARTTLS is
        # mandatory for every delivery, so this flag can never disable
        # TLS or permit plaintext authentication.
        self._use_tls = bool(getattr(settings, "system_smtp_use_tls", True))
        if not all(
            isinstance(v, str) and v.strip()
            for v in (self._host, self._username, self._password, self._sender)
        ) or type(self._port) is not int or not (1 <= self._port <= 65_535):
            raise MailDeliveryError("system mailer is not configured")

    @property
    def sender(self) -> str:
        return str(self._sender)

    async def send_message(self, message: EmailMessage) -> None:
        """Send one already-constructed message through system SMTP.

        Failure classification is stage-aware:

        - Failures before message dispatch (connect, STARTTLS/certificate
          verification, authentication) and definitive SMTP refusals at
          any stage raise ``MailDeliveryError`` with ``code="smtp_error"``.
        - A non-refusal failure during the send stage, or an overall
          timeout while the SMTP thread may still be dispatching, raises
          ``code="delivery_outcome_unknown"``: the DATA may have been
          transmitted without a confirmable acceptance response, so
          callers must not blindly retry or record success.
        - Success is reported only after ``send_message`` returns, i.e.
          after the server's positive final acceptance response.
        """
        host, port = str(self._host), int(self._port)
        username, password = str(self._username), str(self._password)

        def _send() -> None:
            server: Optional[smtplib.SMTP] = None
            stage = "connect"
            try:
                context = _verified_ssl_context()
                if port == 465:
                    # Implicit TLS (SMTPS): the handshake happens at
                    # connect time with a verified context; there is no
                    # STARTTLS upgrade to perform.
                    server = smtplib.SMTP_SSL(host, port, timeout=CONNECT_TIMEOUT_SECONDS, context=context)
                else:
                    server = smtplib.SMTP(host, port, timeout=CONNECT_TIMEOUT_SECONDS)
                    stage = "starttls"
                    # Explicit verified context: certificate chain and
                    # hostname are checked before credentials are sent. If
                    # STARTTLS fails, login and dispatch never happen.
                    server.starttls(context=context)
                stage = "login"
                server.login(username, password)
                stage = "send"
                server.send_message(message)
                stage = "done"
            except BaseException as exc:
                if isinstance(
                    exc, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)
                ):
                    raise
                if stage == "send" and not isinstance(
                    exc, _DEFINITIVE_SMTP_REJECTION
                ):
                    # DATA dispatch may have happened without a confirmable
                    # acceptance response (e.g. connection lost mid-send).
                    raise MailDeliveryError(
                        "email delivery outcome is unknown",
                        code="delivery_outcome_unknown",
                    ) from None
                # Every failure before dispatch, and every definitive SMTP
                # refusal, is a known failure. Converting here (rather than
                # in the caller) also keeps a thread-side socket timeout
                # distinct from an overall wait_for timeout, which is
                # handled below as unknown because the thread may still
                # be dispatching.
                raise MailDeliveryError(
                    "email delivery failed", code="smtp_error"
                ) from None
            finally:
                if server is not None:
                    try:
                        server.quit()
                    except Exception:
                        pass

        try:
            await asyncio.wait_for(
                asyncio.to_thread(_send), timeout=TOTAL_TIMEOUT_SECONDS
            )
        except MailDeliveryError:
            raise
        except asyncio.TimeoutError:
            # wait_for cannot stop the SMTP thread; dispatch may still occur.
            raise MailDeliveryError(
                "email delivery outcome is unknown",
                code="delivery_outcome_unknown",
            ) from None
        except Exception:
            raise MailDeliveryError(
                "email delivery failed", code="smtp_error"
            ) from None

    async def send_otp_email(self, recipient: str, code: str) -> None:
        message = EmailMessage()
        message["Subject"] = "PulseGuard verification code"
        message["From"] = str(self._sender)
        message["To"] = recipient
        message.set_content(
            "Your PulseGuard verification code is:\n\n"
            f"{code}\n\n"
            "It expires in 5 minutes. If you did not request it, ignore this email.\n"
        )
        await self.send_message(message)

    async def send_password_reset_email(self, recipient: str, code: str) -> None:
        message = EmailMessage()
        message["Subject"] = "PulseGuard password reset code"
        message["From"] = str(self._sender)
        message["To"] = recipient
        message.set_content(
            "Your PulseGuard password reset code is:\n\n"
            f"{code}\n\n"
            "It expires in 15 minutes. If you did not request it, ignore this email. "
            "Your password has not been changed by this email alone.\n"
        )
        await self.send_message(message)


class UnavailableMailer:
    name = "unavailable"

    async def send_message(self, message: EmailMessage) -> None:
        del message
        raise MailDeliveryError("email delivery is unavailable", code="smtp_error")

    async def send_otp_email(self, recipient: str, code: str) -> None:
        del recipient, code
        raise MailDeliveryError("email delivery is unavailable")

    async def send_password_reset_email(self, recipient: str, code: str) -> None:
        del recipient, code
        raise MailDeliveryError("email delivery is unavailable")


def get_system_mailer(settings: Any) -> Any:
    """Build the configured system mailer (console > SMTP > unavailable)."""
    if getattr(settings, "app_env", None) != "production" and getattr(
        settings, "otp_console_fallback", False
    ):
        return ConsoleMailer(settings)
    try:
        return SmtpSystemMailer(settings)
    except MailDeliveryError:
        return UnavailableMailer()


__all__ = [
    "ConsoleMailer",
    "MailDeliveryError",
    "SmtpSystemMailer",
    "UnavailableMailer",
    "get_system_mailer",
]
