"""Authenticated monitor CRUD endpoints, pause/resume, and manual checks.

Scheduled monitoring execution lives in ``monitor_jobs``/``check_service``;
dashboards, analytics, and public status pages live in their own
read modules. This module owns only monitor lifecycle mutations (all
owner-scoped) and their post-commit scheduler synchronisation.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal, Optional, Union

from bson import ObjectId
from bson.errors import InvalidId
from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    SecretStr,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)
from pymongo.errors import PyMongoError

from backend.api_utils import ApiModel
from backend.auth import AuthenticatedUser, get_current_user
from backend.check_service import execute_and_persist_monitor_check
from backend.database import get_collection
from backend.errors import ApiError
from backend.monitor_jobs import (
    MonitorAlreadyRunning,
    monitor_execution_guard,
    sync_monitor_job,
)
from backend.notification_validation import normalize_telegram_chat_id
from backend.secret_store import (
    SecretCipher,
    SecretError,
    cipher_from_settings,
    monitor_secret_context,
    secret_is_usable,
)
from backend.url_validation import InvalidMonitorUrl, validate_monitor_url, validate_monitor_url_syntax

router = APIRouter(tags=["monitors"])
logger = logging.getLogger(__name__)


class MonitorStatus(str, Enum):
    UP = "UP"
    DOWN = "DOWN"
    PAUSED = "PAUSED"


def _validate_name(value: Any) -> Any:
    if isinstance(value, str):
        if not value.strip() or any(
            unicodedata.category(character) == "Cc" for character in value
        ):
            raise ValueError("Enter a valid monitor name.")
    return value


def _validate_url_syntax(value: Any) -> Any:
    if isinstance(value, str):
        try:
            validate_monitor_url_syntax(value)
        except InvalidMonitorUrl as exc:
            raise ValueError(str(exc)) from None
    return value


def _validate_status_codes(value: Any) -> Any:
    if value is None:
        return value
    if isinstance(value, (list, tuple)):
        if any(type(item) is not int for item in value):
            raise ValueError("Status codes must be integers between 100 and 599.")
        if len(set(value)) != len(value) or any(not (100 <= item <= 599) for item in value):
            raise ValueError("Status codes must be unique integers between 100 and 599.")
    return value


def _normalize_email(value: Any) -> Any:
    if isinstance(value, str):
        return value.strip().lower()
    return value


class MonitorTelegramConfig(BaseModel):
    """Monitor-level Telegram configuration; token is a write-only secret."""

    model_config = ConfigDict(extra="forbid")

    # Blank is accepted and interpreted by handlers as "keep existing";
    # explicit null clears. Nonblank length is checked in handlers.
    bot_token: Optional[SecretStr] = Field(default=None, max_length=2048)
    chat_id: Optional[Union[StrictInt, StrictStr]] = None

    @field_validator("chat_id")
    @classmethod
    def _chat_id_not_empty(cls, value: Any) -> Any:
        return normalize_telegram_chat_id(value) if value is not None else None


ASSERTION_FIELDS = ("assertion_type", "expected_keyword", "expected_json_path", "expected_json_value")
_JSON_PATH_PATTERN = re.compile(r"^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)*$")


def _assertion_config_valid(values: dict[str, Any]) -> bool:
    """Validate a (possibly merged) assertion configuration (D4)."""
    assertion_type = values.get("assertion_type")
    keyword = values.get("expected_keyword")
    json_path = values.get("expected_json_path")
    json_value = values.get("expected_json_value")
    if assertion_type is None:
        return all(v is None for v in (keyword, json_path, json_value))
    if assertion_type == "keyword":
        return (
            isinstance(keyword, str)
            and 1 <= len(keyword) <= 500
            and json_path is None
            and json_value is None
        )
    if assertion_type == "json":
        return (
            keyword is None
            and isinstance(json_path, str)
            and 1 <= len(json_path) <= 200
            and _JSON_PATH_PATTERN.match(json_path) is not None
            and isinstance(json_value, str)
            and len(json_value) <= 500
        )
    return False


def _validate_assertion_model(model: Any) -> Any:
    values = {field: getattr(model, field) for field in ASSERTION_FIELDS}
    if not _assertion_config_valid(values):
        raise ValueError("Assertion configuration is invalid.")
    return model


class MonitorCreateRequest(BaseModel):
    """Create-monitor request; unknown/privileged fields are rejected."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    url: str = Field(min_length=1, max_length=2048)
    alert_email: EmailStr
    interval_minutes: StrictInt = Field(default=5)
    timeout_seconds: StrictInt = Field(default=5, ge=1, le=30)
    success_status_codes: list[int] = Field(default_factory=lambda: list(range(200, 300)))
    failure_status_codes: list[int] = Field(default_factory=lambda: [500, 502, 503, 504])
    consecutive_failure_threshold: StrictInt = Field(default=3, ge=1, le=10)
    telegram: Optional[MonitorTelegramConfig] = None
    webhook_url: Optional[str] = Field(default=None, max_length=2048)
    assertion_type: Optional[Literal["keyword", "json"]] = None
    expected_keyword: Optional[str] = Field(default=None, min_length=1, max_length=500)
    expected_json_path: Optional[str] = Field(
        default=None,
        min_length=1,
        max_length=200,
        pattern=r"^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)*$",
    )
    expected_json_value: Optional[str] = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _validate_assertion(self) -> Any:
        return _validate_assertion_model(self)

    @field_validator("name", mode="after")
    @classmethod
    def _validate_name_field(cls, value: str) -> str:
        return _validate_name(value)

    @field_validator("url", mode="after")
    @classmethod
    def _validate_url_field(cls, value: str) -> str:
        return _validate_url_syntax(value)

    @field_validator("alert_email", mode="before")
    @classmethod
    def _normalize_alert_email_field(cls, value: Any) -> Any:
        return _normalize_email(value)

    @field_validator("success_status_codes", "failure_status_codes", mode="before")
    @classmethod
    def _validate_status_code_lists(cls, value: Any) -> Any:
        return _validate_status_codes(value)

    @field_validator("interval_minutes", mode="after")
    @classmethod
    def _validate_interval(cls, value: int) -> int:
        if value not in {1, 5, 15}:
            raise ValueError("Interval must be 1, 5, or 15 minutes.")
        return value


