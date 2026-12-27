"""Account management: profile editing, password change, email change,
and account deletion (Prompt 17).

Security invariants:

- Identity always comes from the verified JWT subject
  (``get_current_user``); no endpoint accepts a client-supplied user id.
- Profile updates accept only ``username``. Role, password hash, token
  version, ownership, and every other field are rejected (``extra=
  "forbid"``), so profile editing can never escalate privileges or
  change credentials.
- Email is a login identity and is never replaced silently: a change
  requires the current password (step-up authentication at start) plus
  a six-digit code delivered to the *new* address through the
  existing system mailer, stored only as an HMAC hash (same primitive
  as login OTP), verifiable only after delivery is confirmed, with
  3-attempt cap, 30s resend cooldown, and 5-minute expiry. The
  verified email changes only after the code verifies.
- Password changes verify the current password with Argon2id, hash the
  new password with the existing utility, and bump the user's stored
  ``token_version``. Every outstanding token (including the caller's)
  carries the old version and is rejected afterwards — the caller must
  reauthenticate. The presented token is also explicitly revoked.
- Account deletion requires the current password plus an explicit
  typed confirmation, blocks while a remediation execution could still
  act (PENDING / AWAITING_APPROVAL / APPROVED / RUNNING) or holds a live
  lease, and performs the authoritative owner-scoped deletes plus
  execution-audit owner-tombstoning in one MongoDB transaction. A
  post-commit, idempotent cleanup removes late monitor-scoped rows that
  an already-authorized in-flight request may have written. Remediation execution
  documents are signed audit history: they are never deleted or
  rewritten in place; ``user_id`` is tombstoned and ``approved_by`` is
  removed inside the same transaction. ``account_deleted_at`` is also
  written so the remediation lease acquisition cannot authorize a new
  action afterwards. The HMAC-signed envelope is immutable: it can
  itself contain the original owner id, so it is preserved for audit
  integrity rather than rewritten. The pending audit-retention decision
  covers those records.
  VERIFICATION_PENDING executions are anonymizable (the external action
  already happened; the remaining step is a read-only recovery check),
  but the four blocking states or a live lease abort deletion with 409
  and the account is preserved untouched.
- The account record is deleted with a compare-and-set guard on the
  verified password hash and token version, so a concurrent password or
  email change cannot leave a half-reauthenticated deletion.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from bson import ObjectId
from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, EmailStr, Field, SecretStr, field_validator
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError

from backend.auth import (
    AuthenticatedUser,
    UserResponse,
    _extract_bearer_token,
    get_current_user,
)
from backend.database import get_collection, run_in_transaction
from backend.errors import ApiError
from backend.mailer import MailDeliveryError, get_system_mailer
from backend.otp import (
    OTP_DELIVERY_DELIVERED,
    OTP_DELIVERY_FAILED,
    OTP_DELIVERY_PENDING,
    OTP_MAX_ATTEMPTS,
    OTP_RESEND_COOLDOWN_SECONDS,
    OTP_TTL_SECONDS,
    _as_utc,
    _hash_key,
    _increment_attempts_atomically,
    generate_otp,
    hash_otp,
    otp_matches,
)
from backend.security import (
    dummy_password_hash,
    hash_password,
    is_usable_password_hash,
    revoke_token,
    verify_password,
)

logger = logging.getLogger("backend.account")

router = APIRouter(tags=["account"])

DELETE_CONFIRMATION_PHRASE = "DELETE"

# Executions in these states may still cause an external action, so an
# account that owns one cannot be deleted yet (409, account preserved).
BLOCKING_REMEDIATION_STATES = ("PENDING", "AWAITING_APPROVAL", "APPROVED", "RUNNING")

# Tombstone owner for anonymized remediation audit records. The all-zero
# ObjectId can never be a real account id issued by MongoDB.
TOMBSTONE_USER_ID = ObjectId("000000000000000000000000")


class _ActiveRemediationError(Exception):
    """Raised inside the deletion transaction to abort with rollback."""


class _AccountGoneError(Exception):
    """Raised inside the deletion transaction when the user vanished."""


class _AccountChangedError(Exception):
    """Raised inside the deletion transaction when credentials changed concurrently."""


def _database_unavailable() -> ApiError:
    return ApiError(503, "database_unavailable", "Database is unavailable.")


def _invalid_credentials() -> ApiError:
    return ApiError(401, "invalid_credentials", "Invalid credentials.")


def _invalid_token() -> ApiError:
    return ApiError(401, "invalid_token", "Access token is missing or invalid.")


def _profile_response(document: Any, fallback: Optional[AuthenticatedUser] = None) -> UserResponse:
    if document is None and fallback is not None:
        return UserResponse(
            id=str(fallback.id),
            username=fallback.username,
            email=fallback.email,
            role=fallback.role,
            status_page_public=fallback.status_page_public,
        )
    return UserResponse(
        id=str(document["_id"]),
        username=str(document.get("username", "")),
        email=str(document.get("email", "")),
        role=str(document.get("role", "user")),
        status_page_public=bool(document.get("status_page_public", False)),
    )


def _revoke_presented_token(request: Request) -> None:
    """Best-effort explicit revocation; token-version bump already applies."""
    try:
        revoke_token(_extract_bearer_token(request), request.app.state.settings)
    except ApiError:
        pass


async def _load_user(user_id: ObjectId) -> Optional[dict[str, Any]]:
    try:
        return await get_collection("users").find_one({"_id": user_id})
    except PyMongoError:
        raise _database_unavailable() from None


def _password_matches(document: dict[str, Any], password: Any) -> bool:
    """Verify against the stored hash (dummy hash for unusable records)."""
    encoded = dummy_password_hash()
    usable = False
    if is_usable_password_hash(document.get("password_hash")):
        encoded = str(document["password_hash"])
        usable = True
    # Always run the verification (against the dummy hash for unusable
    # records) so the outcome is not a timing oracle for malformed
    # stored hashes; usability is applied to the result only.
    verified = verify_password(password, encoded)
    return usable and verified


# ---------------------------------------------------------------------------
# Profile editing
# ---------------------------------------------------------------------------


class ProfileUpdateRequest(BaseModel):
    """Profile update. Only ``username`` is editable; every other field
    (email, role, password, token_version, status flags, ...) is rejected
    by ``extra="forbid"``. Email changes use the verified flow below."""

    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=3, max_length=50, pattern=r"^[A-Za-z0-9_]+$")


@router.patch("/api/me", response_model=UserResponse)
async def update_profile(
    payload: ProfileUpdateRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> UserResponse:
    """Update the caller's username; identity is the JWT subject only."""
    if payload.username == current_user.username:
        return _profile_response(None, current_user)

    users = get_collection("users")
    try:
        existing = await users.find_one(
            {"username": payload.username, "_id": {"$ne": current_user.id}}
        )
    except PyMongoError:
        raise _database_unavailable() from None
    if existing is not None:
        raise ApiError(409, "username_taken", "Username is already in use.")

    now = datetime.now(timezone.utc)
    try:
        result = await users.update_one(
            {"_id": current_user.id},
            {"$set": {"username": payload.username, "updated_at": now}},
        )
    except DuplicateKeyError:
        raise ApiError(409, "username_taken", "Username is already in use.") from None
    except PyMongoError:
        raise _database_unavailable() from None
    if getattr(result, "matched_count", 0) == 0:
        raise _invalid_token()

    updated = await _load_user(current_user.id)
    return _profile_response(updated, current_user)


