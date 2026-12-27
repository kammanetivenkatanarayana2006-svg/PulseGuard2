"""Environment-based configuration for the PulseGuard backend.

Only foundation settings needed by the application entry point are
defined here. Authentication, notification-delivery, scheduler, and
monitor settings will be added by the tasks that implement those
features. Secrets are represented with :class:`SecretStr` so normal
repr/logging paths do not expose their values.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from pydantic import (
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

AppEnvironment = Literal["development", "production", "test"]

_MIN_JWT_SECRET_LENGTH = 32


def is_local_or_private_hostname(hostname: str) -> bool:
    """Return True for localhost, private, loopback or non-public hosts.

    Used by production APP_BASE_URL validation so neither exact loopback
    spellings nor equivalent forms (trailing dot, private/loopback IPv4/
    IPv6 ranges, IPv4-mapped IPv6) can place a development address into a
    production email link.
    """

    import ipaddress

    normalized = (hostname or "").strip().rstrip(".").lower()
    if not normalized:
        return True
    if (
        normalized == "localhost"
        or normalized.endswith(".localhost")
        or normalized.endswith(".local")
        or normalized.endswith(".internal")
    ):
        return True
    try:
        address = ipaddress.ip_address(normalized)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return bool(
        address.is_loopback
        or address.is_private
        or address.is_link_local
        or address.is_unspecified
        or address.is_reserved
        or address.is_multicast
    )


class Settings(BaseSettings):
    """PulseGuard backend settings loaded from the environment."""

    model_config = SettingsConfigDict(
        env_file=None,
        case_sensitive=False,
        extra="ignore",
        populate_by_name=True,
    )

    app_name: str = Field(default="PulseGuard", min_length=1)
    app_env: AppEnvironment = "development"
    debug: bool = False
    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65_535)

    mongodb_uri: SecretStr | None = None
    mongodb_database: str = Field(
        default="pulseguard",
        min_length=1,
        max_length=63,
        pattern=r"^[A-Za-z0-9_-]+$",
    )
    legacy_mongo_uri: SecretStr | None = Field(
        default=None,
        validation_alias="MONGO_URI",
        exclude=True,
    )
    legacy_db_name: str | None = Field(
        default=None,
        validation_alias="DB_NAME",
        exclude=True,
    )
    jwt_secret: SecretStr | None = None
    jwt_algorithm: Literal["HS256"] = "HS256"
    access_token_expire_minutes: int = Field(default=15, ge=1, le=1_440)
    secret_encryption_keys: SecretStr | None = None
    # Both localhost and 127.0.0.1 spellings: the frontend dev server is
    # commonly opened via 127.0.0.1 while the API base URL defaults to
    # 127.0.0.1:8000, and browsers treat the two hosts as different
    # origins. Omitting one spelling makes every API call fail CORS.
    cors_allow_origins: str = (
        "http://localhost:5173,http://127.0.0.1:5173,"
        "http://127.0.0.1:5174,"
        "http://localhost:3000,http://127.0.0.1:3000"
    )
    cors_allow_credentials: bool = False
    # Prompt 9 hardening: comma-separated Host allowlist for
    # TrustedHostMiddleware; empty = disabled (local development).
    trusted_hosts: str = ""
    # Prompt 9: the in-process scheduler/rate-limiter topology supports
    # exactly ONE backend process/replica. Production startup requires
    # this attestation so multi-instance deployments fail closed at
    # boot instead of silently duplicating schedulers/jobs.
    single_instance_attested: bool = False
    max_request_body_bytes: int = Field(default=1_048_576, ge=1024, le=10_485_760)
    trusted_proxy_cidrs: str = ""
    # Dedicated system mailer for pre-authentication OTP email (decision
    # D2). These are intentionally separate from per-user notification
    # SMTP settings stored on user documents.
    system_smtp_host: str | None = None
    system_smtp_port: int = Field(default=587, ge=1, le=65_535)
    system_smtp_username: str | None = None
    system_smtp_password: SecretStr | None = None
    system_smtp_from: str | None = None
    system_smtp_use_tls: bool = True
    otp_console_fallback: bool = False
    # Public base URL of the PulseGuard web application (for example
    # ``https://app.example.com``). Used to build links in post-login
    # notification emails; when unset or invalid, login emails are skipped
    # safely (authentication is never affected). Loopback hosts are
    # rejected in production so development URLs never reach real emails.
    app_base_url: str | None = None
    # Prompt 4 (Phase 7, decision D1): demo login requires a SEPARATE
    # isolated process/database with production disabled. This flag only
    # records intent for a future isolated demo deployment; no demo
    # endpoint exists, and production configuration can never enable it.
    demo_login_enabled: bool = False
    # Admin bootstrap CLI gate (backend/admin_bootstrap.py). Deliberately
    # defaults to false: the operator must explicitly enable it in the
    # environment for the one-off promotion command to run at all.
    admin_bootstrap_enabled: bool = False
    # Prompt 6 (D7): global remediation kill switch. When true, every
    # trigger/evaluation/execution path refuses to act, server-side.
    remediation_kill_switch: bool = False
    # Dedicated HMAC signing material for remediation envelopes. NEVER
    # the JWT secret. ``remediation_signing_keys`` is an ordered
    # comma-separated list (first signs, all verify during rotation);
    # the singular key is a compatible fallback.
    remediation_signing_key: SecretStr | None = None
    remediation_signing_keys: SecretStr | None = None
    # Prompt 7: Docker restart adapter. Disabled by default; the
    # socket path/target mapping are server-only configuration and are
    # never exposed via API or frontend config.
    docker_remediation_enabled: bool = False
    docker_socket_path: str = "/var/run/docker.sock"
    docker_api_version: str = "v1.43"
    docker_request_timeout_seconds: float = Field(default=10.0, ge=1, le=60)
    docker_restart_timeout_seconds: int = Field(default=10, ge=0, le=120)
    docker_remediation_targets: SecretStr | None = None
    # Shared monitoring HTTP client (Prompt 2, decision D5). Keepalive
    # defaults to 0 on purpose: httpcore pools connections by IP
    # origin, not by SNI/hostname, so reused idle connections could
    # skip certificate validation for a different hostname on the
    # same IP. Raising it is an explicit operator trade-off.
    http_max_connections: int = Field(default=150, ge=1, le=1000)
    http_max_keepalive_connections: int = Field(default=0, ge=0, le=1000)
    monitor_check_concurrency: int = Field(default=50, ge=1, le=500)
    assertion_max_body_bytes: int = Field(default=65_536, ge=1024, le=1_048_576)

    @field_validator(
        "mongodb_uri", "jwt_secret", "secret_encryption_keys", "system_smtp_password",
        "remediation_signing_key", "remediation_signing_keys", "docker_remediation_targets", mode="before"
    )
    @classmethod
    def _blank_secret_is_unset(cls, value: object) -> object:
        """Treat blank secret environment values as unset."""

        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("jwt_secret")
    @classmethod
    def _jwt_secret_length(cls, value: SecretStr | None) -> SecretStr | None:
        """Reject a supplied JWT secret shorter than the approved minimum."""

        if value is not None and len(value.get_secret_value()) < _MIN_JWT_SECRET_LENGTH:
            raise ValueError("JWT secret must contain at least 32 characters")
        return value

    @field_validator("secret_encryption_keys")
    @classmethod
    def _validate_encryption_keys(cls, value: SecretStr | None) -> SecretStr | None:
        """Reject malformed encryption key configuration without echoing it."""

        if value is None:
            return None
        from backend.secret_store import parse_encryption_keys

        try:
            parse_encryption_keys(value.get_secret_value())
        except ValueError:
            raise ValueError("Invalid encryption key configuration") from None
        return value

    @field_validator("remediation_signing_key", "remediation_signing_keys")
    @classmethod
    def _remediation_signing_key_length(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return value
        parts = [p.strip() for p in value.get_secret_value().split(",") if p.strip()]
        if not parts or any(len(p) < _MIN_JWT_SECRET_LENGTH for p in parts):
            raise ValueError("Remediation signing keys must contain at least 32 characters each")
        return value

    @field_validator("docker_api_version")
    @classmethod
    def _docker_api_version(cls, value: str) -> str:
        from backend.docker_adapter import normalize_api_version
        return normalize_api_version(value)

    @field_validator("docker_remediation_targets")
    @classmethod
    def _docker_targets(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return value
        from backend.docker_adapter import parse_targets
        parse_targets(value)  # strict: malformed mappings fail configuration
        return value

    @field_validator("app_base_url", mode="before")
    @classmethod
    def _normalize_app_base_url(cls, value: object) -> object:
        """Treat blank values as unset and strip surrounding whitespace."""

        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @field_validator("app_base_url")
    @classmethod
    def _validate_app_base_url(cls, value: str | None) -> str | None:
        """Accept only an absolute HTTP(S) base URL without credentials.

        The value is interpolated into email templates, so schemes other
        than http/https, embedded credentials, whitespace/control
        characters, and query/fragment components are rejected. The error
        message never echoes the supplied value because it could contain
        credentials.
        """
        if value is None:
            return None
        from urllib.parse import urlsplit

        if len(value) > 2048 or any(
            ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value
        ):
            raise ValueError("APP_BASE_URL must be a valid absolute http(s) URL")
        try:
            parsed = urlsplit(value)
            _ = parsed.port
        except ValueError:
            raise ValueError("APP_BASE_URL must be a valid absolute http(s) URL") from None
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("APP_BASE_URL must be a valid absolute http(s) URL")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("APP_BASE_URL must not include credentials")
        if parsed.query or parsed.fragment:
            raise ValueError("APP_BASE_URL must not include a query string or fragment")
        return value

    @field_validator("trusted_hosts")
    @classmethod
    def _validate_trusted_hosts(cls, value: str) -> str:
        entries = [h.strip() for h in str(value).split(",") if h.strip()]
        for entry in entries:
            if "://" in entry or "/" in entry or ":" in entry or any(c.isspace() for c in entry):
                raise ValueError("Trusted hosts must be bare hostnames")
        return ",".join(entries)

    @field_validator("trusted_proxy_cidrs")
    @classmethod
    def _validate_trusted_proxies(cls, value: str) -> str:
        from backend.rate_limit import parse_trusted_proxy_cidrs

        try:
            parse_trusted_proxy_cidrs(value)
        except ValueError:
            raise ValueError("Invalid trusted proxy configuration") from None
        return value

    @model_validator(mode="after")
    def _merge_legacy_mongodb_aliases(self) -> "Settings":
        """Preserve MONGO_URI/DB_NAME compatibility without changing precedence."""

        if self.mongodb_uri is None and self.legacy_mongo_uri is not None:
            self.mongodb_uri = self.legacy_mongo_uri
        if self.legacy_db_name and self.mongodb_database == "pulseguard":
            self.mongodb_database = self.legacy_db_name
        return self

    @model_validator(mode="after")
    def _validate_environment_requirements(self) -> "Settings":
        """Reject insecure or incomplete production configuration."""

        origins = [origin.strip() for origin in self.cors_allow_origins.split(",") if origin.strip()]
        if not origins:
            raise ValueError("At least one CORS origin must be configured")
        if "*" in origins:
            raise ValueError("Wildcard CORS origins are not allowed")

        # Production browser origins must be exact HTTPS origins on public
        # hostnames: plaintext HTTP, paths, trailing slashes, credentials, and
        # loopback/private hosts are rejected fail-closed at startup.
        if self.app_env == "production":
            from urllib.parse import urlsplit

            for origin in origins:
                try:
                    parsed_origin = urlsplit(origin)
                    _ = parsed_origin.port
                except ValueError:
                    raise ValueError("CORS_ALLOW_ORIGINS contains an invalid origin") from None
                if (
                    parsed_origin.scheme != "https"
                    or not parsed_origin.hostname
                    or parsed_origin.username is not None
                    or parsed_origin.password is not None
                    or parsed_origin.path
                    or parsed_origin.query
                    or parsed_origin.fragment
                ):
                    raise ValueError(
                        "CORS_ALLOW_ORIGINS must contain only https origins without paths in production"
                    )
                if is_local_or_private_hostname(parsed_origin.hostname):
                    raise ValueError(
                        "CORS_ALLOW_ORIGINS must not contain local or private origins in production"
                    )

        # The OTP console fallback prints one-time codes to the server
        # log for local development only; it must never be available
        # in production, regardless of explicit configuration.
        if self.app_env == "production" and self.otp_console_fallback:
            raise ValueError("OTP console fallback must be disabled in production")

        # Login notification emails link to the configured application;
        # never allow a loopback/private/development URL or plaintext HTTP
        # link in production emails.
        if self.app_env == "production" and self.app_base_url:
            from urllib.parse import urlsplit

            parsed_base = urlsplit(self.app_base_url)
            if parsed_base.scheme != "https":
                raise ValueError("APP_BASE_URL must use https in production")
            if is_local_or_private_hostname(parsed_base.hostname or ""):
                raise ValueError(
                    "APP_BASE_URL must not point to a local or private address in production"
                )

        # Docker remediation is privileged: enabling it requires a
        # parseable target mapping and an absolute socket path.
        if self.docker_remediation_enabled:
            import re as _re
            if not (self.docker_socket_path.startswith("/") or _re.match(r"^[A-Za-z]:[\\/]", self.docker_socket_path)):
                raise ValueError("DOCKER_SOCKET_PATH must be an absolute Unix socket path")
            if self.docker_remediation_targets is None:
                raise ValueError("Docker remediation targets must be configured when enabled")

        # Demo authentication must never be activatable in production:
        # it requires a separate isolated demo process/database (D1).
        if self.app_env == "production" and self.demo_login_enabled:
            raise ValueError("Demo login must be disabled in production; use an isolated demo deployment")

        # Single-instance topology enforcement (Prompt 9 Phase D): the
        # scheduler and rate limiter are process-local. Running two
        # replicas would duplicate scheduled checks/jobs, so production
        # requires explicit attestation of the single-instance topology.
        if self.app_env == "production" and not self.single_instance_attested:
            raise ValueError(
                "Production requires SINGLE_INSTANCE_ATTESTED=true: run exactly one backend "
                "process/replica (uvicorn --workers 1) until a distributed scheduler exists"
            )

        if self.app_env != "production":
            return self

        if self.debug:
            raise ValueError("Debug mode must be disabled in production")
        if self.mongodb_uri is None:
            raise ValueError("MONGODB_URI is required in production")
        if self.jwt_secret is None:
            raise ValueError("JWT_SECRET is required in production")
        if self.secret_encryption_keys is None:
            raise ValueError("SECRET_ENCRYPTION_KEYS is required in production")
        return self


def _load_local_env() -> None:
    """Load backend/.env for local development without overriding real env vars.

    Production deployments are expected to provide environment variables
    directly; a local .env is never loaded when APP_ENV is production.
    """

    if os.environ.get("APP_ENV", "").strip().lower() == "production":
        return
    env_path = Path(__file__).resolve().with_name(".env")
    if not env_path.exists():
        return
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv(env_path, override=False)


def load_settings() -> Settings:
    """Load settings without leaking supplied secret values in errors.

    Local development reads ``backend/.env`` when present; real environment
    variables always take precedence. Pydantic's default ``ValidationError``
    rendering can include the original input value for a field.
    Application startup should use this loader instead of constructing
    ``Settings`` directly and logging the resulting exception, so a rejected
    secret is never exposed through logs or exception messages.

    Raises:
        ValueError: If the environment does not produce valid settings.
    """

    _load_local_env()
    try:
        return Settings()
    except ValidationError:
        raise ValueError("Invalid backend configuration.") from None


__all__ = ["AppEnvironment", "Settings", "load_settings"]