class MonitorUpdateRequest(BaseModel):
    """Partial monitor update; unknown/privileged fields are rejected."""

    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = None
    url: Optional[str] = None
    alert_email: Optional[EmailStr] = None
    interval_minutes: Optional[StrictInt] = None
    timeout_seconds: Optional[StrictInt] = Field(default=None, ge=1, le=30)
    success_status_codes: Optional[list[int]] = None
    failure_status_codes: Optional[list[int]] = None
    consecutive_failure_threshold: Optional[StrictInt] = Field(default=None, ge=1, le=10)
    telegram: Optional[MonitorTelegramConfig] = None
    webhook_url: Optional[str] = Field(default=None, max_length=2048)
    # Public-status visibility may only be changed by an explicit
    # update (never at creation, never implicitly; see Prompt 1 §5B).
    status_visible: Optional[bool] = None
    assertion_type: Optional[Literal["keyword", "json"]] = None
    expected_keyword: Optional[str] = Field(default=None, min_length=1, max_length=500)
    expected_json_path: Optional[str] = Field(
        default=None,
        min_length=1,
        max_length=200,
        pattern=r"^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)*$",
    )
    expected_json_value: Optional[str] = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _validate_assertion(self) -> Any:
        # Partial updates may legitimately send a subset of fields;
        # consistency is re-validated against the merged stored
        # document in update_monitor. Individual field bounds above
        # still apply to whatever is sent.
        return self

    @field_validator("name", mode="after")
    @classmethod
    def _validate_name_field(cls, value: Optional[str]) -> Optional[str]:
        return _validate_name(value) if value is not None else None

    @field_validator("url", mode="after")
    @classmethod
    def _validate_url_field(cls, value: Optional[str]) -> Optional[str]:
        return _validate_url_syntax(value) if value is not None else None

    @field_validator("alert_email", mode="before")
    @classmethod
    def _normalize_alert_email_field(cls, value: Any) -> Any:
        return _normalize_email(value)

    @field_validator("success_status_codes", "failure_status_codes", mode="before")
    @classmethod
    def _validate_status_code_lists(cls, value: Any) -> Any:
        return _validate_status_codes(value)

    @field_validator("interval_minutes", mode="after")
    @classmethod
    def _validate_interval(cls, value: Optional[int]) -> Optional[int]:
        if value is not None and value not in {1, 5, 15}:
            raise ValueError("Interval must be 1, 5, or 15 minutes.")
        return value


