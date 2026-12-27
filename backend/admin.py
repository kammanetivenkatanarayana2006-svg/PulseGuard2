"""Platform-owner administrator APIs (dashboard, users, health, audit).

Authorization is centralized in :func:`require_admin`: the caller must
present a valid Bearer token (verified by ``get_current_user``, which
re-reads the authoritative role and account status from the database on
every request) and the stored role must be ``admin``. Normal users get
403, unauthenticated callers 401, and database failures fail closed
with 503 — a role is never trusted from the token claim or the client.

Every successful administrative mutation (and authenticated access
denials) appends a sanitized record to ``admin_audit_logs``. Audit
records are read-only through the API: there is deliberately no
create/update/delete endpoint for them.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Literal, Optional

from bson import ObjectId
from bson.errors import InvalidId
from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, EmailStr, Field, SecretStr, field_validator
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError

from backend.api_utils import ApiModel, as_utc
from backend.auth import AuthenticatedUser, RegisterRequest, UserResponse, get_current_user
from backend.database import get_client, get_collection, run_in_transaction
from backend.errors import ApiError
from backend.scheduler import is_scheduler_running
from backend.security import hash_password

def _request_id(request: Optional[Request]) -> Optional[str]:
    if request is not None:
        value = request.headers.get("x-request-id")
        if value and len(value) <= 128:
            return value
    try:  # Lazy: backend.main imports this module for its router.
        from backend.main import request_id_var

        value = request_id_var.get()
        if isinstance(value, str) and value and value != "-":
            return value[:128]
    except Exception:
        pass
    return None

router = APIRouter(prefix="/api/admin", tags=["admin"])
public_router = APIRouter(tags=["admin-public"])

AUDIT_COLLECTION = "admin_audit_logs"
INVITATIONS_COLLECTION = "admin_invitations"
# Singleton document touched (version-bumped) inside every privilege-
# changing transaction. Concurrent transactions that touch the same
# document conflict at commit, retry, and re-read the authoritative
# administrator count — serializing privilege changes across processes
# so two racing demotions/suspensions cannot both pass a stale
# "another admin remains" check. Seeded at database initialization.
GUARD_COLLECTION = "admin_privilege_guard"
GUARD_ID = "privilege_guard"
MAX_PAGE_SIZE = 100


# --------------------------------------------------------------------- util

def _database_unavailable() -> ApiError:
    return ApiError(503, "database_unavailable", "Database is unavailable.")


def _forbidden() -> ApiError:
    return ApiError(403, "forbidden", "Administrator role is required.")


def _conflict(code: str, message: str) -> ApiError:
    return ApiError(409, code, message)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _sanitize_reason(value: Any) -> str:
    text = "" if value is None else str(value)
    text = "".join(ch for ch in text if ch == " " or ch.isprintable())
    return " ".join(text.split())[:500]


def _request_id(request: Optional[Request]) -> Optional[str]:
    if request is not None:
        value = request.headers.get("x-request-id")
        if value and len(value) <= 128:
            return value
    try:  # Lazy: backend.main imports this module for its router.
        from backend.main import request_id_var

        value = request_id_var.get()
        if isinstance(value, str) and value and value != "-":
            return value[:128]
    except Exception:
        pass
    return None


def _status_of(document: dict[str, Any]) -> str:
    raw = document.get("account_status", "active")
    return raw if raw in {"active", "suspended"} else "unknown"


async def _audit(
    event_type: str,
    actor_id: Any,
    target_user_id: Any,
    reason: str,
    request: Optional[Request] = None,
) -> None:
    """Append one sanitized audit record. Raises on storage failure."""
    await get_collection(AUDIT_COLLECTION).insert_one(
        {
            "event_type": event_type,
            "actor_id": actor_id,
            "target_user_id": target_user_id,
            "reason": _sanitize_reason(reason),
            "request_id": _request_id(request),
            "created_at": _now(),
        }
    )


async def _audit_best_effort(*args: Any, **kwargs: Any) -> None:
    try:
        await _audit(*args, **kwargs)
    except Exception:
        pass


async def require_admin(
    request: Request,
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> AuthenticatedUser:
    """Fail-closed administrator gate used by every admin endpoint."""
    if current_user.role != "admin":
        await _audit_best_effort(
            "access_denied", current_user.id, None, "admin_role_required", request
        )
        raise _forbidden()
    return current_user


async def _ping_database() -> bool:
    try:
        await get_client().admin.command("ping")
        return True
    except Exception:
        return False


def _parse_target_id(value: str) -> ObjectId:
    try:
        return ObjectId(value)
    except (InvalidId, TypeError, ValueError):
        raise ApiError(404, "not_found", "User not found.") from None


async def _load_target(target_id: ObjectId) -> dict[str, Any]:
    try:
        document = await get_collection("users").find_one({"_id": target_id})
    except PyMongoError:
        raise _database_unavailable() from None
    if document is None:
        raise ApiError(404, "not_found", "User not found.")
    return document


async def _active_admin_count(session: Any = None) -> int:
    """Total number of active administrators (optionally in a transaction)."""
    query: dict[str, Any] = {
        "role": "admin",
        "$or": [{"account_status": "active"}, {"account_status": None}],
    }
    try:
        return await get_collection("users").count_documents(query, session=session)
    except PyMongoError:
        raise _database_unavailable() from None


def _safe_user(document: dict[str, Any]) -> dict[str, Any]:
    """The only user fields an admin response may ever contain."""
    return {
        "id": str(document["_id"]),
        "username": document.get("username"),
        "email": document.get("email"),
        "role": document.get("role", "user"),
        "account_status": _status_of(document),
        "created_at": as_utc(document.get("created_at")),
        "updated_at": as_utc(document.get("updated_at")),
        "first_login_at": as_utc(document.get("first_login_at")),
        "status_page_public": bool(document.get("status_page_public", False)),
        "suspended_at": as_utc(document.get("suspended_at")),
        "suspended_by": (
            str(document["suspended_by"]) if document.get("suspended_by") else None
        ),
        "suspension_reason": document.get("suspension_reason"),
    }


async def _touch_guard(session: Any) -> None:
    """Bump the singleton guard document inside the current transaction.

    Any concurrent privilege transaction touching the same document
    fails to commit, retries via ``with_transaction``, and re-reads
    fresh state before deciding — the cross-process serialization
    point for the last-active-administrator invariant.
    """
    await get_collection(GUARD_COLLECTION).find_one_and_update(
        {"_id": GUARD_ID},
        {"$inc": {"version": 1}, "$setOnInsert": {"created_at": _now()}},
        upsert=True,
        session=session,
        return_document=ReturnDocument.AFTER,
    )


async def _privilege_change(target_id, actor, request, build):
    """Run a privilege change + its audit record in one transaction.

    ``build(target, session)`` re-reads fresh state inside the
    transaction (after the guard touch) and returns
    ``(update, event_type, reason)`` or raises ``ApiError`` for
    conflicts (already-suspended, last-admin, ...). The user update
    and the audit insert commit or roll back together, so a privileged
    change can never succeed unaudited. If transactions are
    unavailable (e.g. standalone mongod without a replica set) the
    helper fails closed with 503 instead of proceeding unsafely.
    """

    async def _callback(session):
        await _touch_guard(session)
        try:
            target = await get_collection("users").find_one({"_id": target_id}, session=session)
        except PyMongoError:
            raise
        if target is None:
            raise ApiError(404, "not_found", "User not found.")
        update, event_type, reason = await build(target, session)
        updated = await get_collection("users").find_one_and_update(
            {"_id": target_id},
            update,
            session=session,
            return_document=ReturnDocument.AFTER,
        )
        if updated is None:
            raise ApiError(404, "not_found", "User not found.")
        await get_collection(AUDIT_COLLECTION).insert_one(
            {
                "event_type": event_type,
                "actor_id": actor.id,
                "target_user_id": target_id,
                "reason": _sanitize_reason(reason),
                "request_id": _request_id(request),
                "created_at": _now(),
            },
            session=session,
        )
        return updated

    try:
        return await run_in_transaction(_callback)
    except ApiError:
        raise
    except Exception:
        raise _database_unavailable() from None


# ------------------------------------------------------------------ schemas

class UserListItem(ApiModel):
    id: str
    username: Optional[str] = None
    email: Optional[str] = None
    role: str
    account_status: str
    created_at: Optional[datetime] = None


class UserListResponse(ApiModel):
    items: list[UserListItem]
    total: int
    page: int
    page_size: int
    pages: int


class UserDetailResponse(ApiModel):
    id: str
    username: Optional[str] = None
    email: Optional[str] = None
    role: str
    account_status: str
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    first_login_at: Optional[datetime] = None
    status_page_public: bool = False
    suspended_at: Optional[datetime] = None
    suspended_by: Optional[str] = None
    suspension_reason: Optional[str] = None
    monitors_count: int = 0
    open_incidents_count: int = 0


class _ReasonRequired(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=500)

    @field_validator("reason")
    @classmethod
    def _reason_nonblank(cls, value: Any) -> Any:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("reason is required")
        return value


class SuspendRequest(_ReasonRequired):
    reason: str = Field(min_length=1, max_length=500)


class ReactivateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(default="", max_length=500)


class RoleChangeRequest(_ReasonRequired):
    role: Literal["user", "admin"]
    reason: str = Field(min_length=1, max_length=500)


class DashboardResponse(ApiModel):
    total_users: int
    active_users: int
    suspended_users: int
    total_admins: int
    total_monitors: int
    active_monitors: int
    open_incidents: int
    resolved_incidents: int
    recent_registrations_7d: int
    backend_health: str
    database_health: str
    scheduler_health: str


class HealthComponent(ApiModel):
    status: str  # healthy | degraded | unavailable | unknown
    detail: str


class SystemHealthResponse(ApiModel):
    status: str
    environment: str
    app_version: str
    backend: HealthComponent
    database: HealthComponent
    scheduler: HealthComponent
    checked_at: datetime


class AuditLogItem(ApiModel):
    id: str
    event_type: str
    actor_id: Optional[str] = None
    target_user_id: Optional[str] = None
    reason: str = ""
    request_id: Optional[str] = None
    created_at: Optional[datetime] = None


class AuditLogResponse(ApiModel):
    items: list[AuditLogItem]
    total: int
    page: int
    page_size: int
    pages: int


# ---------------------------------------------------------------- dashboard

@router.get("/dashboard", response_model=DashboardResponse)
async def admin_dashboard(
    request: Request,
    admin: AuthenticatedUser = Depends(require_admin),
) -> DashboardResponse:
    users = get_collection("users")
    monitors = get_collection("monitors")
    incidents = get_collection("incidents")
    try:
        total_users = await users.count_documents({})
        active_users = await users.count_documents(
            {"$or": [{"account_status": "active"}, {"account_status": None}]}
        )
        suspended_users = await users.count_documents({"account_status": "suspended"})
        total_admins = await users.count_documents({"role": "admin"})
        recent = await users.count_documents(
            {"created_at": {"$gte": _now() - timedelta(days=7)}}
        )
        total_monitors = await monitors.count_documents({})
        active_monitors = await monitors.count_documents({"status": {"$ne": "PAUSED"}})
        open_incidents = await incidents.count_documents({"status": "OPEN"})
        resolved_incidents = await incidents.count_documents({"status": "RESOLVED"})
    except PyMongoError:
        raise _database_unavailable() from None

    db_ok = await _ping_database()
    try:
        scheduler_ok: Optional[bool] = bool(is_scheduler_running())
    except Exception:
        scheduler_ok = None

    return DashboardResponse(
        total_users=total_users,
        active_users=active_users,
        suspended_users=suspended_users,
        total_admins=total_admins,
        total_monitors=total_monitors,
        active_monitors=active_monitors,
        open_incidents=open_incidents,
        resolved_incidents=resolved_incidents,
        recent_registrations_7d=recent,
        backend_health="healthy",
        database_health="healthy" if db_ok else "unavailable",
        scheduler_health=(
            "healthy" if scheduler_ok is True else "unavailable" if scheduler_ok is False else "unknown"
        ),
    )


# --------------------------------------------------------------------- users

@router.get("/users", response_model=UserListResponse)
async def admin_list_users(
    request: Request,
    search: str = Query(default="", max_length=200),
    role: Optional[str] = Query(default=None, pattern=r"^(user|admin)$"),
    status: Optional[str] = Query(default=None, pattern=r"^(active|suspended)$"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=MAX_PAGE_SIZE),
    admin: AuthenticatedUser = Depends(require_admin),
) -> UserListResponse:
    clauses: list[dict[str, Any]] = []
    needle = search.strip()
    if needle:
        pattern = re.escape(needle)
        clauses.append(
            {
                "$or": [
                    {"username": {"$regex": pattern, "$options": "i"}},
                    {"email": {"$regex": pattern, "$options": "i"}},
                ]
            }
        )
    if role:
        clauses.append({"role": role})
    if status == "active":
        clauses.append(
            {"$or": [{"account_status": "active"}, {"account_status": None}]}
        )
    elif status == "suspended":
        clauses.append({"account_status": "suspended"})
    query: dict[str, Any] = {"$and": clauses} if clauses else {}

    users = get_collection("users")
    try:
        total = await users.count_documents(query)
        cursor = (
            users.find(query)
            .sort([("created_at", -1), ("_id", -1)])
            .skip((page - 1) * page_size)
            .limit(page_size)
        )
        docs = await cursor.to_list(length=page_size)
    except PyMongoError:
        raise _database_unavailable() from None

    pages = (total + page_size - 1) // page_size if total else 0
    return UserListResponse(
        items=[UserListItem(**{k: _safe_user(d)[k] for k in ("id", "username", "email", "role", "account_status", "created_at")}) for d in docs],
        total=total,
        page=page,
        page_size=page_size,
        pages=pages,
    )


@router.get("/users/{user_id}", response_model=UserDetailResponse)
async def admin_get_user(
    user_id: str,
    request: Request,
    admin: AuthenticatedUser = Depends(require_admin),
) -> UserDetailResponse:
    target = await _load_target(_parse_target_id(user_id))
    try:
        monitors_count = await get_collection("monitors").count_documents({"user_id": target["_id"]})
        open_incidents = await get_collection("incidents").count_documents(
            {"user_id": target["_id"], "status": "OPEN"}
        )
    except PyMongoError:
        raise _database_unavailable() from None
    safe = _safe_user(target)
    safe["monitors_count"] = monitors_count
    safe["open_incidents_count"] = open_incidents
    return UserDetailResponse(**safe)


@router.post("/users/{user_id}/suspend", response_model=UserDetailResponse)
async def admin_suspend_user(
    user_id: str,
    payload: SuspendRequest,
    request: Request,
    admin: AuthenticatedUser = Depends(require_admin),
) -> UserDetailResponse:
    target_id = _parse_target_id(user_id)
    if target_id == admin.id:
        raise _conflict("cannot_suspend_self", "An administrator cannot suspend themselves.")
    reason = _sanitize_reason(payload.reason)

    async def _build(target, session):
        if _status_of(target) == "suspended":
            raise _conflict("already_suspended", "This account is already suspended.")
        if (
            target.get("role") == "admin"
            and _status_of(target) == "active"
            and await _active_admin_count(session=session) <= 1
        ):
            raise _conflict("last_admin", "The last active administrator cannot be suspended.")
        now = _now()
        return (
            {
                "$set": {
                    "account_status": "suspended",
                    "suspended_at": now,
                    "suspended_by": admin.id,
                    "suspension_reason": reason,
                    "updated_at": now,
                },
                # Bumping token_version invalidates every outstanding
                # session on the very next request.
                "$inc": {"token_version": 1},
            },
            "user_suspended",
            reason,
        )

    updated = await _privilege_change(target_id, admin, request, _build)
    return UserDetailResponse(**_safe_user(updated))


@router.post("/users/{user_id}/reactivate", response_model=UserDetailResponse)
async def admin_reactivate_user(
    user_id: str,
    payload: ReactivateRequest,
    request: Request,
    admin: AuthenticatedUser = Depends(require_admin),
) -> UserDetailResponse:
    target_id = _parse_target_id(user_id)
    reason = _sanitize_reason(payload.reason) or "reactivated"

    async def _build(target, session):
        if _status_of(target) != "suspended":
            raise _conflict("not_suspended", "This account is not suspended.")
        return (
            {
                "$set": {
                    "account_status": "active",
                    "suspended_at": None,
                    "suspended_by": None,
                    "suspension_reason": None,
                    "updated_at": _now(),
                }
            },
            "user_reactivated",
            reason,
        )

    updated = await _privilege_change(target_id, admin, request, _build)
    return UserDetailResponse(**_safe_user(updated))


@router.put("/users/{user_id}/role", response_model=UserDetailResponse)
async def admin_change_role(
    user_id: str,
    payload: RoleChangeRequest,
    request: Request,
    admin: AuthenticatedUser = Depends(require_admin),
) -> UserDetailResponse:
    target_id = _parse_target_id(user_id)
    if target_id == admin.id:
        raise _conflict("cannot_change_own_role", "An administrator cannot change their own role.")
    reason = _sanitize_reason(payload.reason)

    async def _build(target, session):
        current_role = target.get("role", "user")
        if payload.role == current_role:
            raise _conflict("role_unchanged", "This account already has the requested role.")
        if (
            current_role == "admin"
            and payload.role == "user"
            and _status_of(target) == "active"
            and await _active_admin_count(session=session) <= 1
        ):
            raise _conflict("last_admin", "The last active administrator cannot be demoted.")
        return (
            {
                "$set": {"role": payload.role, "updated_at": _now()},
                # Role loss must take effect immediately: bump
                # token_version alongside the DB-authoritative role
                # read in get_current_user.
                "$inc": {"token_version": 1},
            },
            "admin_role_changed",
            f"role:{current_role}->{payload.role}:{reason}",
        )

    updated = await _privilege_change(target_id, admin, request, _build)
    return UserDetailResponse(**_safe_user(updated))


# -------------------------------------------------------------------- health

@router.get("/health", response_model=SystemHealthResponse)
async def admin_system_health(
    request: Request,
    admin: AuthenticatedUser = Depends(require_admin),
) -> SystemHealthResponse:
    settings = getattr(request.app.state, "settings", None)
    environment = str(getattr(settings, "app_env", "unknown"))
    version = str(getattr(settings, "app_version", "") or "").strip() or "unknown"

    db_ok = await _ping_database()
    try:
        scheduler_running: Optional[bool] = bool(is_scheduler_running())
    except Exception:
        scheduler_running = None

    if scheduler_running is True:
        scheduler = HealthComponent(status="healthy", detail="Scheduler is running.")
    elif scheduler_running is False:
        scheduler = HealthComponent(status="unavailable", detail="Scheduler is not running.")
    else:
        scheduler = HealthComponent(status="unknown", detail="Scheduler state could not be verified.")

    database = HealthComponent(
        status="healthy" if db_ok else "unavailable",
        detail="Database ping succeeded." if db_ok else "Database ping failed.",
    )
    backend = HealthComponent(status="healthy", detail="API request is being served.")
    overall = (
        "healthy"
        if db_ok and scheduler_running is True
        else "degraded"
        if db_ok or scheduler_running is True
        else "unavailable"
    )
    return SystemHealthResponse(
        status=overall,
        environment=environment,
        app_version=version,
        backend=backend,
        database=database,
        scheduler=scheduler,
        checked_at=_now(),
    )


# ---------------------------------------------------------------- audit logs

@router.get("/audit-logs", response_model=AuditLogResponse)
async def admin_list_audit_logs(
    request: Request,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=MAX_PAGE_SIZE),
    admin: AuthenticatedUser = Depends(require_admin),
) -> AuditLogResponse:
    coll = get_collection(AUDIT_COLLECTION)
    try:
        total = await coll.count_documents({})
        cursor = (
            coll.find({})
            .sort([("created_at", -1), ("_id", -1)])
            .skip((page - 1) * page_size)
            .limit(page_size)
        )
        docs = await cursor.to_list(length=page_size)
    except PyMongoError:
        raise _database_unavailable() from None

    pages = (total + page_size - 1) // page_size if total else 0
    return AuditLogResponse(
        items=[
            AuditLogItem(
                id=str(d["_id"]),
                event_type=str(d.get("event_type", "unknown")),
                actor_id=str(d["actor_id"]) if d.get("actor_id") else None,
                target_user_id=str(d["target_user_id"]) if d.get("target_user_id") else None,
                reason=str(d.get("reason", "")),
                request_id=d.get("request_id"),
                created_at=as_utc(d.get("created_at")),
            )
            for d in docs
        ],
        total=total,
        page=page,
        page_size=page_size,
        pages=pages,
    )


# ---------------------------------------------------------------- invitations
#
# Invitation-only administrator registration. The raw token is returned
# exactly once at creation; only its HMAC-SHA256 hash is ever stored.
# Consumption is a single atomic find_one_and_update guarded by
# status="pending" + expiry + bound email, so concurrent attempts
# cannot both succeed and every invalid case (unknown, malformed,
# expired, revoked, consumed, email mismatch) returns the same error.

class InvitationCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    expires_in_hours: int = Field(default=72, ge=1, le=720)

    @field_validator("email", mode="before")
    @classmethod
    def _normalize_email(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().lower()
        return value


class InvitationRevokeRequest(_ReasonRequired):
    pass


class InvitationCreatedResponse(ApiModel):
    id: str
    email: str
    status: str
    expires_at: Optional[datetime] = None
    invitation_token: str


class InvitationItem(ApiModel):
    id: str
    email: str
    status: str
    created_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    consumed_at: Optional[datetime] = None
    revoked_at: Optional[datetime] = None
    created_by: Optional[str] = None


class InvitationListResponse(ApiModel):
    items: list[InvitationItem]
    total: int
    page: int
    page_size: int
    pages: int


def _invitation_hash(token: str, request: Request) -> str:
    secret = getattr(getattr(request.app.state, "settings", None), "jwt_secret", None)
    key = secret.get_secret_value() if secret is not None and hasattr(secret, "get_secret_value") else ""
    return hmac.new(str(key).encode("utf-8"), token.encode("utf-8"), hashlib.sha256).hexdigest()


def _invalid_invitation() -> ApiError:
    return ApiError(400, "invalid_invitation", "Invitation is invalid or expired.")


def _invitation_status(document: dict[str, Any]) -> str:
    status = document.get("status", "pending")
    if status == "pending":
        expires = as_utc(document.get("expires_at"))
        if expires is not None and expires <= _now():
            return "expired"
    return status if status in {"pending", "consumed", "revoked"} else "unknown"


def _invitation_item(document: dict[str, Any]) -> InvitationItem:
    return InvitationItem(
        id=str(document["_id"]),
        email=str(document.get("email", "")),
        status=_invitation_status(document),
        created_at=as_utc(document.get("created_at")),
        expires_at=as_utc(document.get("expires_at")),
        consumed_at=as_utc(document.get("consumed_at")),
        revoked_at=as_utc(document.get("revoked_at")),
        created_by=str(document["created_by"]) if document.get("created_by") else None,
    )


@router.post("/invitations", response_model=InvitationCreatedResponse, status_code=201)
async def admin_create_invitation(
    payload: InvitationCreateRequest,
    request: Request,
    admin: AuthenticatedUser = Depends(require_admin),
) -> InvitationCreatedResponse:
    email = str(payload.email).strip().lower()
    token = secrets.token_urlsafe(32)
    now = _now()
    expires_at = now + timedelta(hours=payload.expires_in_hours)
    document = {
        "email": email,
        "token_hash": _invitation_hash(token, request),
        "status": "pending",
        "created_by": admin.id,
        "created_at": now,
        "expires_at": expires_at,
        "consumed_at": None,
        "consumed_by_user_id": None,
        "revoked_at": None,
        "revoked_by": None,
    }
    try:
        result = await get_collection(INVITATIONS_COLLECTION).insert_one(document)
    except PyMongoError:
        raise _database_unavailable() from None
    try:
        await _audit("invitation_created", admin.id, None, "admin_invitation", request)
    except Exception:
        try:
            await get_collection(INVITATIONS_COLLECTION).delete_one({"_id": result.inserted_id})
        except Exception:
            pass
        raise _database_unavailable() from None
    return InvitationCreatedResponse(
        id=str(result.inserted_id),
        email=email,
        status="pending",
        expires_at=expires_at,
        invitation_token=token,
    )


@router.get("/invitations", response_model=InvitationListResponse)
async def admin_list_invitations(
    request: Request,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=MAX_PAGE_SIZE),
    admin: AuthenticatedUser = Depends(require_admin),
) -> InvitationListResponse:
    coll = get_collection(INVITATIONS_COLLECTION)
    try:
        total = await coll.count_documents({})
        cursor = (
            coll.find({})
            .sort([("created_at", -1), ("_id", -1)])
            .skip((page - 1) * page_size)
            .limit(page_size)
        )
        docs = await cursor.to_list(length=page_size)
    except PyMongoError:
        raise _database_unavailable() from None
    pages = (total + page_size - 1) // page_size if total else 0
    return InvitationListResponse(
        items=[_invitation_item(d) for d in docs],
        total=total,
        page=page,
        page_size=page_size,
        pages=pages,
    )


@router.post("/invitations/{invitation_id}/revoke", response_model=InvitationItem)
async def admin_revoke_invitation(
    invitation_id: str,
    payload: InvitationRevokeRequest,
    request: Request,
    admin: AuthenticatedUser = Depends(require_admin),
) -> InvitationItem:
    try:
        oid = ObjectId(invitation_id)
    except (InvalidId, TypeError, ValueError):
        raise ApiError(404, "not_found", "Invitation not found.") from None
    coll = get_collection(INVITATIONS_COLLECTION)
    now = _now()
    try:
        updated = await coll.find_one_and_update(
            {"_id": oid, "status": "pending", "expires_at": {"$gt": now}},
            {
                "$set": {
                    "status": "revoked",
                    "revoked_at": now,
                    "revoked_by": admin.id,
                }
            },
        )
    except PyMongoError:
        raise _database_unavailable() from None
    if updated is None:
        try:
            existing = await coll.find_one({"_id": oid})
        except PyMongoError:
            raise _database_unavailable() from None
        if existing is None:
            raise ApiError(404, "not_found", "Invitation not found.")
        raise _conflict("invitation_not_revocable", "Only a pending, unexpired invitation can be revoked.")
    reason = _sanitize_reason(payload.reason)
    try:
        await _audit("invitation_revoked", admin.id, None, reason, request)
    except Exception:
        try:
            await coll.update_one(
                {"_id": oid},
                {"$set": {"status": "pending", "revoked_at": None, "revoked_by": None}},
            )
        except Exception:
            pass
        raise _database_unavailable() from None
    try:
        current = await coll.find_one({"_id": oid})
    except PyMongoError:
        raise _database_unavailable() from None
    return _invitation_item(current or updated)


class AdminRegisterRequest(RegisterRequest):
    invitation_token: str = Field(min_length=20, max_length=512)


@public_router.post("/api/auth/register-admin", response_model=UserResponse, status_code=201)
async def register_admin(payload: AdminRegisterRequest, request: Request) -> UserResponse:
    """Invitation-only administrator registration.

    The role is never client-selected: a valid, unexpired, unconsumed
    invitation bound to the submitted email is the sole authority.
    Existing accounts are never promoted by this endpoint.
    """
    email = str(payload.email).strip().lower()
    token_hash = _invitation_hash(payload.invitation_token.strip(), request)
    invitations = get_collection(INVITATIONS_COLLECTION)
    users = get_collection("users")
    now = _now()

    # Existing accounts (user or admin) are refused without consuming
    # the invitation, so a mistaken attempt does not burn it.
    try:
        existing_user = await users.find_one(
            {"$or": [{"username": payload.username}, {"email": email}]}
        )
    except PyMongoError:
        raise _database_unavailable() from None
    if existing_user is not None:
        hash_password(payload.password)  # timing parity with the success path
        raise ApiError(409, "username_or_email_taken", "Username or email is already in use.")

    # Atomic single-use consumption, guarded by hash + bound email +
    # pending status + expiry in one update.
    try:
        invitation = await invitations.find_one_and_update(
            {
                "token_hash": token_hash,
                "email": email,
                "status": "pending",
                "expires_at": {"$gt": now},
            },
            {"$set": {"status": "consumed", "consumed_at": now}},
        )
    except PyMongoError:
        raise _database_unavailable() from None
    if invitation is None:
        hash_password(payload.password)
        raise _invalid_invitation()

    document: dict[str, Any] = {
        "username": payload.username,
        "email": email,
        "password_hash": hash_password(payload.password),
        "role": "admin",
        "account_status": "active",
        "status_page_public": False,
        "first_login_at": None,
        "created_at": now,
        "updated_at": now,
    }
    try:
        result = await users.insert_one(document)
    except DuplicateKeyError:
        # Lost a registration race: restore the invitation for a retry.
        try:
            await invitations.update_one(
                {"_id": invitation["_id"]},
                {"$set": {"status": "pending", "consumed_at": None}},
            )
        except Exception:
            pass
        raise ApiError(409, "username_or_email_taken", "Username or email is already in use.") from None
    except PyMongoError:
        try:
            await invitations.update_one(
                {"_id": invitation["_id"]},
                {"$set": {"status": "pending", "consumed_at": None}},
            )
        except Exception:
            pass
        raise _database_unavailable() from None

    inserted_id = result.inserted_id
    try:
        await invitations.update_one(
            {"_id": invitation["_id"]},
            {"$set": {"consumed_by_user_id": inserted_id}},
        )
        await _audit(
            "invitation_consumed",
            invitation.get("created_by"),
            inserted_id,
            "admin_invitation_consumed",
            request,
        )
    except Exception:
        # Roll back the half-completed registration rather than leaving
        # an unaudited admin account.
        try:
            await users.delete_one({"_id": inserted_id})
            await invitations.update_one(
                {"_id": invitation["_id"]},
                {"$set": {"status": "pending", "consumed_at": None, "consumed_by_user_id": None}},
            )
        except Exception:
            pass
        raise _database_unavailable() from None

    document["_id"] = inserted_id
    return UserResponse(
        id=str(inserted_id),
        username=str(document["username"]),
        email=str(document["email"]),
        role="admin",
        status_page_public=False,
    )


__all__ = ["router", "public_router", "require_admin", "AUDIT_COLLECTION", "INVITATIONS_COLLECTION"]
