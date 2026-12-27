"""Standalone PulseGuard host agent (telemetry only).

Collects CPU/RAM/disk/network metrics with psutil every 30 seconds
(default) and POSTs them to ``POST /api/agent/ingest`` with the
``X-Agent-Key`` header. Uses only the standard library for transport
(urllib) so the agent stays lightweight on monitored hosts.

Configuration (environment):
    PULSEGUARD_AGENT_ENDPOINT  e.g. https://pulseguard.example.com/api/agent/ingest
    PULSEGUARD_AGENT_KEY       per-monitor key from the PulseGuard API
    PULSEGUARD_AGENT_INTERVAL  seconds between sends (default 30, min 5)
    PULSEGUARD_AGENT_DISK      disk path to measure (default "/")

The agent never prints the API key, never executes remote commands,
retries transient failures with capped backoff, and keeps running
through temporary backend outages. Plain HTTP is refused for
non-local endpoints so keys are never sent in cleartext remotely.

Usage:
    python -m agent.pulse_agent            # continuous
    python -m agent.pulse_agent --once     # one sample, then exit
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

try:
    import psutil
except ImportError:  # pragma: no cover - exercised only on bare hosts
    psutil = None  # type: ignore[assignment]

DEFAULT_INTERVAL_SECONDS = 30
MIN_INTERVAL_SECONDS = 5
MAX_BACKOFF_SECONDS = 300
REQUEST_TIMEOUT_SECONDS = 10


def collect_metrics(disk_path: str = "/") -> dict[str, Any]:
    """Collect one telemetry sample. Requires psutil."""
    if psutil is None:
        raise RuntimeError("psutil is not installed; run: pip install -r agent/requirements.txt")
    cpu = float(psutil.cpu_percent(interval=0.1))
    ram = float(psutil.virtual_memory().percent)
    disk = float(psutil.disk_usage(disk_path).percent)
    try:
        net_connections = len(psutil.net_connections(kind="inet"))
    except (PermissionError, OSError):
        net_connections = 0
    return {
        "cpu_percent": cpu,
        "ram_percent": ram,
        "disk_percent": disk,
        "net_connections": int(net_connections),
        "recorded_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }


def validate_endpoint(endpoint: str) -> str:
    parsed = urlsplit(endpoint)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("PULSEGUARD_AGENT_ENDPOINT must be an http(s) URL")
    hostname = (parsed.hostname or "").lower()
    if parsed.scheme == "http" and hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("refusing to send agent key over plain HTTP to a non-local endpoint")
    return endpoint


def send_metrics(
    endpoint: str,
    api_key: str,
    payload: dict[str, Any],
    *,
    timeout: float = REQUEST_TIMEOUT_SECONDS,
    opener: Optional[Callable[..., Any]] = None,
) -> int:
    """POST one sample; returns HTTP status. Key is never logged."""
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        endpoint,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-Agent-Key": api_key,
            "User-Agent": "PulseGuard-Agent/1.0",
        },
    )
    open_fn = opener or urllib.request.urlopen
    with open_fn(request, timeout=timeout) as response:
        return int(response.status)


def run(endpoint: str, api_key: str, interval: float, disk_path: str, *, once: bool = False) -> int:
    validate_endpoint(endpoint)
    if not api_key:
        raise ValueError("PULSEGUARD_AGENT_KEY is required")
    failures = 0
    while True:
        try:
            payload = collect_metrics(disk_path)
            status = send_metrics(endpoint, api_key, payload)
            failures = 0
            print(f"pulse-agent: sent sample (HTTP {status})", flush=True)
        except urllib.error.HTTPError as exc:
            failures += 1
            print(f"pulse-agent: backend rejected sample (HTTP {exc.code})", flush=True)
            if exc.code in {401, 403}:
                # A rejected key will not fix itself.
                print("pulse-agent: agent key rejected; exiting", flush=True)
                return 2
        except Exception as exc:  # transient network / collection errors
            failures += 1
            print(f"pulse-agent: temporary failure ({type(exc).__name__}); retrying", flush=True)
        if once:
            return 0
        backoff = min(MAX_BACKOFF_SECONDS, interval * (2 ** min(failures, 4))) if failures else interval
        time.sleep(backoff)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="PulseGuard telemetry agent")
    parser.add_argument("--once", action="store_true", help="send one sample and exit")
    parser.add_argument("--interval", type=float, default=None, help="seconds between sends")
    args = parser.parse_args(argv)
    endpoint = os.environ.get("PULSEGUARD_AGENT_ENDPOINT", "")
    api_key = os.environ.get("PULSEGUARD_AGENT_KEY", "")
    interval_raw = args.interval
    if interval_raw is None:
        try:
            interval_raw = float(os.environ.get("PULSEGUARD_AGENT_INTERVAL", DEFAULT_INTERVAL_SECONDS))
        except ValueError:
            interval_raw = DEFAULT_INTERVAL_SECONDS
    interval = max(MIN_INTERVAL_SECONDS, float(interval_raw))
    disk_path = os.environ.get("PULSEGUARD_AGENT_DISK", "/")
    try:
        return run(endpoint, api_key, interval, disk_path, once=args.once)
    except ValueError as exc:
        print(f"pulse-agent: configuration error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