class MonitorResponse(ApiModel):
    """Safe monitor representation returned by the CRUD endpoints."""

    id: str
    name: str
    url: str
    alert_email: str
    interval_minutes: int
    timeout_seconds: int
    success_status_codes: list[int]
    failure_status_codes: list[int]
    consecutive_failure_threshold: int
    status: MonitorStatus
    last_checked_at: Optional[datetime] = None
    last_status_code: Optional[int] = None
    last_latency_ms: Optional[float] = None
    assertion_type: Optional[str] = None
    expected_keyword: Optional[str] = None
    expected_json_path: Optional[str] = None
    expected_json_value: Optional[str] = None
    ssl_days_remaining: Optional[float] = None
    certificate_expiry: Optional[datetime] = None
    security_grade: Optional[str] = None
    hsts_present: Optional[bool] = None
    x_frame_options_present: Optional[bool] = None
    csp_present: Optional[bool] = None
    telegram_configured: bool = False
    webhook_configured: bool = False
    # Prompt 4 (Phase 6): owner-facing public-visibility flag. Stored on
    # the monitor since Prompt 1 but previously omitted from this
    # response. Public endpoints still filter server-side and never
    # expose this or other private monitor metadata.
    status_visible: bool = False
    # Boolean only: an agent key exists. Never the key or its hash.
    agent_configured: bool = False
    created_at: datetime
    updated_at: datetime


class MonitorCheckResponse(ApiModel):
    checked_at: datetime
    status_code: Optional[int] = None
    latency_ms: Optional[float] = None
    is_failure: bool
    error_code: Optional[str] = None
    ssl_days_remaining: Optional[float] = None
    certificate_expiry: Optional[datetime] = None
    security_grade: Optional[str] = None
    hsts_present: Optional[bool] = None
    x_frame_options_present: Optional[bool] = None
    csp_present: Optional[bool] = None


def _database_unavailable() -> ApiError:
    return ApiError(503, "database_unavailable", "Database is unavailable.")


def _not_found() -> ApiError:
    return ApiError(404, "not_found", "Monitor not found.")


def _invalid_url() -> ApiError:
    return ApiError(422, "validation_failed", "Enter a valid public HTTP or HTTPS URL.")


def _parse_monitor_id(monitor_id: str) -> ObjectId:
    try:
        return ObjectId(monitor_id)
    except (InvalidId, TypeError, ValueError):
        raise _not_found() from None


def _present_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value)


def _telegram_configured(
    value: Any,
    *,
    settings: Any,
    user_id: Any,
    monitor_id: Any,
) -> bool:
    if not isinstance(value, dict) or value.get("chat_id") is None:
        return False
    try:
        normalize_telegram_chat_id(value.get("chat_id"))
        cipher = cipher_from_settings(settings)
    except (ValueError, SecretError):
        return False
    if secret_is_usable(
        cipher,
        value.get("bot_token"),
        **monitor_secret_context(user_id, monitor_id, "telegram.bot_token"),
    ):
        return True
    token = value.get("bot_token")
    return isinstance(token, str) and bool(token) and not token.startswith("enc:")


def _webhook_configured(value: Any, *, settings: Any, user_id: Any, monitor_id: Any) -> bool:
    try:
        cipher = cipher_from_settings(settings)
    except SecretError:
        return False
    if secret_is_usable(
        cipher,
        value,
        **monitor_secret_context(user_id, monitor_id, "webhook_url"),
    ):
        return True
    return isinstance(value, str) and bool(value) and not value.startswith("enc:")


def _cipher(settings: Any) -> SecretCipher:
    try:
        return cipher_from_settings(settings)
    except SecretError:
        raise ApiError(500, "internal_error", "Notification configuration is unavailable.") from None


def _validate_telegram_fields(telegram: dict[str, Any]) -> None:
    if "bot_token" in telegram and not _present_string(telegram.get("bot_token")):
        raise ApiError(422, "validation_failed", "Telegram configuration is invalid.")
    if "chat_id" in telegram and telegram.get("chat_id") is not None:
        try:
            telegram["chat_id"] = normalize_telegram_chat_id(telegram["chat_id"])
        except ValueError:
            raise ApiError(422, "validation_failed", "Telegram chat ID is invalid.") from None


async def _validate_webhook_url(url: str) -> None:
    try:
        await validate_monitor_url(url)
    except InvalidMonitorUrl:
        raise _invalid_url() from None


