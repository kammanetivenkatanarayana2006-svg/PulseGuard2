"""Central process-local rate limiting for public and sensitive endpoints.

The MVP runs a single backend process. This limiter is intentionally
in-memory and provides no cross-process or distributed guarantees. A shared
store would be required before claiming multi-instance enforcement.
"""

from __future__ import annotations

import asyncio
import ipaddress
import math
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import Callable, Deque, Iterable, Optional

from fastapi import Request


@dataclass(frozen=True)
class RateLimitRule:
    limit: int
    window_seconds: int


# Central policy: do not hardcode limits in route handlers.
AUTH_RATE_LIMIT = RateLimitRule(limit=10, window_seconds=60)
AGENT_INGEST_RATE_LIMIT = RateLimitRule(limit=120, window_seconds=60)
PUBLIC_STATUS_RATE_LIMIT = RateLimitRule(limit=60, window_seconds=60)
CHECK_NOW_RATE_LIMIT = RateLimitRule(limit=10, window_seconds=60)
AUTHENTICATED_API_RATE_LIMIT = RateLimitRule(limit=100, window_seconds=60)
# Prompt 6: policy changes and approvals are sensitive control actions.
REMEDIATION_RATE_LIMIT = RateLimitRule(limit=20, window_seconds=60)
# Administrator APIs: authenticated, low-volume, and safety-sensitive.
ADMIN_RATE_LIMIT = RateLimitRule(limit=60, window_seconds=60)
# Phase 2 account-aware budgets. These are keyed by a resolved account id
# or a hash of the normalized identifier (never stored plaintext), and are
# deliberately generous/decaying: they slow distributed guessing and mail
# cycling without creating a permanent lockout an attacker can weaponize.
# A successful authentication resets the login-failure budget.
ACCOUNT_LOGIN_FAILURE_LIMIT = RateLimitRule(limit=20, window_seconds=600)
OTP_SEND_ACCOUNT_LIMIT = RateLimitRule(limit=10, window_seconds=3600)
# Readiness performs a bounded database ping; keep probes useful but finite.
PROBE_RATE_LIMIT = RateLimitRule(limit=120, window_seconds=60)

_CLEANUP_LIMIT = 1000


class RateLimitExceeded(Exception):
    def __init__(self, retry_after: int) -> None:
        super().__init__("Rate limit exceeded.")
        self.retry_after = max(1, retry_after)


@dataclass
class _Bucket:
    events: Deque[float]
    last_seen: float
    window_seconds: int