# ---------------------------------------------------------------------------
# Password change
# ---------------------------------------------------------------------------


class ChangePasswordRequest(BaseModel):
    """Password change; the new password follows the registration policy."""

    model_config = ConfigDict(extra="forbid")

    current_password: SecretStr = Field(min_length=1, max_length=1024)
    new_password: SecretStr = Field(min_length=8, max_length=1024)


class ChangePasswordResponse(BaseModel):
    status: str = "password_changed"


@router.post("/api/me/change-password", response_model=ChangePasswordResponse)
async def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> ChangePasswordResponse:
    """Verify the current password, store a new Argon2id hash, and bump
    the token version so every existing session (including this one)
    must reauthenticate with the new password."""
    document = await _load_user(current_user.id)
    if document is None:
        raise _invalid_token()
    if not _password_matches(document, payload.current_password):
        raise _invalid_credentials()
    if payload.new_password.get_secret_value() == payload.current_password.get_secret_value():
        raise ApiError(
            422, "password_unchanged", "New password must differ from the current password."
        )

    old_hash = str(document.get("password_hash", ""))
    now = datetime.now(timezone.utc)
    try:
        result = await get_collection("users").update_one(
            {"_id": current_user.id, "password_hash": old_hash},
            {
                "$set": {
                    "password_hash": hash_password(payload.new_password),
                    "updated_at": now,
                },
                "$inc": {"token_version": 1},
            },
        )
    except PyMongoError:
        raise _database_unavailable() from None
    if getattr(result, "matched_count", 0) == 0:
        # The stored hash changed between verification and update: a
        # concurrent password change won. Nothing was modified by us.
        raise ApiError(
            409,
            "password_changed_concurrently",
            "Your password was changed by another request. Sign in again.",
        )

    _revoke_presented_token(request)
    return ChangePasswordResponse()


