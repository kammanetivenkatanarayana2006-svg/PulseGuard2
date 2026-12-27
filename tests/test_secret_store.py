"""Focused tests for AES-256-GCM secret storage helpers."""

from __future__ import annotations

import base64

import pytest
from pydantic import ValidationError

from backend.config import Settings
from backend.secret_store import (
    SecretCipher,
    SecretConfigurationError,
    SecretDecryptionError,
    _b64url_decode,
    build_aad,
    cipher_from_settings,
    key_id_for,
    monitor_secret_context,
    parse_encryption_keys,
    user_secret_context,
)

KEY_ONE = b"a" * 32
KEY_TWO = b"b" * 32
CONTEXT = user_secret_context("user-1", "notification_settings.smtp.password")


def _encoded(key: bytes) -> str:
    return base64.b64encode(key).decode("ascii")


def _settings(**overrides):
    values = {
        "app_env": "test",
        "mongodb_uri": "mongodb://user:fake-test-secret@127.0.0.1:27017",
        "jwt_secret": "test-jwt-secret-for-foundation-tests-32",
        "secret_encryption_keys": _encoded(KEY_ONE),
    }
    values.update(overrides)
    return Settings(**values)


def test_encrypt_decrypt_roundtrip() -> None:
    cipher = SecretCipher([KEY_ONE])
    envelope = cipher.encrypt("super-secret", **CONTEXT)

    assert envelope.startswith("enc:v1:")
    assert "super-secret" not in envelope
    assert cipher.decrypt(envelope, **CONTEXT) == "super-secret"


def test_nonce_is_random_for_each_encryption() -> None:
    cipher = SecretCipher([KEY_ONE])
    first = cipher.encrypt("same", **CONTEXT)
    second = cipher.encrypt("same", **CONTEXT)

    assert first != second


def test_wrong_key_cannot_decrypt() -> None:
    envelope = SecretCipher([KEY_ONE]).encrypt("secret", **CONTEXT)

    with pytest.raises(SecretDecryptionError):
        SecretCipher([KEY_TWO]).decrypt(envelope, **CONTEXT)


def test_unknown_key_id_is_rejected() -> None:
    envelope = SecretCipher([KEY_ONE]).encrypt("secret", **CONTEXT)
    parts = envelope.split(":")
    parts[2] = "0" * 16

    with pytest.raises(SecretDecryptionError):
        SecretCipher([KEY_ONE]).decrypt(":".join(parts), **CONTEXT)


def test_tampered_ciphertext_is_rejected() -> None:
    envelope = SecretCipher([KEY_ONE]).encrypt("secret", **CONTEXT)
    prefix, ciphertext = envelope.rsplit(":", 1)
    replacement = ("A" if ciphertext[0] != "A" else "B") + ciphertext[1:]

    with pytest.raises(SecretDecryptionError):
        SecretCipher([KEY_ONE]).decrypt(f"{prefix}:{replacement}", **CONTEXT)


def test_incorrect_aad_context_is_rejected() -> None:
    cipher = SecretCipher([KEY_ONE])
    envelope = cipher.encrypt("secret", **CONTEXT)

    with pytest.raises(SecretDecryptionError):
        cipher.decrypt(
            envelope,
            **user_secret_context("user-1", "notification_settings.telegram.bot_token"),
        )
    with pytest.raises(SecretDecryptionError):
        cipher.decrypt(
            envelope,
            **monitor_secret_context("user-1", "monitor-1", "webhook_url"),
        )


@pytest.mark.parametrize(
    "envelope",
    [
        "plaintext",
        "enc:v2:aaaaaaaaaaaaaaaa:bbbb:cccc",
        "enc:v1:aaaaaaaaaaaaaaaa:bbbb",
        "enc:v1:aaaaaaaaaaaaaaaa:not-base64!:not-base64!",
        "enc:v1:aaaaaaaaaaaaaaaa::",
    ],
)
def test_malformed_envelopes_are_rejected(envelope: str) -> None:
    with pytest.raises(SecretDecryptionError):
        SecretCipher([KEY_ONE]).decrypt(envelope, **CONTEXT)


@pytest.mark.parametrize("value", ["!!!!", "AA==", "A", "AB"])
def test_base64url_decoding_is_strict(value: str) -> None:
    with pytest.raises(ValueError):
        _b64url_decode(value)


def test_base64url_decoding_accepts_canonical_value() -> None:
    assert _b64url_decode("AA") == b"\x00"


@pytest.mark.parametrize(
    "overrides",
    [
        {"owner_type": ""},
        {"owner_id": ""},
        {"record_type": "bad|type"},
        {"record_id": "bad:id"},
        {"field_path": ""},
    ],
)
def test_aad_components_are_validated(overrides: dict[str, str]) -> None:
    values = {
        "owner_type": "user",
        "owner_id": "owner-1",
        "record_type": "monitor",
        "record_id": "monitor-1",
        "field_path": "webhook_url",
    }
    values.update(overrides)

    with pytest.raises(ValueError):
        build_aad(**values)


def test_key_rotation_decrypts_old_values_and_encrypts_with_primary() -> None:
    old_cipher = SecretCipher([KEY_ONE])
    old_envelope = old_cipher.encrypt("rotating", **CONTEXT)

    rotated = SecretCipher([KEY_TWO, KEY_ONE])
    assert rotated.decrypt(old_envelope, **CONTEXT) == "rotating"
    assert rotated.needs_reencryption(old_envelope) is True

    new_envelope = rotated.encrypt("rotating", **CONTEXT)
    assert new_envelope.split(":")[2] == key_id_for(KEY_TWO)
    assert rotated.needs_reencryption(new_envelope) is False


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "not-base64",
        base64.b64encode(b"short").decode(),
        f"{_encoded(KEY_ONE)},{_encoded(KEY_ONE)}",
        f"{_encoded(KEY_ONE)},,",
    ],
)
def test_invalid_key_configuration_is_rejected(raw: str) -> None:
    with pytest.raises(ValueError) as exc_info:
        parse_encryption_keys(raw)

    if raw:
        assert raw not in str(exc_info.value)


def test_production_requires_encryption_key_configuration() -> None:
    with pytest.raises(ValidationError):
        _settings(app_env="production", secret_encryption_keys=None)

    with pytest.raises(ValidationError):
        _settings(app_env="production", secret_encryption_keys="invalid-key")


def test_production_accepts_valid_encryption_key_configuration() -> None:
    settings = _settings(
        app_env="production",
        single_instance_attested=True,
        cors_allow_origins="https://app.example.com",
    )

    cipher = cipher_from_settings(settings)
    envelope = cipher.encrypt("value", **CONTEXT)
    assert cipher.decrypt(envelope, **CONTEXT) == "value"


def test_missing_keys_raise_configuration_error_for_cipher() -> None:
    with pytest.raises(SecretConfigurationError):
        cipher_from_settings(_settings(secret_encryption_keys=None))
