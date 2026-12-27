"""Deliberate one-shot live SMTP delivery test (operator CLI only).

This is NOT an HTTP endpoint and never runs during the ordinary test
suite. Sending a real email requires BOTH:

* ``PULSEGUARD_SMTP_LIVE_TEST=1`` in the operator environment, and
* ``PULSEGUARD_SMTP_TEST_RECIPIENT`` explicitly set to an approved
  inbox controlled by the project owner.

Without both it prints BLOCKED and sends nothing. With both it sends
exactly one harmless connectivity email (no codes or credentials)
through the configured system SMTP mailer and prints only safe
metadata: host, port, TLS mode, timestamp, recipient *domain*, SMTP
acceptance, and a sanitized error category. The full recipient
address and all credentials are never printed.

Usage (repository root):

    $env:PULSEGUARD_SMTP_LIVE_TEST = "1"
    $env:PULSEGUARD_SMTP_TEST_RECIPIENT = "owner@example.com"  # your own inbox
    python -m backend.smtp_live_test

SMTP acceptance means the server accepted the message; it is not by
itself proof of inbox arrival (check the inbox/spam folder).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import secrets
import sys
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Mapping, Optional

OPT_IN_ENV = "PULSEGUARD_SMTP_LIVE_TEST"
RECIPIENT_ENV = "PULSEGUARD_SMTP_TEST_RECIPIENT"


def _load_local_env() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    env_path = repo_root / "backend" / ".env"
    if env_path.exists():
        try:
            from dotenv import load_dotenv

            load_dotenv(env_path)
        except Exception:
            pass


def validate_opt_in(env: Mapping[str, str]) -> list[str]:
    """Return blocking reasons; empty means a live test may proceed."""
    blockers: list[str] = []
    if env.get(OPT_IN_ENV, "").strip() != "1":
        blockers.append(f"{OPT_IN_ENV} is not '1'")
    recipient = env.get(RECIPIENT_ENV, "").strip()
    if not recipient or "@" not in recipient or recipient.count("@") != 1:
        blockers.append(f"{RECIPIENT_ENV} is missing or malformed")
    return blockers


def tls_mode_for_port(port: int) -> str:
    return "implicit-tls" if port == 465 else "starttls"


async def run_once(settings: Any, recipient: str, mailer: Any = None) -> dict[str, Any]:
    """Send exactly one harmless test email; return safe metadata only."""
    from backend.mailer import MailDeliveryError, SmtpSystemMailer

    active = mailer if mailer is not None else SmtpSystemMailer(settings)
    host = str(getattr(settings, "system_smtp_host", "") or "")
    port = int(getattr(settings, "system_smtp_port", 587) or 587)
    run_id = secrets.token_hex(6)
    message = EmailMessage()
    message["Subject"] = f"PulseGuard SMTP test [{run_id}]"
    sender = getattr(active, "sender", None) or getattr(settings, "system_smtp_from", "")
    if sender:
        message["From"] = str(sender)
    message["To"] = recipient
    message.set_content(
        "This is a one-time PulseGuard SMTP connectivity test sent by the "
        f"project operator (run id {run_id}). It contains no codes, links, "
        "or credentials. If you did not expect it, you can ignore it.\n"
    )
    metadata: dict[str, Any] = {
        "host": host,
        "port": port,
        "tls_mode": tls_mode_for_port(port),
        "recipient_domain": recipient.rsplit("@", 1)[-1].lower(),
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "run_id": run_id,
    }
    try:
        await active.send_message(message)
    except MailDeliveryError as exc:
        metadata["accepted"] = False
        metadata["error_category"] = exc.code
        return metadata
    except Exception:
        metadata["accepted"] = False
        metadata["error_category"] = "unexpected_error"
        return metadata
    metadata["accepted"] = True
    metadata["error_category"] = None
    return metadata


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pulseguard-smtp-live-test",
        description="Send one harmless live SMTP test email (explicit opt-in required).",
    )
    parser.parse_args(argv)
    _load_local_env()
    blockers = validate_opt_in(os.environ)
    if blockers:
        print("BLOCKED — live SMTP test not run:")
        for blocker in blockers:
            print(f"  - {blocker}")
        print("Set both env vars in your operator shell to enable a single test email.")
        return 2

    from backend.config import load_settings

    try:
        settings = load_settings()
    except Exception:
        print("BLOCKED — application settings are invalid or incomplete.")
        return 2

    recipient = os.environ[RECIPIENT_ENV].strip()
    try:
        metadata = asyncio.run(run_once(settings, recipient))
    except Exception as exc:
        # Configuration-level failure (e.g. incomplete SMTP settings):
        # report only the safe category, never values.
        from backend.mailer import MailDeliveryError

        category = exc.code if isinstance(exc, MailDeliveryError) else "configuration_error"
        print(f"SMTP test could not start (error_category={category}). No email was sent.")
        return 1

    print("SMTP live test result:")
    for key in ("host", "port", "tls_mode", "recipient_domain", "checked_at", "run_id"):
        print(f"  {key}: {metadata[key]}")
    if metadata["accepted"]:
        print("  accepted: true (server acceptance only — check the inbox/spam folder to confirm arrival)")
        return 0
    print(f"  accepted: false (error_category={metadata['error_category']})")
    return 1


if __name__ == "__main__":
    sys.exit(main())