# ---------------------------------------------------------------------------
# Verified email change
# ---------------------------------------------------------------------------


class StartEmailChangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    new_email: EmailStr
    # Step-up authentication: starting an email change rebinds the
    # passwordless OTP login identity, so it requires knowledge of the
    # current password in addition to a valid access token. A stolen
    # bearer token alone can therefore no longer redirect the account
    # (and its OTP sign-in) to an attacker-controlled address.
    password: SecretStr = Field(min_length=1, max_length=1024)

    @field_validator("new_email", mode="before")
    @classmethod
    def _normalize_new_email(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().lower()
        return value


class VerifyEmailChangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(pattern=r"^[0-9]{6}$")


class EmailChangeResponse(BaseModel):
    status: str


def _invalid_email_code() -> ApiError:
    return ApiError(401, "invalid_code", "Invalid or expired verification code.")


@router.post("/api/me/email-change/start", response_model=EmailChangeResponse)
async def start_email_change(
    payload: StartEmailChangeRequest,
    request: Request,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> EmailChangeResponse:
    """Begin a verified email change: mail a code to the new address.

    The current verified email is untouched until the code verifies.
    """
    normalized = str(payload.new_email).strip().lower()

    users = get_collection("users")
    document = await _load_user(current_user.id)
    if document is None:
        raise _invalid_token()
    if not _password_matches(document, payload.password):
        raise _invalid_credentials()

    if normalized == current_user.email:
        raise ApiError(422, "email_unchanged", "New email must differ from your current email.")
    changes = get_collection("email_change_requests")
    try:
        owner = await users.find_one({"email": normalized})
        existing = await changes.find_one({"user_id": current_user.id})
    except PyMongoError:
        raise _database_unavailable() from None
    if owner is not None and owner.get("_id") != current_user.id:
        raise ApiError(409, "email_in_use", "That email cannot be used.")

    now = datetime.now(timezone.utc)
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
            # Cooldown: keep the existing valid code; send nothing new.
            # Only a confirmed-delivered code earns the cooldown (same
            # rule as login OTP): a pending/failed record must not block
            # a fresh, deliverable code.
            return EmailChangeResponse(status="accepted")

    # Per-target mail budget (Phase 2): multiple attacker accounts must
    # not be able to mail-bomb one target address with email-change
    # codes. Keyed by hash; suppresses issuance silently when exceeded.
    rate_limiter = getattr(request.app.state, "rate_limiter", None)
    if rate_limiter is not None:
        from backend.rate_limit import OTP_SEND_ACCOUNT_LIMIT

        send_key = "email_change_send:" + hashlib.sha256(
            normalized.encode("utf-8")
        ).hexdigest()
        if not await rate_limiter.record(send_key, OTP_SEND_ACCOUNT_LIMIT):
            return EmailChangeResponse(status="accepted")

    code = generate_otp()
    settings = request.app.state.settings
    code_hash = hash_otp(code, _hash_key(settings))
    document: dict[str, Any] = {
        "user_id": current_user.id,
        "new_email": normalized,
        "code_hash": code_hash,
        # Verifiable only after SMTP delivery is confirmed below, so a
        # failed delivery can never leave a usable credential behind
        # even if cleanup of the stored record fails.
        "delivery_status": OTP_DELIVERY_PENDING,
        "attempts": 0,
        "created_at": now,
        "last_sent_at": now,
        "expires_at": now + timedelta(seconds=OTP_TTL_SECONDS),
    }
    try:
        if existing is not None:
            # Compare-and-set on the pending code: exactly one concurrent
            # start can replace it and send mail. A loser is idempotent.
            stored = await changes.find_one_and_update(
                {
                    "_id": existing["_id"],
                    "user_id": current_user.id,
                    "code_hash": existing.get("code_hash"),
                },
                {"$set": document},
                return_document=ReturnDocument.AFTER,
            )
            if stored is None:
                return EmailChangeResponse(status="accepted")
            stored_id = stored["_id"]
        else:
            try:
                result = await changes.insert_one(document)
            except DuplicateKeyError:
                # The unique (user_id) index means another start created
                # the pending request first; it owns delivery.
                return EmailChangeResponse(status="accepted")
            stored_id = getattr(result, "inserted_id", None)
    except PyMongoError:
        raise _database_unavailable() from None
    if stored_id is None:
        raise _database_unavailable()

    own_pending = {
        "_id": stored_id,
        "user_id": current_user.id,
        "code_hash": code_hash,
        "delivery_status": OTP_DELIVERY_PENDING,
    }
    try:
        await get_system_mailer(settings).send_otp_email(normalized, code)
    except MailDeliveryError:
        try:
            # Only remove the code this request stored, never a newer one.
            removed = await changes.delete_one(own_pending)
            if getattr(removed, "deleted_count", 0) == 0:
                # Already removed or replaced by a newer request; the
                # pending record is not ours to mutate further.
                pass
        except PyMongoError:
            # Fallback: durably mark this exact pending code unusable.
            # Verification also rejects non-delivered records, so safety
            # does not depend on this cleanup succeeding.
            try:
                await changes.update_one(
                    own_pending, {"$set": {"delivery_status": OTP_DELIVERY_FAILED}}
                )
            except PyMongoError:
                pass
        raise ApiError(503, "email_unavailable", "Verification email could not be sent.") from None

    # SMTP accepted the message: confirm delivery atomically on this
    # exact pending code before it can ever be verified.
    try:
        confirmed = await changes.update_one(
            own_pending, {"$set": {"delivery_status": OTP_DELIVERY_DELIVERED}}
        )
    except PyMongoError:
        confirmed = None
    if getattr(confirmed, "matched_count", 0) != 1:
        try:
            await changes.delete_one(own_pending)
        except PyMongoError:
            pass
        raise ApiError(503, "email_unavailable", "Verification email could not be sent.") from None
    return EmailChangeResponse(status="accepted")


@router.post("/api/me/email-change/verify", response_model=EmailChangeResponse)
async def verify_email_change(
    payload: VerifyEmailChangeRequest,
    request: Request,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> EmailChangeResponse:
    """Verify the mailed code and atomically replace the login email.

    On success the token version is bumped: every session (including
    this one) must sign in again with the new email address.
    """
    settings = request.app.state.settings
    changes = get_collection("email_change_requests")
    users = get_collection("users")
    now = datetime.now(timezone.utc)
    try:
        document = await _load_user(current_user.id)
        pending = await changes.find_one({"user_id": current_user.id})
    except PyMongoError:
        raise _database_unavailable() from None
    if document is None:
        raise _invalid_token()
    if pending is None:
        raise _invalid_email_code()
    # Only codes whose delivery was confirmed are verifiable. Records
    # left pending/failed by an interrupted delivery (or predating the
    # delivery_status field) are never accepted.
    if pending.get("delivery_status") != OTP_DELIVERY_DELIVERED:
        raise _invalid_email_code()

    expires_at = _as_utc(pending.get("expires_at"))
    if expires_at is None or expires_at <= now:
        try:
            await changes.delete_one({"_id": pending["_id"], "user_id": current_user.id})
        except PyMongoError:
            pass
        raise _invalid_email_code()

    try:
        claimed = await _increment_attempts_atomically(changes, pending, now)
    except PyMongoError:
        raise _database_unavailable() from None
    if claimed is None:
        raise _invalid_email_code()
    if claimed.get("delivery_status") != OTP_DELIVERY_DELIVERED:
        raise _invalid_email_code()

    if not otp_matches(payload.code, claimed.get("code_hash"), _hash_key(settings)):
        if claimed.get("attempts", 0) >= OTP_MAX_ATTEMPTS:
            # Retain the saturated record and restart its resend cooldown
            # from the exhaustion moment (same Phase 2 rule as login
            # OTP): deleting it would let the next start mint a fresh
            # code and fresh attempts immediately.
            try:
                await changes.update_one(
                    {
                        "_id": claimed["_id"],
                        "user_id": current_user.id,
                        "code_hash": claimed.get("code_hash"),
                    },
                    {"$set": {"last_sent_at": now}},
                )
            except PyMongoError:
                pass
        raise _invalid_email_code()

    new_email = str(claimed.get("new_email", "")).strip().lower()
    if not new_email or new_email == str(document.get("email", "")):
        raise _invalid_email_code()

    try:
        owner = await users.find_one({"email": new_email})
    except PyMongoError:
        raise _database_unavailable() from None
    if owner is not None and owner.get("_id") != current_user.id:
        try:
            await changes.delete_many({"user_id": current_user.id})
        except PyMongoError:
            pass
        raise ApiError(409, "email_in_use", "That email cannot be used.")

    try:
        result = await users.update_one(
            {"_id": current_user.id, "email": document.get("email")},
            {"$set": {"email": new_email, "updated_at": now}, "$inc": {"token_version": 1}},
        )
    except DuplicateKeyError:
        raise ApiError(409, "email_in_use", "That email cannot be used.") from None
    except PyMongoError:
        raise _database_unavailable() from None
    if getattr(result, "matched_count", 0) == 0:
        raise ApiError(409, "email_in_use", "That email cannot be used.")

    try:
        await changes.delete_many({"user_id": current_user.id})
    except PyMongoError:
        pass
    _revoke_presented_token(request)
    return EmailChangeResponse(status="email_changed")


# ---------------------------------------------------------------------------
# Account deletion
# ---------------------------------------------------------------------------


class DeleteAccountRequest(BaseModel):
    """Account deletion requires password reauthentication plus an
    explicit typed confirmation phrase; identity comes from the JWT."""

    model_config = ConfigDict(extra="forbid")

    password: SecretStr = Field(min_length=1, max_length=1024)
    confirmation: str = Field(min_length=1, max_length=64)


def _remediation_conflict() -> ApiError:
    return ApiError(
        409,
        "remediation_active",
        "Account deletion is temporarily unavailable while remediation is active. "
        "Wait for it to finish, then try again.",
    )


def _active_remediation_query(user_id: ObjectId, now: datetime) -> dict[str, Any]:
    """Owned executions that could still act or hold an unexpired lease."""

    return {
        "user_id": user_id,
        "$or": [
            {"state": {"$in": list(BLOCKING_REMEDIATION_STATES)}},
            {"lease_expires_at": {"$gt": now}},
        ],
    }


@router.post("/api/me/delete", status_code=204)
async def delete_account(
    payload: DeleteAccountRequest,
    request: Request,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> Response:
    """Permanently delete the caller's account and owner-scoped data.

    All deletes and the remediation-audit anonymization run in one
    MongoDB transaction. Pre-transaction checks (password, active
    remediation) produce a clear 409/401 without touching any data.
    """
    if payload.confirmation != DELETE_CONFIRMATION_PHRASE:
        raise ApiError(
            422,
            "confirmation_mismatch",
            f"Type {DELETE_CONFIRMATION_PHRASE} to confirm account deletion.",
        )

    document = await _load_user(current_user.id)
    if document is None:
        raise _invalid_token()
    if not _password_matches(document, payload.password):
        raise _invalid_credentials()

    user_id = current_user.id
    user_email = str(document.get("email", ""))
    verified_password_hash = str(document["password_hash"])
    stored_token_version = document.get("token_version", 0)
    if type(stored_token_version) is not int:
        stored_token_version = 0

    executions = get_collection("remediation_executions")
    try:
        active = await executions.count_documents(
            _active_remediation_query(user_id, datetime.now(timezone.utc))
        )
    except PyMongoError:
        raise _database_unavailable() from None
    if active:
        raise _remediation_conflict()

    async def _delete_in_transaction(session: Any) -> list[ObjectId]:
        # Re-check inside the transaction: with_transaction retries the
        # callback on write conflicts, and the re-check then observes
        # any execution created or leased after the pre-check.
        active_now = await executions.count_documents(
            _active_remediation_query(user_id, datetime.now(timezone.utc)),
            session=session,
        )
        if active_now:
            raise _ActiveRemediationError()

        monitor_documents = (
            await get_collection("monitors")
            .find({"user_id": user_id}, {"_id": 1}, session=session)
            .to_list(length=None)
        )
        monitor_ids = [
            doc["_id"] for doc in (monitor_documents or []) if isinstance(doc.get("_id"), ObjectId)
        ]

        # Remediation audit history is never deleted or rewritten in place:
        # detach the owner and approver while preserving the signed payload.
        # ``account_deleted_at`` is also the lease-acquisition fence checked
        # by remediation.acquire_lease. The signed envelope may retain the
        # original owner id; it cannot be altered without breaking HMAC
        # integrity, and the audit-retention decision is still pending.
        await executions.update_many(
            {"user_id": user_id},
            {
                "$set": {
                    "user_id": TOMBSTONE_USER_ID,
                    "account_deleted_at": datetime.now(timezone.utc),
                },
                "$unset": {"approved_by": ""},
            },
            session=session,
        )

        await get_collection("notifications").delete_many(
            {"user_id": user_id}, session=session
        )
        await get_collection("incidents").delete_many({"user_id": user_id}, session=session)
        if monitor_ids:
            scoped = {"monitor_id": {"$in": monitor_ids}}
            await get_collection("ping_logs").delete_many(scoped, session=session)
            await get_collection("agent_metrics").delete_many(scoped, session=session)
            await get_collection("monitor_daily_stats").delete_many(scoped, session=session)
            await get_collection("remediation_cooldowns").delete_many(
                scoped, session=session
            )
        await get_collection("remediation_policies").delete_many(
            {"user_id": user_id}, session=session
        )
        await get_collection("email_change_requests").delete_many(
            {"user_id": user_id}, session=session
        )
        await get_collection("otp_codes").delete_many({"email": user_email}, session=session)

        # Deleting monitors revokes their agent-key hashes and stops future
        # telemetry/scheduling for this account.
        await get_collection("monitors").delete_many({"user_id": user_id}, session=session)

        # Compare-and-set on the credentials verified above: a concurrent
        # password or verified-email change aborts (and rolls back) the
        # whole deletion instead of deleting a half-reauthenticated account.
        user_guard: dict[str, Any] = {
            "_id": user_id,
            "password_hash": verified_password_hash,
        }
        if stored_token_version == 0:
            user_guard["$or"] = [
                {"token_version": 0},
                {"token_version": {"$exists": False}},
            ]
        else:
            user_guard["token_version"] = stored_token_version
        deleted_user = await get_collection("users").delete_one(user_guard, session=session)
        if getattr(deleted_user, "deleted_count", 0) == 0:
            remaining = await get_collection("users").find_one(
                {"_id": user_id}, {"_id": 1}, session=session
            )
            if remaining is None:
                raise _AccountGoneError()
            raise _AccountChangedError()
        return monitor_ids

    deleted_monitor_ids: list[ObjectId]
    try:
        deleted_monitor_ids = await run_in_transaction(_delete_in_transaction)
    except _ActiveRemediationError:
        raise _remediation_conflict() from None
    except _AccountChangedError:
        raise ApiError(
            409,
            "account_changed",
            "Account credentials changed concurrently. Sign in again.",
        ) from None
    except _AccountGoneError:
        raise _invalid_token() from None
    except PyMongoError:
        raise _database_unavailable() from None

    _revoke_presented_token(request)

    # Post-commit side effect (cannot join the transaction): remove any
    # monitor-scoped row that an already-authorized in-flight request wrote
    # while the transaction was committing. Monitor ObjectIds are never
    # reused, so this cannot touch another account. Idempotent and
    # best-effort: a late write after this pass is covered by the monitor's
    # absent owner/key (and the existing TTLs).
    cleanup_monitor_ids = set(deleted_monitor_ids)
    try:
        # A request authorized before the transaction snapshot can insert a
        # monitor after it. The owner is already deleted, so every monitor
        # still carrying this user_id is late and must be revoked too.
        late_monitors = (
            await get_collection("monitors")
            .find({"user_id": user_id}, {"_id": 1})
            .to_list(length=None)
        )
        late_ids = [
            doc["_id"] for doc in (late_monitors or []) if isinstance(doc.get("_id"), ObjectId)
        ]
        if late_ids:
            cleanup_monitor_ids.update(late_ids)
            await get_collection("monitors").delete_many(
                {"_id": {"$in": late_ids}, "user_id": user_id}
            )
        if cleanup_monitor_ids:
            scoped = {"monitor_id": {"$in": list(cleanup_monitor_ids)}}
            for collection_name in (
                "ping_logs",
                "agent_metrics",
                "monitor_daily_stats",
                "remediation_cooldowns",
            ):
                await get_collection(collection_name).delete_many(scoped)
    except PyMongoError:
        logger.warning("post-deletion monitor artifact cleanup failed")

    # Post-commit side effect (cannot join the transaction): drop this
    # account's scheduler jobs. Best-effort — reconcile also runs at
    # startup, and a stale job for a deleted monitor no-ops safely.
    try:
        from backend.monitor_jobs import reconcile_monitor_jobs
        from backend.scheduler import get_scheduler, is_scheduler_running

        if is_scheduler_running():
            await reconcile_monitor_jobs(get_scheduler())
    except Exception:  # noqa: BLE001 - post-commit, must not fail deletion
        logger.warning("post-deletion scheduler reconcile failed")

    return Response(status_code=204)


__all__ = [
    "BLOCKING_REMEDIATION_STATES",
    "DELETE_CONFIRMATION_PHRASE",
    "TOMBSTONE_USER_ID",
    "router",
]
