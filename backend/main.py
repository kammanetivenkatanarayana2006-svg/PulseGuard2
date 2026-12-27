"""FastAPI application entry point for PulseGuard.

This module wires application metadata, lifespan handling, the
existing MongoDB lifecycle, scheduler lifecycle (including monitor-job
reconciliation and notification-delivery registration), middleware,
error handlers, the liveness endpoint, and all API routers
(authentication, OTP, monitors, agent, incidents, analytics,
dashboard, public status, and notifications).
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager, suppress
from contextvars import ContextVar
from typing import Any, Awaitable, Callable, Optional

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse

request_id_var: ContextVar[str] = ContextVar("pulseguard_request_id", default="-")
logger = logging.getLogger("pulseguard")


class _RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:  # type: ignore[override]
        record.request_id = request_id_var.get()  # type: ignore[attr-defined]
        return True


def _configure_logging() -> None:
    root = logging.getLogger()
    if not root.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s request_id=%(request_id)s %(message)s")
        )
        handler.addFilter(_RequestIdFilter())
        root.addHandler(handler)
        root.setLevel(logging.INFO)

from backend.agent import router as agent_router
from backend.admin import public_router as admin_public_router
from backend.admin import router as admin_router
from backend.aggregation_service import register_daily_aggregation_job
from backend.account import router as account_router
from backend.auth import router as auth_router
from backend.analytics import router as analytics_router
from backend.config import Settings, load_settings
from backend.dashboard import router as dashboard_router
from backend.database import get_database, initialize_database, shutdown_database
from backend.errors import _unhandled_error_handler, register_error_handlers
from backend.incidents import router as incidents_router
from backend.intelligence import router as intelligence_router
from backend.login_email import register_login_email_retry_job
from backend.aiops import router as aiops_router
from backend.remediation import register_remediation_job
from backend.remediation import router as remediation_router
from backend.monitor_jobs import reconcile_monitor_jobs
from backend.monitors import router as monitors_router
from backend.notification_service import (
    register_notification_delivery_job,
    router as notifications_router,
)
from backend.notification_settings import router as notification_settings_router
from backend.otp import router as otp_router
from backend.password_reset import router as password_reset_router
from backend.rate_limit import (
    RateLimitExceeded,
    RateLimiter,
    client_identity,
    parse_trusted_proxy_cidrs,
    rule_for_path,
)
from backend.monitoring import configure_monitoring_runtime, shutdown_monitoring_runtime
from backend.scheduler import is_scheduler_running, shutdown_scheduler, start_scheduler
from backend.status import router as status_router

def _apply_security_headers(request: Request, response: Any) -> None:
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if request.url.path.startswith("/api/"):
        # Authenticated API payloads must never sit in a shared cache.
        response.headers.setdefault("Cache-Control", "no-store")
    # Tight CSP for JSON API/status responses; interactive docs keep theirs.
    if request.url.path not in {"/docs", "/redoc", "/openapi.json"} and not request.url.path.startswith("/docs"):
        response.headers.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")


class _BodySizeLimitMiddleware:
    """Bound actual received body bytes, independent of declared headers.

    The hardening middleware's ``Content-Length`` fast path cannot cover
    chunked or length-less bodies, which downstream parsers would buffer
    unboundedly. This ASGI layer counts every ``http.request`` chunk as
    it arrives and rejects with the standard 413 envelope as soon as the
    configured limit is exceeded, before any handler runs. Bodies within
    the limit are buffered (bounded by the configured maximum, at most
    ``Settings.max_request_body_bytes``) and replayed unchanged, so
    downstream semantics are preserved. Registered inside CORS and the
    hardening middleware so its 413 still receives CORS headers, the
    request ID, and the security-header set on the way out.
    """

    def __init__(self, app: Any, *, limit: int) -> None:
        self.app = app
        self.limit = limit

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        body = bytearray()
        while True:
            message = await receive()
            message_type = message.get("type")
            if message_type == "http.disconnect":
                return
            if message_type != "http.request":
                # Unexpected pre-body message: stop consuming and let the
                # downstream app fail closed on its own terms.
                break
            body.extend(message.get("body", b""))
            if len(body) > self.limit:
                response = JSONResponse(
                    status_code=413,
                    content={
                        "error": {
                            "code": "payload_too_large",
                            "message": "Request body is too large.",
                        }
                    },
                )
                await response(scope, receive, send)
                return
            if not message.get("more_body"):
                break

        replayed = bytes(body)
        sent_first = False

        async def _replay_receive() -> dict[str, Any]:
            nonlocal sent_first
            if not sent_first:
                sent_first = True
                return {"type": "http.request", "body": replayed, "more_body": False}
            return await receive()

        await self.app(scope, _replay_receive, send)


DatabaseInitializer = Callable[[], Awaitable[Any]]
DatabaseShutdown = Callable[[], Awaitable[None]]
SchedulerStarter = Callable[[], Awaitable[Any]]
SchedulerShutdown = Callable[[], Awaitable[None]]
MonitorJobsReconciler = Callable[[Any], Awaitable[Any]]
NotificationJobRegistrar = Callable[[Any, Any], Awaitable[Any]]
AggregationJobRegistrar = Callable[[Any, Any], Awaitable[Any]]
RemediationJobRegistrar = Callable[[Any, Any], Awaitable[Any]]
LoginEmailJobRegistrar = Callable[[Any, Any], Awaitable[Any]]


def create_app(
    *,
    settings: Optional[Settings] = None,
    database_initializer: Optional[DatabaseInitializer] = None,
    database_shutdown: Optional[DatabaseShutdown] = None,
    scheduler_starter: Optional[SchedulerStarter] = None,
    scheduler_shutdown: Optional[SchedulerShutdown] = None,
    monitor_jobs_reconciler: Optional[MonitorJobsReconciler] = None,
    notification_job_registrar: Optional[NotificationJobRegistrar] = None,
    aggregation_job_registrar: Optional[AggregationJobRegistrar] = None,
    remediation_job_registrar: Optional[RemediationJobRegistrar] = None,
    login_email_job_registrar: Optional[LoginEmailJobRegistrar] = None,
) -> FastAPI:
    """Create and configure a PulseGuard FastAPI application.

    Args:
        settings: Optional resolved settings instance. When omitted,
            settings are loaded from environment variables.
        database_initializer: Optional async database initializer used
            by tests. Defaults to the reviewed database lifecycle.
        database_shutdown: Optional async database shutdown callable
            used by tests. Defaults to the reviewed database lifecycle.
        scheduler_starter: Optional async scheduler starter used by
            tests. Defaults to the process-local scheduler lifecycle.
        scheduler_shutdown: Optional async scheduler shutdown callable
            used by tests. Defaults to the process-local scheduler lifecycle.
        monitor_jobs_reconciler: Optional async reconciler used by tests.
            It receives the exact scheduler instance returned by the
            scheduler starter. Defaults to ``reconcile_monitor_jobs``.
        notification_job_registrar: Optional async registrar used by tests.
            It receives the started scheduler and resolved settings.
            Defaults to ``register_notification_delivery_job``.
        aggregation_job_registrar: Optional async registrar used by tests.
            Defaults to ``register_daily_aggregation_job``; skipped
            when the started scheduler is None or has no ``add_job``.
    """

    resolved_settings = settings if settings is not None else load_settings()

    async def _initialize_database() -> Any:
        mongodb_uri = (
            resolved_settings.mongodb_uri.get_secret_value()
            if resolved_settings.mongodb_uri is not None
            else None
        )
        return await initialize_database(
            mongodb_uri,
            resolved_settings.mongodb_database,
        )

    initializer = database_initializer or _initialize_database
    shutdown = database_shutdown or shutdown_database
    start_sched = scheduler_starter or start_scheduler
    stop_sched = scheduler_shutdown or shutdown_scheduler
    reconcile = monitor_jobs_reconciler or reconcile_monitor_jobs
    register_notifications = (
        notification_job_registrar or register_notification_delivery_job
    )
    register_aggregation = aggregation_job_registrar or register_daily_aggregation_job
    register_remediation = remediation_job_registrar or register_remediation_job
    register_login_emails = login_email_job_registrar or register_login_email_retry_job

    async def _shutdown_http_quietly() -> None:
        try:
            await shutdown_monitoring_runtime()
        except BaseException:
            pass

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> Any:
        # A database failure aborts startup before the scheduler is touched.
        await initializer()
        # Shared monitoring HTTP client (Prompt 2): created only after
        # the database is ready; closed scheduler -> HTTP -> database.
        _app.state.http_client = configure_monitoring_runtime(resolved_settings)

        scheduler_started = False
        try:
            started_scheduler = await start_sched()
            scheduler_started = True
            # Reconcile against the exact instance returned by startup.
            await reconcile(started_scheduler)
            await register_notifications(started_scheduler, resolved_settings)
            if started_scheduler is not None and hasattr(started_scheduler, "add_job"):
                await register_aggregation(started_scheduler, resolved_settings)
                await register_remediation(started_scheduler, resolved_settings)
                await register_login_emails(started_scheduler, resolved_settings)
        except BaseException:
            # Cleanup order is scheduler, HTTP client, database. Cleanup
            # failures (including cancellation) must not replace the
            # original startup failure.
            if scheduler_started:
                try:
                    await stop_sched()
                except asyncio.CancelledError:
                    pass
                except Exception:
                    pass
            await _shutdown_http_quietly()
            try:
                await shutdown()
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
            raise
        try:
            yield
        except BaseException:
            # A primary application exception is already active: always
            # attempt scheduler then database cleanup, but never let a
            # cleanup failure (including cancellation) replace it.
            try:
                await stop_sched()
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
            await _shutdown_http_quietly()
            try:
                await shutdown()
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
            raise

        cleanup_cancelled = None
        scheduler_error: Optional[BaseException] = None
        try:
            await stop_sched()
        except asyncio.CancelledError as exc:
            cleanup_cancelled = exc
        except Exception as exc:
            scheduler_error = exc
        try:
            await shutdown_monitoring_runtime()
            _app.state.http_client = None
        except asyncio.CancelledError as exc:
            if cleanup_cancelled is None:
                cleanup_cancelled = exc
        except Exception as exc:
            if scheduler_error is None and cleanup_cancelled is None:
                scheduler_error = exc
        try:
            await shutdown()
        except asyncio.CancelledError as exc:
            if cleanup_cancelled is None:
                cleanup_cancelled = exc
        except Exception as exc:
            if scheduler_error is None and cleanup_cancelled is None:
                scheduler_error = exc
        if cleanup_cancelled is not None:
            raise cleanup_cancelled
        if scheduler_error is not None:
            raise scheduler_error

    _production = resolved_settings.app_env == "production"
    application = FastAPI(
        title=resolved_settings.app_name,
        version="0.1.0",
        description="PulseGuard API",
        lifespan=lifespan,
        # API documentation is a development aid: never expose it in production.
        docs_url=None if _production else "/docs",
        redoc_url=None if _production else "/redoc",
        openapi_url=None if _production else "/openapi.json",
    )
    _configure_logging()
    _web_concurrency = os.environ.get("WEB_CONCURRENCY", "")
    if _web_concurrency.isdigit() and int(_web_concurrency) > 1:
        logger.warning(
            "WEB_CONCURRENCY=%s detected: PulseGuard supports exactly one backend process "
            "(process-local scheduler/rate limiter). Multi-worker deployment would duplicate schedulers.",
            _web_concurrency,
        )
    application.state.settings = resolved_settings
    application.state.http_client = None
    application.state.rate_limiter = RateLimiter()
    trusted_proxy_cidrs = parse_trusted_proxy_cidrs(
        resolved_settings.trusted_proxy_cidrs
    )

    @application.middleware("http")
    async def _rate_limit_middleware(request: Request, call_next: Any) -> Any:
        if request.method == "OPTIONS":
            return await call_next(request)
        selected = rule_for_path(request.url.path)
        if selected is None:
            return await call_next(request)
        scope, rule = selected
        identity = client_identity(
            request,
            trusted_proxy_cidrs=trusted_proxy_cidrs,
        )
        try:
            await application.state.rate_limiter.check(f"{scope}:{identity}", rule)
        except RateLimitExceeded as exc:
            return JSONResponse(
                status_code=429,
                content={
                    "error": {
                        "code": "rate_limit_exceeded",
                        "message": "Too many requests.",
                    }
                },
                headers={"Retry-After": str(exc.retry_after)},
            )
        return await call_next(request)

    # Actual-bytes body bound. Registered before TrustedHost/CORS/the
    # hardening middleware so it sits inside them: its 413 responses
    # still pass back out through CORS and hardening.
    application.add_middleware(
        _BodySizeLimitMiddleware, limit=resolved_settings.max_request_body_bytes
    )

    cors_origins = [
        origin.strip()
        for origin in resolved_settings.cors_allow_origins.split(",")
        if origin.strip()
    ]
    if resolved_settings.trusted_hosts:
        application.add_middleware(
            TrustedHostMiddleware,
            allowed_hosts=[h.strip() for h in resolved_settings.trusted_hosts.split(",") if h.strip()],
        )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=resolved_settings.cors_allow_credentials,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
        # The frontend reads Retry-After (rate-limit UX) and may surface
        # the request ID in diagnostics; neither is CORS-safelisted.
        expose_headers=["Retry-After", "X-Request-ID"],
    )

    # Registered last so it is the outermost HTTP middleware: every response
    # returned by CORS, TrustedHost, the rate limiter, or the exception
    # handlers (including 429/400/413/500 short-circuits) receives the same
    # request ID and security headers as normal API responses.
    @application.middleware("http")
    async def _hardening_middleware(request: Request, call_next: Any) -> Any:
        """Request correlation, body-size bound, security headers, access log.

        Query strings, bodies, and auth headers are never logged.
        """
        incoming_id = request.headers.get("x-request-id", "")
        request_id = incoming_id if 0 < len(incoming_id) <= 128 else uuid.uuid4().hex
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        status_code: Any = "-"
        try:
            content_length = request.headers.get("content-length")
            # Any all-digit value longer than 18 digits exceeds every
            # permitted limit; compare by length so int() can neither
            # overflow Python's digit-conversion cap nor raise here.
            declared_too_large = (
                content_length is not None
                and content_length.isdigit()
                and (
                    len(content_length) > 18
                    or int(content_length) > resolved_settings.max_request_body_bytes
                )
            )
            if declared_too_large:
                response = JSONResponse(
                    status_code=413,
                    content={"error": {"code": "payload_too_large", "message": "Request body is too large."}},
                )
                status_code = response.status_code
                _apply_security_headers(request, response)
                response.headers["X-Request-ID"] = request_id
                return response
            try:
                response = await call_next(request)
            except Exception as exc:
                # FastAPI's Exception handler runs in ServerErrorMiddleware,
                # outside user middleware. Render the same standard envelope
                # here so 500 responses also receive security headers and the
                # request ID (CancelledError/BaseException still propagate).
                logger.exception("Unhandled application error")
                response = _unhandled_error_handler(request, exc)
            status_code = response.status_code
            _apply_security_headers(request, response)
            response.headers["X-Request-ID"] = request_id
            return response
        finally:
            duration_ms = round((time.perf_counter() - started) * 1000, 1)
            logger.info("http method=%s path=%s status=%s duration_ms=%s", request.method, request.url.path, status_code, duration_ms)
            request_id_var.reset(token)

    register_error_handlers(application)
    application.include_router(auth_router)
    application.include_router(admin_router)
    application.include_router(admin_public_router)
    application.include_router(account_router)
    application.include_router(otp_router)
    application.include_router(password_reset_router)
    application.include_router(agent_router)
    application.include_router(dashboard_router)
    application.include_router(incidents_router)
    application.include_router(analytics_router)
    application.include_router(intelligence_router)
    application.include_router(aiops_router)
    application.include_router(remediation_router)
    application.include_router(status_router)
    application.include_router(monitors_router)
    application.include_router(notification_settings_router)
    application.include_router(notifications_router)

    @application.get("/health", tags=["health"], summary="Application liveness")
    async def health() -> dict[str, str]:
        """Return a minimal liveness response without readiness claims."""

        return {"status": "ok"}

    @application.get("/readyz", tags=["health"], summary="Application readiness")
    async def readyz() -> JSONResponse:
        """Report dependency readiness without exposing internal details.

        Ready only when MongoDB answers a ping (bounded timeout) and
        the process-local scheduler is running. Docker/SMTP state is
        deliberately not part of readiness: remediation and mail are
        optional capabilities whose absence must not fail readiness.
        """
        checks: dict[str, bool] = {}
        try:
            await asyncio.wait_for(get_database().command("ping"), timeout=2.0)
            checks["database"] = True
        except Exception:
            checks["database"] = False
        checks["scheduler"] = bool(is_scheduler_running())
        ready = all(checks.values())
        return JSONResponse(
            status_code=200 if ready else 503,
            content={"status": "ready" if ready else "not_ready", "checks": checks},
        )

    return application


app = create_app()

__all__ = ["app", "create_app"]