async def _sync_schedule(
    monitor: Optional[dict[str, Any]],
    *,
    monitor_id: Optional[ObjectId] = None,
) -> None:
    """Synchronize the scheduler after a committed monitor mutation.

    The database mutation is authoritative and is not rolled back if scheduler
    synchronization fails. Startup reconciliation recovers the scheduler.
    """

    try:
        synchronized = await sync_monitor_job(monitor, monitor_id=monitor_id)
    except Exception:
        logger.error("Scheduler synchronization failed after a monitor mutation.")
        raise ApiError(
            503,
            "scheduler_unavailable",
            "Monitor change was saved, but scheduling could not be synchronized.",
        ) from None
    if not synchronized:
        raise ApiError(
            503,
            "scheduler_unavailable",
            "Monitor change was saved, but the scheduler is unavailable.",
        )


def _to_response(document: dict[str, Any], settings: Any = None) -> MonitorResponse:
    return MonitorResponse(
        id=str(document["_id"]),
        name=str(document["name"]),
        url=str(document["url"]),
        alert_email=str(document["alert_email"]),
        interval_minutes=int(document.get("interval_minutes", 5)),
        timeout_seconds=int(document.get("timeout_seconds", 5)),
        success_status_codes=list(document.get("success_status_codes", list(range(200, 300)))),
        failure_status_codes=list(document.get("failure_status_codes", [500, 502, 503, 504])),
        consecutive_failure_threshold=int(document.get("consecutive_failure_threshold", 3)),
        status=MonitorStatus(str(document.get("status", "UP"))),
        last_checked_at=document.get("last_checked_at") if isinstance(document.get("last_checked_at"), datetime) else None,
        last_status_code=document.get("last_status_code") if type(document.get("last_status_code")) is int else None,
        last_latency_ms=(
            float(document["last_latency_ms"])
            if isinstance(document.get("last_latency_ms"), (int, float))
            and not isinstance(document.get("last_latency_ms"), bool)
            else None
        ),
        assertion_type=(
            document.get("assertion_type")
            if document.get("assertion_type") in {"keyword", "json"}
            else None
        ),
        expected_keyword=document.get("expected_keyword") if isinstance(document.get("expected_keyword"), str) else None,
        expected_json_path=document.get("expected_json_path") if isinstance(document.get("expected_json_path"), str) else None,
        expected_json_value=document.get("expected_json_value") if isinstance(document.get("expected_json_value"), str) else None,
        ssl_days_remaining=(
            float(document["ssl_days_remaining"])
            if isinstance(document.get("ssl_days_remaining"), (int, float))
            and not isinstance(document.get("ssl_days_remaining"), bool)
            else None
        ),
        certificate_expiry=document.get("certificate_expiry") if isinstance(document.get("certificate_expiry"), datetime) else None,
        security_grade=(
            document.get("security_grade")
            if document.get("security_grade") in {"A+", "A", "B", "C", "D"}
            else None
        ),
        hsts_present=document.get("hsts_present") if isinstance(document.get("hsts_present"), bool) else None,
        x_frame_options_present=document.get("x_frame_options_present") if isinstance(document.get("x_frame_options_present"), bool) else None,
        csp_present=document.get("csp_present") if isinstance(document.get("csp_present"), bool) else None,
        telegram_configured=_telegram_configured(
            document.get("telegram"),
            settings=settings,
            user_id=document.get("user_id"),
            monitor_id=document.get("_id"),
        ),
        webhook_configured=_webhook_configured(
            document.get("webhook_url"),
            settings=settings,
            user_id=document.get("user_id"),
            monitor_id=document.get("_id"),
        ),
        status_visible=document.get("status_visible") is True,
        agent_configured=isinstance(document.get("agent_key_hash"), str) and bool(document.get("agent_key_hash")),
        created_at=document["created_at"],
        updated_at=document["updated_at"],
    )


async def _find_owned_monitor(monitor_object_id: ObjectId, user_id: ObjectId) -> dict[str, Any]:
    try:
        document = await get_collection("monitors").find_one(
            {"_id": monitor_object_id, "user_id": user_id}
        )
    except PyMongoError:
        raise _database_unavailable() from None
    if document is None:
        raise _not_found()
    return document


