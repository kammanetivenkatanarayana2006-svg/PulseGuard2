"""Reusable SSRF-safe validation for user-configured monitor URLs.

This module validates monitor target URLs at configuration time. The
future monitoring execution layer must apply equivalent protections
when requests are made, including redirect-target validation.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import unicodedata
from typing import Awaitable, Callable, Iterable, Optional
from urllib.parse import SplitResult, urlsplit

Resolver = Callable[[str, int], Awaitable[Iterable[str]]]

_INVALID_URL_MESSAGE = "Enter a valid public HTTP or HTTPS URL."


class InvalidMonitorUrl(ValueError):
    """Raised when a monitor URL is syntactically invalid or unsafe."""


class UnsafeMonitorUrl(InvalidMonitorUrl):
    """Raised when a monitor URL targets a non-public destination."""


class MonitorDnsResolutionError(InvalidMonitorUrl):
    """Raised when a monitor hostname cannot be resolved."""


def _invalid() -> InvalidMonitorUrl:
    return InvalidMonitorUrl(_INVALID_URL_MESSAGE)


def _validate_hostname_labels(hostname: str) -> None:
    candidate = hostname[:-1] if hostname.endswith(".") else hostname
    if not candidate or len(candidate) > 253:
        raise _invalid()
    try:
        ascii_candidate = candidate.encode("idna").decode("ascii")
    except (UnicodeError, ValueError):
        raise _invalid() from None
    labels = ascii_candidate.split(".")
    if any(
        not label
        or len(label) > 63
        or label.startswith("-")
        or label.endswith("-")
        or re.fullmatch(r"[A-Za-z0-9-]+", label) is None
        for label in labels
    ):
        raise _invalid()


def _is_public_ip(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False

    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped

    return not (
        address.is_loopback
        or address.is_private
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
        or not address.is_global
    )


def validate_monitor_url_syntax(url: str) -> SplitResult:
    """Validate URL syntax and literal/local hostname restrictions synchronously."""

    if not isinstance(url, str) or not (1 <= len(url) <= 2048):
        raise _invalid()
    if any(character.isspace() or unicodedata.category(character) == "Cc" for character in url):
        raise _invalid()

    try:
        parsed = urlsplit(url)
        # Accessing .port can raise ValueError for a malformed/out-of-range port.
        parsed_port = parsed.port
    except ValueError:
        raise _invalid() from None

    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise _invalid()
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise _invalid()
    if parsed_port is not None and not (1 <= parsed_port <= 65_535):
        raise _invalid()

    hostname = parsed.hostname
    if hostname is None or not hostname.strip():
        raise _invalid()

    normalized_hostname = hostname.lower()
    if normalized_hostname == "localhost" or normalized_hostname.endswith(".localhost"):
        raise UnsafeMonitorUrl(_INVALID_URL_MESSAGE)

    try:
        literal_ip = ipaddress.ip_address(normalized_hostname)
    except ValueError:
        _validate_hostname_labels(normalized_hostname)
    else:
        if not _is_public_ip(str(literal_ip)):
            raise UnsafeMonitorUrl(_INVALID_URL_MESSAGE)

    return parsed


async def _resolve_hostname(hostname: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(
        hostname,
        port,
        family=socket.AF_UNSPEC,
        type=socket.SOCK_STREAM,
    )
    return [str(info[4][0]) for info in infos]


async def resolve_validated_ip_addresses(
    url: str,
    *,
    resolver: Optional[Resolver] = None,
) -> tuple[SplitResult, list[str]]:
    """Resolve a monitor URL and return only fully public IP addresses.

    This is the runtime counterpart to configuration-time validation:
    callers should connect to one returned address (rather than letting
    the HTTP client resolve the hostname again) to prevent DNS
    rebinding between validation and connection.
    """

    parsed = validate_monitor_url_syntax(url)
    hostname = parsed.hostname
    if hostname is None:  # defensive; syntax validation already rejects this
        raise _invalid()

    try:
        literal_ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None = ipaddress.ip_address(
            hostname.lower()
        )
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        # validate_monitor_url_syntax has already rejected non-public literals.
        return parsed, [str(literal_ip)]

    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    resolve = resolver or _resolve_hostname
    try:
        resolved_addresses = [str(address) for address in await resolve(hostname, port)]
    except asyncio.CancelledError:
        raise
    except Exception:
        raise MonitorDnsResolutionError(_INVALID_URL_MESSAGE) from None

    if not resolved_addresses or any(not _is_public_ip(address) for address in resolved_addresses):
        raise UnsafeMonitorUrl(_INVALID_URL_MESSAGE)
    return parsed, resolved_addresses


async def validate_monitor_url(
    url: str,
    *,
    resolver: Optional[Resolver] = None,
) -> str:
    """Validate syntax and every resolved IP for a monitor target URL.

    Returns the original URL string when valid. Raises
    :class:`InvalidMonitorUrl` with a generic message (never containing
    the URL) for syntax, DNS, or SSRF failures.
    """

    await resolve_validated_ip_addresses(url, resolver=resolver)
    return url


__all__ = [
    "InvalidMonitorUrl",
    "MonitorDnsResolutionError",
    "UnsafeMonitorUrl",
    "resolve_validated_ip_addresses",
    "validate_monitor_url",
    "validate_monitor_url_syntax",
]