class RateLimiter:
    """Sliding-window limiter with bounded stale-key cleanup.

    Buckets are kept in access order. A bounded prefix of the oldest keys is
    swept on each check once it is older than the largest configured window,
    so expired identities are reclaimed without a full-dictionary scan.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._buckets: "OrderedDict[str, _Bucket]" = OrderedDict()
        self._lock = asyncio.Lock()
        self._max_window_seconds = 0

    @property
    def tracked_keys(self) -> int:
        return len(self._buckets)

    def _bucket_for(self, key: str, rule: RateLimitRule, now: float) -> _Bucket:
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = _Bucket(events=deque(), last_seen=now, window_seconds=rule.window_seconds)
            self._buckets[key] = bucket
        else:
            bucket.last_seen = now
            bucket.window_seconds = max(bucket.window_seconds, rule.window_seconds)
            self._buckets.move_to_end(key)
        cutoff = now - rule.window_seconds
        while bucket.events and bucket.events[0] <= cutoff:
            bucket.events.popleft()
        return bucket

    def _retry_after(self, bucket: _Bucket, rule: RateLimitRule, now: float) -> int:
        return max(1, math.ceil(bucket.events[0] + rule.window_seconds - now))

    async def check(self, key: str, rule: RateLimitRule) -> None:
        async with self._lock:
            now = self._clock()
            self._max_window_seconds = max(self._max_window_seconds, rule.window_seconds)
            bucket = self._bucket_for(key, rule, now)
            self._purge_stale(now)
            if len(bucket.events) >= rule.limit:
                raise RateLimitExceeded(self._retry_after(bucket, rule, now))
            bucket.events.append(now)

    async def is_exceeded(self, key: str, rule: RateLimitRule) -> bool:
        """Peek without consuming budget (account-aware pre-checks)."""
        async with self._lock:
            now = self._clock()
            self._max_window_seconds = max(self._max_window_seconds, rule.window_seconds)
            bucket = self._bucket_for(key, rule, now)
            self._purge_stale(now)
            return len(bucket.events) >= rule.limit

    async def retry_after(self, key: str, rule: RateLimitRule) -> int:
        async with self._lock:
            now = self._clock()
            bucket = self._buckets.get(key)
            if bucket is None:
                return 1
            cutoff = now - rule.window_seconds
            while bucket.events and bucket.events[0] <= cutoff:
                bucket.events.popleft()
            if not bucket.events:
                return 1
            return self._retry_after(bucket, rule, now)

    async def record(self, key: str, rule: RateLimitRule) -> bool:
        """Record one event if under the limit; False when already full."""
        async with self._lock:
            now = self._clock()
            self._max_window_seconds = max(self._max_window_seconds, rule.window_seconds)
            bucket = self._bucket_for(key, rule, now)
            self._purge_stale(now)
            if len(bucket.events) >= rule.limit:
                return False
            bucket.events.append(now)
            return True

    async def reset(self, key: str) -> None:
        """Clear a budget (e.g. after a successful authentication)."""
        async with self._lock:
            self._buckets.pop(key, None)

    def _purge_stale(self, now: float) -> None:
        removed = 0
        while self._buckets and removed < _CLEANUP_LIMIT:
            key, bucket = next(iter(self._buckets.items()))
            if now - bucket.last_seen < self._max_window_seconds:
                return
            del self._buckets[key]
            removed += 1


def rule_for_path(path: str) -> Optional[tuple[str, RateLimitRule]]:
    """Return the central (scope, rule) for a request path."""

    if path in {
        "/api/auth/register",
        "/api/auth/register-admin",
        "/api/auth/login",
        "/api/auth/send-otp",
        "/api/auth/verify-otp",
        "/api/auth/forgot-password",
        "/api/auth/reset-password",
        # Account-management credentials endpoints (Prompt 17): same
        # strict auth bucket as login/OTP attempts.
        "/api/me/change-password",
        "/api/me/delete",
        "/api/me/email-change/start",
        "/api/me/email-change/verify",
    }:
        return "auth", AUTH_RATE_LIMIT
    if path == "/readyz":
        return "probe", PROBE_RATE_LIMIT
    if path == "/api/agent/ingest":
        return "agent_ingest", AGENT_INGEST_RATE_LIMIT
    if path.startswith("/status/"):
        return "public_status", PUBLIC_STATUS_RATE_LIMIT
    if path.endswith("/check-now"):
        return "check_now", CHECK_NOW_RATE_LIMIT
    if "remediation" in path:
        return "remediation", REMEDIATION_RATE_LIMIT
    if path == "/api/admin" or path.startswith("/api/admin/"):
        return "admin", ADMIN_RATE_LIMIT
    if path.startswith("/api/"):
        return "api", AUTHENTICATED_API_RATE_LIMIT
    return None


def parse_trusted_proxy_cidrs(raw: str) -> list[ipaddress._BaseNetwork]:
    """Parse an explicit trusted-proxy allowlist.

    Catch-all networks (``0.0.0.0/0``, ``::/0``) are rejected: trusting every
    immediate peer would let any direct client choose its rate-limit identity
    through ``X-Forwarded-For``.

    Raises:
        ValueError: If any entry is not a valid IP or CIDR, or is catch-all.
            The message does not echo the supplied value.
    """

    networks: list[ipaddress._BaseNetwork] = []
    if not isinstance(raw, str) or not raw.strip():
        return networks
    for part in raw.split(","):
        candidate = part.strip()
        if not candidate:
            raise ValueError("Trusted proxy configuration contains an empty entry")
        try:
            network = ipaddress.ip_network(candidate, strict=False)
        except ValueError:
            raise ValueError("Trusted proxy configuration is invalid") from None
        if network.prefixlen == 0:
            raise ValueError("Trusted proxy configuration must not be catch-all")
        networks.append(network)
    return networks


def client_identity(
    request: Request,
    *,
    trusted_proxy_cidrs: Iterable[ipaddress._BaseNetwork] = (),
) -> str:
    """Resolve a client key without trusting spoofable proxy headers.

    ``X-Forwarded-For`` is consumed only when the immediate peer is inside the
    explicit trusted-proxy allowlist. Malformed forwarded values are ignored.
    """

    peer = request.client.host if request.client is not None else "unknown"
    try:
        peer_address = ipaddress.ip_address(peer)
    except ValueError:
        return peer

    networks = list(trusted_proxy_cidrs)
    if not any(peer_address in network for network in networks):
        return peer

    forwarded = request.headers.get("x-forwarded-for")
    if not forwarded:
        return peer

    addresses: list[ipaddress._BaseAddress] = []
    for part in forwarded.split(","):
        candidate = part.strip()
        if not candidate:
            return peer
        try:
            addresses.append(ipaddress.ip_address(candidate))
        except ValueError:
            return peer

    chain = [*addresses, peer_address]
    for address in reversed(chain):
        if any(address in network for network in networks):
            continue
        return str(address)
    # Every hop, including the forwarded addresses, is a trusted proxy.
    # The immediate peer is the only identity that cannot be spoofed.
    return peer


__all__ = [
    "ACCOUNT_LOGIN_FAILURE_LIMIT",
    "ADMIN_RATE_LIMIT",
    "AGENT_INGEST_RATE_LIMIT",
    "AUTHENTICATED_API_RATE_LIMIT",
    "AUTH_RATE_LIMIT",
    "CHECK_NOW_RATE_LIMIT",
    "OTP_SEND_ACCOUNT_LIMIT",
    "PROBE_RATE_LIMIT",
    "PUBLIC_STATUS_RATE_LIMIT",
    "REMEDIATION_RATE_LIMIT",
    "RateLimitExceeded",
    "RateLimitRule",
    "RateLimiter",
    "client_identity",
    "parse_trusted_proxy_cidrs",
    "rule_for_path",
]
