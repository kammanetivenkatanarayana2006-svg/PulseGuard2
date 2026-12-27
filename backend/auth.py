"""Registration, login, logout, and authenticated-user support.

Notification-settings endpoints live in ``notification_settings`` and
email OTP endpoints in ``otp``. Refresh tokens are not implemented:
the API issues a single short-lived HS256 access token per login.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Optional

from bson import ObjectId
from bson.errors import InvalidId
from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, EmailStr, Field, SecretStr, StrictBool, field_validator
from pymongo.errors import DuplicateKeyError, PyMongoError

from backend.database import get_collection
from backend.errors import ApiError
from backend.login_email import LOGIN_NOTIFICATIONS_COLLECTION, schedule_login_notification
from backend.rate_limit import ACCOUNT_LOGIN_FAILURE_LIMIT
from backend.security import (
    create_access_token,
    decode_access_token,
    dummy_password_hash,
    hash_password,
    is_usable_password_hash,
    revoke_token,
    verify_password,
)

router = APIRouter(tags=["auth"])
logger = logging.getLogger(__name__)


class RegisterRequest(BaseModel):
    """Registration request; privileged or unknown fields are rejected."""

    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=3, max_length=50, pattern=r"^[A-Za-z0-9_]+$")
    email: EmailStr
    password: SecretStr = Field(min_length=8, max_length=1024)

    @field_validator("email", mode="before")
    @classmethod
    def _normalize_email(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().lower()
        return value


class LoginRequest(BaseModel):
    """Login request using a username or email as the identifier."""

    model_config = ConfigDict(extra="forbid")

    identifier: str = Field(min_length=1, max_length=1024)
    password: SecretStr = Field(min_length=1, max_length=1024)

    @field_validator("identifier", mode="before")
    @classmethod
    def _normalize_identifier(cls, value: Any) -> Any:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped.lower() if "@" in stripped else stripped
        return value


class UserResponse(BaseModel):
    """Public authenticated-user fields; never includes credential data."""

    id: str
    username: str
    email: str
    role: str
    status_page_public: bool = False


class TokenResponse(BaseModel):
    """Successful login response."""

    access_token: str
    token_type: str = "Bearer"
    expires_in: int


@dataclass(frozen=True)
class AuthenticatedUser:
    """Authenticated identity resolved from a verified access token."""

    id: ObjectId
    username: str
    email: str
    role: str
    status_page_public: bool = False
    account_status: str = "active"


def account_status_of(document: Mapping[str, Any]) -> str:
    """Stored account status; legacy records without the field are active."""
    raw = document.get("account_status", "active")
    return raw if isinstance(raw, str) else "unknown"


def _database_unavailable() -> ApiError:
    return ApiError(503, "database_unavailable", "Database is unavailable.")


def _invalid_credentials() -> ApiError:
    return ApiError(401, "invalid_credentials", "Invalid credentials.")


def _user_response(document: Mapping[str, Any]) -> UserResponse:
    return UserResponse(
        id=str(document["_id"]),
        username=str(document["username"]),
        email=str(document["email"]),
        role=str(document.get("role", "user")),
        status_page_public=bool(document.get("status_page_public", False)),
    )


def _extract_bearer_token(request: Request) -> str:
    authorization = request.headers.get("Authorization")
    if authorization is None:
        raise ApiError(401, "invalid_token", "Access token is missing or invalid.")

    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise ApiError(401, "invalid_token", "Access token is missing or invalid.")
    return token.strip()


async def get_current_user(request: Request) -> AuthenticatedUser:
    """Resolve the authenticated user from the Bearer access token.

    The token subject is the only source of identity. A client-supplied
    ``user_id`` in a request body, query, or header is never trusted.
    """

    settings = request.app.state.settings
    claims = decode_access_token(_extract_bearer_token(request), settings)
    try:
        user_object_id = ObjectId(claims.subject)
    except (InvalidId, TypeError, ValueError):
        raise ApiError(401, "invalid_token", "Access token is missing or invalid.") from None

    try:
        document = await get_collection("users").find_one({"_id": user_object_id})
    except PyMongoError:
        raise _database_unavailable() from None

    if document is None:
        raise ApiError(401, "invalid_token", "Access token is missing or invalid.")

    username = document.get("username")
    email = document.get("email")
    if not isinstance(username, str) or not isinstance(email, str):
        raise ApiError(401, "invalid_token", "Access token is missing or invalid.")

    # Credential-change invalidation: a password change or verified
    # email change bumps the stored token version, which rejects every
    # previously issued token (including the caller's current session).
    # Records predating token versioning read as version 0, matching
    # legacy tokens that carry no ``tv`` claim.
    stored_version = document.get("token_version", 0)
    if type(stored_version) is not int or stored_version != claims.token_version:
        raise ApiError(401, "invalid_token", "Access token is missing or invalid.")

    # Role is authoritative from the database record, never from the
    # token claims: a demoted/revoked admin must lose the role on the
    # very next request, not at token expiry.
    stored_role = document.get("role", "user")
    if not isinstance(stored_role, str) or stored_role not in {"user", "admin"}:
        raise ApiError(401, "invalid_token", "Access token is missing or invalid.")

    # Suspension is enforced on every request, not only at login: a
    # suspended account loses access immediately, and an unrecognized
    # stored status fails closed.
    stored_status = account_status_of(document)
    if stored_status == "suspended":
        raise ApiError(403, "account_suspended", "This account has been suspended.")
    if stored_status != "active":
        raise ApiError(401, "invalid_token", "Access token is missing or invalid.")

    return AuthenticatedUser(
        id=user_object_id,
        username=username,
        email=email,
        role=stored_role,
        status_page_public=bool(document.get("status_page_public", False)),
        account_status=stored_status,
    )


@router.post("/api/auth/register", response_model=UserResponse, status_code=201)
async def register(payload: RegisterRequest) -> UserResponse:
    """Register a new user with a normalized email and Argon2id hash."""

    users = get_collection("users")
    normalized_email = str(payload.email).strip().lower()

    try:
        existing = await users.find_one(
            {"$or": [{"username": payload.username}, {"email": normalized_email}]}
        )
    except PyMongoError:
        raise _database_unavailable() from None

    if existing is not None:
        # Equalize work with the success path (which hashes next) so the
        # 409 is not a cheap timing oracle for account existence.
        hash_password(payload.password)
        raise ApiError(
            409,
            "username_or_email_taken",
            "Username or email is already in use.",
        )

    now = datetime.now(timezone.utc)
    document: dict[str, Any] = {
        "username": payload.username,
        "email": normalized_email,
        "password_hash": hash_password(payload.password),
        "role": "user",
        "account_status": "active",
        "status_page_public": False,
        # First successful login sets this atomically; registration alone
        # never sends the welcome email or creates an authenticated session.
        "first_login_at": None,
        "created_at": now,
        "updated_at": now,
    }

    try:
        result = await users.insert_one(document)
    except DuplicateKeyError:
        raise ApiError(
            409,
            "username_or_email_taken",
            "Username or email is already in use.",
        ) from None
    except PyMongoError:
        raise _database_unavailable() from None

    inserted_id = getattr(result, "inserted_id", None)
    if inserted_id is None:
        raise _database_unavailable()
    document["_id"] = inserted_id
    return _user_response(document)


@router.post("/api/auth/login", response_model=TokenResponse)
async def login(
    payload: LoginRequest,
    request: Request,
    background_tasks: BackgroundTasks,
) -> TokenResponse:
    """Authenticate by username/email and password, returning a JWT.

    After the token is created, the first successful login schedules a
    welcome email and later logins schedule a welcome-back email. The
    notification runs as a background task, so mail or configuration
    failures can never change the authentication response.
    """

    identifier = payload.identifier
    query: dict[str, Any] = (
        {"email": identifier}
        if "@" in identifier
        else {"$or": [{"username": identifier}, {"email": identifier}]}
    )

    try:
        document = await get_collection("users").find_one(query)
    except PyMongoError:
        raise _database_unavailable() from None

    # Account-aware failure budget (Phase 2): the IP bucket alone is
    # defeated by rotating source addresses. Keyed by the resolved user
    # id for known accounts, else a hash of the normalized identifier,
    # so unknown accounts get the same throttling shape and the stored
    # key never contains a plaintext email/username. The budget decays
    # (600s window) and resets on success; it delays further guesses
    # rather than permanently locking the account.
    rate_limiter = getattr(request.app.state, "rate_limiter", None)
    failure_key = (
        f"login_fail:user:{document['_id']}"
        if document is not None
        else "login_fail:id:"
        + hashlib.sha256(identifier.encode("utf-8")).hexdigest()
    )
    if rate_limiter is not None and await rate_limiter.is_exceeded(
        failure_key, ACCOUNT_LOGIN_FAILURE_LIMIT
    ):
        raise ApiError(
            429,
            "rate_limit_exceeded",
            "Too many requests.",
            headers={
                "Retry-After": str(
                    await rate_limiter.retry_after(
                        failure_key, ACCOUNT_LOGIN_FAILURE_LIMIT
                    )
                )
            },
        )

    async def _record_failure() -> None:
        if rate_limiter is not None:
            await rate_limiter.record(failure_key, ACCOUNT_LOGIN_FAILURE_LIMIT)

    encoded_hash = dummy_password_hash()
    stored_hash_is_usable = False
    if document is not None and is_usable_password_hash(document.get("password_hash")):
        encoded_hash = str(document["password_hash"])
        stored_hash_is_usable = True

    # Always verify a password hash—including for unknown accounts and
    # accounts whose stored hash is missing or malformed—so the failure
    # path does not become a trivial account-existence oracle. A match
    # against the dummy hash can never authenticate an account: success
    # additionally requires an existing document with a usable hash.
    password_matches = verify_password(payload.password, encoded_hash)
    if document is None or not stored_hash_is_usable or not password_matches:
        await _record_failure()
        raise _invalid_credentials()

    role = document.get("role", "user")
    if not isinstance(role, str) or role not in {"user", "admin"}:
        await _record_failure()
        raise _invalid_credentials()

    # Suspended accounts cannot authenticate. Checked only after the
    # password has verified, so suspension state is not leaked to
    # callers who do not hold valid credentials.
    if account_status_of(document) != "active":
        await _record_failure()
        raise ApiError(403, "account_suspended", "This account has been suspended.")

    stored_version = document.get("token_version", 0)
    if type(stored_version) is not int:
        # Fail closed instead of issuing a version-0 token that
        # get_current_user would reject on every subsequent request.
        await _record_failure()
        raise _invalid_credentials()

    if rate_limiter is not None:
        await rate_limiter.reset(failure_key)
    access_token, expires_in = create_access_token(
        user_id=document["_id"],
        role=str(role),
        settings=request.app.state.settings,
        token_version=stored_version,
    )
    # Successful authentication only: schedule the login notification with
    # a per-login event id. The recipient always comes from the stored user
    # record inside the task, never from the request.
    try:
        schedule_login_notification(
            background_tasks,
            user_id=document["_id"],
            settings=request.app.state.settings,
            users=get_collection("users"),
            deliveries=get_collection(LOGIN_NOTIFICATIONS_COLLECTION),
            event_id=secrets.token_hex(16),
        )
    except Exception:
        logger.warning("Login notification could not be scheduled; kind=login")
    return TokenResponse(
        access_token=access_token,
        token_type="Bearer",
        expires_in=expires_in,
    )


@router.post("/api/auth/logout", status_code=204)
async def logout(request: Request) -> Response:
    """Revoke the presented access token in the process-local list."""

    revoke_token(_extract_bearer_token(request), request.app.state.settings)
    return Response(status_code=204)


class StatusPageUpdateRequest(BaseModel):
    """Explicit owner-scoped public-status-page visibility update."""

    model_config = ConfigDict(extra="forbid")

    status_page_public: StrictBool


@router.put("/api/me/status-page", response_model=UserResponse)
async def update_status_page_visibility(
    payload: StatusPageUpdateRequest,
    authenticated_user: AuthenticatedUser = Depends(get_current_user),
) -> UserResponse:
    """Set only the caller's ``status_page_public`` flag.

    Identity comes solely from the verified token subject; no other
    user's document can be addressed through this endpoint.
    """
    now = datetime.now(timezone.utc)
    try:
        result = await get_collection("users").update_one(
            {"_id": authenticated_user.id},
            {
                "$set": {
                    "status_page_public": payload.status_page_public,
                    "updated_at": now,
                }
            },
        )
    except PyMongoError:
        raise _database_unavailable() from None
    if getattr(result, "matched_count", 0) == 0:
        raise ApiError(401, "invalid_token", "Access token is missing or invalid.")
    return UserResponse(
        id=str(authenticated_user.id),
        username=authenticated_user.username,
        email=authenticated_user.email,
        role=authenticated_user.role,
        status_page_public=payload.status_page_public,
    )


@router.get("/api/me", response_model=UserResponse)
async def current_user(
    authenticated_user: AuthenticatedUser = Depends(get_current_user),
) -> UserResponse:
    """Return the authenticated user's public profile fields."""

    return UserResponse(
        id=str(authenticated_user.id),
        username=authenticated_user.username,
        email=authenticated_user.email,
        role=authenticated_user.role,
        status_page_public=authenticated_user.status_page_public,
    )


__all__ = [
    "AuthenticatedUser",
    "LoginRequest",
    "RegisterRequest",
    "StatusPageUpdateRequest",
    "TokenResponse",
    "UserResponse",
    "get_current_user",
    "router",
]
