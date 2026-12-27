"""Real MongoDB Atlas integration test.

Requires explicit environment configuration:
    MONGODB_TEST_URI
    MONGODB_TEST_DATABASE  (name must contain "test")

The test refuses any database not clearly identified as a test database and
cleans up only the unique collection created by this run.
"""

from __future__ import annotations

import asyncio
import os
import uuid

import pytest
from pymongo.asynchronous.mongo_client import AsyncMongoClient
from pymongo.errors import DuplicateKeyError

MONGODB_TEST_URI = os.environ.get("MONGODB_TEST_URI", "")
MONGODB_TEST_DATABASE = os.environ.get("MONGODB_TEST_DATABASE", "")

pytestmark = pytest.mark.skipif(
    not MONGODB_TEST_URI or not MONGODB_TEST_DATABASE,
    reason="MONGODB_TEST_URI and MONGODB_TEST_DATABASE are required for Atlas integration",
)


def test_atlas_crud_unique_index_and_aggregation() -> None:
    if "test" not in MONGODB_TEST_DATABASE.lower():
        pytest.fail("Refusing to run: MONGODB_TEST_DATABASE must contain 'test'.")

    async def exercise() -> None:
        client = AsyncMongoClient(
            MONGODB_TEST_URI,
            serverSelectionTimeoutMS=8000,
            connectTimeoutMS=8000,
            maxPoolSize=5,
        )
        run_id = uuid.uuid4().hex
        collection_name = f"pulseguard_it_{run_id}"
        collection = client[MONGODB_TEST_DATABASE][collection_name]
        try:
            await client.admin.command("ping")
            await collection.insert_many(
                [
                    {"_test_run": run_id, "slug": "a", "latency_ms": 10},
                    {"_test_run": run_id, "slug": "b", "latency_ms": 20},
                ]
            )
            assert await collection.count_documents({"_test_run": run_id}) == 2

            await collection.update_one(
                {"_test_run": run_id, "slug": "a"},
                {"$set": {"latency_ms": 15}},
            )
            assert (await collection.find_one({"_test_run": run_id, "slug": "a"}))[
                "latency_ms"
            ] == 15

            await collection.create_index("slug", unique=True)
            with pytest.raises(DuplicateKeyError):
                await collection.insert_one(
                    {"_test_run": run_id, "slug": "a", "latency_ms": 99}
                )

            await collection.create_index("expires_at", expireAfterSeconds=60)
            index_info = await collection.index_information()
            assert any(
                specification.get("expireAfterSeconds") == 60
                for specification in index_info.values()
            )

            aggregation_cursor = await collection.aggregate(
                [
                    {"$match": {"_test_run": run_id}},
                    {"$group": {"_id": None, "total": {"$sum": "$latency_ms"}}},
                ]
            )
            aggregated = await aggregation_cursor.to_list(length=1)
            assert aggregated[0]["total"] == 35
        finally:
            await collection.drop()
            await client.close()

    asyncio.run(exercise())


def test_atlas_transaction_commit_and_abort() -> None:
    if "test" not in MONGODB_TEST_DATABASE.lower():
        pytest.fail("Refusing to run: MONGODB_TEST_DATABASE must contain 'test'.")

    async def exercise() -> None:
        client = AsyncMongoClient(
            MONGODB_TEST_URI,
            serverSelectionTimeoutMS=8000,
            connectTimeoutMS=8000,
            maxPoolSize=5,
        )
        run_id = uuid.uuid4().hex
        database = client[MONGODB_TEST_DATABASE]
        first = database[f"pulseguard_txn_a_{run_id}"]
        second = database[f"pulseguard_txn_b_{run_id}"]
        try:
            await client.admin.command("ping")
            async with client.start_session() as session:

                async def commit_callback(active_session):
                    await first.insert_one(
                        {"_test_run": run_id, "value": 1}, session=active_session
                    )
                    await second.insert_one(
                        {"_test_run": run_id, "value": 2}, session=active_session
                    )

                await session.with_transaction(commit_callback)
            assert await first.count_documents({"_test_run": run_id}) == 1
            assert await second.count_documents({"_test_run": run_id}) == 1

            async with client.start_session() as session:

                async def abort_callback(active_session):
                    await first.insert_one(
                        {"_test_run": run_id, "value": 3}, session=active_session
                    )
                    raise RuntimeError("force abort")

                with pytest.raises(RuntimeError):
                    await session.with_transaction(abort_callback)
            assert await first.count_documents({"_test_run": run_id}) == 1
        finally:
            await first.drop()
            await second.drop()
            await client.close()

    asyncio.run(exercise())


def test_application_indexes_are_created_in_the_test_database() -> None:
    if "test" not in MONGODB_TEST_DATABASE.lower():
        pytest.fail("Refusing to run: MONGODB_TEST_DATABASE must contain 'test'.")

    async def exercise() -> None:
        from backend.database import PING_LOG_TTL_SECONDS, _ensure_indexes

        client = AsyncMongoClient(
            MONGODB_TEST_URI,
            serverSelectionTimeoutMS=8000,
            connectTimeoutMS=8000,
            maxPoolSize=5,
        )
        database = client[MONGODB_TEST_DATABASE]
        try:
            await client.admin.command("ping")
            await _ensure_indexes(database)

            users = await database["users"].index_information()
            assert users["username_1"].get("unique") is True
            assert users["email_1"].get("unique") is True

            ping_logs = await database["ping_logs"].index_information()
            assert ping_logs["checked_at_1"].get("expireAfterSeconds") == PING_LOG_TTL_SECONDS

            incidents = await database["incidents"].index_information()
            partial = [
                specification
                for specification in incidents.values()
                if specification.get("partialFilterExpression") == {"status": "OPEN"}
            ]
            assert partial and partial[0].get("unique") is True

            notifications = await database["notifications"].index_information()
            assert any(
                specification.get("unique") is True
                and specification.get("key")
                == [("incident_id", 1), ("event", 1), ("channel", 1)]
                for specification in notifications.values()
            )
        finally:
            await client.close()

    asyncio.run(exercise())
