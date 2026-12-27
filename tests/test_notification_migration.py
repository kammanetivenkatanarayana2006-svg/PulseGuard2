"""Focused tests for the resumable notification-secret migration."""

from __future__ import annotations

from typing import Any, Optional

import pytest
from bson import ObjectId
from pymongo.errors import PyMongoError

from backend.notification_migration import SecretMigrationError, migrate_secret_field
from backend.secret_store import SecretCipher, monitor_secret_context

KEY = b"z" * 32
FIELD = "webhook_url"


class FakeCursor:
    def __init__(self, documents: list[dict[str, Any]]) -> None:
        self._documents = [dict(document) for document in documents]
        self._limit: Optional[int] = None

    def sort(self, field: str, direction: int) -> "FakeCursor":
        del field, direction
        self._documents.sort(key=lambda document: document["_id"])
        return self

    def limit(self, value: int) -> "FakeCursor":
        self._limit = value
        return self

    async def to_list(self, length: Optional[int] = None) -> list[dict[str, Any]]:
        limit = length if length is not None else self._limit
        return self._documents if limit is None else self._documents[:limit]


class FakeCollection:
    def __init__(self, documents: Optional[list[dict[str, Any]]] = None) -> None:
        self.documents = [dict(document) for document in documents or []]
        self.queries: list[dict[str, Any]] = []
        self.update_calls: list[tuple[dict[str, Any], dict[str, Any]]] = []
        self.conflict_ids: set[ObjectId] = set()
        self.fail_query_number: Optional[int] = None

    @staticmethod
    def _matches(document: dict[str, Any], query: dict[str, Any]) -> bool:
        for key, expected in query.items():
            actual = document.get(key)
            if isinstance(expected, dict) and "$gt" in expected:
                if actual is None or not (actual > expected["$gt"]):
                    return False
            elif actual != expected:
                return False
        return True

    async def find_one(self, query: dict[str, Any]) -> Optional[dict[str, Any]]:
        for document in self.documents:
            if self._matches(document, query):
                return dict(document)
        return None

    def find(self, query: dict[str, Any]) -> FakeCursor:
        self.queries.append(dict(query))
        if self.fail_query_number is not None and len(self.queries) == self.fail_query_number:
            raise PyMongoError("simulated read failure")
        documents = [document for document in self.documents if self._matches(document, query)]
        documents.sort(key=lambda document: document["_id"])
        return FakeCursor(documents)

    async def update_one(
        self,
        query: dict[str, Any],
        update: dict[str, Any],
        upsert: bool = False,
    ) -> Any:
        self.update_calls.append((dict(query), dict(update)))
        for document in self.documents:
            if self._matches(document, query):
                if document["_id"] in self.conflict_ids:
                    return type("Result", (), {"matched_count": 0})()
                document.update(update.get("$set", {}))
                for field in update.get("$unset", {}):
                    document.pop(field, None)
                return type("Result", (), {"matched_count": 1})()
        if upsert:
            inserted = dict(update.get("$set", {}))
            for field in update.get("$unset", {}):
                inserted.pop(field, None)
            inserted["_id"] = query["_id"]
            self.documents.append(inserted)
            return type("Result", (), {"matched_count": 0, "upserted_id": inserted["_id"]})()
        return type("Result", (), {"matched_count": 0})()


def _cipher() -> SecretCipher:
    return SecretCipher([KEY])


def _document(value: str, *, owner_id: Optional[ObjectId] = None) -> dict[str, Any]:
    return {
        "_id": ObjectId(),
        "user_id": owner_id or ObjectId(),
        FIELD: value,
    }


def _context(document: dict[str, Any]) -> dict[str, Any]:
    return monitor_secret_context(document["user_id"], document["_id"], FIELD)


def test_plaintext_secret_is_encrypted_and_checkpointed() -> None:
    document = _document("https://hooks.example.com/path")
    source = FakeCollection([document])
    checkpoint = FakeCollection()

    summary = asyncio_run(
        migrate_secret_field(
            collection_name="monitors",
            secret_field=FIELD,
            source_collection=source,
            checkpoint_collection=checkpoint,
            cipher=_cipher(),
            context_factory=_context,
        )
    )

    assert summary.completed is True
    assert summary.migrated == 1
    stored = source.documents[0][FIELD]
    assert stored.startswith("enc:v1:")
    assert _cipher().decrypt(stored, **_context(document)) == "https://hooks.example.com/path"
    saved = checkpoint.documents[0]
    assert saved["collection"] == "monitors"
    assert saved["secret_field"] == FIELD
    assert saved["last_processed_id"] == document["_id"]
    assert saved["completed"] is True


def test_bounded_batches_are_used() -> None:
    documents = [_document("value-1"), _document("value-2"), _document("value-3")]
    source = FakeCollection(documents)
    checkpoint = FakeCollection()

    summary = asyncio_run(
        migrate_secret_field(
            collection_name="monitors",
            secret_field=FIELD,
            source_collection=source,
            checkpoint_collection=checkpoint,
            cipher=_cipher(),
            context_factory=_context,
            batch_size=2,
        )
    )

    assert summary.scanned == 3
    assert source.queries[0] == {}
    assert source.queries[1] == {"_id": {"$gt": documents[1]["_id"]}}


