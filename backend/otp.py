"""Email OTP authentication foundation (Prompt 1, decision D2).

Lifecycle: ``POST /api/auth/send-otp`` creates a six-digit code for an
*existing* account, stores only an HMAC-SHA256 hash (keyed by the JWT
secret, so a database leak alone cannot be brute-forced offline),
expires it after five minutes (TTL index on ``expires_at``; deletion
is asynchronous and expiry is also enforced in code), allows at most
three verification attempts, and enforces a 30-second resend cooldown.
``POST /api/auth/verify-otp`` atomically increments the attempt count
before comparing hashes in constant time, consumes the code on
success, and only then issues the normal HS256 access token.

Enumeration controls: both known and unknown emails receive the same
public ``send-otp`` response (including when SMTP delivery fails for an
existing account); unknown emails create no code and send no mail.
Delivery failures are logged server-side and best-effort remove or
invalidate the undelivered code; verification only accepts codes whose
delivery was confirmed. Verification failures are a single generic error.

Policy: registration/login remain password-based and unchanged. OTP
verification is an email-possession sign-in for existing accounts. A
future email-verification gate on registration is **not** imposed by
this module, and the restricted demo login (Prompt 3) must not
require OTP.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError

from backend.auth import TokenResponse
from backend.database import get_collection
from backend.errors import ApiError
from backend.login_email import LOGIN_NOTIFICATIONS_COLLECTION, schedule_login_notification
from backend.mailer import MailDeliveryError, get_system_mailer
from backend.rate_limit import OTP_SEND_ACCOUNT_LIMIT
from backend.security import create_access_token

router = APIRouter(tags=["auth"])
logger = logging.getLogger(__name__)

OTP_TTL_SECONDS = 300
OTP_MAX_ATTEMPTS = 3
OTP_RESEND_COOLDOWN_SECONDS = 30
# A code is only verifiable after delivery has been confirmed. Records
# written before this field existed (or left behind by a failed cleanup)
# are never treated as delivered; they expire via the 5-minute TTL.
OTP_DELIVERY_PENDING = "pending"
OTP_DELIVERY_DELIVERED = "delivered"
OTP_DELIVERY_FAILED = "failed"


class SendOtpRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr

    @field_validator("email", mode="before")
    @classmethod
    def _normalize_email(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().lower()
        return value


class SendOtpResponse(BaseModel):
    status: str = "accepted"


class VerifyOtpRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    code: str = Field(pattern=r"^[0-9]{6}$")

    @field_validator("email", mode="before")
    @classmethod
    def _normalize_email(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().lower()
        return value


def generate_otp() -> str:
    """Cryptographically secure uniform six-digit code (000000-999999)."""
    return f"{secrets.randbelow(1_000_000):06d}"


def _hash_key(settings: Any) -> str:
    secret = getattr(settings, "jwt_secret", None)
    value = secret.get_secret_value() if hasattr(secret, "get_secret_value") else secret
    if not isinstance(value, str) or not value:
        raise ApiError(500, "internal_error", "Authentication is unavailable.")
    return value


def hash_otp(code: str, key: str) -> str:
    """HMAC-SHA256 of a code under the application secret key."""
    return hmac.new(key.encode("utf-8"), code.encode("utf-8"), hashlib.sha256).hexdigest()


def otp_matches(code: str, stored_hash: Any, key: str) -> bool:
    if not isinstance(stored_hash, str) or not stored_hash:
        return False
    return hmac.compare_digest(hash_otp(code, key), stored_hash)


def _invalid_otp() -> ApiError:
    return ApiError(401, "invalid_otp", "Invalid or expired verification code.")


def _database_unavailable() -> ApiError:
    return ApiError(503, "database_unavailable", "Database is unavailable.")


def _as_utc(value: Any) -> Optional[datetime]:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


async def send_otp_for_email(email: str, settings: Any, *, mailer: Any = None, now: Optional[datetime] = None, rate_limiter: Any = None) -> None:
    """Create+mail a code for an existing account; silent for unknown.

    Raises ``ApiError(503, "email_unavailable")`` when mail delivery or
    delivery-state confirmation fails for an existing account. Codes are
    stored as ``pending`` and become verifiable only after SMTP success
    is confirmed by a conditional ``delivered`` update; best-effort
    cleanup removes or marks undelivered codes, but verification safety
    does not depend on that cleanup succeeding. The public ``send-otp``
    route converts that internal error into the same generic accepted
    response used for unknown accounts.
    """
    # Global configuration check before any account lookup: a missing
    # signing secret must fail for every valid request, not only for
    # requests naming an existing account.
    signing_key = _hash_key(settings)
    normalized = email.strip().lower()
    now = now or datetime.now(timezone.utc)
    users = get_collection("users")
    codes = get_collection("otp_codes")
    try:
        user = await users.find_one({"email": normalized})
    except PyMongoError:
        raise _database_unavailable() from None
    if user is None:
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
            # Cooldown applies only to a delivered code: a failed or pending
            # record (or a legacy record without delivery status) must not
            # block the user from requesting a fresh, deliverable code.
            return

    if rate_limiter is not None:
        # Per-target mail budget (Phase 2): bounds distributed-IP mail
        # cycling against one victim email. Keyed by hash, recorded only
        # when a code will actually be issued; exceeding it silently
        # suppresses issuance (the public route answers identically).
        send_key = "otp_send:" + hashlib.sha256(normalized.encode("utf-8")).hexdigest()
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
        "expires_at": now + timedelta(seconds=OTP_TTL_SECONDS),
    }
    try:
        if existing is not None:
            # Compare-and-set: a concurrent send that already replaced this
            # code owns delivery, so this request must not send a second,
            # immediately-invalid code.
            updated = await codes.update_one(
                {"_id": existing["_id"], "code_hash": existing.get("code_hash")},
                {"$set": document},
            )
            if getattr(updated, "matched_count", 0) == 0:
                return
            stored_id = existing["_id"]
        else:
            # Deterministic _id per normalized email: MongoDB's mandatory
            # unique _id index serializes concurrent first-time sends without
            # requiring a new index or a remote schema migration. Legacy
            # ObjectId documents are still handled by the compare-and-set
            # branch above and expire through the existing TTL.
            document["_id"] = f"otp:{normalized}"
            try:
                result = await codes.insert_one(document)
            except DuplicateKeyError:
                # Another first-time send won. It owns mail delivery; this
                # request is deliberately idempotent and enumeration-safe.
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
        await active_mailer.send_otp_email(normalized, code)
    except MailDeliveryError as exc:
        # Log only the safe failure code: never recipients, OTPs, or
        # exception text from the SMTP transport.
        logger.warning("OTP email delivery failed; mailer_code=%s", exc.code)
        try:
            # Remove only this exact undelivered code; a newer concurrent
            # code must survive this failure path.
            removed = await codes.delete_one(own_pending)
            if getattr(removed, "deleted_count", 0) == 0:
                # Already removed or replaced by a newer send.
                pass
        except PyMongoError:
            logger.warning("Failed to remove undelivered OTP after delivery failure.")
            try:
                # Fallback: durably mark this exact pending code unusable.
                # If this also fails, the record remains ``pending`` and
                # verification still rejects it.
                await codes.update_one(own_pending, {"$set": {"delivery_status": OTP_DELIVERY_FAILED}})
            except PyMongoError:
                logger.warning("Failed to mark undelivered OTP unusable after delivery failure.")
        raise ApiError(503, "email_unavailable", "Verification email could not be sent.") from None

    # SMTP accepted the message: confirm delivery atomically on this exact
    # pending code before it can ever be verified. A stale worker cannot
    # mark a newer replacement code as delivered.
    try:
        confirmed = await codes.update_one(
            own_pending, {"$set": {"delivery_status": OTP_DELIVERY_DELIVERED}}
        )
    except PyMongoError:
        logger.warning("Failed to confirm OTP delivery state.")
        confirmed = None
    if getattr(confirmed, "matched_count", 0) != 1:
        # Fail closed: if the delivered state cannot be confirmed, ensure
        # this exact pending code cannot be verified and report failure.
        try:
            await codes.delete_one(own_pending)
        except PyMongoError:
            logger.warning("Failed to remove unconfirmed OTP after delivery.")
        raise ApiError(503, "email_unavailable", "Verification email could not be sent.") from None


async def _increment_attempts_atomically(codes: Any, document: dict[str, Any], now: datetime) -> Optional[dict[str, Any]]:
    """Atomically consume one attempt; None when expired/exhausted/gone.

    Uses ``find_one_and_update`` against the real PyMongo async API so
    concurrent verifiers serialise in MongoDB and cannot bypass the
    attempt cap. Falls back to a compare-and-set ``update_one`` only
    for test doubles without ``find_one_and_update``.
    """
    find_one_and_update = getattr(codes, "find_one_and_update", None)
    if callable(find_one_and_update):
        return await find_one_and_update(
            {
                "_id": document["_id"],
                "expires_at": {"$gt": now},
                "attempts": {"$lt": OTP_MAX_ATTEMPTS},
            },
            {"$inc": {"attempts": 1}},
            return_document=ReturnDocument.AFTER,
        )
    attempts = document.get("attempts")
    if type(attempts) is not int or attempts >= OTP_MAX_ATTEMPTS:
        return None
    result = await codes.update_one(
        {"_id": document["_id"], "attempts": attempts},
        {"$set": {"attempts": attempts + 1}},
    )
    if getattr(result, "matched_count", 0) == 0:
        return None
    updated = dict(document)
    updated["attempts"] = attempts + 1
    return updated


async def verify_otp_for_email(
    email: str,
    code: str,
    settings: Any,
    *,
    now: Optional[datetime] = None,
    background_tasks: Optional[BackgroundTasks] = None,
) -> TokenResponse:
    """Verify a code and, only on success, issue a normal access token.

    When ``background_tasks`` is supplied (the HTTP route always does), a
    successful verification also schedules the login notification email
    (welcome or welcome back) after the response. Invalid, expired or
    exhausted codes never reach that point and send no email.
    """
    normalized = email.strip().lower()
    now = now or datetime.now(timezone.utc)
    codes = get_collection("otp_codes")
    try:
        document = await codes.find_one({"email": normalized})
    except PyMongoError:
        raise _database_unavailable() from None
    if document is None:
        raise _invalid_otp()
    # Legacy records without ``delivery_status`` and records left behind by
    # a failed cleanup are never accepted; only confirmed deliveries are.
    if document.get("delivery_status") != OTP_DELIVERY_DELIVERED:
        raise _invalid_otp()
    expires_at = _as_utc(document.get("expires_at"))
    if expires_at is None or expires_at <= now:
        try:
            await codes.delete_one({"_id": document["_id"]})
        except PyMongoError:
            pass
        raise _invalid_otp()

    try:
        claimed = await _increment_attempts_atomically(codes, document, now)
    except PyMongoError:
        raise _database_unavailable() from None
    if claimed is None:
        raise _invalid_otp()
    if claimed.get("delivery_status") != OTP_DELIVERY_DELIVERED:
        raise _invalid_otp()

    key = _hash_key(settings)
    if not otp_matches(code, claimed.get("code_hash"), key):
        if claimed.get("attempts", 0) >= OTP_MAX_ATTEMPTS:
            # Attempt exhaustion must not free the resend cooldown:
            # deleting the record let the next send mint a fresh code
            # (and fresh attempts) immediately. Retain the saturated
            # record and restart its cooldown from the exhaustion
            # moment; the attempt claim already refuses further guesses.
            try:
                await codes.update_one(
                    {"_id": claimed["_id"], "code_hash": claimed.get("code_hash")},
                    {"$set": {"last_sent_at": now}},
                )
            except PyMongoError:
                pass
        raise _invalid_otp()

    # Correct code: consume it atomically before issuing any token, so
    # a concurrent verifier cannot reuse the same code.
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
    if getattr(deleted, "deleted_count", 1) == 0:
        raise _invalid_otp()

    try:
        user = await get_collection("users").find_one({"email": normalized})
    except PyMongoError:
        raise _database_unavailable() from None
    if user is None:
        raise _invalid_otp()
    role = user.get("role", "user")
    if not isinstance(role, str) or role not in {"user", "admin"}:
        raise ApiError(401, "invalid_credentials", "Invalid credentials.")
    if user.get("account_status", "active") != "active":
        raise ApiError(403, "account_suspended", "This account has been suspended.")
    stored_version = user.get("token_version", 0)
    if type(stored_version) is not int:
        raise ApiError(401, "invalid_credentials", "Invalid credentials.")
    access_token, expires_in = create_access_token(
        user_id=user["_id"],
        role=role,
        settings=settings,
        token_version=stored_version,
    )
    # Only a fully verified OTP reaches this line. The login email task runs
    # after the token response and resolves the recipient from the stored
    # account, never from the request payload.
    if background_tasks is not None:
        try:
            schedule_login_notification(
                background_tasks,
                user_id=user["_id"],
                settings=settings,
                users=get_collection("users"),
                deliveries=get_collection(LOGIN_NOTIFICATIONS_COLLECTION),
                event_id=secrets.token_hex(16),
            )
        except Exception:
            logger.warning("Login notification could not be scheduled; kind=otp_login")
    return TokenResponse(access_token=access_token, token_type="Bearer", expires_in=expires_in)


@router.post("/api/auth/send-otp", response_model=SendOtpResponse)
async def send_otp(payload: SendOtpRequest, request: Request) -> SendOtpResponse:
    try:
        await send_otp_for_email(
            str(payload.email),
            request.app.state.settings,
            rate_limiter=getattr(request.app.state, "rate_limiter", None),
        )
    except ApiError as exc:
        if exc.code == "email_unavailable":
            # Mail delivery failures occur only for existing accounts.
            # Return the same accepted response as for unknown accounts so
            # SMTP availability cannot be used as an enumeration oracle;
            # the failure is logged server-side by send_otp_for_email.
            return SendOtpResponse()
        raise
    return SendOtpResponse()


@router.post("/api/auth/verify-otp", response_model=TokenResponse)
async def verify_otp(
    payload: VerifyOtpRequest,
    request: Request,
    background_tasks: BackgroundTasks,
) -> TokenResponse:
    return await verify_otp_for_email(
        str(payload.email),
        payload.code,
        request.app.state.settings,
        background_tasks=background_tasks,
    )


__all__ = [
    "OTP_MAX_ATTEMPTS",
    "OTP_RESEND_COOLDOWN_SECONDS",
    "OTP_TTL_SECONDS",
    "SendOtpRequest",
    "SendOtpResponse",
    "TokenResponse",
    "VerifyOtpRequest",
    "generate_otp",
    "hash_otp",
    "otp_matches",
    "router",
    "send_otp_for_email",
    "verify_otp_for_email",
]
