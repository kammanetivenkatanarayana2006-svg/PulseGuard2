"""HTTPS certificate and security-header auditing primitives.

Safety invariants (must not be weakened):

- Destinations are resolved **only** through
  ``url_validation.resolve_validated_ip_addresses`` (all-public-IP,
  SSRF-safe) and the TCP/TLS connection is opened to the *pinned IP*,
  never to a re-resolved hostname.
- TLS uses a verifying context (``ssl.create_default_context``) with
  the original hostname as ``server_hostname`` so SNI and certificate
  hostname verification remain correct for the pinned connection.
- Only ``https`` URLs are auditable; header inspection is a pure
  function over an already-received response header mapping.

Prompt 2 integration dependency: capturing response headers and the
peer certificate *inside* the streaming monitor checker
(``monitoring.execute_monitor_check``) requires a deliberate design
change to that hot path (headers are currently discarded and the body
is not read). This module therefore provides isolated, testable
primitives plus a standalone certificate probe; wiring per-check
header capture into the scheduler is Prompt 2 work.
"""

from __future__ import annotations

import asyncio
import ssl
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Mapping, Optional

from backend.url_validation import resolve_validated_ip_addresses

STATUS_OK = "ok"
STATUS_EXPIRED = "expired"
STATUS_INVALID_CERTIFICATE = "invalid_certificate"
STATUS_TRANSPORT_FAILURE = "transport_failure"
STATUS_UNSUPPORTED_SCHEME = "unsupported_scheme"
STATUS_UNSAFE_DESTINATION = "unsafe_destination"

Resolver = Callable[[str, int], Awaitable[Any]]

# Documented grading rubric (100 points, capped by certificate state):
#   certificate: valid & >=30d -> 50 | valid >=7d -> 35 | valid <7d -> 20
#                expired/invalid/unavailable -> 0 and grade forced to D
#   HSTS present        -> 20
#   CSP present         -> 20
#   X-Frame-Options present OR CSP frame-ancestors -> 10
#   >=95 A+ | >=85 A | >=70 B | >=55 C | otherwise D
RUBRIC_POINTS_CERTIFICATE_HEALTHY = 50
RUBRIC_POINTS_CERTIFICATE_SOON = 35
RUBRIC_POINTS_CERTIFICATE_CRITICAL = 20
RUBRIC_POINTS_HSTS = 20
RUBRIC_POINTS_CSP = 20
RUBRIC_POINTS_FRAME_PROTECTION = 10


def _utc(value: Any) -> Optional[datetime]:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def parse_certificate_not_after(cert: Mapping[str, Any]) -> Optional[datetime]:
    """Parse ``notAfter`` from an ``ssl.getpeercert()``-shaped mapping."""
    raw = cert.get("notAfter") if isinstance(cert, Mapping) else None
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        # Format e.g. "Dec 31 23:59:59 2030 GMT" (asctime-style).
        normalized = " ".join(raw.split())
        parsed_dt = datetime.strptime(normalized, "%b %d %H:%M:%S %Y %Z")
    except (ValueError, TypeError):
        return None
    return parsed_dt.replace(tzinfo=timezone.utc)


def days_remaining(expiry: Optional[datetime], *, now: Optional[datetime] = None) -> Optional[float]:
    """Whole days (floored, may be negative) until expiry, or ``None``."""
    expiry_utc = _utc(expiry)
    if expiry_utc is None:
        return None
    reference = _utc(now) or datetime.now(timezone.utc)
    delta_seconds = (expiry_utc - reference).total_seconds()
    # Floor toward negative infinity so "expires in 12h" reads 0 days
    # and "expired 1h ago" reads -1 rather than a misleading 0.
    import math

    return float(math.floor(delta_seconds / 86400.0))


@dataclass(frozen=True)
class HeaderInspection:
    hsts_present: bool
    x_frame_options_present: bool
    csp_present: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def inspect_security_headers(headers: Optional[Mapping[str, Any]]) -> HeaderInspection:
    """Case-insensitive presence checks over a response header mapping."""
    lowered: dict[str, str] = {}
    if headers:
        for key, value in headers.items():
            lowered[str(key).strip().lower()] = str(value or "")
    csp = lowered.get("content-security-policy", "")
    frame_via_csp = "frame-ancestors" in csp.lower()
    return HeaderInspection(
        hsts_present=bool(lowered.get("strict-transport-security", "").strip()),
        x_frame_options_present=bool(lowered.get("x-frame-options", "").strip()) or frame_via_csp,
        csp_present=bool(csp.strip()),
    )


