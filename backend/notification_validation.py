"""Shared validation helpers for notification configuration."""

from __future__ import annotations

import re
from typing import Any

_CHAT_ID_PATTERN = re.compile(r"^@?[A-Za-z0-9_-]+$")
_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1
MAX_CHAT_ID_LENGTH = 64


def normalize_telegram_chat_id(value: Any) -> Any:
    """Validate and normalize a Telegram chat ID.

    Accepts a signed 64-bit integer or a 1-64 character string containing an
    optional leading ``@`` followed by letters, digits, underscore, or hyphen.
    Raises ``ValueError`` with a generic message otherwise.
    """

    if type(value) is int:
        if not (_INT64_MIN <= value <= _INT64_MAX):
            raise ValueError("Telegram chat ID is out of range.")
        return value
    if isinstance(value, str):
        candidate = value.strip()
        if (
            not candidate
            or len(candidate) > MAX_CHAT_ID_LENGTH
            or _CHAT_ID_PATTERN.fullmatch(candidate) is None
        ):
            raise ValueError("Telegram chat ID is invalid.")
        return candidate
    raise ValueError("Telegram chat ID is invalid.")


__all__ = ["MAX_CHAT_ID_LENGTH", "normalize_telegram_chat_id"]
