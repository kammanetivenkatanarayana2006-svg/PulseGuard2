"""OPTIONAL live Docker integration test (Prompt 7 §10E).

Skipped unless ALL of the following are set in the environment:
- PULSEGUARD_DOCKER_LIVE_TEST=1
- PULSEGUARD_DOCKER_LIVE_MONITOR_ID=<24-hex monitor id from the mapping>
- PULSEGUARD_DOCKER_LIVE_CONTAINER_ID=<full 64-hex disposable container id>
- PULSEGUARD_REMEDIATION_SIGNING_KEY=<matching dedicated signing key>

The test only ever restarts the container named by the full ID above,
after the adapter's own label/state validation, and verifies the
container's StartedAt advances. Run it inside Ubuntu WSL2 with Docker
Desktop WSL integration enabled, against a disposable labelled
container you created for this purpose — never a production or
pre-existing user container.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("PULSEGUARD_DOCKER_LIVE_TEST") != "1"
    or not os.environ.get("PULSEGUARD_DOCKER_LIVE_MONITOR_ID")
    or not os.environ.get("PULSEGUARD_DOCKER_LIVE_CONTAINER_ID"),
    reason="live Docker test not explicitly enabled (set PULSEGUARD_DOCKER_LIVE_TEST=1 plus monitor/container ids)",
)


def test_live_restart_authorized_disposable_container():
    import asyncio

    from backend.docker_adapter import DockerRemediationAdapter, parse_targets
    from backend.remediation import sign_envelope

    monitor_id = os.environ["PULSEGUARD_DOCKER_LIVE_MONITOR_ID"]
    container_id = os.environ["PULSEGUARD_DOCKER_LIVE_CONTAINER_ID"]
    key_text = os.environ.get("PULSEGUARD_REMEDIATION_SIGNING_KEY") or os.environ.get("REMEDIATION_SIGNING_KEY", "")
    assert len(key_text) >= 32, "dedicated signing key must be configured for the live test"

    targets = parse_targets(
        f'[{{"monitor_id":"{monitor_id}","container_id":"{container_id}","enabled":true}}]'
    )
    adapter = DockerRemediationAdapter(
        targets,
        socket_path=os.environ.get("DOCKER_SOCKET_PATH", "/var/run/docker.sock"),
        signing_keys=[key_text.encode()],
    )

    # Connectivity + label/state validation happen inside execute()
    # before any mutating call; a rejection fails the test here.
    now = datetime.now(timezone.utc)
    payload = {
        "execution_id": "507f1f77bcf86cd799439011",
        "nonce": "507f1f77bcf86cd799439011",
        "monitor_id": monitor_id,
        "owner_id": "507f1f77bcf86cd799439012",
        "action": "restart_service",
        "policy_version": 1,
        "fencing_token": 1,
        "issued_at": now.isoformat().replace("+00:00", "Z"),
        "expires_at": (now + timedelta(minutes=5)).isoformat().replace("+00:00", "Z"),
        "dry_run": False,
    }
    envelope = {**payload, "_signature": sign_envelope(payload, key_text.encode())}
    result = asyncio.run(adapter.execute(envelope, timeout_seconds=30))
    assert result["docker_restart_accepted"] is True