@router.post("/api/monitors", response_model=MonitorResponse, status_code=201)
async def create_monitor(
    payload: MonitorCreateRequest,
    request: Request,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> MonitorResponse:
    """Create a monitor owned by the authenticated user."""

    try:
        await validate_monitor_url(payload.url)
    except InvalidMonitorUrl:
        raise _invalid_url() from None

    monitor_id = ObjectId()
    telegram: Optional[dict[str, Any]] = None
    if payload.telegram is not None:
        telegram_values: dict[str, Any] = {}
        if payload.telegram.bot_token is not None:
            secret = payload.telegram.bot_token.get_secret_value()
            if secret.strip():
                if len(secret.strip()) < 10:
                    raise ApiError(422, "validation_failed", "Telegram configuration is invalid.")
                telegram_values["bot_token"] = _cipher(request.app.state.settings).encrypt(
                    secret,
                    **monitor_secret_context(current_user.id, monitor_id, "telegram.bot_token"),
                )
        if payload.telegram.chat_id is not None:
            telegram_values["chat_id"] = payload.telegram.chat_id
        _validate_telegram_fields(telegram_values)
        telegram = telegram_values or None

    webhook_url: Optional[str] = None
    if payload.webhook_url is not None and payload.webhook_url.strip():
        cleaned_webhook_url = payload.webhook_url.strip()
        await _validate_webhook_url(cleaned_webhook_url)
        webhook_url = _cipher(request.app.state.settings).encrypt(
            cleaned_webhook_url,
            **monitor_secret_context(current_user.id, monitor_id, "webhook_url"),
        )

    now = datetime.now(timezone.utc)
    document: dict[str, Any] = {
        "_id": monitor_id,
        "user_id": current_user.id,
        "name": payload.name,
        "url": payload.url,
        "alert_email": str(payload.alert_email).strip().lower(),
        "interval_minutes": payload.interval_minutes,
        "timeout_seconds": payload.timeout_seconds,
        "success_status_codes": list(payload.success_status_codes),
        "failure_status_codes": list(payload.failure_status_codes),
        "consecutive_failure_threshold": payload.consecutive_failure_threshold,
        "status": MonitorStatus.UP.value,
        "telegram": telegram,
        "webhook_url": webhook_url,
        "status_visible": False,
        "assertion_type": payload.assertion_type,
        "expected_keyword": payload.expected_keyword,
        "expected_json_path": payload.expected_json_path,
        "expected_json_value": payload.expected_json_value,
        "created_at": now,
        "updated_at": now,
    }

    try:
        result = await get_collection("monitors").insert_one(document)
    except PyMongoError:
        raise _database_unavailable() from None

    inserted_id = getattr(result, "inserted_id", None)
    if inserted_id is None:
        raise _database_unavailable()
    document["_id"] = inserted_id
    await _sync_schedule(document)
    return _to_response(document, request.app.state.settings)


@router.get("/api/monitors", response_model=list[MonitorResponse])
async def list_monitors(
    request: Request,
    status: Optional[MonitorStatus] = Query(default=None),
    q: Optional[str] = Query(default=None),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> list[MonitorResponse]:
    """List only the authenticated user's monitors, with documented filters."""

    query: dict[str, Any] = {"user_id": current_user.id}
    if status is not None:
        query["status"] = status.value
    if q is not None and q.strip():
        pattern = re.escape(q.strip())
        query["$or"] = [
            {"name": {"$regex": pattern, "$options": "i"}},
            {"url": {"$regex": pattern, "$options": "i"}},
        ]

    try:
        documents = await get_collection("monitors").find(query).to_list(length=None)
    except PyMongoError:
        raise _database_unavailable() from None
    return [_to_response(document, request.app.state.settings) for document in documents]


@router.get("/api/monitors/{monitor_id}", response_model=MonitorResponse)
async def get_monitor(
    monitor_id: str,
    request: Request,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> MonitorResponse:
    """Return one owned monitor or the standard not-found response."""

    document = await _find_owned_monitor(_parse_monitor_id(monitor_id), current_user.id)
    return _to_response(document, request.app.state.settings)


@router.put("/api/monitors/{monitor_id}", response_model=MonitorResponse)
async def update_monitor(
    monitor_id: str,
    payload: MonitorUpdateRequest,
    request: Request,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> MonitorResponse:
    """Partially update an owned monitor after revalidating any changes."""

    monitor_object_id = _parse_monitor_id(monitor_id)
    document = await _find_owned_monitor(monitor_object_id, current_user.id)

    notification_updates: dict[str, Any] = {}
    if "telegram" in payload.model_fields_set:
        update = payload.telegram
        if update is None:
            notification_updates["telegram"] = None
        else:
            existing = document.get("telegram")
            telegram = dict(existing) if isinstance(existing, dict) else {}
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
                            raise ApiError(422, "validation_failed", "Telegram configuration is invalid.")
                        else:
                            telegram["bot_token"] = _cipher(request.app.state.settings).encrypt(
                                secret,
                                **monitor_secret_context(
                                    current_user.id, monitor_object_id, "telegram.bot_token"
                                ),
                            )
                elif value is None:
                    telegram.pop(field, None)
                else:
                    telegram[field] = value
            if not telegram:
                notification_updates["telegram"] = None
            else:
                _validate_telegram_fields(telegram)
                notification_updates["telegram"] = telegram

    if "webhook_url" in payload.model_fields_set:
        webhook_url = payload.webhook_url
        if webhook_url is None:
            notification_updates["webhook_url"] = None
        elif not webhook_url.strip():
            pass  # Blank means keep the existing secret.
        else:
            cleaned_webhook_url = webhook_url.strip()
            await _validate_webhook_url(cleaned_webhook_url)
            notification_updates["webhook_url"] = _cipher(
                request.app.state.settings
            ).encrypt(
                cleaned_webhook_url,
                **monitor_secret_context(
                    current_user.id, monitor_object_id, "webhook_url"
                ),
            )

    # Assertion fields merge against the stored configuration and are
    # re-validated as a whole. Explicit null clears a field;
    # {"assertion_type": null} alone clears the whole assertion.
    assertion_updates: dict[str, Any] = {}
    if any(field in payload.model_fields_set for field in ASSERTION_FIELDS):
        if payload.model_fields_set == {"assertion_type"} and payload.assertion_type is None:
            assertion_updates = {field: None for field in ASSERTION_FIELDS}
        else:
            merged = {field: document.get(field) for field in ASSERTION_FIELDS}
            for field in ASSERTION_FIELDS:
                if field in payload.model_fields_set:
                    merged[field] = getattr(payload, field)
            if not _assertion_config_valid(merged):
                raise ApiError(
                    422,
                    "validation_failed",
                    "Assertion configuration is invalid.",
                )
            assertion_updates = merged

    updates = payload.model_dump(exclude_unset=True)
    updates.pop("telegram", None)
    updates.pop("webhook_url", None)
    for field in ASSERTION_FIELDS:
        updates.pop(field, None)
    if any(value is None for value in updates.values()):
        raise ApiError(422, "validation_failed", "Request validation failed.")
    updates.update(notification_updates)
    updates.update(assertion_updates)
    if not updates:
        return _to_response(document, request.app.state.settings)

    if "url" in updates:
        try:
            await validate_monitor_url(str(updates["url"]))
        except InvalidMonitorUrl:
            raise _invalid_url() from None
    if "alert_email" in updates:
        updates["alert_email"] = str(updates["alert_email"]).strip().lower()

    updates["updated_at"] = datetime.now(timezone.utc)
    try:
        result = await get_collection("monitors").update_one(
            {"_id": monitor_object_id, "user_id": current_user.id},
            {"$set": updates},
        )
    except PyMongoError:
        raise _database_unavailable() from None

    if getattr(result, "matched_count", 0) == 0:
        raise _not_found()

    updated_document = await _find_owned_monitor(monitor_object_id, current_user.id)
    await _sync_schedule(updated_document)
    return _to_response(updated_document, request.app.state.settings)


@router.delete("/api/monitors/{monitor_id}", status_code=204)
async def delete_monitor(
    monitor_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> Response:
    """Delete an owned monitor and cascade to its ping logs and incidents."""

    monitor_object_id = _parse_monitor_id(monitor_id)
    await _find_owned_monitor(monitor_object_id, current_user.id)

    try:
        await get_collection("ping_logs").delete_many({"monitor_id": monitor_object_id})
        await get_collection("agent_metrics").delete_many({"monitor_id": monitor_object_id})
        await get_collection("monitor_daily_stats").delete_many({"monitor_id": monitor_object_id})
        incident_documents = (
            await get_collection("incidents")
            .find(
                {"monitor_id": monitor_object_id, "user_id": current_user.id},
                {"_id": 1},
            )
            .to_list(length=None)
        )
        incident_ids = [
            document["_id"]
            for document in incident_documents
            if isinstance(document.get("_id"), ObjectId)
        ]
        if incident_ids:
            await get_collection("notifications").delete_many(
                {
                    "incident_id": {"$in": incident_ids},
                    "user_id": current_user.id,
                }
            )
        await get_collection("incidents").delete_many(
            {"monitor_id": monitor_object_id, "user_id": current_user.id}
        )
        result = await get_collection("monitors").delete_one(
            {"_id": monitor_object_id, "user_id": current_user.id}
        )
    except PyMongoError:
        raise _database_unavailable() from None

    if getattr(result, "deleted_count", 0) == 0:
        raise _not_found()
    await _sync_schedule(None, monitor_id=monitor_object_id)
    return Response(status_code=204)


@router.post("/api/monitors/{monitor_id}/pause", response_model=MonitorResponse)
async def pause_monitor(
    monitor_id: str,
    request: Request,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> MonitorResponse:
    """Pause an owned monitor; scheduled executions skip it while paused."""

    monitor_object_id = _parse_monitor_id(monitor_id)
    document = await _find_owned_monitor(monitor_object_id, current_user.id)
    if document.get("status") == MonitorStatus.PAUSED.value:
        raise ApiError(409, "conflict", "Monitor is already paused.")
    try:
        result = await get_collection("monitors").update_one(
            {
                "_id": monitor_object_id,
                "user_id": current_user.id,
                "status": document.get("status"),
            },
            {
                "$set": {
                    "status": MonitorStatus.PAUSED.value,
                    "updated_at": datetime.now(timezone.utc),
                }
            },
        )
    except PyMongoError:
        raise _database_unavailable() from None
    if getattr(result, "matched_count", 0) == 0:
        raise ApiError(409, "conflict", "Monitor is already paused.")
    updated = await _find_owned_monitor(monitor_object_id, current_user.id)
    await _sync_schedule(updated)
    return _to_response(updated, request.app.state.settings)


@router.post("/api/monitors/{monitor_id}/resume", response_model=MonitorResponse)
async def resume_monitor(
    monitor_id: str,
    request: Request,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> MonitorResponse:
    """Resume an owned paused monitor."""

    monitor_object_id = _parse_monitor_id(monitor_id)
    document = await _find_owned_monitor(monitor_object_id, current_user.id)
    if document.get("status") != MonitorStatus.PAUSED.value:
        raise ApiError(409, "conflict", "Monitor is not paused.")
    try:
        result = await get_collection("monitors").update_one(
            {
                "_id": monitor_object_id,
                "user_id": current_user.id,
                "status": MonitorStatus.PAUSED.value,
            },
            {
                "$set": {
                    "status": MonitorStatus.UP.value,
                    "updated_at": datetime.now(timezone.utc),
                }
            },
        )
    except PyMongoError:
        raise _database_unavailable() from None
    if getattr(result, "matched_count", 0) == 0:
        raise ApiError(409, "conflict", "Monitor is not paused.")
    updated = await _find_owned_monitor(monitor_object_id, current_user.id)
    await _sync_schedule(updated)
    return _to_response(updated, request.app.state.settings)


@router.post(
    "/api/monitors/{monitor_id}/check-now",
    response_model=MonitorCheckResponse,
)
async def check_monitor_now(
    monitor_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> MonitorCheckResponse:
    """Execute an immediate owned-monitor check through the approved service."""

    monitor_object_id = _parse_monitor_id(monitor_id)
    try:
        async with monitor_execution_guard(monitor_object_id):
            result = await execute_and_persist_monitor_check(
                monitor_object_id,
                user_id=current_user.id,
            )
    except MonitorAlreadyRunning:
        raise ApiError(409, "conflict", "A check is already in progress.") from None
    return MonitorCheckResponse(
        checked_at=result.checked_at,
        status_code=result.status_code,
        latency_ms=result.latency_ms,
        is_failure=result.is_failure,
        error_code=result.error_code,
        ssl_days_remaining=result.ssl_days_remaining,
        certificate_expiry=result.certificate_expiry,
        security_grade=result.security_grade,
        hsts_present=result.hsts_present,
        x_frame_options_present=result.x_frame_options_present,
        csp_present=result.csp_present,
    )


__all__ = [
    "MonitorCheckResponse",
    "MonitorCreateRequest",
    "MonitorResponse",
    "MonitorStatus",
    "MonitorUpdateRequest",
    "router",
]
