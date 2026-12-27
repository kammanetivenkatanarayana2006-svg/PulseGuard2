"""Delivery adapters for Email, Telegram, and Webhook notifications.

Adapters contain no claim, lease, or persistence logic. They raise only
:class:`DeliveryError` with sanitized codes; credentials, destinations, and
provider responses are never included in errors.
"""

from __future__ import annotations

import asyncio
import copy
import json
import time
from email.message import EmailMessage
from typing import Any, Awaitable, Callable, Optional

import httpx
from bson import ObjectId
from pymongo.errors import PyMongoError

from backend.database import get_collection
from backend.mailer import MailDeliveryError, SmtpSystemMailer
from backend.monitoring import build_pinned_request
from backend.notification_validation import normalize_telegram_chat_id
from backend.secret_store import (
    SecretError,
    cipher_from_settings,
    monitor_secret_context,
    user_secret_context,
)
from backend.url_validation import InvalidMonitorUrl, validate_monitor_url

CONNECT_TIMEOUT_SECONDS = 5
TOTAL_TIMEOUT_SECONDS = 10

AuthorizeCallback = Callable[[], Awaitable[bool]]


class DeliveryError(Exception):
    """Safe delivery failure carrying an approved error code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class DeliveryNotAuthorized(Exception):
    """The final claim/lease authorization failed; no request was started."""


def credential_unavailable() -> DeliveryError:
    return DeliveryError("credential_unavailable")


def _nested_mapping(document: Any, *path: str) -> Optional[dict[str, Any]]:
    """Return a nested mapping or ``None`` without raising on malformed data."""

    value: Any = document
    for key in path:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value if isinstance(value, dict) else None


async def _authorize_or_stop(authorize: Optional[AuthorizeCallback]) -> None:
    if authorize is not None and not await authorize():
        raise DeliveryNotAuthorized()


def _cipher(settings: Any):
    try:
        return cipher_from_settings(settings)
    except SecretError:
        raise credential_unavailable() from None


async def _load_user(user_id: ObjectId) -> Optional[dict[str, Any]]:
    return await get_collection("users").find_one({"_id": user_id})


async def _load_monitor(monitor_id: ObjectId, user_id: ObjectId) -> Optional[dict[str, Any]]:
    return await get_collection("monitors").find_one({"_id": monitor_id, "user_id": user_id})


def _decrypt(settings: Any, value: Any, context: dict[str, Any]) -> str:
    if not isinstance(value, str) or not value:
        raise credential_unavailable()
    try:
        return _cipher(settings).decrypt(value, **context)
    except SecretError:
        raise credential_unavailable() from None


def _encrypt_legacy(settings: Any, value: str, context: dict[str, Any]) -> str:
    try:
        return _cipher(settings).encrypt(value, **context)
    except SecretError:
        raise credential_unavailable() from None


async def _persist_lazy_migration(collection_name: str, filter_doc: dict[str, Any], update: dict[str, Any]) -> bool:
    """Conditionally persist one legacy-secret encryption; never overwrite a newer value."""
    try:
        result = await get_collection(collection_name).update_one(filter_doc, update)
    except PyMongoError:
        raise credential_unavailable() from None
    return getattr(result, "matched_count", 0) == 1


def _telegram_text(payload: dict[str, Any]) -> str:
    if not isinstance(payload, dict):
        payload = {}
    event = payload.get("event")
    monitor = payload.get("monitor_name", "monitor")
    url = payload.get("url", "")
    if event == "recovery":
        return (
            f"PulseGuard RECOVERED\n"
            f"Monitor: {monitor}\n"
            f"URL: {url}\n"
            f"Downtime: {payload.get('downtime_seconds')}s"
        )
    return (
        f"PulseGuard DOWN\n"
        f"Monitor: {monitor}\n"
        f"URL: {url}\n"
        f"Since: {payload.get('started_at')}"
    )


async def deliver_email(
    notification: dict[str, Any],
    settings: Any,
    authorize: Optional[AuthorizeCallback] = None,
) -> None:
    recipient = notification.get("recipient")
    if not isinstance(recipient, str) or not recipient.strip():
        raise credential_unavailable()

    payload = notification.get("payload", {})
    if not isinstance(payload, dict):
        payload = {}
    message = EmailMessage()
    message["Subject"] = (
        f"[PulseGuard] RECOVERED: {payload.get('monitor_name', 'monitor')}"
        if payload.get("event") == "recovery"
        else f"[PulseGuard] DOWN: {payload.get('monitor_name', 'monitor')}"
    )
    message["To"] = recipient
    message.set_content(
        "\n".join(
            [
                f"Event: {payload.get('event')}",
                f"Monitor: {payload.get('monitor_name')}",
                f"URL: {payload.get('url')}",
                f"Status: {payload.get('status')}",
                f"Started at: {payload.get('started_at')}",
                f"Ended at: {payload.get('ended_at')}",
                f"Downtime seconds: {payload.get('downtime_seconds')}",
                f"Incident: {payload.get('incident_id')}",
            ]
        )
    )

    # All incident email goes through the centralized system SMTP sender
    # in backend.mailer (verified STARTTLS, SYSTEM_SMTP_* settings,
    # SYSTEM_SMTP_FROM identity). Per-user SMTP settings are legacy
    # compatibility data: they are never loaded or decrypted here, and
    # credential_source ("user" on legacy rows, "system" on new rows)
    # does not select a different implementation. The recipient above is
    # the immutable notification snapshot.
    try:
        system_mailer = SmtpSystemMailer(settings)
    except MailDeliveryError:
        raise credential_unavailable() from None
    message["From"] = system_mailer.sender

    # Final claim/lease authorization immediately before dispatch, after
    # message construction and preparation above.
    await _authorize_or_stop(authorize)
    try:
        await system_mailer.send_message(message)
    except MailDeliveryError as exc:
        if exc.code == "delivery_outcome_unknown":
            raise DeliveryError("delivery_outcome_unknown") from None
        raise DeliveryError("smtp_error") from None


async def deliver_telegram(
    notification: dict[str, Any],
    settings: Any,
    authorize: Optional[AuthorizeCallback] = None,
) -> None:
    user_id = notification["user_id"]
    monitor_id = notification["monitor_id"]
    started = time.monotonic()
    token: Optional[str] = None
    for _attempt in range(2):
        user = await _load_user(user_id)
        monitor = await _load_monitor(monitor_id, user_id)
        if monitor is None:
            raise credential_unavailable()

        source = notification.get("credential_source")
        if source == "monitor":
            config = _nested_mapping(monitor, "telegram")
            context = monitor_secret_context(user_id, monitor_id, "telegram.bot_token")
        elif source == "user":
            config = _nested_mapping(user, "notification_settings", "telegram")
            context = user_secret_context(user_id, "notification_settings.telegram.bot_token")
        else:
            raise credential_unavailable()
        if config is None:
            raise credential_unavailable()

        stored_token = config.get("bot_token")
        if not isinstance(stored_token, str) or not stored_token.strip():
            raise credential_unavailable()
        if stored_token.startswith("enc:"):
            token = _decrypt(settings, stored_token, context)
            break

        # Legacy plaintext token: encrypt and conditionally persist it for
        # this exact document/value before use. A concurrent rotation makes
        # the conditional update miss and the loop reloads the new source.
        envelope = _encrypt_legacy(settings, stored_token, context)
        if source == "monitor":
            migrated = dict(config)
            migrated["bot_token"] = envelope
            if await _persist_lazy_migration(
                "monitors",
                {"_id": monitor_id, "user_id": user_id, "telegram": config},
                {"$set": {"telegram": migrated}},
            ):
                token = stored_token
                break
        else:
            old_settings = user.get("notification_settings") if isinstance(user, dict) else None
            if not isinstance(old_settings, dict):
                raise credential_unavailable()
            new_settings = copy.deepcopy(old_settings)
            new_settings["telegram"]["bot_token"] = envelope
            if await _persist_lazy_migration(
                "users",
                {"_id": user_id, "notification_settings": old_settings},
                {"$set": {"notification_settings": new_settings}},
            ):
                token = stored_token
                break
    if token is None:
        raise credential_unavailable()

    # The chat ID is an immutable recipient snapshot. The token may rotate at
    # the snapshotted source, but the recipient must never be replaced by the
    # source's latest chat_id value.
    try:
        chat_id = normalize_telegram_chat_id(notification.get("recipient"))
    except ValueError:
        raise credential_unavailable() from None

    text = _telegram_text(notification.get("payload", {}))
    remaining = TOTAL_TIMEOUT_SECONDS - (time.monotonic() - started)
    if remaining <= 0:
        raise DeliveryError("telegram_error")
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(
                remaining, connect=min(float(CONNECT_TIMEOUT_SECONDS), remaining)
            ),
            trust_env=False,
        ) as client:
            await _authorize_or_stop(authorize)
            response = await asyncio.wait_for(
                client.post(
                    f"https://api.telegram.org/bot{token}/sendMessage",
                    json={"chat_id": chat_id, "text": text},
                ),
                timeout=remaining,
            )
    except DeliveryNotAuthorized:
        raise
    except asyncio.CancelledError:
        raise
    except httpx.ConnectTimeout:
        raise DeliveryError("telegram_error") from None
    except (httpx.ReadError, httpx.WriteError, httpx.RemoteProtocolError):
        # The request was dispatched, but provider acceptance is unknown.
        raise DeliveryError("delivery_outcome_unknown") from None
    except (httpx.TimeoutException, asyncio.TimeoutError):
        # The request may have reached Telegram before the deadline.
        raise DeliveryError("delivery_outcome_unknown") from None
    except Exception:
        raise DeliveryError("telegram_error") from None

    if response.status_code >= 400:
        raise DeliveryError("telegram_error")
    try:
        body = response.json()
    except Exception:
        raise DeliveryError("telegram_error") from None
    if not isinstance(body, dict) or body.get("ok") is not True:
        raise DeliveryError("telegram_error")


async def deliver_webhook(
    notification: dict[str, Any],
    settings: Any,
    authorize: Optional[AuthorizeCallback] = None,
) -> None:
    """Deliver to the latest URL from the notification's snapshotted source.

    The webhook URL is a rotatable destination credential, not a plaintext
    recipient snapshot. Notification history stores only a redacted recipient.
    Rotation within the original source intentionally retargets pending rows;
    the source itself never changes and no fallback to the other source occurs.
    """

    user_id = notification["user_id"]
    monitor_id = notification["monitor_id"]
    url: Optional[str] = None
    for _attempt in range(2):
        user = await _load_user(user_id)
        monitor = await _load_monitor(monitor_id, user_id)
        if monitor is None:
            raise credential_unavailable()

        source = notification.get("credential_source")
        if source == "monitor":
            stored_url = monitor.get("webhook_url")
            context = monitor_secret_context(user_id, monitor_id, "webhook_url")
        elif source == "user":
            webhook = _nested_mapping(user, "notification_settings", "webhook")
            stored_url = webhook.get("url") if webhook is not None else None
            context = user_secret_context(user_id, "notification_settings.webhook.url")
        else:
            raise credential_unavailable()

        if not isinstance(stored_url, str) or not stored_url.strip():
            raise credential_unavailable()
        if stored_url.startswith("enc:"):
            url = _decrypt(settings, stored_url, context)
            break

        # Legacy plaintext URL: validate (including SSRF policy) before
        # encrypting/using it, then conditionally persist the ciphertext for
        # this exact document/value. A concurrent rotation misses and reloads.
        try:
            await validate_monitor_url(stored_url)
        except InvalidMonitorUrl:
            raise credential_unavailable() from None
        envelope = _encrypt_legacy(settings, stored_url, context)
        if source == "monitor":
            if await _persist_lazy_migration(
                "monitors",
                {"_id": monitor_id, "user_id": user_id, "webhook_url": stored_url},
                {"$set": {"webhook_url": envelope}},
            ):
                url = stored_url
                break
        else:
            old_settings = user.get("notification_settings") if isinstance(user, dict) else None
            if not isinstance(old_settings, dict):
                raise credential_unavailable()
            new_settings = copy.deepcopy(old_settings)
            new_settings["webhook"] = {"url": envelope}
            if await _persist_lazy_migration(
                "users",
                {"_id": user_id, "notification_settings": old_settings},
                {"$set": {"notification_settings": new_settings}},
            ):
                url = stored_url
                break
    if url is None:
        raise credential_unavailable()
    try:
        body = json.dumps(notification.get("payload", {}), separators=(",", ":")).encode(
            "utf-8"
        )
    except Exception:
        raise DeliveryError("webhook_error") from None
    started = time.monotonic()

    try:
        # Cancelling the async resolver may not terminate an underlying
        # getaddrinfo thread, but no provider request has been dispatched in
        # this preparation phase, so a timeout here is a definitive no-send.
        request = await asyncio.wait_for(
            build_pinned_request(
                url,
                method="POST",
                content=body,
                headers={
                    "Content-Type": "application/json",
                    "User-Agent": "PulseGuard-Notification/1.0",
                    "X-PulseGuard-Event": str(notification.get("event", "")),
                    "X-PulseGuard-Notification-Id": str(notification.get("_id", "")),
                },
            ),
            timeout=TOTAL_TIMEOUT_SECONDS,
        )
    except (asyncio.TimeoutError, InvalidMonitorUrl):
        raise DeliveryError("webhook_error") from None

    remaining = TOTAL_TIMEOUT_SECONDS - (time.monotonic() - started)
    if remaining <= 0:
        raise DeliveryError("webhook_error")
    request_timeout = httpx.Timeout(
        remaining,
        connect=min(float(CONNECT_TIMEOUT_SECONDS), remaining),
    )

    try:
        async with httpx.AsyncClient(
            timeout=request_timeout,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            await _authorize_or_stop(authorize)
            response = await asyncio.wait_for(
                client.send(request),
                timeout=remaining,
            )
    except DeliveryNotAuthorized:
        raise
    except asyncio.CancelledError:
        raise
    except httpx.ConnectTimeout:
        raise DeliveryError("webhook_error") from None
    except (httpx.ReadError, httpx.WriteError, httpx.RemoteProtocolError):
        # The request was dispatched, but destination acceptance is unknown.
        raise DeliveryError("delivery_outcome_unknown") from None
    except (httpx.TimeoutException, asyncio.TimeoutError):
        # The request may have reached the destination before the deadline.
        raise DeliveryError("delivery_outcome_unknown") from None
    except Exception:
        raise DeliveryError("webhook_error") from None

    if response.status_code < 200 or response.status_code >= 300:
        raise DeliveryError("webhook_error")


async def deliver_notification(
    notification: dict[str, Any],
    settings: Any,
    authorize: Optional[AuthorizeCallback] = None,
) -> None:
    channel = notification.get("channel")
    if channel == "email":
        await deliver_email(notification, settings, authorize)
    elif channel == "telegram":
        await deliver_telegram(notification, settings, authorize)
    elif channel == "webhook":
        await deliver_webhook(notification, settings, authorize)
    else:
        raise DeliveryError("invalid_channel")


__all__ = [
    "DeliveryError",
    "DeliveryNotAuthorized",
    "deliver_email",
    "deliver_notification",
    "deliver_telegram",
    "deliver_webhook",
]