def test_interrupted_run_resumes_from_checkpoint() -> None:
    documents = [_document("value-1"), _document("value-2")]
    source = FakeCollection(documents)
    source.fail_query_number = 2
    checkpoint = FakeCollection()

    with pytest.raises(SecretMigrationError):
        asyncio_run(
            migrate_secret_field(
                collection_name="monitors",
                secret_field=FIELD,
                source_collection=source,
                checkpoint_collection=checkpoint,
                cipher=_cipher(),
                context_factory=_context,
                batch_size=1,
            )
        )

    saved = checkpoint.documents[0]
    assert saved["last_processed_id"] == documents[0]["_id"]

    source.fail_query_number = None
    start_index = len(source.queries)
    summary = asyncio_run(
        migrate_secret_field(
            collection_name="monitors",
            secret_field=FIELD,
            source_collection=source,
            checkpoint_collection=checkpoint,
            cipher=_cipher(),
            context_factory=_context,
            batch_size=1,
        )
    )

    assert summary.completed is True
    assert source.queries[start_index] == {"_id": {"$gt": documents[0]["_id"]}}
    assert all(document[FIELD].startswith("enc:v1:") for document in source.documents)


def test_concurrent_modification_blocks_without_overwrite() -> None:
    first = _document("value-1")
    second = _document("value-2")
    source = FakeCollection([first, second])
    source.conflict_ids = {second["_id"]}
    checkpoint = FakeCollection()

    summary = asyncio_run(
        migrate_secret_field(
            collection_name="monitors",
            secret_field=FIELD,
            source_collection=source,
            checkpoint_collection=checkpoint,
            cipher=_cipher(),
            context_factory=_context,
            batch_size=2,
        )
    )

    assert summary.completed is False
    assert summary.blocked_id == second["_id"]
    assert source.documents[1][FIELD] == "value-2"
    saved = checkpoint.documents[0]
    assert saved["blocked_id"] == second["_id"]
    assert saved["last_processed_id"] is None


def test_undecryptable_value_is_reported_not_deleted() -> None:
    document = _document("enc:v1:0000000000000000:AAAAAAAAAAAAAAAA:BBBBBBBB")
    source = FakeCollection([document])
    checkpoint = FakeCollection()

    summary = asyncio_run(
        migrate_secret_field(
            collection_name="monitors",
            secret_field=FIELD,
            source_collection=source,
            checkpoint_collection=checkpoint,
            cipher=_cipher(),
            context_factory=_context,
        )
    )

    assert summary.failures == 1
    assert summary.blocked_id == document["_id"]
    assert source.documents[0][FIELD] == document[FIELD]
    assert "BBBBBBBB" not in repr(summary)


def test_tampered_current_key_envelope_is_blocked() -> None:
    document = _document("temporary")
    cipher = _cipher()
    envelope = cipher.encrypt("secret", **_context(document))
    prefix, ciphertext = envelope.rsplit(":", 1)
    document[FIELD] = f"{prefix}:{'A' if ciphertext[0] != 'A' else 'B'}{ciphertext[1:]}"
    source = FakeCollection([document])
    checkpoint = FakeCollection()

    summary = asyncio_run(
        migrate_secret_field(
            collection_name="monitors",
            secret_field=FIELD,
            source_collection=source,
            checkpoint_collection=checkpoint,
            cipher=cipher,
            context_factory=_context,
        )
    )

    assert summary.failures == 1
    assert summary.blocked_id == document["_id"]
    assert source.documents[0][FIELD] == document[FIELD]
    assert checkpoint.documents[0]["completed"] is False


@pytest.mark.parametrize(
    "value",
    [
        "enc:v1:ffffffffffffffff:AAAAAAAAAAAAAAAA:BBBBBBBB",
        "enc:not-a-valid-envelope",
        "enc:v2:0000000000000000:AAAAAAAAAAAAAAAA:BBBBBBBB",
    ],
)
def test_unknown_key_and_malformed_envelopes_are_blocked(value: str) -> None:
    document = _document(value)
    source = FakeCollection([document])
    checkpoint = FakeCollection()

    summary = asyncio_run(
        migrate_secret_field(
            collection_name="monitors",
            secret_field=FIELD,
            source_collection=source,
            checkpoint_collection=checkpoint,
            cipher=_cipher(),
            context_factory=_context,
        )
    )

    assert summary.failures == 1
    assert summary.blocked_id == document["_id"]
    assert source.documents[0][FIELD] == value


def test_successful_retry_clears_stale_checkpoint_failure() -> None:
    document = _document("enc:v1:ffffffffffffffff:AAAAAAAAAAAAAAAA:BBBBBBBB")
    source = FakeCollection([document])
    checkpoint = FakeCollection()

    blocked = asyncio_run(
        migrate_secret_field(
            collection_name="monitors",
            secret_field=FIELD,
            source_collection=source,
            checkpoint_collection=checkpoint,
            cipher=_cipher(),
            context_factory=_context,
        )
    )
    assert blocked.blocked_id == document["_id"]
    assert checkpoint.documents[0]["blocked_id"] == document["_id"]
    assert checkpoint.documents[0]["completed"] is False

    source.documents[0][FIELD] = "repaired-plaintext"
    completed = asyncio_run(
        migrate_secret_field(
            collection_name="monitors",
            secret_field=FIELD,
            source_collection=source,
            checkpoint_collection=checkpoint,
            cipher=_cipher(),
            context_factory=_context,
        )
    )

    assert completed.completed is True
    saved = checkpoint.documents[0]
    assert "blocked_id" not in saved
    assert saved["completed"] is True


def test_already_encrypted_value_with_primary_key_is_skipped() -> None:
    document = _document("temporary")
    cipher = _cipher()
    document[FIELD] = cipher.encrypt("secret", **_context(document))
    source = FakeCollection([document])
    checkpoint = FakeCollection()

    summary = asyncio_run(
        migrate_secret_field(
            collection_name="monitors",
            secret_field=FIELD,
            source_collection=source,
            checkpoint_collection=checkpoint,
            cipher=cipher,
            context_factory=_context,
        )
    )

    assert summary.already_current == 1
    assert summary.migrated == 0


def asyncio_run(coroutine: Any) -> Any:
    import asyncio

    return asyncio.run(coroutine)
