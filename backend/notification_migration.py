"""Resumable migration for notification-related stored secrets.

The migration scans one collection/field pair in ``_id`` order using bounded
batches. A checkpoint document records the collection, secret field, and last
processed record ID. Updates are conditional on the originally read value so a
concurrent credential change is never overwritten.

Values already encrypted with the primary key are skipped. Plaintext legacy
values and envelopes using an older key are re-encrypted. The migration never
logs or stores plaintext, ciphertext, or partial secret values.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from bson import ObjectId
from pymongo.errors import PyMongoError

from backend.secret_store import SecretCipher, SecretDecryptionError

CHECKPOINT_COLLECTION = "migration_state"


class SecretMigrationError(RuntimeError):
    """Safe migration failure without secret material."""


@dataclass
class SecretMigrationSummary:
    collection: str
    secret_field: str
    scanned: int = 0
    migrated: int = 0
    already_current: int = 0
    blocked_id: Optional[ObjectId] = None
    failures: int = 0
    completed: bool = False


def _get_path(document: dict[str, Any], path: str) -> Any:
    value: Any = document
    for part in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


ContextFactory = Callable[[dict[str, Any]], dict[str, Any]]


async def migrate_secret_field(
    *,
    collection_name: str,
    secret_field: str,
    source_collection: Any,
    checkpoint_collection: Any,
    cipher: SecretCipher,
    context_factory: ContextFactory,
    batch_size: int = 100,
) -> SecretMigrationSummary:
    """Migrate one collection/secret-field pair.

    The checkpoint is only advanced after a batch completes without a blocked
    record. A blocked record (concurrent modification or undecryptable
    envelope) is left untouched for explicit retry.
    """

    if batch_size < 1:
        raise ValueError("batch_size must be positive")

    summary = SecretMigrationSummary(
        collection=collection_name,
        secret_field=secret_field,
    )
    checkpoint_id = f"{collection_name}:{secret_field}"
    checkpoint = await checkpoint_collection.find_one({"_id": checkpoint_id})
    last_id = checkpoint.get("last_processed_id") if isinstance(checkpoint, dict) else None

    while True:
        query = {"_id": {"$gt": last_id}} if last_id is not None else {}
        try:
            documents = (
                await source_collection.find(query)
                .sort("_id", 1)
                .limit(batch_size)
                .to_list(length=batch_size)
            )
        except PyMongoError:
            raise SecretMigrationError("Unable to read records for secret migration.") from None

        if not documents:
            summary.completed = True
            await _save_checkpoint(
                checkpoint_collection,
                checkpoint_id,
                collection_name,
                secret_field,
                last_id,
                completed=True,
            )
            break

        for document in documents:
            summary.scanned += 1
            value = _get_path(document, secret_field)
            if not isinstance(value, str) or not value:
                continue

            if value.startswith("enc:"):
                try:
                    plaintext = cipher.decrypt(value, **context_factory(document))
                except SecretDecryptionError:
                    summary.failures += 1
                    summary.blocked_id = document["_id"]
                    await _save_checkpoint(
                        checkpoint_collection,
                        checkpoint_id,
                        collection_name,
                        secret_field,
                        last_id,
                        blocked_id=document["_id"],
                    )
                    return summary
                if cipher.is_current(value):
                    summary.already_current += 1
                    continue
            else:
                plaintext = value

            replacement = cipher.encrypt(plaintext, **context_factory(document))
            try:
                result = await source_collection.update_one(
                    {"_id": document["_id"], secret_field: value},
                    {"$set": {secret_field: replacement}},
                )
            except PyMongoError:
                raise SecretMigrationError(
                    "Unable to persist a migrated secret."
                ) from None

            if getattr(result, "matched_count", 0) == 0:
                summary.failures += 1
                summary.blocked_id = document["_id"]
                await _save_checkpoint(
                    checkpoint_collection,
                    checkpoint_id,
                    collection_name,
                    secret_field,
                    last_id,
                    blocked_id=document["_id"],
                )
                return summary
            summary.migrated += 1

        last_id = documents[-1]["_id"]
        await _save_checkpoint(
            checkpoint_collection,
            checkpoint_id,
            collection_name,
            secret_field,
            last_id,
        )

    return summary


async def _save_checkpoint(
    checkpoint_collection: Any,
    checkpoint_id: str,
    collection_name: str,
    secret_field: str,
    last_processed_id: Optional[ObjectId],
    *,
    blocked_id: Optional[ObjectId] = None,
    completed: bool = False,
) -> None:
    document: dict[str, Any] = {
        "collection": collection_name,
        "secret_field": secret_field,
        "last_processed_id": last_processed_id,
        "updated_at": datetime.now(timezone.utc),
        "completed": completed,
    }
    if blocked_id is not None:
        document["blocked_id"] = blocked_id
    update: dict[str, Any] = {"$set": document}
    if blocked_id is None:
        update["$unset"] = {"blocked_id": ""}
    try:
        await checkpoint_collection.update_one(
            {"_id": checkpoint_id},
            update,
            upsert=True,
        )
    except PyMongoError:
        raise SecretMigrationError("Unable to persist the migration checkpoint.") from None


__all__ = [
    "CHECKPOINT_COLLECTION",
    "SecretMigrationError",
    "SecretMigrationSummary",
    "migrate_secret_field",
]
