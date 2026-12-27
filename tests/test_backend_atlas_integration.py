"""Real FastAPI + MongoDB Atlas integration test.

Requires MONGODB_TEST_URI and MONGODB_TEST_DATABASE (name must contain
"test"). The test runs the real application lifecycle against a dedicated
test database and cleans up only its own synthetic records.
"""

from __future__ import annotations

import asyncio
import base64
import os
import uuid

import httpx
import pytest
from bson import ObjectId

import backend.database as database_module
from backend.config import Settings
from backend.main import create_app

MONGODB_TEST_URI = os.environ.get("MONGODB_TEST_URI", "")
MONGODB_TEST_DATABASE = os.environ.get("MONGODB_TEST_DATABASE", "")

pytestmark = pytest.mark.skipif(
    not MONGODB_TEST_URI or not MONGODB_TEST_DATABASE,
    reason="MONGODB_TEST_URI and MONGODB_TEST_DATABASE are required for Atlas integration",
)


def test_real_backend_lifecycle_against_atlas() -> None:
    if "test" not in MONGODB_TEST_DATABASE.lower():
        pytest.fail("Refusing to run: MONGODB_TEST_DATABASE must contain 'test'.")

    settings = Settings(
        app_env="test",
        mongodb_uri=MONGODB_TEST_URI,
        mongodb_database=MONGODB_TEST_DATABASE,
        jwt_secret="backend-atlas-integration-jwt-secret-32",
        secret_encryption_keys=base64.b64encode(b"i" * 32).decode("ascii"),
    )
    app = create_app(settings=settings)

    suffix = uuid.uuid4().hex[:10]
    username = f"qa_{suffix}"
    email = f"{username}@example.com"
    password = "password123"

    async def exercise() -> None:
        user_id = None
        monitor_ids: list[ObjectId] = []
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as client:
                try:
                    registered = await client.post(
                        "/api/auth/register",
                        json={"username": username, "email": email, "password": password},
                    )
                    assert registered.status_code == 201, registered.text
                    user_document = await database_module.get_collection(
                        "users"
                    ).find_one({"username": username})
                    user_id = user_document["_id"]

                    login = await client.post(
                        "/api/auth/login",
                        json={"identifier": username, "password": password},
                    )
                    assert login.status_code == 200, login.text
                    headers = {
                        "Authorization": f"Bearer {login.json()['access_token']}"
                    }

                    me = await client.get("/api/me", headers=headers)
                    assert me.status_code == 200
                    assert me.json()["username"] == username

                    created = await client.post(
                        "/api/monitors",
                        headers=headers,
                        json={
                            "name": "Atlas QA Monitor",
                            "url": "https://example.com/",
                            "alert_email": email,
                            "interval_minutes": 5,
                        },
                    )
                    assert created.status_code == 201, created.text
                    monitor_id = ObjectId(created.json()["id"])
                    monitor_ids.append(monitor_id)

                    listed = await client.get("/api/monitors", headers=headers)
                    assert listed.status_code == 200
                    assert any(item["id"] == str(monitor_id) for item in listed.json())

                    updated = await client.put(
                        f"/api/monitors/{monitor_id}",
                        headers=headers,
                        json={"name": "Atlas QA Monitor Updated"},
                    )
                    assert updated.status_code == 200
                    assert updated.json()["name"] == "Atlas QA Monitor Updated"

                    assert (
                        await client.post(
                            f"/api/monitors/{monitor_id}/pause", headers=headers
                        )
                    ).status_code == 200
                    assert (
                        await client.post(
                            f"/api/monitors/{monitor_id}/resume", headers=headers
                        )
                    ).status_code == 200

                    checks = await client.get(
                        f"/api/monitors/{monitor_id}/checks", headers=headers
                    )
                    assert checks.status_code == 200
                    assert checks.json()["items"] == []
                    analytics = await client.get(
                        f"/api/monitors/{monitor_id}/analytics", headers=headers
                    )
                    assert analytics.status_code == 200
                    assert analytics.json()["total_checks"] == 0
                    assert analytics.json()["uptime_percentage"] is None

                    dashboard = await client.get("/api/me/dashboard", headers=headers)
                    assert dashboard.status_code == 200
                    assert dashboard.json()["total_monitors"] >= 1
                    assert len(dashboard.json()["latency_chart"]) == 24

                    settings_response = await client.put(
                        "/api/me/notification-settings",
                        headers=headers,
                        json={
                            "telegram": {
                                "bot_token": "1234567890",
                                "chat_id": "qa-chat",
                            }
                        },
                    )
                    assert settings_response.status_code == 200, settings_response.text
                    assert settings_response.json()["telegram"]["configured"] is True
                    assert "1234567890" not in settings_response.text
                    assert (
                        await client.get("/api/me/notification-settings", headers=headers)
                    ).status_code == 200

                    await database_module.get_collection("users").update_one(
                        {"_id": user_id}, {"$set": {"status_page_public": True}}
                    )
                    await database_module.get_collection("monitors").update_one(
                        {"_id": monitor_id}, {"$set": {"status_visible": True}}
                    )
                    public = await client.get(f"/status/{username}")
                    assert public.status_code == 200
                    assert len(public.json()["monitors"]) == 1
                    assert email not in public.text

                    await database_module.get_collection("users").update_one(
                        {"_id": user_id}, {"$set": {"status_page_public": False}}
                    )
                    assert (await client.get(f"/status/{username}")).json()["monitors"] == []

                    deleted = await client.delete(
                        f"/api/monitors/{monitor_id}", headers=headers
                    )
                    assert deleted.status_code == 204
                    monitor_ids.clear()
                finally:
                    if user_id is not None:
                        for monitor_id in monitor_ids:
                            await database_module.get_collection("ping_logs").delete_many(
                                {"monitor_id": monitor_id}
                            )
                        await database_module.get_collection("monitors").delete_many(
                            {"user_id": user_id}
                        )
                        await database_module.get_collection("incidents").delete_many(
                            {"user_id": user_id}
                        )
                        await database_module.get_collection("notifications").delete_many(
                            {"user_id": user_id}
                        )
                        await database_module.get_collection("users").delete_one(
                            {"_id": user_id}
                        )

    asyncio.run(exercise())
