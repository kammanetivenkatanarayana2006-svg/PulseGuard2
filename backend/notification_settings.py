"""User notification-settings API and persistence helpers.

Secrets are encrypted with :mod:`backend.secret_store` before storage and are
never serialized back to clients. Responses expose only enable flags,
non-secret SMTP/Telegram fields, and configured indicators.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
from typing import Any, Optional, Union

from bson import ObjectId
from fastapi import APIRouter, Depends, Request
from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    SecretStr,
    StrictInt,
    StrictStr,
    TypeAdapter,
    field_validator,
)
from pymongo.errors import PyMongoError

from backend.auth import AuthenticatedUser, get_current_user
from backend.database import get_collection
from backend.errors import ApiError
from backend.mailer import MailDeliveryError, SmtpSystemMailer
from backend.notification_validation import normalize_telegram_chat_id
from backend.secret_store import (
    SecretCipher,
    SecretError,
    cipher_from_settings,
    secret_is_usable,
    user_secret_context,
)
from backend.url_validation import InvalidMonitorUrl, validate_monitor_url

router = APIRouter(tags=["notifications"])

_EMAIL_ADAPTER = TypeAdapter(EmailStr)


def _validation_error(message: str = "Request validation failed.") -> ApiError:
    return ApiError(422, "validation_failed", message)


def _database_unavailable() -> ApiError:
    return ApiError(503, "database_unavailable", "Database is unavailable.")


def _unauthenticated() -> ApiError:
    return ApiError(401, "invalid_token", "Access token is missing or invalid.")


def _configuration_unavailable() -> ApiError:
    return ApiError(500, "internal_error", "Notification configuration is unavailable.")


def _cipher(settings: Any) -> SecretCipher:
    try:
        return cipher_from_settings(settings)
    except SecretError:
        raise _configuration_unavailable() from None


class SmtpSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: Optional[str] = Field(default=None, min_length=1, max_length=255)
    port: Optional[StrictInt] = Field(default=None, ge=1, le=65_535)
    username: Optional[str] = Field(default=None, min_length=1, max_length=255)
    password: Optional[SecretStr] = Field(default=None, min_length=1, max_length=1024)
    from_address: Optional[EmailStr] = Field(default=None, alias="from")
    use_tls: Optional[bool] = None


class TelegramSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Blank values are accepted here and interpreted by the update handler
    # as "keep existing"; explicit null clears. Nonblank length is checked
    # there so blank-vs-null remains distinguishable.
    bot_token: Optional[SecretStr] = Field(default=None, max_length=2048)
    chat_id: Optional[Union[StrictInt, StrictStr]] = None

    @field_validator("chat_id")
    @classmethod
    def _chat_id_not_empty(cls, value: Any) -> Any:
        return normalize_telegram_chat_id(value) if value is not None else None


class WebhookSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Blank values are interpreted by the update handler as "keep existing";
    # explicit null clears. This mirrors the bot-token semantics above.
    url: Optional[str] = Field(default=None, max_length=2048)


class NotificationSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email_enabled: Optional[bool] = None
    telegram_enabled: Optional[bool] = None
    webhook_enabled: Optional[bool] = None
    smtp: Optional[SmtpSettingsUpdate] = None
    telegram: Optional[TelegramSettingsUpdate] = None
    webhook: Optional[WebhookSettingsUpdate] = None


class SafeSmtpSettings(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    configured: bool
    host: Optional[str] = None
    port: Optional[int] = None
    username: Optional[str] = None
    from_address: Optional[str] = Field(default=None, alias="from")
    use_tls: bool = True
    password_configured: bool = False


class SafeTelegramSettings(BaseModel):
    configured: bool
    chat_id: Optional[Union[int, str]] = None


class SafeWebhookSettings(BaseModel):
    configured: bool


class NotificationSettingsResponse(BaseModel):
    email_enabled: bool = True
    telegram_enabled: bool = True
    webhook_enabled: bool = True
    # Read-only server-managed availability only; never host/credentials.
    system_email_configured: bool = False
    # Legacy compatibility object retained for existing API clients. It is
    # not used for incident email delivery.
    smtp: Optional[SafeSmtpSettings] = None
    telegram: Optional[SafeTelegramSettings] = None
    webhook: Optional[SafeWebhookSettings] = None


def _present(value: Any) -> bool:
    return isinstance(value, str) and bool(value)


def _cipher_or_none(settings: Any) -> Optional[SecretCipher]:
    try:
        return cipher_from_settings(settings)
    except SecretError:
        return None


def _system_email_configured(settings: Any) -> bool:
    """Whether centralized incident SMTP is configured (no details exposed)."""
    try:
        SmtpSystemMailer(settings)
    except MailDeliveryError:
        return False
    return _valid_email(getattr(settings, "system_smtp_from", None))


def _secret_configured(cipher: Optional[SecretCipher], value: Any, **context: Any) -> bool:
    """True for a usable envelope or a legacy plaintext secret awaiting lazy migration."""
    if secret_is_usable(cipher, value, **context):
        return True
    return isinstance(value, str) and bool(value) and not value.startswith("enc:")


def _valid_email(value: Any) -> bool:
    try:
        _EMAIL_ADAPTER.validate_python(value)
    except Exception:
        return False
    return True


def _settings_response(
    settings_document: Optional[dict[str, Any]],
    *,
    user_id: ObjectId,
    settings: Any,
) -> NotificationSettingsResponse:
    settings_document = settings_document if isinstance(settings_document, dict) else {}
    cipher = _cipher_or_none(settings)

    smtp_value = settings_document.get("smtp")
    smtp_response: Optional[SafeSmtpSettings] = None
    if isinstance(smtp_value, dict):
        password_usable = secret_is_usable(
            cipher,
            smtp_value.get("password"),
            **user_secret_context(user_id, "notification_settings.smtp.password"),
        )
        smtp_response = SafeSmtpSettings(
            configured=(
                _present(smtp_value.get("host"))
                and type(smtp_value.get("port")) is int
                and 1 <= smtp_value["port"] <= 65_535
                and _present(smtp_value.get("username"))
                and password_usable
                and _valid_email(smtp_value.get("from"))
            ),
            host=smtp_value.get("host"),
            port=smtp_value.get("port"),
            username=smtp_value.get("username"),
            from_address=smtp_value.get("from"),
            use_tls=bool(smtp_value.get("use_tls", True)),
            password_configured=password_usable,
        )

    telegram_value = settings_document.get("telegram")
    telegram_response: Optional[SafeTelegramSettings] = None
    if isinstance(telegram_value, dict):
        chat_id = telegram_value.get("chat_id")
        try:
            normalized_chat_id = (
                normalize_telegram_chat_id(chat_id) if chat_id is not None else None
            )
        except ValueError:
            normalized_chat_id = None
        token_usable = _secret_configured(
            cipher,
            telegram_value.get("bot_token"),
            **user_secret_context(user_id, "notification_settings.telegram.bot_token"),
        )
        telegram_response = SafeTelegramSettings(
            configured=token_usable and normalized_chat_id is not None,
            chat_id=normalized_chat_id,
        )

    webhook_value = settings_document.get("webhook")
    webhook_response: Optional[SafeWebhookSettings] = None
    if isinstance(webhook_value, dict):
        webhook_response = SafeWebhookSettings(
            configured=_secret_configured(
                cipher,
                webhook_value.get("url"),
                **user_secret_context(user_id, "notification_settings.webhook.url"),
            )
        )

    return NotificationSettingsResponse(
        email_enabled=bool(settings_document.get("email_enabled", True)),
        telegram_enabled=bool(settings_document.get("telegram_enabled", True)),
        webhook_enabled=bool(settings_document.get("webhook_enabled", True)),
        system_email_configured=_system_email_configured(settings),
        smtp=smtp_response,
        telegram=telegram_response,
        webhook=webhook_response,
    )


def _validate_smtp(smtp: dict[str, Any]) -> None:
    if "port" in smtp and (
        type(smtp.get("port")) is not int or not (1 <= smtp["port"] <= 65_535)
    ):
        raise _validation_error("SMTP port is invalid.")
    if "from" in smtp and not _valid_email(smtp.get("from")):
        raise _validation_error("SMTP sender address is invalid.")
    for field in ("host", "username", "password"):
        if field in smtp and not _present(smtp.get(field)):
            raise _validation_error("SMTP configuration is invalid.")


def _validate_telegram(telegram: dict[str, Any]) -> None:
    if "bot_token" in telegram and not _present(telegram.get("bot_token")):
        raise _validation_error("Telegram configuration is invalid.")
    if "chat_id" in telegram and telegram.get("chat_id") is not None:
        try:
            telegram["chat_id"] = normalize_telegram_chat_id(telegram["chat_id"])
        except ValueError:
            raise _validation_error("Telegram chat ID is invalid.") from None


async def get_notification_settings(
    user_id: ObjectId,
    *,
    settings: Any,
) -> NotificationSettingsResponse:
    try:
        document = await get_collection("users").find_one({"_id": user_id})
    except PyMongoError:
        raise _database_unavailable() from None
    if document is None:
        raise _unauthenticated()
    return _settings_response(
        document.get("notification_settings"),
        user_id=user_id,
        settings=settings,
    )


async def update_notification_settings(
    user_id: ObjectId,
    payload: NotificationSettingsUpdate,
    *,
    settings: Any,
    _retries: int = 3,
) -> NotificationSettingsResponse:
    users = get_collection("users")
    try:
        document = await users.find_one({"_id": user_id})
    except PyMongoError:
        raise _database_unavailable() from None
    if document is None:
        raise _unauthenticated()

    current = document.get("notification_settings")
    merged: dict[str, Any] = copy.deepcopy(current) if isinstance(current, dict) else {}

    for flag in ("email_enabled", "telegram_enabled", "webhook_enabled"):
        if flag in payload.model_fields_set:
            value = getattr(payload, flag)
            if value is None:
                raise _validation_error(f"{flag} cannot be null.")
            merged[flag] = value

    if "smtp" in payload.model_fields_set:
        update = payload.smtp
        if update is None:
            merged.pop("smtp", None)
        else:
            smtp = dict(merged.get("smtp") or {})
            for field in update.model_fields_set:
                value = getattr(update, field)
                if field == "password":
                    if value is None:
                        smtp.pop("password", None)
                    else:
                        smtp["password"] = _cipher(settings).encrypt(
                            value.get_secret_value(),
                            **user_secret_context(
                                user_id, "notification_settings.smtp.password"
                            ),
                        )
                elif field == "from_address":
                    if value is None:
                        smtp.pop("from", None)
                    else:
                        smtp["from"] = str(value)
                elif value is None:
                    smtp.pop(field, None)
                else:
                    smtp[field] = value
            _validate_smtp(smtp)
            if smtp:
                merged["smtp"] = smtp
            else:
                merged.pop("smtp", None)

    if "telegram" in payload.model_fields_set:
        update = payload.telegram
        if update is None:
            merged.pop("telegram", None)
        else:
            telegram = dict(merged.get("telegram") or {})
            for field in update.model_fields_set:
                value = getattr(update, field)
                if field == "bot_token":
                    if value is None:
                        telegram.pop("bot_token", None)
                    else:
                        secret = value.get_secret_value()
                        if not secret.strip():
                            pass  # Blank means keep the existing secret.
                        elif len(secret.strip()) < 10:
                            raise _validation_error("Telegram configuration is invalid.")
                        else:
                            telegram["bot_token"] = _cipher(settings).encrypt(
                                secret,
                                **user_secret_context(
                                    user_id, "notification_settings.telegram.bot_token"
                                ),
                            )
                elif value is None:
                    telegram.pop(field, None)
                else:
                    telegram[field] = value
            _validate_telegram(telegram)
            if telegram:
                merged["telegram"] = telegram
            else:
                merged.pop("telegram", None)

    if "webhook" in payload.model_fields_set:
        update = payload.webhook
        if update is None or update.url is None:
            merged.pop("webhook", None)
        elif not update.url.strip():
            pass  # Blank means keep the existing secret.
        else:
            webhook_url = update.url.strip()
            try:
                await validate_monitor_url(webhook_url)
            except InvalidMonitorUrl:
                raise _validation_error("Enter a valid public webhook URL.") from None
            merged["webhook"] = {
                "url": _cipher(settings).encrypt(
                    webhook_url,
                    **user_secret_context(user_id, "notification_settings.webhook.url"),
                )
            }

    version = document.get("notification_settings_version", 0)
    if type(version) is not int or version < 0:
        version = 0
    concurrency_filter: dict[str, Any] = {"_id": user_id}
    if "notification_settings_version" in document:
        concurrency_filter["notification_settings_version"] = version
    else:
        concurrency_filter["notification_settings_version"] = {"$exists": False}

    now = datetime.now(timezone.utc)
    try:
        result = await users.update_one(
            concurrency_filter,
            {
                "$set": {"notification_settings": merged, "updated_at": now},
                "$inc": {"notification_settings_version": 1},
            },
        )
    except PyMongoError:
        raise _database_unavailable() from None
    if getattr(result, "matched_count", 0) == 0:
        # Another request changed the settings between read and write.
        # Retry from a fresh read so unrelated channel changes are merged.
        if _retries > 0:
            return await update_notification_settings(
                user_id, payload, settings=settings, _retries=_retries - 1
            )
        raise ApiError(
            409, "conflict", "Notification settings were modified concurrently."
        )

    return _settings_response(
        merged,
        user_id=user_id,
        settings=settings,
    )


@router.get(
    "/api/me/notification-settings",
    response_model=NotificationSettingsResponse,
)
async def read_notification_settings(
    request: Request,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> NotificationSettingsResponse:
    return await get_notification_settings(
        current_user.id, settings=request.app.state.settings
    )


@router.put(
    "/api/me/notification-settings",
    response_model=NotificationSettingsResponse,
)
async def write_notification_settings(
    payload: NotificationSettingsUpdate,
    request: Request,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> NotificationSettingsResponse:
    return await update_notification_settings(
        current_user.id,
        payload,
        settings=request.app.state.settings,
    )


__all__ = [
    "NotificationSettingsResponse",
    "NotificationSettingsUpdate",
    "get_notification_settings",
    "router",
    "update_notification_settings",
]