def grade_security(
    *,
    certificate_status: str,
    ssl_days: Optional[float],
    headers: HeaderInspection,
) -> str:
    """Grade A+..D per the rubric documented at module top."""
    if certificate_status != STATUS_OK:
        return "D"
    if ssl_days is None:
        return "D"
    if ssl_days < 0:
        return "D"
    if ssl_days >= 30:
        score = RUBRIC_POINTS_CERTIFICATE_HEALTHY
    elif ssl_days >= 7:
        score = RUBRIC_POINTS_CERTIFICATE_SOON
    else:
        score = RUBRIC_POINTS_CERTIFICATE_CRITICAL
    if headers.hsts_present:
        score += RUBRIC_POINTS_HSTS
    if headers.csp_present:
        score += RUBRIC_POINTS_CSP
    if headers.x_frame_options_present:
        score += RUBRIC_POINTS_FRAME_PROTECTION
    if score >= 95:
        return "A+"
    if score >= 85:
        return "A"
    if score >= 70:
        return "B"
    if score >= 55:
        return "C"
    return "D"


@dataclass(frozen=True)
class CertificateInspection:
    status: str
    certificate_expiry: Optional[datetime]
    ssl_days_remaining: Optional[float]
    hostname: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["certificate_expiry"] = (
            self.certificate_expiry.isoformat().replace("+00:00", "Z") if self.certificate_expiry else None
        )
        return data


def inspect_certificate(
    cert: Optional[Mapping[str, Any]],
    *,
    now: Optional[datetime] = None,
    hostname: Optional[str] = None,
) -> CertificateInspection:
    """Classify a ``getpeercert()`` mapping.

    An empty/missing mapping with no ``notAfter`` is treated as an
    invalid/unverifiable certificate (this is what Python returns for
    connections made without verification, which this code never does).
    """
    if not cert:
        return CertificateInspection(STATUS_INVALID_CERTIFICATE, None, None, hostname)
    expiry = parse_certificate_not_after(cert)
    if expiry is None:
        return CertificateInspection(STATUS_INVALID_CERTIFICATE, None, None, hostname)
    remaining = days_remaining(expiry, now=now)
    status = STATUS_EXPIRED if (remaining is not None and remaining < 0) else STATUS_OK
    return CertificateInspection(status, expiry, remaining, hostname)


@dataclass(frozen=True)
class SecurityAuditResult:
    url: str
    hostname: Optional[str]
    certificate_status: str
    certificate_expiry: Optional[datetime]
    ssl_days_remaining: Optional[float]
    hsts_present: bool
    x_frame_options_present: bool
    csp_present: bool
    security_grade: Optional[str]
    reasons: tuple = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["certificate_expiry"] = (
            self.certificate_expiry.isoformat().replace("+00:00", "Z") if self.certificate_expiry else None
        )
        data["reasons"] = list(self.reasons)
        return data


def build_audit_result(
    url: str,
    certificate: CertificateInspection,
    headers: Optional[Mapping[str, Any]] = None,
    *,
    now: Optional[datetime] = None,
) -> SecurityAuditResult:
    """Combine a certificate inspection with (optional) response headers.

    ``headers=None`` means "not captured" — treated as absent for
    grading, with an explicit reason so callers do not mistake a
    Prompt-2 integration gap for a measured absence.
    """
    del now
    inspection = inspect_security_headers(headers)
    reasons: list[str] = []
    if certificate.status == STATUS_EXPIRED:
        reasons.append("certificate expired")
    elif certificate.status != STATUS_OK:
        reasons.append(f"certificate status: {certificate.status}")
    if headers is None:
        reasons.append("response headers not captured (Prompt 2 integration)")
    else:
        if not inspection.hsts_present:
            reasons.append("missing Strict-Transport-Security header")
        if not inspection.csp_present:
            reasons.append("missing Content-Security-Policy header")
        if not inspection.x_frame_options_present:
            reasons.append("missing X-Frame-Options / CSP frame-ancestors")
    grade = grade_security(
        certificate_status=certificate.status,
        ssl_days=certificate.ssl_days_remaining,
        headers=inspection,
    )
    return SecurityAuditResult(
        url=str(url),
        hostname=certificate.hostname,
        certificate_status=certificate.status,
        certificate_expiry=certificate.certificate_expiry,
        ssl_days_remaining=certificate.ssl_days_remaining,
        hsts_present=inspection.hsts_present,
        x_frame_options_present=inspection.x_frame_options_present,
        csp_present=inspection.csp_present,
        security_grade=grade,
        reasons=tuple(reasons),
    )


