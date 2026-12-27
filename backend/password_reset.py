"""Forgot-password / reset-password flow (purpose-separated from login OTP).

Design mirrors the hardened login-OTP lifecycle in ``backend.otp``
(pending → delivered confirmation, HMAC-hashed codes, attempt caps,
resend cooldown, per-target mail budget, enumeration-safe generic
responses) but with its own collection (``password_reset_codes``), TTL
(15 minutes), and lifecycle, so reset credentials can never be used
as login OTPs or vice versa.

Endpoints:
- ``POST /api/auth/forgot-password`` — always answers the same generic
  ``{"status": "accepted"}`` for known, unknown, suspended, and
  undeliverable addresses alike; only existing active accounts get a
  code (stored hashed, mailed, and marked delivered only after SMTP
  acceptance).
- ``POST /api/auth/reset-password`` — verifies the code with the same
  atomic attempt/consume discipline as OTP, then updates the password
  hash and bumps ``token_version`` (invalidating every session). No
  token is issued: the user returns to Login with the new password.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, EmailStr, Field, SecretStr, field_validator
from pymongo.errors import DuplicateKeyError, PyMongoError

from backend.database import get_collection
from backend.errors import ApiError
from backend.mailer import MailDeliveryError, get_system_mailer
from backend.otp import (
    OTP_DELIVERY_DELIVERED,
    OTP_DELIVERY_FAILED,
    OTP_DELIVERY_PENDING,
    OTP_MAX_ATTEMPTS,
    OTP_RESEND_COOLDOWN_SECONDS,
    _hash_key,
    _increment_attempts_atomically,
    generate_otp,
    hash_otp,
    otp_matches,
)
from backend.rate_limit import OTP_SEND_ACCOUNT_LIMIT
from backend.security import hash_password

router = APIRouter(tags=["auth"])
logger = logging.getLogger(__name__)

RESET_TTL_SECONDS = 900  # 15 minutes


class ForgotPasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr

    @field_validator("email", mode="before")
    @classmethod
    def _normalize_email(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().lower()
        return value


class ForgotPasswordResponse(BaseModel):
    status: str = "accepted"


class ResetPasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    code: str = Field(pattern=r"^[0-9]{6}$")
    new_password: SecretStr = Field(min_length=8, max_length=1024)

    @field_validator("email", mode="before")
    @classmethod
    def _normalize_email(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().lower()
        return value


class ResetPasswordResponse(BaseModel):
    status: str = "password_updated"


def _invalid_reset() -> ApiError:
    return ApiError(401, "invalid_reset_code", "Invalid or expired reset code.")


def _database_unavailable() -> ApiError:
    return ApiError(503, "database_unavailable", "Database is unavailable.")


def _as_utc(value: Any) -> Optional[datetime]:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


async def request_password_reset(
    email: str,
    settings: Any,
    *,
    mailer: Any = None,
    now: Optional[datetime] = None,
    rate_limiter: Any = None,
) -> None:
    """Create+mail a reset code for an existing active account.

    Silent for unknown, suspended, or undeliverable accounts: the
    public route answers identically in every case, and delivery
    failures only ever surface as safe server-side log codes.
    """
    signing_key = _hash_key(settings)
    normalized = email.strip().lower()
    now = now or datetime.now(timezone.utc)
    users = get_collection("users")
    codes = get_collection("password_reset_codes")
    try:
        user = await users.find_one({"email": normalized})
    except PyMongoError:
        raise _database_unavailable() from None
    if user is None or user.get("account_status", "active") != "active":
        # Enumeration-safe: identical public outcome, no code, no mail.
        return

    try:
        existing = await codes.find_one({"email": normalized})
    except PyMongoError:
        raise _database_unavailable() from None
    if existing is not None:
        expires_at = _as_utc(existing.get("expires_at"))
        last_sent_at = _as_utc(existing.get("last_sent_at") or existing.get("created_at"))
        if (
            existing.get("delivery_status") == OTP_DELIVERY_DELIVERED
            and expires_at is not None
            and expires_at > now
            and last_sent_at is not None
            and (now - last_sent_at).total_seconds() < OTP_RESEND_COOLDOWN_SECONDS
        ):
            return

    if rate_limiter is not None:
        send_key = "pwreset_send:" + hashlib.sha256(normalized.encode("utf-8")).hexdigest()
        issued = await rate_limiter.record(send_key, OTP_SEND_ACCOUNT_LIMIT)
        if not issued:
            return

    code = generate_otp()
    code_hash = hash_otp(code, signing_key)
    document: dict[str, Any] = {
        "email": normalized,
        "code_hash": code_hash,
        "delivery_status": OTP_DELIVERY_PENDING,
        "attempts": 0,
        "created_at": now,
        "last_sent_at": now,
        "expires_at": now + timedelta(seconds=RESET_TTL_SECONDS),
    }
    try:
        if existing is not None:
            updated = await codes.update_one(
                {"_id": existing["_id"], "code_hash": existing.get("code_hash")},
                {"$set": document},
            )
            if getattr(updated, "matched_count", 0) == 0:
                return
            stored_id = existing["_id"]
        else:
            document["_id"] = f"pwreset:{normalized}"
            try:
                result = await codes.insert_one(document)
            except DuplicateKeyError:
                return
            stored_id = getattr(result, "inserted_id", None)
    except PyMongoError:
        raise _database_unavailable() from None
    if stored_id is None:
        raise _database_unavailable()

    active_mailer = mailer if mailer is not None else get_system_mailer(settings)
    own_pending = {
        "_id": stored_id,
        "code_hash": code_hash,
        "delivery_status": OTP_DELIVERY_PENDING,
    }
    try:
        send_reset = getattr(active_mailer, "send_password_reset_email", None)
        if callable(send_reset):
            await send_reset(normalized, code)
        else:  # pragma: no cover - custom mailers without the helper
            from email.message import EmailMessage

            message = EmailMessage()
            message["Subject"] = "PulseGuard password reset code"
            message.set_content(
                "Your PulseGuard password reset code is:\n\n"
                f"{code}\n\n"
                "It expires in 15 minutes. If you did not request it, ignore this email.\n"
            )
            await active_mailer.send_message(message)
    except MailDeliveryError as exc:
        logger.warning("Password reset email delivery failed; mailer_code=%s", exc.code)
        try:
            await codes.delete_one(own_pending)
        except PyMongoError:
            try:
                await codes.update_one(
                    own_pending, {"$set": {"delivery_status": OTP_DELIVERY_FAILED}}
                )
            except PyMongoError:
                logger.warning("Failed to invalidate undelivered reset code.")
        return
    except Exception:
        logger.warning("Password reset email delivery failed; mailer_code=unexpected")
        try:
            await codes.delete_one(own_pending)
        except PyMongoError:
            pass
        return

    try:
        confirmed = await codes.update_one(
            own_pending, {"$set": {"delivery_status": OTP_DELIVERY_DELIVERED}}
        )
    except PyMongoError:
        logger.warning("Failed to confirm reset email delivery state.")
        confirmed = None
    if getattr(confirmed, "matched_count", 0) != 1:
        try:
            await codes.delete_one(own_pending)
        except PyMongoError:
            logger.warning("Failed to remove unconfirmed reset code.")
        return


async def reset_password_for_email(
    email: str,
    code: str,
    new_password: Any,
    settings: Any,
    *,
    now: Optional[datetime] = None,
) -> None:
    """Verify a reset code and update the password (sessions invalidated)."""
    normalized = email.strip().lower()
    now = now or datetime.now(timezone.utc)
    codes = get_collection("password_reset_codes")
    try:
        document = await codes.find_one({"email": normalized})
    except PyMongoError:
        raise _database_unavailable() from None
    if document is None or document.get("delivery_status") != OTP_DELIVERY_DELIVERED:
        raise _invalid_reset()
    expires_at = _as_utc(document.get("expires_at"))
    if expires_at is None or expires_at <= now:
        try:
            await codes.delete_one({"_id": document["_id"]})
        except PyMongoError:
            pass
        raise _invalid_reset()

    try:
        claimed = await _increment_attempts_atomically(codes, document, now)
    except PyMongoError:
        raise _database_unavailable() from None
    if claimed is None:
        raise _invalid_reset()
    if claimed.get("delivery_status") != OTP_DELIVERY_DELIVERED:
        raise _invalid_reset()

    if not otp_matches(code, claimed.get("code_hash"), _hash_key(settings)):
        if claimed.get("attempts", 0) >= OTP_MAX_ATTEMPTS:
            try:
                await codes.update_one(
                    {"_id": claimed["_id"], "code_hash": claimed.get("code_hash")},
                    {"$set": {"last_sent_at": now}},
                )
            except PyMongoError:
                pass
        raise _invalid_reset()

    # Correct code: consume atomically before touching the account, so
    # a concurrent reset cannot reuse it.
    try:
        deleted = await codes.delete_one(
            {
                "_id": claimed["_id"],
                "code_hash": claimed.get("code_hash"),
                "delivery_status": OTP_DELIVERY_DELIVERED,
            }
        )
    except PyMongoError:
        raise _database_unavailable() from None
    if getattr(deleted, "deleted_count", 0) == 0:
        raise _invalid_reset()

    users = get_collection("users")
    try:
        user = await users.find_one({"email": normalized})
    except PyMongoError:
        raise _database_unavailable() from None
    if user is None or user.get("account_status", "active") != "active":
        # Suspended/deleted accounts gain nothing from recovery; the
        # generic error keeps this indistinguishable from a bad code.
        raise _invalid_reset()

    try:
        await users.update_one(
            {"_id": user["_id"]},
            {
                "$set": {
                    "password_hash": hash_password(new_password),
                    "updated_at": now,
                },
                # Invalidate every outstanding session for the account.
                "$inc": {"token_version": 1},
            },
        )
    except PyMongoError:
        raise _database_unavailable() from None


@router.post("/api/auth/forgot-password", response_model=ForgotPasswordResponse)
async def forgot_password(payload: ForgotPasswordRequest, request: Request) -> ForgotPasswordResponse:
    try:
        await request_password_reset(
            str(payload.email),
            request.app.state.settings,
            rate_limiter=getattr(request.app.state, "rate_limiter", None),
        )
    except ApiError as exc:
        if exc.code == "database_unavailable":
            raise
        # Any other internal failure (e.g. signing unavailable) must not
        # turn the generic response into an oracle either; but a missing
        # JWT secret is a deployment failure surfaced as 500 by _hash_key.
        raise
    return ForgotPasswordResponse()


@router.post("/api/auth/reset-password", response_model=ResetPasswordResponse)
async def reset_password(payload: ResetPasswordRequest, request: Request) -> ResetPasswordResponse:
    await reset_password_for_email(
        str(payload.email),
        payload.code,
        payload.new_password,
        request.app.state.settings,
    )
    return ResetPasswordResponse()


__all__ = [
    "RESET_TTL_SECONDS",
    "router",
    "request_password_reset",
    "reset_password_for_email",
]
