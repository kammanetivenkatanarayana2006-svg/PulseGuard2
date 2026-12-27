"""SSL/security auditor primitive tests (no real network access)."""

from __future__ import annotations

import asyncio
import ssl
from datetime import datetime, timedelta, timezone

from backend.auditor import (
    STATUS_EXPIRED,
    STATUS_INVALID_CERTIFICATE,
    STATUS_OK,
    STATUS_UNSAFE_DESTINATION,
    STATUS_UNSUPPORTED_SCHEME,
    build_audit_result,
    build_verifying_ssl_context,
    days_remaining,
    fetch_certificate,
    grade_security,
    inspect_certificate,
    inspect_security_headers,
)

NOW = datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc)


def _cert(expiry: datetime) -> dict:
    return {"notAfter": expiry.strftime("%b %d %H:%M:%S %Y GMT"), "subject": ()}


def test_valid_certificate():
    cert = inspect_certificate(_cert(NOW + timedelta(days=90)), now=NOW)
    assert cert.status == STATUS_OK
    assert cert.ssl_days_remaining == 90
    assert cert.certificate_expiry == NOW + timedelta(days=90)


def test_expired_certificate():
    cert = inspect_certificate(_cert(NOW - timedelta(days=2)), now=NOW)
    assert cert.status == STATUS_EXPIRED
    assert cert.ssl_days_remaining == -2


def test_invalid_certificate_empty_and_unparseable():
    assert inspect_certificate({}, now=NOW).status == STATUS_INVALID_CERTIFICATE
    assert inspect_certificate(None, now=NOW).status == STATUS_INVALID_CERTIFICATE
    bad = inspect_certificate({"notAfter": "not a date"}, now=NOW)
    assert bad.status == STATUS_INVALID_CERTIFICATE
    assert bad.ssl_days_remaining is None


def test_days_remaining_flooring():
    assert days_remaining(NOW + timedelta(hours=12), now=NOW) == 0
    assert days_remaining(NOW - timedelta(hours=1), now=NOW) == -1
    assert days_remaining(None, now=NOW) is None


def test_missing_headers_and_case_insensitivity():
    inspection = inspect_security_headers(
        {"STRICT-Transport-Security": "max-age=31536000", "Content-Security-Policy": "default-src 'self'"}
    )
    assert inspection.hsts_present is True
    assert inspection.csp_present is True
    assert inspection.x_frame_options_present is False
    empty = inspect_security_headers(None)
    assert empty.hsts_present is False and empty.csp_present is False


def test_csp_frame_ancestors_satisfies_frame_protection():
    inspection = inspect_security_headers(
        {"Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'"}
    )
    assert inspection.x_frame_options_present is True


def test_grading_rubric():
    headers = inspect_security_headers(
        {
            "Strict-Transport-Security": "max-age=1",
            "Content-Security-Policy": "default-src 'self'",
            "X-Frame-Options": "DENY",
        }
    )
    assert grade_security(certificate_status=STATUS_OK, ssl_days=90, headers=headers) == "A+"
    no_headers = inspect_security_headers({})
    # Valid cert (50 pts) with no headers scores below the C threshold.
    assert grade_security(certificate_status=STATUS_OK, ssl_days=90, headers=no_headers) == "D"
    assert grade_security(certificate_status=STATUS_EXPIRED, ssl_days=-1, headers=headers) == "D"
    assert grade_security(certificate_status=STATUS_INVALID_CERTIFICATE, ssl_days=None, headers=headers) == "D"


def test_build_audit_result_separates_concerns():
    cert = inspect_certificate(_cert(NOW + timedelta(days=90)), now=NOW, hostname="example.com")
    result = build_audit_result("https://example.com/", cert, {}, now=NOW)
    assert result.certificate_status == STATUS_OK
    assert result.hsts_present is False
    assert any("Strict-Transport-Security" in r for r in result.reasons)
    uncaptured = build_audit_result("https://example.com/", cert, None, now=NOW)
    assert any("not captured" in r for r in uncaptured.reasons)


def test_private_ip_rejected_before_any_connection():
    result = asyncio.run(fetch_certificate("https://127.0.0.1/health", now=NOW))
    assert result.status == STATUS_UNSAFE_DESTINATION


def test_non_https_unsupported():
    # Literal public IP: resolution needs no network, scheme gate fires.
    result = asyncio.run(fetch_certificate("http://93.184.216.34/health", now=NOW))
    assert result.status == STATUS_UNSUPPORTED_SCHEME


def test_verifying_context_enforces_hostname_and_certs():
    context = build_verifying_ssl_context()
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True