def build_verifying_ssl_context() -> ssl.SSLContext:
    """Default verifying context (hostname checks + cert verification on)."""
    return ssl.create_default_context()


def _ascii_hostname(hostname: str) -> str:
    try:
        import ipaddress

        ipaddress.ip_address(hostname)
        return hostname
    except ValueError:
        return hostname.encode("idna").decode("ascii")


async def fetch_certificate(
    url: str,
    *,
    resolver: Optional[Resolver] = None,
    timeout_seconds: float = 5.0,
    now: Optional[datetime] = None,
) -> CertificateInspection:
    """Probe leaf-certificate expiry over a pinned, verified TLS connection.

    The hostname is resolved only via the SSRF-safe pinned resolver;
    the socket connects to a validated public IP while
    ``server_hostname`` preserves SNI + hostname verification.
    Non-HTTPS URLs, unsafe destinations, TLS failures, and transport
    failures are returned as distinct statuses, never raised silently
    (programming errors still propagate).
    """
    from backend.url_validation import InvalidMonitorUrl, UnsafeMonitorUrl

    try:
        parsed, ips = await asyncio.wait_for(
            resolve_validated_ip_addresses(url, resolver=resolver),
            timeout=timeout_seconds,
        )
    except UnsafeMonitorUrl:
        return CertificateInspection(STATUS_UNSAFE_DESTINATION, None, None, None)
    except InvalidMonitorUrl:
        return CertificateInspection(STATUS_INVALID_CERTIFICATE, None, None, None)
    except (asyncio.TimeoutError, TimeoutError):
        return CertificateInspection(STATUS_TRANSPORT_FAILURE, None, None, None)

    if parsed.scheme.lower() != "https":
        return CertificateInspection(STATUS_UNSUPPORTED_SCHEME, None, None, parsed.hostname)
    hostname = parsed.hostname or ""
    port = parsed.port or 443
    context = build_verifying_ssl_context()
    try:
        _reader, writer = await asyncio.wait_for(
            asyncio.open_connection(ips[0], port, ssl=context, server_hostname=_ascii_hostname(hostname)),
            timeout=timeout_seconds,
        )
    except ssl.SSLCertVerificationError:
        return CertificateInspection(STATUS_INVALID_CERTIFICATE, None, None, hostname)
    except ssl.SSLError:
        return CertificateInspection(STATUS_INVALID_CERTIFICATE, None, None, hostname)
    except (asyncio.TimeoutError, TimeoutError, OSError):
        return CertificateInspection(STATUS_TRANSPORT_FAILURE, None, None, hostname)
    try:
        transport = writer.transport
        assert transport is not None
        ssl_object = transport.get_extra_info("ssl_object")
        cert = ssl_object.getpeercert() if ssl_object is not None else None
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass
    return inspect_certificate(cert, now=now, hostname=hostname)  # type: ignore[arg-type]


async def audit_url(
    url: str,
    *,
    headers: Optional[Mapping[str, Any]] = None,
    resolver: Optional[Resolver] = None,
    timeout_seconds: float = 5.0,
    now: Optional[datetime] = None,
) -> SecurityAuditResult:
    """Certificate probe + grading for ``url`` (headers if supplied)."""
    certificate = await fetch_certificate(
        url, resolver=resolver, timeout_seconds=timeout_seconds, now=now
    )
    return build_audit_result(url, certificate, headers, now=now)


__all__ = [
    "RUBRIC_POINTS_CERTIFICATE_CRITICAL",
    "RUBRIC_POINTS_CERTIFICATE_HEALTHY",
    "RUBRIC_POINTS_CERTIFICATE_SOON",
    "RUBRIC_POINTS_CSP",
    "RUBRIC_POINTS_FRAME_PROTECTION",
    "RUBRIC_POINTS_HSTS",
    "STATUS_EXPIRED",
    "STATUS_INVALID_CERTIFICATE",
    "STATUS_OK",
    "STATUS_TRANSPORT_FAILURE",
    "STATUS_UNSAFE_DESTINATION",
    "STATUS_UNSUPPORTED_SCHEME",
    "CertificateInspection",
    "HeaderInspection",
    "SecurityAuditResult",
    "audit_url",
    "build_audit_result",
    "build_verifying_ssl_context",
    "days_remaining",
    "fetch_certificate",
    "grade_security",
    "inspect_certificate",
    "inspect_security_headers",
    "parse_certificate_not_after",
]
