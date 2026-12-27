"""Notification creation, delivery worker, and history API.

Notification rows are created inside the authoritative incident transaction.
The delivery worker claims rows with fenced leases, invokes provider adapters
outside the transaction, and persists a terminal outcome. No automatic retry is
performed in the MVP.
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from bson import ObjectId
from fastapi import APIRouter, Depends, Query, Request
from pymongo import ReturnDocument
from pymongo.errors import PyMongoError

from backend.api_utils import ApiModel
from backend.auth import AuthenticatedUser, get_current_user
from backend.database import get_collection
from backend.errors import ApiError
from backend.notification_providers import (
    DeliveryError,
    DeliveryNotAuthorized,
    deliver_notification,
)

logger = logging.getLogger(__name__)

POLL_INTERVAL_SECONDS = 10
CLAIM_BATCH_SIZE = 50
EXPIRY_BATCH_SIZE = 50
DELIVERY_LEASE_SECONDS = 60
NOTIFICATION_JOB_ID = "notifications:deliver"

WORKER_ID = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4()}"

router = APIRouter(tags=["notifications"])

_legacy_reconciled = False


def _database_unavailable() -> ApiError:
    return ApiError(503, "database_unavailable", "Database is unavailable.")


def _utc(value: Any) -> Optional[datetime]:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value: Any) -> Any:
    if isinstance(value, datetime):
        return _utc(value).isoformat().replace("+00:00", "Z")
    if isinstance(value, ObjectId):
        return str(value)
    return value


def _payload(
    *,
    event: str,
    incident_id: ObjectId,
    monitor: dict[str, Any],
    started_at: Any,
    ended_at: Any,
    downtime_seconds: Any,
    timestamp: Any,
) -> dict[str, Any]:
    recovery = event == "recovery"
    return {
        "event": event,
        "incident_id": str(incident_id),
        "monitor_id": str(monitor.get("_id")),
        "monitor_name": str(monitor.get("name", "Monitor")),
        "url": str(monitor.get("url", "")),
        "status": "UP" if recovery else "DOWN",
        "started_at": _iso(started_at),
        "ended_at": _iso(ended_at) if recovery else None,
        "downtime_seconds": downtime_seconds if recovery else None,
        "timestamp": _iso(timestamp),
    }


def _eligible_channels(
    monitor: dict[str, Any],
    user_settings: dict[str, Any],
) -> list[tuple[str, str, str]]:
    """Return (channel, credential_source, recipient) snapshots."""

    eligible: list[tuple[str, str, str]] = []

    # Email uses the centralized system SMTP service; per-user SMTP settings
    # are no longer required. The alert address remains an immutable snapshot.
    if (
        bool(user_settings.get("email_enabled", True))
        and isinstance(monitor.get("alert_email"), str)
        and monitor["alert_email"].strip()
    ):
        eligible.append(("email", "system", monitor["alert_email"]))

    monitor_telegram = monitor.get("telegram")
    if isinstance(monitor_telegram, dict):
        telegram = monitor_telegram
        source = "monitor"
    else:
        telegram = user_settings.get("telegram")
        source = "user"
    if (
        bool(user_settings.get("telegram_enabled", True))
        and isinstance(telegram, dict)
        and telegram.get("bot_token")
        and telegram.get("chat_id") is not None
    ):
        eligible.append(("telegram", source, str(telegram["chat_id"])))

    monitor_webhook = monitor.get("webhook_url")
    user_webhook = user_settings.get("webhook")
    if isinstance(monitor_webhook, str) and monitor_webhook:
        webhook_present = True
        source = "monitor"
    else:
        webhook_present = isinstance(user_webhook, dict) and bool(user_webhook.get("url"))
        source = "user"
    if bool(user_settings.get("webhook_enabled", True)) and webhook_present:
        # The destination is resolved from the snapshotted source at delivery
        # time and is never stored in plaintext.
        eligible.append(("webhook", source, "[redacted]"))

    return eligible


async def create_incident_notifications(
    *,
    incident_id: ObjectId,
    event: str,
    monitor: dict[str, Any],
    incident_start_time: Any,
    session: Any,
    ended_at: Any = None,
    downtime_seconds: Any = None,
) -> None:
    """Create pending notifications for one real incident transition.

    The incident marker is written first in the same transaction. If it was
    already present, this transition was already processed and nothing is
    created. Duplicate-key errors are intentionally not caught.
    """

    user_id = monitor.get("user_id")
    if not isinstance(user_id, ObjectId):
        return

    marker = await get_collection("incidents").find_one_and_update(
        {
            "_id": incident_id,
            "user_id": user_id,
            "notification_events": {"$ne": event},
        },
        {"$addToSet": {"notification_events": event}},
        return_document=ReturnDocument.AFTER,
        session=session,
    )
    if marker is None:
        return

    user = await get_collection("users").find_one({"_id": user_id}, session=session)
    user_settings = (user or {}).get("notification_settings")
    if not isinstance(user_settings, dict):
        user_settings = {}

    timestamp = monitor.get("last_checked_at") or datetime.now(timezone.utc)
    payload = _payload(
        event=event,
        incident_id=incident_id,
        monitor=monitor,
        started_at=incident_start_time,
        ended_at=ended_at,
        downtime_seconds=downtime_seconds,
        timestamp=timestamp,
    )
    now = datetime.now(timezone.utc)

    for channel, credential_source, recipient in _eligible_channels(
        monitor, user_settings
    ):
        document = {
            "user_id": user_id,
            "incident_id": incident_id,
            "monitor_id": monitor.get("_id"),
            "event": event,
            "channel": channel,
            "credential_source": credential_source,
            "recipient": recipient,
            "payload": payload,
            "status": "pending",
            "sent_at": None,
            "error": None,
            "created_at": now,
            "claim_token": None,
            "claimed_at": None,
            "claimed_by": None,
            "lease_expires_at": None,
        }
        await get_collection("notifications").update_one(
            {
                "incident_id": incident_id,
                "event": event,
                "channel": channel,
            },
            {"$setOnInsert": document},
            upsert=True,
            session=session,
        )


async def _expire_claims(now: datetime) -> None:
    notifications = get_collection("notifications")
    for _ in range(EXPIRY_BATCH_SIZE):
        expired = await notifications.find_one_and_update(
            {
                "status": "pending",
                "claim_token": {"$ne": None},
                "lease_expires_at": {"$lte": now},
            },
            {
                "$set": {
                    "status": "failed",
                    "sent_at": None,
                    "error": "delivery_outcome_unknown",
                },
                "$unset": {
                    "claim_token": "",
                    "claimed_at": "",
                    "claimed_by": "",
                    "lease_expires_at": "",
                },
            },
            sort=[("lease_expires_at", 1)],
            return_document=ReturnDocument.AFTER,
        )
        if expired is None:
            return


async def _claim_one(now: datetime) -> Optional[dict[str, Any]]:
    return await get_collection("notifications").find_one_and_update(
        {"status": "pending", "claim_token": None},
        {
            "$set": {
                "claim_token": ObjectId(),
                "claimed_at": now,
                "claimed_by": WORKER_ID,
                "lease_expires_at": now + timedelta(seconds=DELIVERY_LEASE_SECONDS),
            }
        },
        sort=[("created_at", 1)],
        return_document=ReturnDocument.AFTER,
    )


async def _finalize(
    notification: dict[str, Any],
    *,
    status: str,
    error: Optional[str],
) -> None:
    now = datetime.now(timezone.utc)
    update: dict[str, Any] = {
        "$set": {
            "status": status,
            "sent_at": now if status == "sent" else None,
            "error": error,
        },
        "$unset": {
            "claim_token": "",
            "claimed_at": "",
            "claimed_by": "",
            "lease_expires_at": "",
        },
    }
    await get_collection("notifications").update_one(
        {
            "_id": notification["_id"],
            "claim_token": notification["claim_token"],
            "status": "pending",
        },
        update,
    )


async def _authorize_delivery(notification: dict[str, Any]) -> bool:
    """Atomically verify the claim is unexpired and renew its lease.

    The conditional update is the final gate before the provider call. If the
    lease has expired, or the row was finalized/expired, no match occurs and
    the worker must not initiate delivery.
    """

    now = datetime.now(timezone.utc)
    authorized = await get_collection("notifications").find_one_and_update(
        {
            "_id": notification["_id"],
            "claim_token": notification["claim_token"],
            "status": "pending",
            "lease_expires_at": {"$gt": now},
        },
        {
            "$set": {
                "lease_expires_at": now
                + timedelta(seconds=DELIVERY_LEASE_SECONDS)
            }
        },
        return_document=ReturnDocument.AFTER,
    )
    return authorized is not None


async def _claim_is_active(notification: dict[str, Any]) -> bool:
    """Preliminary claim check without renewing the lease."""

    current = await get_collection("notifications").find_one(
        {
            "_id": notification["_id"],
            "claim_token": notification["claim_token"],
            "status": "pending",
        }
    )
    return current is not None


async def _deliver_claimed(notification: dict[str, Any], settings: Any) -> None:
    # Preliminary monitor and claim validation. The provider adapter performs
    # the atomic lease-renewing authorization immediately before its request.
    monitor = await get_collection("monitors").find_one(
        {"_id": notification.get("monitor_id"), "user_id": notification.get("user_id")},
        {"_id": 1},
    )
    if monitor is None:
        await _finalize(
            notification,
            status="failed",
            error="monitor_unavailable",
        )
        return
    if not await _claim_is_active(notification):
        return

    async def authorize() -> bool:
        return await _authorize_delivery(notification)

    try:
        await deliver_notification(notification, settings, authorize)
    except DeliveryNotAuthorized:
        return
    except asyncio.CancelledError:
        raise
    except DeliveryError as exc:
        await _finalize(notification, status="failed", error=exc.code)
        return
    except Exception:
        channel = notification.get("channel")
        error = {
            "email": "smtp_error",
            "telegram": "telegram_error",
            "webhook": "webhook_error",
        }.get(channel, "delivery_error")
        await _finalize(notification, status="failed", error=error)
        return

    await _finalize(notification, status="sent", error=None)


async def reconcile_legacy_notification_markers(batch_size: int = 500) -> int:
    """Backfill missing incident markers for all existing notification rows.

    Rows are scanned in stable ``_id`` order with bounded batches. No
    checkpoint is required: the scan is idempotent and restarts from the
    beginning after interruption, while ``$addToSet`` makes repeated marker
    writes harmless. Notification rows are never created or deleted here.
    """

    notifications = get_collection("notifications")
    incidents = get_collection("incidents")
    reconciled = 0
    last_id: Optional[ObjectId] = None

    while True:
        query: dict[str, Any] = {"event": {"$in": ["downtime", "recovery"]}}
        if last_id is not None:
            query["_id"] = {"$gt": last_id}
        documents = (
            await notifications.find(
                query,
                {"_id": 1, "incident_id": 1, "event": 1},
            )
            .sort([("_id", 1)])
            .limit(batch_size)
            .to_list(length=batch_size)
        )
        if not documents:
            return reconciled

        for document in documents:
            incident_id = document.get("incident_id")
            event = document.get("event")
            if not isinstance(incident_id, ObjectId) or event not in {
                "downtime",
                "recovery",
            }:
                continue
            result = await incidents.update_one(
                {"_id": incident_id, "notification_events": {"$ne": event}},
                {"$addToSet": {"notification_events": event}},
            )
            if getattr(result, "modified_count", 0):
                reconciled += 1

        last_id = documents[-1]["_id"]


async def deliver_pending_notifications(settings: Any) -> None:
    """One delivery poll: bounded expiry reconciliation then bounded claims."""

    global _legacy_reconciled

    if not _legacy_reconciled:
        try:
            await reconcile_legacy_notification_markers()
        except PyMongoError:
            raise _database_unavailable() from None
        _legacy_reconciled = True

    now = datetime.now(timezone.utc)
    await _expire_claims(now)
    for _ in range(CLAIM_BATCH_SIZE):
        notification = await _claim_one(now)
        if notification is None:
            return
        await _deliver_claimed(notification, settings)


async def register_notification_delivery_job(scheduler: Any, settings: Any) -> None:
    """Idempotently register the delivery poll on the existing scheduler."""

    if scheduler is None:
        raise RuntimeError("Scheduler is not available.")
    job = scheduler.get_job(NOTIFICATION_JOB_ID)
    if job is None:
        scheduler.add_job(
            deliver_pending_notifications,
            "interval",
            seconds=POLL_INTERVAL_SECONDS,
            id=NOTIFICATION_JOB_ID,
            args=[settings],
            replace_existing=False,
            max_instances=1,
            coalesce=True,
        )
        return
    trigger = getattr(job, "trigger", None)
    interval = getattr(trigger, "interval", None)
    if interval is not None and interval.total_seconds() != POLL_INTERVAL_SECONDS:
        scheduler.reschedule_job(
            NOTIFICATION_JOB_ID, trigger="interval", seconds=POLL_INTERVAL_SECONDS
        )


class NotificationHistoryItem(ApiModel):
    id: str
    incident_id: str
    monitor_id: Optional[str] = None
    event: str
    channel: str
    credential_source: Optional[str] = None
    recipient: str
    payload: dict[str, Any]
    status: str
    sent_at: Optional[datetime] = None
    error: Optional[str] = None
    created_at: datetime


class NotificationHistoryResponse(ApiModel):
    items: list[NotificationHistoryItem]
    limit: int
    offset: int
    total: int
    has_more: bool


def _history_item(document: dict[str, Any]) -> NotificationHistoryItem:
    channel = str(document.get("channel"))
    return NotificationHistoryItem(
        id=str(document["_id"]),
        incident_id=str(document.get("incident_id")),
        monitor_id=str(document["monitor_id"]) if document.get("monitor_id") else None,
        event=str(document.get("event")),
        channel=channel,
        credential_source=document.get("credential_source"),
        recipient="[redacted]" if channel == "webhook" else str(document.get("recipient", "")),
        payload=dict(document.get("payload") or {}),
        status=str(document.get("status")),
        sent_at=document.get("sent_at"),
        error=document.get("error"),
        created_at=document["created_at"],
    )


@router.get("/api/notifications", response_model=NotificationHistoryResponse)
async def list_notifications(
    incident_id: Optional[str] = Query(default=None),
    event: Optional[str] = Query(default=None),
    channel: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> NotificationHistoryResponse:
    query: dict[str, Any] = {"user_id": current_user.id}
    if incident_id is not None:
        try:
            query["incident_id"] = ObjectId(incident_id)
        except Exception:
            raise ApiError(422, "validation_failed", "Request validation failed.") from None
    if event is not None:
        if event not in {"downtime", "recovery"}:
            raise ApiError(422, "validation_failed", "Request validation failed.")
        query["event"] = event
    if channel is not None:
        if channel not in {"email", "telegram", "webhook"}:
            raise ApiError(422, "validation_failed", "Request validation failed.")
        query["channel"] = channel
    if status is not None:
        if status not in {"pending", "sent", "failed"}:
            raise ApiError(422, "validation_failed", "Request validation failed.")
        query["status"] = status

    notifications = get_collection("notifications")
    try:
        total = await notifications.count_documents(query)
        documents = (
            await notifications.find(query)
            .sort([("created_at", -1), ("_id", -1)])
            .skip(offset)
            .limit(limit)
            .to_list(length=limit)
        )
    except PyMongoError:
        raise _database_unavailable() from None

    return NotificationHistoryResponse(
        items=[_history_item(document) for document in documents],
        limit=limit,
        offset=offset,
        total=total,
        has_more=offset + len(documents) < total,
    )


__all__ = [
    "NOTIFICATION_JOB_ID",
    "create_incident_notifications",
    "deliver_pending_notifications",
    "reconcile_legacy_notification_markers",
    "register_notification_delivery_job",
    "router",
]
