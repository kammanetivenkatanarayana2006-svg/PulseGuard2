"""Shared in-memory async collection double for Prompt 1 tests.

Supports the query/update operators used by the new OTP and agent
code (equality, $or/$in/$ne/$gt/$gte/$lt/$lte/$exists, $set/$inc/$unset,
find_one_and_update). It is a test double only; production code paths
use real PyMongo async collections.
"""

from __future__ import annotations

import copy
from typing import Any, Optional

from bson import ObjectId


class _Result:
    def __init__(self, **kwargs: Any) -> None:
        self.__dict__.update(kwargs)


class FakeCursor:
    def __init__(self, documents: list[dict[str, Any]]) -> None:
        self._documents = documents
        self._skip = 0
        self._limit: Optional[int] = None

    def sort(self, keys: Any = None, **_kwargs: Any) -> "FakeCursor":
        if keys:
            for field, direction in reversed(list(keys)):
                self._documents.sort(
                    key=lambda d: (d.get(field) is None, d.get(field)),
                    reverse=direction < 0,
                )
        return self

    def skip(self, n: int) -> "FakeCursor":
        self._skip = int(n)
        return self

    def limit(self, n: int) -> "FakeCursor":
        self._limit = int(n)
        return self

    def _window(self, length: Optional[int] = None) -> list[dict[str, Any]]:
        docs = self._documents[self._skip :]
        cap = length if length is not None else self._limit
        if cap is not None:
            docs = docs[:cap]
        return docs

    async def to_list(self, length: Optional[int] = None) -> list[dict[str, Any]]:
        return [dict(d) for d in self._window(length)]

    def __aiter__(self):
        self._index = 0
        self._windowed = self._window()
        return self

    async def __anext__(self):
        if self._index >= len(self._windowed):
            raise StopAsyncIteration
        doc = self._windowed[self._index]
        self._index += 1
        return dict(doc)


def _match_value(actual: Any, expected: Any) -> bool:
    if isinstance(expected, dict) and any(k.startswith("$") for k in expected):
        for op, operand in expected.items():
            if op == "$exists":
                if operand and actual is None and _MISSING:
                    return False
                # existence handled by caller sentinel; approximate here
                continue
            if op == "$in":
                if actual not in operand:
                    return False
            elif op == "$ne":
                if actual == operand:
                    return False
            elif op == "$gt":
                if actual is None or not actual > operand:
                    return False
            elif op == "$gte":
                if actual is None or not actual >= operand:
                    return False
            elif op == "$lt":
                if actual is None or not actual < operand:
                    return False
            elif op == "$lte":
                if actual is None or not actual <= operand:
                    return False
            elif op == "$regex":
                import re

                flags = re.IGNORECASE if expected.get("$options") == "i" else 0
                if re.search(operand, str(actual or ""), flags) is None:
                    return False
            elif op == "$options":
                continue
            else:  # unknown operator: fail closed
                return False
        return True
    return actual == expected


_MISSING = object()


class FakeCollection:
    def __init__(self, documents: Optional[list[dict[str, Any]]] = None) -> None:
        self.documents: list[dict[str, Any]] = [dict(d) for d in documents or []]

    def _matches(self, document: dict[str, Any], query: dict[str, Any]) -> bool:
        for key, expected in query.items():
            if key == "$or":
                if not any(self._matches(document, clause) for clause in expected):
                    return False
                continue
            if key == "$and":
                if not all(self._matches(document, clause) for clause in expected):
                    return False
                continue
            actual = document.get(key)
            if not _match_value(actual, expected):
                return False
        return True

    def _apply_update(self, document: dict[str, Any], update: dict[str, Any]) -> None:
        for op, changes in update.items():
            if op == "$set":
                document.update(changes)
            elif op == "$inc":
                for field, amount in changes.items():
                    document[field] = (document.get(field) or 0) + amount
            elif op == "$unset":
                for field in changes:
                    document.pop(field, None)
            elif op == "$setOnInsert":
                continue
            elif op == "$addToSet":
                for field, value in changes.items():
                    current = document.setdefault(field, [])
                    if value not in current:
                        current.append(value)
            else:
                raise AssertionError(f"fake does not support update operator {op}")

    async def find_one(self, query: dict[str, Any], *args: Any, **kwargs: Any) -> Optional[dict[str, Any]]:
        del args, kwargs
        for document in self.documents:
            if self._matches(document, query):
                return copy.deepcopy(document)
        return None

    def find(self, query: dict[str, Any], *args: Any, **kwargs: Any) -> FakeCursor:
        del args, kwargs
        return FakeCursor([d for d in self.documents if self._matches(d, query)])

    async def insert_one(self, document: dict[str, Any], *args: Any, **kwargs: Any) -> _Result:
        del args, kwargs
        stored = dict(document)
        stored.setdefault("_id", ObjectId())
        self.documents.append(stored)
        return _Result(inserted_id=stored["_id"])

    async def update_one(self, query: dict[str, Any], update: dict[str, Any], *args: Any, **kwargs: Any) -> _Result:
        del args
        for document in self.documents:
            if self._matches(document, query):
                self._apply_update(document, update)
                return _Result(matched_count=1, modified_count=1)
        if kwargs.get("upsert"):
            document = {}
            for key, value in query.items():
                if not (isinstance(value, dict) and any(k.startswith("$") for k in value)):
                    document[key] = value
            document.update(update.get("$setOnInsert", {}))
            self._apply_update(document, {k: v for k, v in update.items() if k != "$setOnInsert"})
            document.setdefault("_id", ObjectId())
            self.documents.append(document)
            return _Result(matched_count=0, modified_count=0, upserted_id=document["_id"])
        return _Result(matched_count=0, modified_count=0)

    async def find_one_and_update(self, query: dict[str, Any], update: dict[str, Any], *args: Any, **kwargs: Any) -> Optional[dict[str, Any]]:
        # Intentionally atomic within the event loop: no awaits inside.
        del args
        for document in self.documents:
            if self._matches(document, query):
                before = copy.deepcopy(document)
                self._apply_update(document, update)
                return_document = kwargs.get("return_document")
                # ReturnDocument.AFTER == 1 in pymongo
                if return_document == 1:
                    return copy.deepcopy(document)
                return before
        return None

    async def update_many(
        self, query: dict[str, Any], update: dict[str, Any], *args: Any, **kwargs: Any
    ) -> _Result:
        del args, kwargs
        matched = 0
        for document in self.documents:
            if self._matches(document, query):
                self._apply_update(document, update)
                matched += 1
        return _Result(matched_count=matched, modified_count=matched)

    async def delete_one(self, query: dict[str, Any], *args: Any, **kwargs: Any) -> _Result:
        del args, kwargs
        for index, document in enumerate(self.documents):
            if self._matches(document, query):
                del self.documents[index]
                return _Result(deleted_count=1)
        return _Result(deleted_count=0)

    async def delete_many(self, query: dict[str, Any], *args: Any, **kwargs: Any) -> _Result:
        del args, kwargs
        remaining = [d for d in self.documents if not self._matches(d, query)]
        deleted = len(self.documents) - len(remaining)
        self.documents = remaining
        return _Result(deleted_count=deleted)

    async def count_documents(self, query: dict[str, Any], *args: Any, **kwargs: Any) -> int:
        del args, kwargs
        return sum(1 for d in self.documents if self._matches(d, query))


class FakeDatabase:
    def __init__(self) -> None:
        self.collections: dict[str, FakeCollection] = {}

    def get_collection(self, name: str) -> FakeCollection:
        return self.collections.setdefault(name, FakeCollection())
