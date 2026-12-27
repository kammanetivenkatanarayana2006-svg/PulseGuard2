"""Controlled operator CLI to bootstrap the first administrator.

This is deliberately *not* an HTTP endpoint. Promotion requires all of:

* the ``ADMIN_BOOTSTRAP_ENABLED=true`` environment variable set by the
  operator in their shell/deployment environment, and
* an explicit ``--email`` identifying an existing account, and
* ``--confirm`` repeating that exact email (deliberate operator action).

The command is idempotent: promoting an existing admin is a no-op. It
never creates accounts, never accepts a password, and never promotes a
suspended account. A sanitized ``admin_bootstrap`` audit record is
written on every actual promotion.

Usage (from the repository root, backend environment configured):

    ADMIN_BOOTSTRAP_ENABLED=true python -m backend.admin_bootstrap \
        --email owner@example.com --confirm owner@example.com
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from datetime import datetime, timezone
from pathlib import Path


def _load_local_env() -> None:
    """Load backend/.env if present (values already in the shell win)."""
    repo_root = Path(__file__).resolve().parents[1]
    env_path = repo_root / "backend" / ".env"
    if env_path.exists():
        try:
            from dotenv import load_dotenv

            load_dotenv(env_path)
        except Exception:
            pass


async def _promote(email: str) -> int:
    from pymongo import ReturnDocument

    from backend.admin import GUARD_COLLECTION, GUARD_ID
    from backend.database import (
        get_collection,
        initialize_database,
        run_in_transaction,
        shutdown_database,
    )

    normalized = email.strip().lower()
    await initialize_database()
    try:
        # Promotion runs in the same transaction shape as API privilege
        # changes: touch the shared guard document first so a racing
        # demotion/suspension conflicts, retries, and re-reads fresh
        # state. The role update and its audit record commit together;
        # if transactions are unavailable the command fails closed.
        async def _callback(session):
            await get_collection(GUARD_COLLECTION).find_one_and_update(
                {"_id": GUARD_ID},
                {"$inc": {"version": 1}, "$setOnInsert": {"created_at": datetime.now(timezone.utc)}},
                upsert=True,
                session=session,
                return_document=ReturnDocument.AFTER,
            )
            document = await get_collection("users").find_one(
                {"email": normalized}, session=session
            )
            if document is None:
                return ("missing", None)
            if document.get("account_status") == "suspended":
                return ("suspended", document)
            if document.get("role") == "admin":
                return ("already", document)
            now = datetime.now(timezone.utc)
            updated = await get_collection("users").find_one_and_update(
                {"_id": document["_id"]},
                {"$set": {"role": "admin", "updated_at": now}},
                session=session,
                return_document=ReturnDocument.AFTER,
            )
            if updated is None:
                return ("conflict", document)
            await get_collection("admin_audit_logs").insert_one(
                {
                    "event_type": "admin_bootstrap",
                    "actor_id": document["_id"],
                    "target_user_id": document["_id"],
                    "reason": "cli_bootstrap",
                    "request_id": None,
                    "created_at": now,
                },
                session=session,
            )
            return ("promoted", updated)

        outcome, document = await run_in_transaction(_callback)
        if outcome == "missing":
            print("No account exists for that email; register the account first.")
            return 2
        if outcome == "suspended":
            print("Refusing to promote a suspended account.")
            return 3
        if outcome == "already":
            print(f"Account {document.get('username')} is already an administrator (no change).")
            return 0
        if outcome == "conflict":
            print("Promotion did not apply; account may have changed concurrently.")
            return 4
        print(
            f"Promoted {document.get('username')} <{normalized}> "
            f"(id={document['_id']}) to administrator."
        )
        return 0
    finally:
        await shutdown_database()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pulseguard-admin-bootstrap",
        description="Promote an existing PulseGuard account to administrator (operator CLI only).",
    )
    parser.add_argument("--email", required=True, help="Email of the existing account to promote.")
    parser.add_argument(
        "--confirm",
        required=True,
        help="Repeat the exact --email value to confirm this deliberate action.",
    )
    args = parser.parse_args(argv)

    _load_local_env()
    if os.environ.get("ADMIN_BOOTSTRAP_ENABLED", "").strip().lower() != "true":
        print(
            "Refusing: set ADMIN_BOOTSTRAP_ENABLED=true in the operator "
            "environment to enable admin bootstrap."
        )
        return 2
    if args.confirm.strip().lower() != args.email.strip().lower():
        print("Refusing: --confirm must exactly match --email.")
        return 2
    try:
        return asyncio.run(_promote(args.email))
    except Exception:
        print("Bootstrap failed: database is unavailable or misconfigured.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
