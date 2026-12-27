"""Application-level authenticated encryption for stored notification secrets.

AES-256-GCM is used with a random 96-bit nonce per encryption. Ciphertexts are
bound to their owner, record, and field through AAD, so moving a value between
documents or fields makes decryption fail.

Envelope format:
    ``enc:v1:<key_id>:<base64url(nonce)>:<base64url(ciphertext)>``

Keys are supplied as an ordered comma-separated list of base64-encoded 32-byte
values in ``SECRET_ENCRYPTION_KEYS``. The first key encrypts new values; every
configured key can decrypt existing values during rotation.
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
from typing import Any, Sequence

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ENCRYPTION_VERSION = "v1"
ENCRYPTION_PREFIX = "enc"
KEY_BYTES = 32
NONCE_BYTES = 12
_GCM_TAG_BYTES = 16
_BASE64URL_PATTERN = re.compile(r"^[A-Za-z0-9_-]*$")


class SecretError(Exception):
    """Base class for safe secret-operation errors."""


class SecretConfigurationError(SecretError):
    """Encryption keys are missing or invalid."""


class SecretDecryptionError(SecretError):
    """An envelope is malformed, uses an unknown key, or fails authentication."""


def _b64url_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    if not isinstance(value, str) or _BASE64URL_PATTERN.fullmatch(value) is None:
        raise ValueError("Invalid base64url value.")
    if len(value) % 4 == 1:
        raise ValueError("Invalid base64url length.")
    padding = "=" * (-len(value) % 4)
    decoded = base64.urlsafe_b64decode(value + padding)
    if _b64url_encode(decoded) != value:
        raise ValueError("Non-canonical base64url value.")
    return decoded


def key_id_for(key: bytes) -> str:
    """Return the stable 16-hex-character identifier for a raw key."""

    return hashlib.sha256(key).hexdigest()[:16]


def parse_encryption_keys(raw: str) -> list[bytes]:
    """Parse and validate the ordered encryption key list.

    Raises:
        ValueError: If the list is empty, contains malformed base64, contains
            a non-32-byte key, or has duplicate key identifiers. The message
            never contains key material.
    """

    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("Encryption key configuration is empty.")
    keys: list[bytes] = []
    for part in raw.split(","):
        candidate = part.strip()
        if not candidate:
            raise ValueError("Encryption key configuration contains an empty entry.")
        try:
            key = base64.b64decode(candidate, validate=True)
        except Exception:
            raise ValueError("Encryption key configuration is not valid base64.") from None
        if len(key) != KEY_BYTES:
            raise ValueError("Encryption keys must be exactly 32 bytes.")
        keys.append(key)
    identifiers = [key_id_for(key) for key in keys]
    if len(set(identifiers)) != len(identifiers):
        raise ValueError("Encryption key identifiers must be unique.")
    return keys


def build_aad(
    *,
    owner_type: str,
    owner_id: Any,
    record_type: str,
    record_id: Any,
    field_path: str,
) -> bytes:
    """Build the approved AAD string for one encrypted field."""

    components = (owner_type, str(owner_id), record_type, str(record_id), field_path)
    for component in components:
        if not component:
            raise ValueError("AAD components must not be empty.")
        if "|" in component or ":" in component:
            raise ValueError("AAD components must not contain delimiters.")
    return (
        f"pulseguard|enc|{ENCRYPTION_VERSION}"
        f"|owner={owner_type}:{owner_id}"
        f"|record={record_type}:{record_id}"
        f"|field={field_path}"
    ).encode("utf-8")


def user_secret_context(user_id: Any, field_path: str) -> dict[str, Any]:
    """AAD context for a user-owned secret field."""

    return {
        "owner_type": "user",
        "owner_id": user_id,
        "record_type": "user",
        "record_id": user_id,
        "field_path": field_path,
    }


def monitor_secret_context(user_id: Any, monitor_id: Any, field_path: str) -> dict[str, Any]:
    """AAD context for a monitor-owned secret field."""

    return {
        "owner_type": "user",
        "owner_id": user_id,
        "record_type": "monitor",
        "record_id": monitor_id,
        "field_path": field_path,
    }


class SecretCipher:
    """Encrypt/decrypt helper bound to an ordered key set."""

    def __init__(self, keys: Sequence[bytes]) -> None:
        if not keys:
            raise SecretConfigurationError("Encryption keys are not configured.")
        if any(len(key) != KEY_BYTES for key in keys):
            raise SecretConfigurationError("Encryption keys must be exactly 32 bytes.")
        self._keys: dict[str, bytes] = {}
        for key in keys:
            identifier = key_id_for(key)
            if identifier in self._keys:
                raise SecretConfigurationError("Encryption key identifiers must be unique.")
            self._keys[identifier] = key
        self._primary_id = key_id_for(keys[0])

    @property
    def primary_key_id(self) -> str:
        return self._primary_id

    def encrypt(self, plaintext: str, **aad_context: Any) -> str:
        """Encrypt ``plaintext`` with the primary key and bind it to the AAD."""

        if not isinstance(plaintext, str):
            raise SecretConfigurationError("Only string secrets can be encrypted.")
        key = self._keys[self._primary_id]
        nonce = os.urandom(NONCE_BYTES)
        aad = build_aad(**aad_context)
        ciphertext = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), aad)
        return (
            f"{ENCRYPTION_PREFIX}:{ENCRYPTION_VERSION}:{self._primary_id}:"
            f"{_b64url_encode(nonce)}:{_b64url_encode(ciphertext)}"
        )

    def decrypt(self, envelope: Any, **aad_context: Any) -> str:
        """Decrypt an envelope, raising a safe error on any failure."""

        if not isinstance(envelope, str):
            raise SecretDecryptionError("Stored secret is not a valid envelope.")
        parts = envelope.split(":")
        if (
            len(parts) != 5
            or parts[0] != ENCRYPTION_PREFIX
            or parts[1] != ENCRYPTION_VERSION
        ):
            raise SecretDecryptionError("Stored secret is not a valid envelope.")
        key_id, nonce_text, ciphertext_text = parts[2], parts[3], parts[4]
        key = self._keys.get(key_id)
        if key is None:
            raise SecretDecryptionError("Stored secret uses an unknown encryption key.")
        try:
            nonce = _b64url_decode(nonce_text)
            ciphertext = _b64url_decode(ciphertext_text)
        except Exception:
            raise SecretDecryptionError("Stored secret is not a valid envelope.") from None
        if len(nonce) != NONCE_BYTES or len(ciphertext) < _GCM_TAG_BYTES:
            raise SecretDecryptionError("Stored secret is not a valid envelope.")
        try:
            plaintext = AESGCM(key).decrypt(nonce, ciphertext, build_aad(**aad_context))
        except (InvalidTag, ValueError, TypeError):
            raise SecretDecryptionError(
                "Stored secret could not be authenticated."
            ) from None
        try:
            return plaintext.decode("utf-8")
        except UnicodeDecodeError:
            raise SecretDecryptionError("Stored secret could not be decoded.") from None

    def is_current(self, envelope: Any) -> bool:
        """Return whether an envelope is well-formed and uses the primary key."""

        if not isinstance(envelope, str):
            return False
        parts = envelope.split(":")
        return (
            len(parts) == 5
            and parts[0] == ENCRYPTION_PREFIX
            and parts[1] == ENCRYPTION_VERSION
            and parts[2] == self._primary_id
        )

    def needs_reencryption(self, envelope: str) -> bool:
        """Return whether an envelope is not encrypted with the primary key."""

        if not isinstance(envelope, str):
            return False
        parts = envelope.split(":")
        return (
            len(parts) == 5
            and parts[0] == ENCRYPTION_PREFIX
            and parts[1] == ENCRYPTION_VERSION
            and parts[2] != self._primary_id
        )


def cipher_from_settings(settings: Any) -> SecretCipher:
    """Build a cipher from the settings object's key configuration."""

    raw = getattr(settings, "secret_encryption_keys", None)
    if raw is None:
        raise SecretConfigurationError("Encryption keys are not configured.")
    value = raw.get_secret_value() if hasattr(raw, "get_secret_value") else str(raw)
    try:
        keys = parse_encryption_keys(value)
    except ValueError:
        raise SecretConfigurationError("Encryption key configuration is invalid.") from None
    return SecretCipher(keys)


def secret_is_usable(cipher: Optional[SecretCipher], value: Any, **aad_context: Any) -> bool:
    """Return whether ``value`` is a non-empty envelope decryptable in context."""

    if cipher is None or not isinstance(value, str) or not value:
        return False
    try:
        cipher.decrypt(value, **aad_context)
    except SecretError:
        return False
    return True


__all__ = [
    "ENCRYPTION_PREFIX",
    "ENCRYPTION_VERSION",
    "SecretCipher",
    "SecretConfigurationError",
    "SecretDecryptionError",
    "SecretError",
    "build_aad",
    "cipher_from_settings",
    "key_id_for",
    "monitor_secret_context",
    "parse_encryption_keys",
    "secret_is_usable",
    "user_secret_context",
]
