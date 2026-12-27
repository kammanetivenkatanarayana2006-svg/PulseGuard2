"""Deployment packaging invariants checked without running containers."""

from __future__ import annotations

import base64
import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from backend.config import Settings, load_settings

ROOT = Path(__file__).resolve().parent.parent


def test_backend_image_honors_platform_port_and_stays_single_worker() -> None:
    dockerfile = (ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")

    # Render injects PORT (default 10000). The image must bind 0.0.0.0 on that
    # port while retaining 8000 as the Docker Compose/local default.
    assert "ENV PORT=8000" in dockerfile
    assert "${PORT:-8000}" in dockerfile
    assert "--host 0.0.0.0" in dockerfile
    assert "--workers 1" in dockerfile
    assert "os.environ.get('PORT', '8000')" in dockerfile
    assert "http://127.0.0.1:" in dockerfile
    assert "/health" in dockerfile


def test_render_blueprint_uses_paid_single_backend_and_free_static_frontend() -> None:
    blueprint = (ROOT / "render.yaml").read_text(encoding="utf-8")

    assert "name: pulseguard-api" in blueprint
    assert "runtime: docker" in blueprint
    assert "plan: 0.5c-512mb" in blueprint
    assert "healthCheckPath: /readyz" in blueprint
    assert "name: pulseguard-web" in blueprint
    assert "runtime: static" in blueprint
    assert "source: /*" in blueprint
    assert "destination: /index.html" in blueprint
    assert "connect-src 'self' https://pulseguard-api.onrender.com;" in blueprint
    assert "__PULSEGUARD_CONNECT_SRC__" not in blueprint
    # Secrets are prompted/generated in Render, never committed as literals.
    assert "key: MONGODB_URI\n        sync: false" in blueprint
    assert "key: SYSTEM_SMTP_PASSWORD\n        sync: false" in blueprint
    assert "key: JWT_SECRET\n        generateValue: true" in blueprint
    assert "key: SECRET_ENCRYPTION_KEYS\n        generateValue: true" in blueprint


def test_render_blueprint_env_names_match_settings_and_urls() -> None:
    blueprint = (ROOT / "render.yaml").read_text(encoding="utf-8")
    api_section, web_section = blueprint.split("name: pulseguard-web", 1)
    api_section = api_section.split("name: pulseguard-api", 1)[1]

    accepted_env_names = set()
    for name, field in Settings.model_fields.items():
        accepted_env_names.add(name.lower())
        alias = field.validation_alias
        if isinstance(alias, str):
            accepted_env_names.add(alias.lower())

    api_keys = re.findall(r"^\s*-\s*key:\s*(\S+)", api_section, re.M)
    assert api_keys
    assert set(key.lower() for key in api_keys) <= accepted_env_names
    assert "CORS_ALLOW_ORIGINS" in api_keys
    assert "TRUSTED_PROXY_CIDRS" not in api_keys
    assert "CORS_ALLOWED_ORIGINS" not in blueprint

    web_keys = re.findall(r"^\s*-\s*key:\s*(\S+)", web_section, re.M)
    assert set(web_keys) == {"NODE_VERSION", "VITE_API_BASE_URL"}

    api_url = re.search(
        r"key: VITE_API_BASE_URL\s+value:\s*(\S+)", web_section
    ).group(1)
    web_url = re.search(
        r"key: APP_BASE_URL\s+value:\s*(\S+)", api_section
    ).group(1)
    cors_origin = re.search(
        r"key: CORS_ALLOW_ORIGINS\s+value:\s*(\S+)", api_section
    ).group(1)
    trusted_host = re.search(
        r"key: TRUSTED_HOSTS\s+value:\s*(\S+)", api_section
    ).group(1)

    assert api_url == "https://pulseguard-api.onrender.com"
    assert web_url == cors_origin == "https://pulseguard-web.onrender.com"
    assert trusted_host == "pulseguard-api.onrender.com"
    assert f"connect-src 'self' {api_url};" in blueprint
    assert "rootDir: frontend" in blueprint
    assert "staticPublishPath: ./dist" in blueprint
    assert "buildCommand: npm ci && npm run build" in blueprint
    assert "autoDeployTrigger: commit" in blueprint
    assert "region: oregon" in blueprint


def _configure_production_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, field in Settings.model_fields.items():
        monkeypatch.delenv(name, raising=False)
        alias = field.validation_alias
        if isinstance(alias, str):
            monkeypatch.delenv(alias, raising=False)
    monkeypatch.delenv("CORS_ALLOWED_ORIGINS", raising=False)

    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("SINGLE_INSTANCE_ATTESTED", "true")
    monkeypatch.setenv("DEBUG", "false")
    monkeypatch.setenv("OTP_CONSOLE_FALLBACK", "false")
    monkeypatch.setenv("MONGODB_URI", "mongodb://user:pass@example.invalid:27017")
    monkeypatch.setenv("JWT_SECRET", "j" * 32)
    monkeypatch.setenv(
        "SECRET_ENCRYPTION_KEYS",
        base64.b64encode(b"k" * 32).decode("ascii"),
    )
    monkeypatch.setenv("CORS_ALLOW_ORIGINS", "https://pulseguard-web.onrender.com")
    monkeypatch.setenv("TRUSTED_HOSTS", "pulseguard-api.onrender.com")
    monkeypatch.setenv("APP_BASE_URL", "https://pulseguard-web.onrender.com")


def test_settings_exact_production_env_names_are_parsed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_production_env(monkeypatch)

    settings = Settings()

    assert settings.app_env == "production"
    assert settings.cors_allow_origins == "https://pulseguard-web.onrender.com"
    assert settings.trusted_hosts == "pulseguard-api.onrender.com"
    assert settings.app_base_url == "https://pulseguard-web.onrender.com"
    assert settings.trusted_proxy_cidrs == ""
    assert settings.single_instance_attested is True


def test_misspelled_cors_env_name_fails_closed_in_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_production_env(monkeypatch)
    monkeypatch.delenv("CORS_ALLOW_ORIGINS", raising=False)
    monkeypatch.setenv(
        "CORS_ALLOWED_ORIGINS", "https://pulseguard-web.onrender.com"
    )

    with pytest.raises(ValidationError):
        Settings()
    with pytest.raises(ValueError, match="Invalid backend configuration"):
        load_settings()
