"""Delete only synthetic e2e_* users and their owned data from the test DB."""

from __future__ import annotations

import asyncio
from pathlib import Path

from pymongo.asynchronous.mongo_client import AsyncMongoClient

TEST_DATABASE = "pulseguard_integration_test"


def _uri() -> str:
    for line in (Path(__file__).resolve().parents[1] / "backend" / ".env").read_text(encoding="utf-8").splitlines():
        if line.startswith("MONGO_URI="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("MongoDB URI is not configured.")


async def main() -> None:
    client = AsyncMongoClient(_uri(), serverSelectionTimeoutMS=8000, connectTimeoutMS=8000)
    database = client[TEST_DATABASE]
    try:
        users = await database["users"].find({"username": {"$regex": "^e2e_"}}).to_list(length=None)
        user_ids = [user["_id"] for user in users]
        if not user_ids:
            print("No E2E users to clean up.")
            return
        monitors = await database["monitors"].find({"user_id": {"$in": user_ids}}).to_list(length=None)
        monitor_ids = [monitor["_id"] for monitor in monitors]
        await database["ping_logs"].delete_many({"monitor_id": {"$in": monitor_ids}})
        await database["notifications"].delete_many({"user_id": {"$in": user_ids}})
        await database["incidents"].delete_many({"user_id": {"$in": user_ids}})
        await database["monitors"].delete_many({"user_id": {"$in": user_ids}})
        await database["users"].delete_many({"_id": {"$in": user_ids}})
        print(f"Cleaned up {len(user_ids)} E2E user(s) and {len(monitor_ids)} monitor(s).")
    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())
