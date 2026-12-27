"""Password hashing and JWT access-token helpers.

The approved Architecture selects Argon2id for password hashing and
HS256 JWT access tokens. Passwords are handled only as in-memory
secret values; this module never logs passwords, hashes, tokens, or
JWT secrets.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Union

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from bson import ObjectId
from pydantic import SecretStr

from backend.config import Settings
from backend.errors import ApiError

_PASSWORD_HASHER = PasswordHasher(
    time_cost=3,
    memory_cost=64 * 1024,
    parallelism=4,
    hash_len=32,
    salt_len=16,
)

# A valid Argon2id hash of a non-credential dummy password. Login uses
# it for unknown accounts and unusable stored hashes so those attempts
# still perform password verification work and return the same error.
_DUMMY_PASSWORD_HASH = _PASSWORD_HASHER.hash("pulseguard-timing-dummy-password")

# Process-local revocation list approved for the MVP. Keys are SHA-256
# digests of complete tokens (never raw JWTs); values are the token
# ``exp`` epoch seconds. Entries are removed after expiry. Revocations
# are lost on backend restart and are not shared between processes.
_REVOKED_TOKEN_EXPIRIES: dict[str, int] = {}
_REVOKED_TOKENS_LOCK = threading.Lock()


@dataclass(frozen=True)
class TokenClaims:
    """Validated JWT subject, role, expiry, and token-version claims."""

    subject: str
    role: str
    expires_at: int
    # ``tv`` claim: bumped server-side on credential changes (password
    # change, verified email change). Tokens issued before this claim
    # existed decode as version 0, matching pre-existing user records.
    token_version: int = 0


def _secret_value(value: Union[str, SecretStr]) -> str:
    return value.get_secret_value() if isinstance(value, SecretStr) else value


def hash_password(password: Union[str, SecretStr]) -> str:
    """Hash a password with Argon2id and return the encoded hash."""

    return _PASSWORD_HASHER.hash(_secret_value(password))


def is_usable_password_hash(value: object) -> bool:
    """Return whether ``value`` is a parseable stored Argon2id hash."""

    if not isinstance(value, str) or not value.startswith("$argon2id$"):
        return False
    try:
        _PASSWORD_HASHER.check_needs_rehash(value)
    except (InvalidHashError, TypeError, ValueError):
        return False
    return True


def verify_password(password: Union[str, SecretStr], encoded_hash: str) -> bool:
    """Verify a password against an Argon2id hash.

    Password mismatches and malformed hashes return ``False``. Unexpected
    programming/runtime errors are not broadly suppressed.
    """

    try:
        return _PASSWORD_HASHER.verify(encoded_hash, _secret_value(password))
    except (VerificationError, InvalidHashError, ValueError):
        return False


def _require_jwt_secret(settings: Settings) -> str:
    if settings.jwt_secret is None:
        raise ApiError(500, "internal_error", "Authentication is unavailable.")
    return settings.jwt_secret.get_secret_value()


def create_access_token(
    *,
    user_id: Union[str, ObjectId],
    role: str,
    settings: Settings,
    token_version: int = 0,
) -> tuple[str, int]:
    """Create a signed HS256 access token and its lifetime in seconds.

    ``token_version`` must be the user's current stored token version;
    ``get_current_user`` rejects tokens whose version no longer matches
    the stored value, which is how credential changes invalidate every
    outstanding session (including the caller's) without a session store.
    """

    secret = _require_jwt_secret(settings)
    issued_at = datetime.now(timezone.utc)
    lifetime = timedelta(minutes=settings.access_token_expire_minutes)
    expires_at = issued_at + lifetime
    payload = {
        "sub": str(user_id),
        "role": role,
        "iat": issued_at,
        "exp": expires_at,
        "tv": int(token_version),
        # Unique per issued token: without this, a re-login in the same
        # second as a logout reissues the identical token string, which
        # the revocation list would then reject. Older tokens without a
        # ``jti`` claim remain acceptable until they expire.
        "jti": secrets.token_hex(16),
    }
    token = jwt.encode(payload, secret, algorithm="HS256")
    return token, int(lifetime.total_seconds())


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _prune_expired_revoked_tokens(now_timestamp: int | None = None) -> None:
    """Remove revocation entries whose JWT expiry has passed. Caller holds the lock."""

    now = int(datetime.now(timezone.utc).timestamp()) if now_timestamp is None else now_timestamp
    expired = [digest for digest, expires_at in _REVOKED_TOKEN_EXPIRIES.items() if expires_at <= now]
    for digest in expired:
        del _REVOKED_TOKEN_EXPIRIES[digest]


def _decode_verified_token(token: str, settings: Settings) -> TokenClaims:
    """Verify signature, expiry, and required claims without checking revocation."""

    secret = _require_jwt_secret(settings)
    try:
        claims = jwt.decode(
            token,
            secret,
            algorithms=["HS256"],
            options={"require": ["sub", "role", "iat", "exp"], "verify_exp": False},
        )
    except jwt.InvalidTokenError:
        raise ApiError(401, "invalid_token", "Access token is missing or invalid.") from None

    subject = claims.get("sub")
    role = claims.get("role")
    expires_at = claims.get("exp")
    token_version = claims.get("tv", 0)
    if not isinstance(subject, str) or not subject.strip():
        raise ApiError(401, "invalid_token", "Access token is missing or invalid.")
    if not isinstance(role, str) or role not in {"user", "admin"}:
        raise ApiError(401, "invalid_token", "Access token is missing or invalid.")
    if isinstance(expires_at, bool) or not isinstance(expires_at, int):
        raise ApiError(401, "invalid_token", "Access token is missing or invalid.")
    if isinstance(token_version, bool) or not isinstance(token_version, int) or token_version < 0:
        raise ApiError(401, "invalid_token", "Access token is missing or invalid.")
    if expires_at <= int(datetime.now(timezone.utc).timestamp()):
        raise ApiError(401, "token_expired", "Access token has expired.")
    return TokenClaims(
        subject=subject, role=role, expires_at=expires_at, token_version=token_version
    )


def is_token_revoked(token: str) -> bool:
    """Return whether a token digest is present in the in-memory revocation list."""

    digest = _token_digest(token)
    with _REVOKED_TOKENS_LOCK:
        _prune_expired_revoked_tokens()
        return digest in _REVOKED_TOKEN_EXPIRIES


def revoke_token(token: str, settings: Settings) -> None:
    """Verify a token and add its SHA-256 digest to the revocation list.

    Revoking the same valid token repeatedly is idempotent. Expired,
    malformed, or incorrectly signed tokens are rejected by the same
    verification used for protected requests, except that an already
    revoked but otherwise valid token can be revoked again safely.
    """

    claims = _decode_verified_token(token, settings)
    digest = _token_digest(token)
    with _REVOKED_TOKENS_LOCK:
        _prune_expired_revoked_tokens()
        _REVOKED_TOKEN_EXPIRIES[digest] = claims.expires_at


def decode_access_token(token: str, settings: Settings) -> TokenClaims:
    """Verify an HS256 access token, including in-memory revocation status."""

    claims = _decode_verified_token(token, settings)
    if is_token_revoked(token):
        raise ApiError(401, "invalid_token", "Access token is missing or invalid.")
    return claims


def dummy_password_hash() -> str:
    """Return the dummy Argon2id hash used for unknown-account logins."""

    return _DUMMY_PASSWORD_HASH


__all__ = [
    "TokenClaims",
    "create_access_token",
    "decode_access_token",
    "dummy_password_hash",
    "hash_password",
    "is_token_revoked",
    "is_usable_password_hash",
    "revoke_token",
    "verify_password",
]
