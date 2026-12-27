"""Live concurrency tests for the last-active-administrator invariant.

These run ONLY against a disposable replica-set MongoDB + backend
(the transaction/guard mechanism needs real MongoDB semantics):

    PULSEGUARD_ADMIN_LIVE_TEST=1
    PULSEGUARD_ADMIN_LIVE_BASE=http://127.0.0.1:8001
    PULSEGUARD_ADMIN_LIVE_URI=mongodb://127.0.0.1:27017/?replicaSet=rs0
    PULSEGUARD_ADMIN_LIVE_DB=pulseguard_admin_conc_test   (must contain "test")

Without those variables every test skips. Two administrators race
privilege-changing operations at the same instant; exactly one may
succeed and at least one active administrator must always remain.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("PULSEGUARD_ADMIN_LIVE_TEST") != "1",
    reason="live admin concurrency test (set PULSEGUARD_ADMIN_LIVE_TEST=1)",
)

BASE = os.environ.get("PULSEGUARD_ADMIN_LIVE_BASE", "http://127.0.0.1:8001")
URI = os.environ.get("PULSEGUARD_ADMIN_LIVE_URI", "")
DB_NAME = os.environ.get("PULSEGUARD_ADMIN_LIVE_DB", "pulseguard_admin_conc_test")
REPO_ROOT = Path(__file__).resolve().parents[1]


def _unique(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def _post_retry(client, path, json_body):
    """POST with Retry-After-aware retries (auth bucket is 10/min/IP)."""
    import time

    for _ in range(8):
        r = client.post(path, json=json_body)
        if r.status_code != 429:
            return r
        wait = int(r.headers.get("retry-after", "2") or 2)
        time.sleep(min(max(wait, 1), 65))
    return r


def _register_login(username: str) -> dict:
    password = "Live-Concurrency-2026!Aa"
    email = f"{username}@example.com"
    with httpx.Client(base_url=BASE, timeout=30) as client:
        r = _post_retry(
            client,
            "/api/auth/register",
            {"username": username, "email": email, "password": password},
        )
        assert r.status_code == 201, r.text
        r = _post_retry(
            client,
            "/api/auth/login",
            {"identifier": username, "password": password},
        )
        assert r.status_code == 200, r.text
        return {"username": username, "email": email, "password": password, "token": r.json()["access_token"]}


def _bootstrap(email: str) -> None:
    env = {
        **os.environ,
        "ADMIN_BOOTSTRAP_ENABLED": "true",
        "MONGODB_URI": URI,
        "MONGODB_DATABASE": DB_NAME,
    }
    result = subprocess.run(
        [sys.executable, "-m", "backend.admin_bootstrap", "--email", email, "--confirm", email],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _headers(user: dict) -> dict:
    return {"Authorization": f"Bearer {user['token']}"}


def _me_id(user: dict) -> str:
    with httpx.Client(base_url=BASE, timeout=30) as client:
        r = client.get("/api/me", headers=_headers(user))
        assert r.status_code == 200, r.text
        return r.json()["id"]


def _active_admin_count() -> int:
    from pymongo import MongoClient

    client = MongoClient(URI)
    return client[DB_NAME]["users"].count_documents(
        {"role": "admin", "$or": [{"account_status": "active"}, {"account_status": None}]}
    )


def _roles(user_ids: list[str]) -> dict[str, str]:
    from pymongo import MongoClient
    from bson import ObjectId

    client = MongoClient(URI)
    out = {}
    for doc in client[DB_NAME]["users"].find({"_id": {"$in": [ObjectId(i) for i in user_ids]}}):
        out[str(doc["_id"])] = doc.get("role")
    return out


def _make_admin_pair() -> tuple[dict, dict, str, str]:
    """Bootstrap admin A via CLI, promote B via API. Returns users + ids."""
    a = _register_login(_unique("conca"))
    _bootstrap(a["email"])
    a_id = _me_id(a)
    b = _register_login(_unique("concb"))
    b_id = _me_id(b)
    with httpx.Client(base_url=BASE, timeout=30) as client:
        r = client.put(
            f"/api/admin/users/{b_id}/role",
            json={"role": "admin", "reason": "concurrency fixture"},
            headers=_headers(a),
        )
        assert r.status_code == 200, r.text
        # B's pre-promotion token is dead (tv bump); log B in fresh.
        r = _post_retry(
            client,
            "/api/auth/login",
            {"identifier": b["username"], "password": b["password"]},
        )
        assert r.status_code == 200, r.text
        b["token"] = r.json()["access_token"]
    assert _active_admin_count() >= 2
    # Isolate the pair: demote any other active admins left over from
    # earlier tests in the same disposable database, so the race
    # below involves exactly two administrators.
    from bson import ObjectId as _OID
    from pymongo import MongoClient as _MC

    others = [
        str(d["_id"])
        for d in _MC(URI)[DB_NAME]["users"].find(
            {
                "role": "admin",
                "_id": {"$nin": [_OID(a_id), _OID(b_id)]},
                "$or": [{"account_status": "active"}, {"account_status": None}],
            }
        )
    ]
    with httpx.Client(base_url=BASE, timeout=30) as client:
        for other_id in others:
            r = client.put(
                f"/api/admin/users/{other_id}/role",
                json={"role": "user", "reason": "concurrency fixture isolation"},
                headers=_headers(a),
            )
            assert r.status_code == 200, r.text
    assert _active_admin_count() == 2
    return a, b, a_id, b_id


def _race(fn_a, fn_b):
    barrier = threading.Barrier(2)

    def wrap(fn):
        barrier.wait(timeout=10)
        return fn()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(wrap, fn_a), pool.submit(wrap, fn_b)]
        return [f.result(timeout=60).status_code for f in futures]


def test_concurrent_mutual_demotion_keeps_one_admin():
    a, b, a_id, b_id = _make_admin_pair()

    def demote(actor, target_id):
        with httpx.Client(base_url=BASE, timeout=30) as client:
            return client.put(
                f"/api/admin/users/{target_id}/role",
                json={"role": "user", "reason": "race"},
                headers=_headers(actor),
            )

    codes = _race(lambda: demote(a, b_id), lambda: demote(b, a_id))
    # Exactly one demotion may win; the loser is refused (409 last-admin
    # or 401 because the winner bumped the loser's token_version).
    assert codes.count(200) == 1, codes
    assert all(c in (200, 401, 403, 409) for c in codes)
    roles = _roles([a_id, b_id])
    assert list(roles.values()).count("admin") == 1, roles
    assert _active_admin_count() == 1


def test_concurrent_mutual_suspension_keeps_one_admin():
    a, b, a_id, b_id = _make_admin_pair()

    def suspend(actor, target_id):
        with httpx.Client(base_url=BASE, timeout=30) as client:
            return client.post(
                f"/api/admin/users/{target_id}/suspend",
                json={"reason": "race"},
                headers=_headers(actor),
            )

    codes = _race(lambda: suspend(a, b_id), lambda: suspend(b, a_id))
    assert codes.count(200) == 1, codes
    assert _active_admin_count() >= 1
    from pymongo import MongoClient
    from bson import ObjectId

    client = MongoClient(URI)
    statuses = {
        str(d["_id"]): d.get("account_status", "active")
        for d in client[DB_NAME]["users"].find(
            {"_id": {"$in": [ObjectId(a_id), ObjectId(b_id)]}}
        )
    }
    assert list(statuses.values()).count("suspended") == 1, statuses
    # Pair was isolated, so exactly one active administrator remains.
    assert _active_admin_count() == 1


def test_concurrent_demote_vs_suspend_keeps_one_admin():
    a, b, a_id, b_id = _make_admin_pair()

    def demote():
        with httpx.Client(base_url=BASE, timeout=30) as client:
            return client.put(
                f"/api/admin/users/{b_id}/role",
                json={"role": "user", "reason": "race"},
                headers=_headers(a),
            )

    def suspend():
        with httpx.Client(base_url=BASE, timeout=30) as client:
            return client.post(
                f"/api/admin/users/{a_id}/suspend",
                json={"reason": "race"},
                headers=_headers(b),
            )

    codes = _race(demote, suspend)
    # At most one of the two competing removals may succeed before the
    # invariant trips; an active administrator must remain regardless.
    assert codes.count(200) == 1, codes
    assert _active_admin_count() == 1


def test_bootstrap_racing_demotion_never_breaks_invariant():
    a, b, a_id, b_id = _make_admin_pair()
    c = _register_login(_unique("concc"))

    def demote_b():
        with httpx.Client(base_url=BASE, timeout=30) as client:
            return client.put(
                f"/api/admin/users/{b_id}/role",
                json={"role": "user", "reason": "race"},
                headers=_headers(a),
            )

    barrier = threading.Barrier(2)

    def bootstrap_c():
        barrier.wait(timeout=10)
        _bootstrap(c["email"])

    def demote_wrapped():
        barrier.wait(timeout=10)
        return demote_b()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(bootstrap_c)
        f2 = pool.submit(demote_wrapped)
        f1.result(timeout=120)
        demote_code = f2.result(timeout=60).status_code

    # Bootstrap only ever adds an administrator; the demotion of B is
    # safe because A (and shortly C) remain. Invariant holds either way.
    assert demote_code in (200, 401, 403, 409)
    assert _active_admin_count() >= 1
    from pymongo import MongoClient

    doc = MongoClient(URI)[DB_NAME]["users"].find_one({"email": c["email"]})
    assert doc["role"] == "admin"
