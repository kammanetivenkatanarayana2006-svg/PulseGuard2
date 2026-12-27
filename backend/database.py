"""Database bootstrap for PulseGuard.

This module provides the minimal database lifecycle for the PulseGuard
MongoDB (Atlas) persistence design:

- Connection settings are read from the ``MONGODB_URI`` environment
  variable. No credentials are hardcoded or included in error messages.
- A single ``AsyncMongoClient`` is created lazily and reused.
  Concurrent initialization is serialized with an asyncio lock so that
  racing callers cannot create duplicate clients.
- Index creation is idempotent (``create_index`` is a no-op when the
  index already exists with the same keys/options).
- A TTL index (single-field) is created on ``ping_logs.checked_at``
  for the 30-day ping-log retention required by the PRD.
- A partial unique index on ``incidents.monitor_id`` (only for
  ``status = "OPEN"``) guarantees at most one open incident per monitor
  under concurrent check results.
- ``users.email`` values are expected to be stored after
  ``strip().lower()`` normalization; the unique index therefore
  enforces uniqueness on the normalized email value.
- Existing deployments containing the legacy unique notification
  index on ``(incident_id, channel)`` are migrated idempotently:
  the replacement ``(incident_id, event, channel)`` unique index is
  created first, and only an exact legacy unique index is dropped.
  Unrelated indexes are never dropped by this migration.

Only connection lifecycle, index setup, and collection access are
provided. Models, routes, business logic, authentication, the
scheduler, and the monitoring engine are intentionally not included.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any, Dict, List, Optional, Tuple

from pymongo import ASCENDING
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.asynchronous.mongo_client import AsyncMongoClient

MONGODB_URI_ENV_VAR = "MONGODB_URI"
MONGODB_DATABASE_ENV_VAR = "MONGODB_DATABASE"
DATABASE_NAME = "pulseguard"
SERVER_SELECTION_TIMEOUT_MS = 10_000
CONNECT_TIMEOUT_MS = 10_000
MAX_POOL_SIZE = 50

# Ping-log retention period: 30 days (PRD section 12.1).
PING_LOG_TTL_SECONDS = 30 * 24 * 60 * 60
# Raw agent telemetry retention: 30 days (decision D6).
AGENT_METRICS_TTL_SECONDS = 30 * 24 * 60 * 60
# OTP codes: 5-minute expiry TTL (decision D2). MongoDB TTL deletion is
# asynchronous; expiry is additionally enforced in application code.
OTP_CODE_TTL_SECONDS = 300
# Daily aggregates: retain at least 90 days (decision D6).
MONITOR_DAILY_STATS_TTL_SECONDS = 90 * 24 * 60 * 60

IndexKey = Tuple[str, int]
IndexSpec = Tuple[List[IndexKey], Dict[str, Any]]

_client: Optional[AsyncMongoClient] = None
_database: Optional[AsyncDatabase] = None
_initialization_lock = asyncio.Lock()

# Index specifications: collection name -> list of (keys, options).
_INDEXES: Dict[str, List[IndexSpec]] = {
    "users": [
        ([("username", ASCENDING)], {"unique": True}),
        ([("email", ASCENDING)], {"unique": True}),
        # Admin user management: role/status filters and newest-first paging.
        ([("role", ASCENDING), ("account_status", ASCENDING)], {}),
        ([("created_at", ASCENDING)], {}),
    ],
    # Persistent administrator audit log: newest-first listing only.
    "admin_audit_logs": [
        ([("created_at", -1), ("_id", -1)], {}),
    ],
    # Invitation-only admin registration: token hash is unique (single
    # live token per hash), email+status serve the management listing.
    "admin_invitations": [
        ([("token_hash", ASCENDING)], {"unique": True}),
        ([("email", ASCENDING), ("status", ASCENDING)], {}),
        ([("created_at", ASCENDING)], {}),
    ],
    "monitors": [
        ([("user_id", ASCENDING)], {}),
        ([("user_id", ASCENDING), ("status", ASCENDING)], {}),
        # Agent ingest authenticates by current key hash. Sparse so
        # monitors without agent keys are not indexed by a null value.
        ([("agent_key_hash", ASCENDING)], {"sparse": True}),
    ],
    "agent_metrics": [
        ([("monitor_id", ASCENDING), ("recorded_at", ASCENDING)], {}),
    ],
    "otp_codes": [
        ([("email", ASCENDING)], {}),
    ],
    # Password-reset codes: purpose-separated from login OTPs above.
    "password_reset_codes": [
        ([("email", ASCENDING)], {}),
    ],
    # At most one pending verified-email-change request per account. The
    # unique index makes concurrent starts deterministic instead of
    # leaving two live codes in the collection.
    "email_change_requests": [
        ([("user_id", ASCENDING)], {"unique": True}),
    ],
    "monitor_daily_stats": [
        (
            [("monitor_id", ASCENDING), ("date", ASCENDING)],
            {"unique": True},
        ),
    ],
    "ping_logs": [
        # AUD-008: security-history queries filter by monitor_id +
        # checked_at range and sort (checked_at, _id) before skip/limit;
        # including _id makes the descending newest-first variant
        # serveable from this index (backwards scan) with deterministic
        # tie order, instead of needing a separate sort stage.
        (
            [("monitor_id", ASCENDING), ("checked_at", ASCENDING), ("_id", ASCENDING)],
            {},
        ),
    ],
    "incidents": [
        (
            [
                ("monitor_id", ASCENDING),
                ("status", ASCENDING),
                ("resolved_at", ASCENDING),
            ],
            {},
        ),
        ([("user_id", ASCENDING)], {}),
        (
            [("monitor_id", ASCENDING)],
            {
                "unique": True,
                "partialFilterExpression": {"status": "OPEN"},
            },
        ),
    ],
    # Prompt 6 remediation control plane. Policies are unique per
    # (owner, monitor); executions carry unique nonce (replay) and
    # idempotency keys, plus owner/monitor/state/lease lookups. No TTL:
    # execution records are audit history and must not expire early.
    "remediation_policies": [
        ([("user_id", ASCENDING), ("monitor_id", ASCENDING)], {"unique": True}),
    ],
    "remediation_executions": [
        ([("nonce", ASCENDING)], {"unique": True}),
        ([("idempotency_key", ASCENDING)], {"unique": True}),
        ([("user_id", ASCENDING), ("monitor_id", ASCENDING), ("created_at", ASCENDING)], {}),
        ([("state", ASCENDING), ("lease_expires_at", ASCENDING)], {}),
        ([("monitor_id", ASCENDING), ("created_at", ASCENDING)], {}),
    ],
    "remediation_cooldowns": [
        ([("monitor_id", ASCENDING)], {"unique": True}),
    ],
    "notifications": [
        ([("incident_id", ASCENDING)], {}),
        ([("user_id", ASCENDING), ("created_at", ASCENDING)], {}),
        ([("status", ASCENDING), ("claim_token", ASCENDING), ("created_at", ASCENDING)], {}),
        ([("status", ASCENDING), ("lease_expires_at", ASCENDING)], {}),
    ],
}

_NOTIFICATION_UNIQUE_INDEX: IndexSpec = (
    [
        ("incident_id", ASCENDING),
        ("event", ASCENDING),
        ("channel", ASCENDING),
    ],
    {"unique": True},
)

_LEGACY_NOTIFICATION_UNIQUE_KEYS: List[IndexKey] = [
    ("incident_id", ASCENDING),
    ("channel", ASCENDING),
]

# TTL indexes: collection name -> (keys, options).
_TTL_INDEXES: Dict[str, IndexSpec] = {
    "ping_logs": ([("checked_at", ASCENDING)], {"expireAfterSeconds": PING_LOG_TTL_SECONDS}),
    "agent_metrics": ([("recorded_at", ASCENDING)], {"expireAfterSeconds": AGENT_METRICS_TTL_SECONDS}),
    "otp_codes": ([("expires_at", ASCENDING)], {"expireAfterSeconds": OTP_CODE_TTL_SECONDS}),
    "password_reset_codes": ([("expires_at", ASCENDING)], {"expireAfterSeconds": 900}),
    "monitor_daily_stats": ([("date", ASCENDING)], {"expireAfterSeconds": MONITOR_DAILY_STATS_TTL_SECONDS}),
}

__all__ = [
    "AGENT_METRICS_TTL_SECONDS",
    "DATABASE_NAME",
    "MONGODB_URI_ENV_VAR",
    "MONITOR_DAILY_STATS_TTL_SECONDS",
    "OTP_CODE_TTL_SECONDS",
    "PING_LOG_TTL_SECONDS",
    "get_mongodb_uri",
    "get_client",
    "get_database",
    "get_collection",
    "initialize_database",
    "shutdown_database",
    "ensure_indexes",
    "run_in_transaction",
]


def get_mongodb_uri() -> str:
    """Return the MongoDB URI from the environment.

    ``MONGO_URI`` is accepted as a legacy alias, matching the alias
    handling in ``config.Settings`` (existing local ``.env`` files use
    it), so direct ``initialize_database()`` calls work either way.

    Raises:
        RuntimeError: If neither ``MONGODB_URI`` nor ``MONGO_URI`` is set.
    """
    uri = os.environ.get(MONGODB_URI_ENV_VAR) or os.environ.get("MONGO_URI")
    if not uri:
        raise RuntimeError(
            f"Environment variable {MONGODB_URI_ENV_VAR} (or MONGO_URI) must be set"
        )
    return uri


def get_database() -> AsyncDatabase:
    """Return the initialized AsyncDatabase.

    Raises:
        RuntimeError: If the database has not been initialized.
    """
    if _database is None:
        raise RuntimeError("Database is not initialized. Call initialize_database() first.")
    return _database


def get_client() -> AsyncMongoClient:
    """Return the initialized AsyncMongoClient.

    Raises:
        RuntimeError: If the database has not been initialized.
    """
    if _client is None:
        raise RuntimeError("Database is not initialized. Call initialize_database() first.")
    return _client


async def run_in_transaction(callback: Any) -> Any:
    """Run ``callback(session)`` in a retrying MongoDB transaction.

    ``AsyncClientSession.with_transaction`` retries the callback on
    transient transaction errors and retries commit when the commit
    outcome is unknown. Every database operation in the callback must
    therefore use the provided session and be safe to re-run. PyMongo
    exceptions are propagated unchanged so their error labels remain
    available to the retry logic; callers convert them to safe
    application errors only after retries are exhausted.
    """

    client = get_client()
    async with client.start_session() as session:
        return await session.with_transaction(callback)


def get_collection(name: str) -> AsyncCollection:
    """Return a collection from the initialized database."""
    return get_database()[name]


def _normalize_index_keys(raw_keys: Any) -> List[IndexKey]:
    """Normalize an index-information key list for exact comparison."""
    try:
        return [(str(key), int(direction)) for key, direction in raw_keys]
    except (TypeError, ValueError):
        return []


async def _migrate_notification_unique_index(collection: AsyncCollection) -> None:
    """Create the triple-field unique index, then drop only the legacy unique index.

    The replacement index is created first. Therefore, if creation
    fails, the legacy index remains in place and initialization can be
    retried after the underlying problem is corrected. Only indexes
    whose ordered keys exactly match ``(incident_id, channel)`` and
    whose ``unique`` option is true are candidates for removal;
    unrelated indexes are preserved.
    """
    keys, options = _NOTIFICATION_UNIQUE_INDEX
    await collection.create_index(list(keys), **options)

    index_information = await collection.index_information()
    for index_name, specification in index_information.items():
        if index_name == "_id":
            continue
        if specification.get("unique") is not True:
            continue
        if _normalize_index_keys(specification.get("key")) == _LEGACY_NOTIFICATION_UNIQUE_KEYS:
            await collection.drop_index(index_name)


async def _ensure_indexes(database: AsyncDatabase) -> None:
    """Create all required indexes on ``database`` idempotently."""
    for collection_name, indexes in _INDEXES.items():
        collection = database[collection_name]
        for keys, options in indexes:
            await collection.create_index(list(keys), **options)
    await _migrate_notification_unique_index(database["notifications"])
    # Seed the singleton privilege-guard document used to serialize
    # admin role/status transactions (see backend/admin.py). It must
    # exist before any transaction touches it.
    await database["admin_privilege_guard"].update_one(
        {"_id": "privilege_guard"},
        {"$setOnInsert": {"version": 0}},
        upsert=True,
    )
    for collection_name, (keys, options) in _TTL_INDEXES.items():
        collection = database[collection_name]
        await collection.create_index(list(keys), **options)


async def initialize_database(
    uri: str | None = None,
    database_name: str | None = None,
) -> AsyncDatabase:
    """Create the AsyncMongoClient (if needed), verify connectivity, and ensure indexes.

    When ``uri`` is omitted, the MongoDB URI is read from the
    ``MONGODB_URI`` environment variable. When ``database_name`` is
    omitted, ``MONGODB_DATABASE``, the legacy ``DB_NAME`` alias, or the
    ``pulseguard`` default is used. Concurrent calls are serialized so
    that only one client is created. If connectivity verification or
    index creation fails, or if the calling task is cancelled, the
    local client is closed, global state remains uninitialized, and a
    later call may retry. Cancellation is re-raised as
    ``asyncio.CancelledError`` after cleanup; it is never suppressed.
    Error messages do not include connection strings or credentials.

    Raises:
        RuntimeError: If no MongoDB URI is available or initialization fails.
        asyncio.CancelledError: If the calling task is cancelled.
    """
    global _client, _database

    resolved_database_name = (
        database_name
        or os.environ.get(MONGODB_DATABASE_ENV_VAR)
        or os.environ.get("DB_NAME")
        or DATABASE_NAME
    )
    if not isinstance(resolved_database_name, str) or not resolved_database_name.strip():
        raise RuntimeError("MongoDB database name must be a non-empty string")

    async with _initialization_lock:
        if _database is not None:
            return _database
        if _client is not None:
            # A previous shutdown did not finish closing this client.
            # Retain it (rather than replacing/losing it) until shutdown
            # can be retried successfully.
            raise RuntimeError(
                "Previous database shutdown did not complete; "
                "retry shutdown_database() before initializing a new client."
            )

        client: Optional[AsyncMongoClient] = None
        try:
            client = AsyncMongoClient(
                get_mongodb_uri() if uri is None else uri,
                serverSelectionTimeoutMS=SERVER_SELECTION_TIMEOUT_MS,
                connectTimeoutMS=CONNECT_TIMEOUT_MS,
                maxPoolSize=MAX_POOL_SIZE,
            )
            database = client[resolved_database_name.strip()]
            await client.admin.command("ping")
            await _ensure_indexes(database)
        except BaseException as exc:
            if client is not None:
                try:
                    await client.close()
                except BaseException:
                    pass
            _client = None
            _database = None
            if isinstance(exc, asyncio.CancelledError):
                raise
            if isinstance(exc, Exception):
                raise RuntimeError("Failed to initialize MongoDB connection and indexes.") from None
            raise

        _client = client
        _database = database
        return _database


async def shutdown_database() -> None:
    """Close the client and reset module-level database state.

    Safe to call more than once after a successful close; subsequent
    calls are no-ops. The database handle is cleared before closing,
    but ``_client`` is cleared only after ``close()`` succeeds. If
    closing fails or the task is cancelled, the client reference is
    retained so a later shutdown call can retry closing that same
    client instead of losing track of it.
    """
    global _client, _database

    async with _initialization_lock:
        client = _client
        if client is None:
            _database = None
            return
        _database = None
        await client.close()
        _client = None


async def ensure_indexes() -> None:
    """Create all required indexes on the initialized database idempotently.

    Idempotency is provided by ``create_index``: creating an index
    that already exists with the same keys and options is a no-op.
    """
    await _ensure_indexes(get_database())
