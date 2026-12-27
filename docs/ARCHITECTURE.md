# PulseGuard System Architecture

> **Document note:** This file preserves the original Phase 2 design document below for historical context. The section immediately following describes the **implemented** system as verified against `backend/`, `frontend/`, `agent/`, `docker-compose*.yml`, and `frontend/nginx.conf`. Where the legacy design text differs, the implemented section is authoritative.

## Implemented Architecture (Verified Against Source)

### Verified runtime topology and trust boundaries

- **Frontend:** React 18 + Vite SPA (`frontend/src`) using an axios client with the short-lived JWT stored in `sessionStorage` (`pulseguard.access_token`). Production assets are served by nginx 1.27 in the frontend image with SPA fallback, immutable asset caching, and security headers. The nginx `Content-Security-Policy` `connect-src` is rendered at image build time from the public `VITE_API_BASE_URL` build arg (`frontend/scripts/render-nginx-config.mjs`): `'self'` plus the configured API's exact `scheme://host[:port]` origin, never a broad `http:`/`https:` allowlist. Local Vite development does not use this nginx config.
- **Backend:** FastAPI on Python 3.11, run as a single process with one uvicorn worker (`backend/Dockerfile`). Middleware provides request correlation (`X-Request-ID`), bounded request bodies, security headers, CORS, optional `TrustedHostMiddleware`, and process-local rate limiting. Routers cover auth/OTP, account management, monitors, incidents, analytics, dashboard, intelligence, AIOps, remediation, notifications, public status, and agent ingestion.
- **Persistence:** MongoDB Atlas via `pymongo`'s async API (`AsyncMongoClient`), with idempotent index creation at startup, TTL indexes, and multi-document transactions for monitor/incident, notification, and telemetry paths.
- **Scheduler and background work:** one process-local `AsyncIOScheduler` inside the backend process. Monitor check jobs, notification delivery polling, daily aggregation, remediation evaluation, and login-email retry all run in-process; there is no distributed coordination, so production requires `SINGLE_INSTANCE_ATTESTED=true`.
- **External integrations:** MongoDB Atlas, the configured system SMTP server (for OTP and incident/login email), Telegram Bot API, user webhook destinations, monitored HTTP(S) targets, and an **optional** host Docker socket adapter for remediation (disabled by default; enabled only through explicit configuration and the Compose `docker-compose.docker.yaml` overlay).

```mermaid
flowchart LR
    subgraph Browser["Browser"]
        SPA["React 18 + Vite SPA<br/>axios API client<br/>Bearer token in sessionStorage"]
    end

    subgraph Static["Frontend deployment"]
        NGINX["nginx static dist<br/>SPA fallback<br/>security headers<br/>CSP connect-src = self + built API origin"]
    end

    subgraph Backend["Backend: one process, one worker"]
        API["FastAPI routers<br/>auth, OTP, account, monitors, incidents,<br/>analytics, dashboard, intelligence, AIOps,<br/>remediation, notifications, status, agent"]
        MW["Middleware<br/>request ID, body limit, TrustedHost, CORS,<br/>process-local rate limiter, security headers"]
        SCHED["APScheduler AsyncIOScheduler<br/>process-local jobs"]
        CHECK["Monitoring engine<br/>httpx, SSRF-safe DNS/IP pinning, redirects"]
        MAIL["System mailer<br/>SMTP with verified STARTTLS"]
        DOCKADAPT["Optional Docker adapter<br/>inspect + restart mapped containers"]
    end

    subgraph External["External services / integrations"]
        MONGO[("MongoDB Atlas<br/>PyMongo Async")]
        TARGET["Monitored HTTP(S) endpoints"]
        SMTP["System SMTP / Gmail"]
        TELEGRAM["Telegram Bot API"]
        WEBHOOK["Webhook destinations"]
        DOCKERD["Docker Engine socket<br/>opt-in overlay only"]
    end

    SPA -->|static assets| NGINX
    SPA -->|HTTPS REST /api + Authorization| MW
    MW --> API
    API --> MONGO
    SCHED --> API
    SCHED --> CHECK
    CHECK -->|pinned-IP requests| TARGET
    CHECK --> MONGO
    API --> MAIL
    MAIL --> SMTP
    API --> TELEGRAM
    API --> WEBHOOK
    API --> DOCKADAPT
    DOCKADAPT --> DOCKERD
    API -->|security headers / JSON envelope| MW
```

### Authentication and authorization flow

- Passwords are hashed with Argon2id (`backend/security.py`); login uses a dummy hash for unknown accounts to keep timing consistent.
- A successful password login or verified email OTP issues a single short-lived HS256 JWT (default 15 minutes) containing `sub`, `role`, `iat`, `exp`, `tv` (token version), and `jti`.
- Every authenticated request verifies signature/expiry, checks the process-local logout revocation list, reloads the user, and compares the stored `token_version` and authoritative database `role`. A password change or verified email change bumps `token_version`, invalidating outstanding sessions.
- Email OTP (`backend/otp.py`) creates a six-digit code for an existing account, stores only an HMAC-SHA256 hash keyed by `JWT_SECRET`, expires after 5 minutes, allows 3 verification attempts, and enforces a 30-second resend cooldown. Unknown/invalid recipients get the same generic response. OTP email goes through the centralized system SMTP mailer; the console fallback logs codes only in non-production and is rejected at startup when `APP_ENV=production`.
- Frontend route guards: `ProtectedRoute` requires an authenticated session, `PublicOnlyRoute` redirects authenticated users away from auth pages, and `RoleRoute` gates admin-only views from the server-provided user role.

```mermaid
sequenceDiagram
    participant U as Browser SPA
    participant A as FastAPI auth/OTP/account routers
    participant DB as MongoDB
    participant SMTP as System SMTP
    participant G as Route guards

    U->>A: POST /api/auth/register
    A->>A: Hash password with Argon2id
    A->>DB: Insert user with unique username/email

    alt Password login
        U->>A: POST /api/auth/login
        A->>DB: Load user + verify Argon2id hash
    else Email OTP login
        U->>A: POST /api/auth/send-otp
        A->>DB: Store HMAC-SHA256 code hash (5 min TTL)
        A->>SMTP: Send six-digit code (verified STARTTLS)
        U->>A: POST /api/auth/verify-otp
        A->>DB: Atomic attempt increment + constant-time hash compare + consume
    end

    A->>A: Sign HS256 JWT (sub, role, iat, exp, tv, jti)
    A-->>U: access_token + expires_in
    U->>G: Store token in sessionStorage, apply ProtectedRoute/PublicOnlyRoute/RoleRoute

    U->>A: API request with Authorization: Bearer token
    A->>A: Verify JWT signature/expiry and process-local revocation list
    A->>DB: Load user, compare stored token_version and role
    alt valid
        A-->>U: Authorized response
    else revoked, expired, changed credentials, or role mismatch
        A-->>U: 401 invalid_token
    end

    Note over A,DB: Password/email change bumps token_version.<br/>Logout revocation is process-local and lost on restart.
```

### Monitoring and incident lifecycle

- A scheduled monitor job or manual `POST /api/monitors/{monitor_id}/check-now` calls `execute_and_persist_monitor_check` (`backend/check_service.py`), which re-verifies ownership and skips `PAUSED` monitors.
- The monitoring engine performs an SSRF-safe HTTP(S) check with pinned resolved IPs, redirect validation (max 5), timeout, status-code policy (`success`/`failure`/`neutral`), optional response assertions, and TLS/security-header audit fields.
- A `ping_logs` document is inserted before the transactional transition; `ping_logs.checked_at` has a 30-day TTL.
- In one MongoDB transaction, the monitor status/counters/last-check fields are updated using a monotonic ordering tuple, then incident transitions are applied. A failure streak reaching `consecutive_failure_threshold` opens an incident (partial unique index permits at most one `OPEN` incident per monitor); the first successful or neutral check resolves the open incident and records `end_time`/`downtime_seconds`.
- Opening and resolving an incident create pending notification rows for eligible channels inside the same transaction.

```mermaid
flowchart TD
    TRIGGER["Scheduled monitor:<id> job<br/>or POST /api/monitors/{id}/check-now"] --> GUARD["execute_and_persist_monitor_check<br/>owner check + PAUSED guard"]
    GUARD --> CHECK["execute_monitor_check<br/>pinned IP, timeout, redirects <= 5,<br/>status classification, assertions,<br/>TLS/security headers"]
    CHECK --> PING["insert ping_logs<br/>30-day TTL"]
    PING --> TX{"MongoDB transaction"}
    TX --> MON["update monitor status UP/DOWN<br/>consecutive_failed_checks<br/>last_checked_at ordering tuple"]
    MON --> THRESH{"status DOWN and failure streak<br/>>= consecutive_failure_threshold?"}
    THRESH -->|yes, no OPEN incident| OPEN["create OPEN incident<br/>unique partial index: one OPEN per monitor"]
    OPEN --> NOTIF1["create pending downtime notifications<br/>same transaction"]
    THRESH -->|no| DONE["commit"]
    MON --> RECOVER{"status UP and OPEN incident exists?"}
    RECOVER -->|yes| RESOLVE["resolve incident<br/>end_time, downtime_seconds"]
    RESOLVE --> NOTIF2["create pending recovery notifications<br/>same transaction"]
    RECOVER -->|no| DONE
```

### Scheduler and database interaction

- Startup order in the FastAPI lifespan: initialize database and indexes, create the shared monitoring HTTP client, start the single `AsyncIOScheduler`, then reconcile monitor jobs and register background jobs.
- `reconcile_monitor_jobs` scans `monitors`, creates/reschedules `monitor:<id>` interval jobs for active monitors, removes jobs for paused/deleted monitors, and rolls back partial scheduler failures using APScheduler public APIs.
- Each monitor has an in-process execution guard (`monitor_execution_guard`) in addition to APScheduler `max_instances=1`.
- `GET /readyz` returns 200 only when a bounded (2 s) MongoDB ping succeeds and the scheduler reports running; Docker/SMTP availability is intentionally excluded from readiness.

```mermaid
flowchart LR
    LIFESPAN["FastAPI lifespan startup"] --> INIT["initialize_database + ensure_indexes<br/>idempotent unique/TTL indexes"]
    INIT --> SCHEDSTART["start_scheduler<br/>one AsyncIOScheduler"]
    SCHEDSTART --> RECON["reconcile_monitor_jobs<br/>monitors collection -> monitor:<id> interval jobs"]
    SCHEDSTART --> NOTIFJOB["notification delivery poll job"]
    SCHEDSTART --> AGGJOB["daily aggregation job"]
    SCHEDSTART --> REMJOB["remediation evaluation job (1 min)"]
    SCHEDSTART --> LOGINJOB["login-email retry job"]
    RECON --> MONGO[("MongoDB Atlas")]
    NOTIFJOB --> MONGO
    AGGJOB --> MONGO
    REMJOB --> MONGO
    LOGINJOB --> MONGO
    SCHEDSTART -.-> SINGLE["Process-local only:<br/>no leader election, no distributed lock<br/>SINGLE_INSTANCE_ATTESTED=true in production"]
    READY["GET /readyz"] --> PROBE["MongoDB ping (2 s) + scheduler.running"] --> MONGO
```

### AIOps and analytics

- `aggregation_service` recomputes `monitor_daily_stats` for UTC days from `ping_logs` (upsert by `monitor_id`+`date`; 90-day TTL; quality/coverage flags; empty days write no record).
- Statistical engines are pure, deterministic, and I/O-free: `baseline_engine` (winsorized median/MAD baseline), `anomaly_detector` (robust z-score thresholds and severity/grouping), `correlation_engine`, and `predictor` (velocity/trend). There are **no external AI/LLM calls** in the backend.
- `intelligence.py` exposes daily analytics, SLA (uptime, Apdex, error budget, MTTR), prediction, security audit history, and agent metric/latest views. `aiops.py` exposes active/list/detail anomalies, baselines, correlations, and incident intelligence by composing stored ping logs, incidents, and agent metrics with those engines.

```mermaid
flowchart LR
    PINGS["ping_logs (30-day TTL)"] --> AGG["aggregation_service<br/>daily monitor_daily_stats (90-day TTL)"]
    PINGS --> INTEL["intelligence router<br/>daily analytics, SLA/Apdex/error budget/MTTR,<br/>prediction, security history, agent metrics/latest"]
    AGENTM["agent_metrics (30-day TTL)"] --> INTEL
    STATS["monitor_daily_stats"] --> INTEL
    INCIDENTS["incidents"] --> AIOPS["aiops router<br/>anomalies, baselines, correlations,<br/>incident intelligence"]
    PINGS --> AIOPS
    AGENTM --> AIOPS
    INTEL --> PRED["predictor<br/>velocity / trend"]
    AIOPS --> BASE["baseline_engine<br/>winsorized median/MAD"]
    AIOPS --> ANOM["anomaly_detector<br/>robust z-score"]
    AIOPS --> CORR["correlation_engine"]
    AIOPS --> PRED
    NOTE["Pure statistical computation only:<br/>no external AI/LLM integration"]
```

### Remediation approval and execution

- Remediation is opt-in per monitor policy and disabled/`dry_run` by default. A global `REMEDIATION_KILL_SWITCH` (Compose defaults it to `true`) blocks every evaluation/trigger/execution path server-side.
- `evaluate_trigger` checks policy enablement, circuit breaker, maintenance window, cooldown/attempt limits, and evidence (open incident, consecutive failures, and 1-hour anomaly severity). It atomically claims a cooldown/attempt and creates an execution with a unique nonce and idempotency key.
- Actions that require approval enter `AWAITING_APPROVAL`; the owner can approve (`APPROVED`) or reject (`CANCELLED`), with approval expiry. Otherwise the execution starts as `PENDING`.
- `run_execution` acquires a fenced lease and heartbeat (`state=RUNNING`), rechecks policy/account state, builds an execution envelope, and signs it with dedicated `REMEDIATION_SIGNING_KEY(S)` (never the JWT secret). Real (non-dry-run) execution fails closed if no signing key is configured.
- `dry_run=true` never calls an adapter and ends `SUCCEEDED` (`succeeded_dry_run`). Real execution calls the configured adapter (`restart_service` is the Docker adapter; other catalog actions report `adapter_not_configured`). After a successful real call, state is `VERIFICATION_PENDING` until post-execution monitoring evidence verifies recovery (`VERIFIED`); failures/timeouts/lost leases become `FAILED`/`TIMED_OUT`/`CANCELLED` with safe categories.
- The Docker adapter is disabled by default. The socket is mounted into the **backend only** by the explicit `docker-compose.docker.yaml` Compose override and can restart only server-mapped, correctly labelled containers.

```mermaid
flowchart TD
    EVAL["Scheduled remediation evaluation (1 min)<br/>or POST /api/monitors/{id}/remediation-executions/evaluate"] --> GATES["evaluate_trigger<br/>kill switch, policy enabled, circuit breaker,<br/>maintenance window, cooldown/attempt claim"]
    GATES -->|not eligible| NONE["No execution created"]
    GATES -->|evidence met| CREATE["create execution<br/>nonce + idempotency key + policy_version"]
    CREATE --> APPROVAL{"require human approval?"}
    APPROVAL -->|yes| WAIT["AWAITING_APPROVAL"]
    APPROVAL -->|no| PENDING["PENDING"]
    WAIT -->|owner approves| APPROVED["APPROVED"]
    WAIT -->|owner rejects / approval expires| CANCELLED["CANCELLED"]
    APPROVED --> RUN["run_execution<br/>fenced lease + heartbeat, state=RUNNING"]
    PENDING --> RUN
    RUN --> DRY{"dry_run?"}
    DRY -->|yes| OKDRY["SUCCEEDED<br/>no adapter invoked"]
    DRY -->|no| SIGN{"dedicated signing key configured?"}
    SIGN -->|no| FAILSIGN["FAILED<br/>signing_not_configured"]
    SIGN -->|yes| ADAPTER["HMAC-signed envelope -> adapter<br/>Docker restart_service for mapped container<br/>or adapter_not_configured"]
    ADAPTER -->|success| VERIFYP["VERIFICATION_PENDING"]
    VERIFYP --> RECOVERY{"monitoring evidence verifies recovery?"}
    RECOVERY -->|yes| VERIFIED["VERIFIED"]
    RECOVERY -->|no / timeout| FAILED["FAILED / TIMED_OUT"]
    ADAPTER -->|error, timeout, lost lease| FAILED
```

### Notification delivery

- Incident downtime/recovery events create pending rows in `notifications` for eligible channels (email, Telegram, webhook) in the incident transaction, with an incident `notification_events` marker for idempotency.
- A scheduled poll (`deliver_pending_notifications`) expires stale claim leases, claims pending rows with a lease token, atomically authorizes/renews the claim immediately before the provider call, and finalizes `sent` or `failed` with a safe error code. Incident deliveries are not automatically retried; failures remain visible in notification history.
- Email always uses the centralized system SMTP mailer (`SYSTEM_SMTP_*`) with certificate/hostname-verified STARTTLS. Legacy per-user SMTP settings remain for API compatibility only. Telegram uses the Bot API; webhooks are SSRF-validated and do not follow redirects.
- Post-login welcome/welcome-back email (`login_email.py`) is separate from incident notifications: it uses the centralized mailer, deduplicates by deterministic records, and retries only definitive `smtp_error` failures in a bounded background job (max 4 attempts, exponential backoff); ambiguous `delivery_outcome_unknown` outcomes are never retried automatically.

```mermaid
sequenceDiagram
    participant TX as Incident transaction
    participant DB as MongoDB notifications
    participant POLL as Delivery poll job
    participant PROV as Channel provider
    participant LOGIN as Login-email retry job

    TX->>DB: Insert pending notification rows per eligible channel
    TX->>DB: Add incident notification_events marker
    POLL->>DB: Expire stale claim leases
    POLL->>DB: Claim oldest pending row with lease token
    POLL->>DB: Authorize + renew lease immediately before send
    alt email
        POLL->>PROV: System SMTP (verified STARTTLS)
    else telegram
        POLL->>PROV: Telegram Bot API sendMessage
    else webhook
        POLL->>PROV: SSRF-validated webhook POST (no redirects)
    end
    PROV-->>POLL: Result or safe error
    POLL->>DB: Finalize sent / failed with safe error code

    note over LOGIN: Separate job retries only definitive smtp_error<br/>for login welcome/welcome-back emails (max 4 attempts)
```

### Agent telemetry ingestion

- Each monitor may have one active agent key. The plaintext key (`pgagent_...`) is returned exactly once by `POST /api/monitors/{monitor_id}/agent-key`; only its SHA-256 hash is stored on the monitor. `DELETE` revokes it immediately.
- `agent/pulse_agent.py` is an optional host-side script that sends samples. `POST /api/agent/ingest` authenticates with `X-Agent-Key`, validates payload bounds and clock skew (at most 5 minutes future, 24 hours past), applies the per-IP and per-monitor rate limits, and in one MongoDB transaction fences on the still-matching key and non-paused monitor before inserting an `agent_metrics` row (30-day TTL).
- Agent telemetry is read back through monitor intelligence endpoints (`/agent/metrics`, `/agent/latest`) and feeds anomaly/baseline analysis.

```mermaid
sequenceDiagram
    participant OWNER as Authenticated owner
    participant API as FastAPI agent router
    participant HOST as Host running pulse_agent.py
    participant DB as MongoDB
    participant READ as Monitor intelligence APIs

    OWNER->>API: POST /api/monitors/{id}/agent-key
    API->>DB: Store SHA-256 key hash only
    API-->>OWNER: Plaintext key returned once
    HOST->>API: POST /api/agent/ingest<br/>X-Agent-Key + cpu/ram/disk/net/recorded_at
    API->>API: Validate key prefix/hash, bounds, clock skew, rate limits
    API->>DB: Transaction: verify key hash + monitor not PAUSED + insert agent_metrics
    API-->>HOST: 201 accepted (monitor_id only)
    READ->>DB: Query agent_metrics + ping_logs (30-day TTL)
    OWNER->>API: DELETE /api/monitors/{id}/agent-key
    API->>DB: Clear stored hash (old key rejected immediately)
```

### External integrations and test-only behavior

- **Live external integrations:** MongoDB Atlas, system SMTP (for example Gmail with an app password), Telegram Bot API, user webhooks, monitored target URLs, and the optional Docker Engine socket. These are real code paths but are not exercised against live providers in the default test suite.
- **Test doubles and isolation:** the default backend pytest suite uses `tests/fake_db.py` (in-memory fake MongoDB) and mocked SMTP/Telegram/webhook/Docker transports. Atlas integration tests require `MONGODB_TEST_URI`/`MONGODB_TEST_DATABASE` (database name must contain `test`) and otherwise self-skip. The live Docker test requires `PULSEGUARD_DOCKER_LIVE_TEST=1` plus explicit monitor/container IDs and otherwise self-skips. Frontend default Playwright specs mock API routes in the browser; stateful `e2e-real` specs require a separately started isolated test backend/database on port 8001 and are not part of the default CI workflow.
- **Not implemented / intentionally absent:** distributed scheduler/leader election, distributed rate limiting, refresh tokens, a demo login endpoint (the `DEMO_LOGIN_ENABLED` config flag only reserves intent and is rejected in production), external AI/LLM services, and automatic retry of incident notifications.

---

# Legacy Phase 2 Design Document (Preserved)

- **Status:** Architecture design; notification architecture approved (Task 4.5A), with listed API schema/pagination items still unresolved
- **Version:** 1.0
- **Product:** PulseGuard - API Uptime & Performance Monitoring SaaS
- **Scope:** Architecture and database design only. No implementation code except `backend/database.py`.

## Table of Contents

1. [0. Resolved Architec

tural Decisions](#0-resolved-architectural-decisions)
2. [1. System Overview](#1-system-overview)
3. [2. Technology Stack](#2-technology-stack)
4. [3. High-Level Architecture](#3-high-level-architecture)
5. [4. Component Responsibilities](#4-component-responsibilities)
6. [5. Backend Folder Structure](#5-backend-folder-structure)
7. [6. Frontend Folder Structure (design only)](#6-frontend-folder-structure-design-only)
8. [7. Authentication and Authorization Flow](#7-authentication-and-authorization-flow)
9. [8. Monitor Creation and Management Flow](#8-monitor-creation-and-management-flow)
10. [9. Background Monitoring Workflow](#9-background-monitoring-workflow)
11. [10. Incident Detection and Recovery Workflow](#10-incident-detection-and-recovery-workflow)
12. [11. Notification Architecture](#11-notification-architecture)
13. [12. API Design and Endpoint Responsibilities](#12-api-design-and-endpoint-responsibilities)
14. [13. Database Architecture](#13-database-architecture)
15. [14. Security Architecture](#14-security-architecture)
16. [15. Error Handling and Logging](#15-error-handling-and-logging)
17. [16. Scheduler and Multi-Instance Strategy](#16-scheduler-and-multi-instance-strategy)
18. [17. Deployment Architecture](#17-deployment-architecture)
19. [18. Scalability and Future Improvements](#18-scalability-and-future-improvements)
20. [19. Architectural Decisions and Trade-offs](#19-architectural-decisions-and-trade-offs)

---


## 0. Resolved Architectural Decisions

The following decisions were evaluated during Phase 2. The selected approaches are consistent with the PRD requirements as amended, including PRD section 11.13's distinction between inbound-request, outbound monitor-target, and outbound webhook-destination SSRF protection. Details are repeated in section 19.

| # | Decision | Options considered | Selected approach | Rationale |
|---|---|---|---|---|
| 1 | Password hashing | Argon2id, bcrypt (2b+) | Argon2id (recommended); bcrypt (2b+) remains an accepted alternative. | Argon2id is memory-hard and recommended by the PRD; bcrypt is the documented fallback. Only the hash is stored. |
| 2 | JWT signing algorithm, secret management, expiry, refresh, logout | HS256, RS256; secret from env; access TTL 15 min; no refresh tokens in MVP; logout revokes token via revocation list. | HS256; secret from environment (minimum length enforced); access-token TTL 15 minutes; no refresh tokens in the MVP; logout adds the token to a revocation list (limitation: in-memory revocation is not persistent). | HS256 is sufficient for a single-backend MVP; no refresh tokens are explicitly out of scope in the PRD; logout revocation requires a persistent store to be fully effective. |
| 3 | Monitor deletion | Cascade (delete ping logs, incidents, and notification history) vs. retain. | Cascade: deleting a monitor deletes its ping logs, incident records, and the notifications belonging to those incidents. | Ping logs are already retained only 30 days; incident records are meaningless without their monitor; notification history without its incident is orphaned. This matches the PRD assumption. |
| 4 | HTTP status classification | success / failure / neutral. | Neutral for status codes that are in neither `success_status_codes` nor `failure_status_codes` (default: 3xx and unconfigured 4xx). | Prevents every 4xx from being classified as a server outage, as required by the PRD. |
| 5 | Scheduler deployment scope | Single backend/scheduler instance vs. multi-instance coordination. | Single backend/scheduler instance only for the MVP; multi-instance deployment is unsupported until distributed coordination is implemented. Redis is a future enhancement, not part of the current stack. | Matches the PRD MVP assumption of a single backend instance and avoids claiming coordination that is not implemented. |
| 6 | Notification retry | Automatic retry vs. none. | None in the MVP; failures are recorded with status `failed`. | The PRD and review list automatic retry as a future enhancement; no retry avoids duplicate spam and keeps MVP simple. |
| 7 | SSRF / DNS rebinding / redirects | Separate validation for monitor target URLs and outgoing webhook destination URLs. | Monitor targets: validate URL and resolved IPs at creation and before each check, and validate every redirect target (max 5). Webhook destinations: validate URL and resolved IPs at configuration and immediately before delivery, disable redirects, and apply a 10-second timeout. DNS rebinding protection remains out of scope for the MVP. | Both user-controlled URL classes can reach server-side network destinations, so both require SSRF validation; webhook redirects are disabled rather than followed to a second destination. |
| 8 | Monitoring concurrency, timeouts, resource limits | Per-monitor serialization; concurrent checks across monitors; request timeout = `timeout_seconds`. | A monitor is never checked more than once at a time; different monitors may be checked concurrently; timeout = `timeout_seconds` (1-30, default 5). | Matches the PRD concurrency and timeout requirements. |

---


## 1. System Overview

PulseGuard is a web-based monitoring platform that continuously monitors user-configured websites and APIs, records availability and response latency for every check, detects downtime through stateful incidents, and notifies users via Email, Telegram, and optional Webhooks. Users manage monitors through a dashboard and can publish a public status page.

The system is decomposed into:

- A **frontend** (React.js, Vite, Tailwind CSS) — design only in this phase.
- A **backend** (Python 3.11+, FastAPI) providing REST APIs, JWT authentication, and role-based authorization.
- A **background scheduler** (APScheduler) that triggers HTTP checks for due monitors.
- A **monitoring engine** that executes checks with `httpx`, records ping logs, and feeds the incident detection service.
- A **notification service** that delivers downtime and recovery notifications through Email (SMTP), Telegram (Bot API), and Webhooks.
- **MongoDB Atlas** as the persistence layer (PyMongo Async, not Motor).

There is no component that requires the user to keep a browser open: all checks run server-side.

---


## 2. Technology Stack

| Layer | Technology | Purpose |
|---|---|---|
| Backend language | Python 3.11+ | Runtime for all backend components. |
| Web framework | FastAPI (async) | REST APIs, request validation (Pydantic), dependency injection. |
| Database driver | PyMongo Async (`AsyncMongoClient`) | Async MongoDB access. Motor is explicitly not used. |
| HTTP client | httpx | Executing monitor checks and outgoing webhook deliveries. |
| Scheduler | APScheduler (async) | Triggering checks at configured intervals; supports cron/trigger-based scheduling. |
| JWT library | PyJWT (HS256) | Signing and verifying access tokens. |
| Validation | Pydantic | Request/response schema validation; unknown fields rejected. |
| Tests | pytest | Unit and integration tests (design; no test files created in this phase). |
| Frontend (design only) | React.js, Vite, Tailwind CSS | User dashboard and public status page. |
| Deployment (design only) | Docker, GitHub Actions, Render | Backend/container deployment. |
| Database | MongoDB Atlas | Data store, TTL indexes, and unique constraints. |

---


## 3. High-Level Architecture

The system consists of a stateless API layer, a background scheduler/worker tier, and a MongoDB persistence tier. The API layer serves user requests (authentication, monitor CRUD, dashboard, analytics, public status). The scheduler tier runs checks in the background, independent of any user session. The monitoring engine records ping logs; the incident service consumes ping logs to create/resolve incidents; the notification service delivers notifications for incident events.

```mermaid
flowchart LR
    subgraph Client
        FE[React + Vite + Tailwind frontend]
    end

    subgraph Backend["PulseGuard Backend (FastAPI, Python 3.11+)"]
        API[API Layer<br/>auth, monitors, incidents,<br/>dashboard, admin, status]
        Sched[APScheduler<br/>interval triggers]
        Check[Check Engine<br/>httpx requests]
        Inc[Incident Detection<br/>failure counter, state machine]
        Notif[Notification Service<br/>Email / Telegram / Webhook]
        PublicStatus[Public status endpoint<br/>GET /status/:username]
    end

    subgraph Data["MongoDB Atlas (PyMongo Async)"]
        DB[(users / monitors / ping_logs / incidents / notifications)]
    end

    FE -->|REST / HTTPS| API
    API --> DB
    Sched --> Check
    Sched --> Inc
    Check --> DB
    Check -->|feed results| Inc
    Inc -->|incident events| Notif
    Notif --> DB
    API --> Notif
    API -->|/status/:username| PublicStatus
```

Notes:

- The frontend is design only in this phase.
- The scheduler tier runs checks server-side; no user browser is required.
- All user-owned queries enforce `user_id` ownership (see section 13).

---


## 4. Component Responsibilities

| Component | Responsibility |
|---|---|
| API Layer (FastAPI routers) | Expose REST endpoints; validate requests with Pydantic; enforce JWT auth and role checks; return the standard error envelope. |
| Auth module | Registration, login, JWT issuing/validation, logout revocation, password hashing verification. |
| Monitor service | Monitor CRUD, validation, pause/resume, manual check trigger. |
| Check engine | Execute HTTP checks via httpx with the monitor's timeout; record ping logs; apply the status policy (success/failure/neutral). |
| Incident service | Track consecutive failed checks; create/resolve incidents; record start/end times and downtime duration; feed notification triggers. |
| Notification service | Build payloads; deliver via Email (SMTP), Telegram (Bot API), or Webhook (HTTP POST); record delivery status; no automatic retry in the MVP. |
| Scheduler | Trigger checks for due monitors according to interval and skip paused monitors. In the MVP it runs only in the single backend/scheduler instance; multi-instance deployment is unsupported. |
| Persistence layer | MongoDB access via PyMongo Async; indexes; TTL for ping logs; ownership-scoped queries. |
| Public status endpoint | Serve publicly shared monitor data for `/status/:username` without authentication. |
| Admin endpoints | Global platform metrics and user/monitor statistics (admin role only); never expose credentials. |

---


## 5. Backend Folder Structure

```
backend/
├── main.py                 # FastAPI app entrypoint; wiring only
├── database.py             # connection lifecycle + idempotent index creation (created in this phase)
├── config.py               # environment-based configuration (design only)
├── core/
│   ├── security.py         # password hashing, JWT issue/verify, auth dependencies (design only)
│   ├── errors.py           # standard error envelope helpers (design only)
│   └── deps.py             # dependency injection helpers (design only)
├── api/
│   └── v1/
│       ├── auth.py         # register, login, logout, current profile, notification settings
│       ├── monitors.py     # monitor CRUD, pause, resume, check-now
│       ├── incidents.py    # incident listing and detail
│       ├── dashboard.py    # dashboard summary
│       ├── analytics.py    # latency history and analytics windows
│       ├── admin.py        # admin-only platform metrics
│       └── status.py       # public status page data (`/status/:username`)
├── services/
│   ├── monitor_service.py  # monitor CRUD and validation
│   ├── check_engine.py     # httpx check execution and ping log recording
│   ├── incident_service.py # incident state machine
│   └── notification_service.py  # channel delivery and delivery status records
└── scheduler/
    └── monitor_scheduler.py  # APScheduler job definitions
```

Rules:

- Only `backend/database.py` is created in this phase; the remaining files are design only.
- No models, routes, business logic, authentication, scheduler, or monitoring logic is implemented in this phase.

---


## 6. Frontend Folder Structure (design only)

```
frontend/
├── index.html
├── package.json
├── vite.config.ts
├── tailwind.config.js
└── src/
    ├── main.tsx
    ├── App.tsx
    ├── api/
    │   └── client.js        # typed fetch wrapper (design only)
    ├── pages/
    │   ├── Dashboard.jsx
    │   ├── MonitorDetail.jsx
    │   └── PublicStatus.jsx
    └── components/
        └── StatusBadge.jsx
```

The frontend is design only; no frontend files are created in this phase.

---


## 7. Authentication and Authorization Flow

Authentication uses JWT access tokens. Access tokens are signed with HS256, contain the claims `sub` (user id), `role` (`user` or `admin`), `iat`, and `exp` (default TTL 15 minutes), and are transmitted as `Authorization: Bearer <token>`. Logout revokes the presented token via a revocation list; if the revocation store is unavailable, the token remains valid (limitation accepted for the MVP).

```mermaid
flowchart TD
    A[Register request] --> B[Validate input]
    B --> C[Hash password with Argon2id]
    C --> D[Store user record]
    E[Login request] --> F[Verify credentials]
    F --> G[Issue JWT access token<br/>HS256, 15 min TTL]
    H[Protected request + Bearer token] --> I{Token valid?}
    I -- no --> J[401 invalid_token / token_expired]
    I -- yes --> K[Load user by sub; enforce role]
    K --> L{Caller owns resource?}
    L -- no --> M[404 not found]
    L -- yes --> N[Execute endpoint]
    O[Logout] --> P[Add token to revocation list]
```

Key rules:

- Public endpoints (no authentication): `POST /api/auth/register`, `POST /api/auth/login`, `GET /status/:username`.
- All other endpoints require a valid token.
- The `role` claim is authoritative; client-supplied role claims are ignored.
- Admin-only endpoints (under `/api/admin/*`) require the token to have `role == "admin"`; otherwise `403 Forbidden` with error code `forbidden`.

---


## 8. Monitor Creation and Management Flow

Monitor creation and management follow these steps:

1. The client calls the endpoint (e.g., `POST /api/monitors`) with a JSON body.
2. The API validates the body with Pydantic; rule violations return `422` with field-level errors.
3. The URL is parsed and must be an absolute http/https URL with no whitespace and no embedded credentials.
4. The monitor target URL must pass the monitor-target SSRF validation in section 14 at creation: the hostname must not resolve to a loopback, private, link-local, unique-local, multicast, reserved, or otherwise internal/non-public IP; literal hostnames such as `localhost` are rejected. Webhook destinations are validated separately under section 14.
5. The monitor is persisted with defaults: `interval_minutes = 5`, `timeout_seconds = 5`, `consecutive_failure_threshold = 3`, `status = UP`, `success_status_codes = [200..299]`, `failure_status_codes = [500, 502, 503, 504]`.
6. The monitor's scheduler trigger is (re)created according to `interval_minutes` (1, 5, or 15 minutes).
7. The API responds `201 Created` with the monitor document (never containing secrets).

Pause and resume:

1. `POST /api/monitors/{id}/pause` sets `status = PAUSED` and removes the monitor from the scheduler.
2. `POST /api/monitors/{id}/resume` sets `status = UP` and re-arms the scheduler trigger.
3. Pausing an already paused monitor returns `409`; resuming a monitor that is not paused returns `409`.

Manual check (`POST /api/monitors/{id}/check-now`):

1. If the monitor is paused, the request is rejected with `409`.
2. Otherwise, an immediate check is executed (see section 9), independent of the interval.

Deletion:

1. `DELETE /api/monitors/{id}` deletes the monitor and cascades to its ping logs, incident records, and the notifications belonging to those incidents. External messages already delivered cannot be retracted.

---


## 9. Background Monitoring Workflow

Checks run server-side via a scheduler. The workflow for a due monitor is:

1. The scheduler (APScheduler) fires a check for the monitor at its `interval_minutes`.
2. The MVP deployment runs exactly one backend/scheduler instance, so no distributed lock is acquired; running multiple scheduler instances is unsupported until distributed coordination is designed and implemented (section 16).
3. The monitor target URL is re-validated under the monitor-target SSRF rules in section 14.
4. An HTTP request is executed with `httpx` using method GET, the monitor URL, and a total timeout of `timeout_seconds`.
5. The result is classified by the status policy (section 5.4): the check is **failed** if the request errored (timeout, connection error, DNS failure, SSRF violation) or the status code is in `failure_status_codes`; it is **successful** if the status code is in `success_status_codes`; otherwise it is **neutral**.
6. A ping log record is created/updated with `checked_at`, `status_code`, `latency_ms`, `is_failure`, and `error_code`.
7. The monitor status is updated from the last check result (UP/DOWN), and the result is fed to the incident detection service.

```mermaid
flowchart TD
    A[Monitor due / manual check] --> B{Monitor paused?}
    B -- yes --> C[Reject with 409]
    B -- no --> D[SSRF re-validation]
    D --> E{Target valid?}
    E -- no --> F[Record check: is_failure=true, error_code=ssrf_violation]
    E -- yes --> G[HTTP request via httpx<br/>timeout = timeout_seconds]
    G --> H{Response or transport error?}
    H -- error --> I[Record ping log: is_failure=true, error_code set]
    H -- response --> J{Status code policy}
    J -->|in success_status_codes| K[Record ping log: is_failure=false]
    J -->|in failure_status_codes| L[Record ping log: is_failure=true]
    J -->|neither (neutral)| M[Record ping log: is_failure=false]
    I --> N[Update monitor status]
    K --> N
    L --> N
    M --> N
    N --> O[Feed result to incident detection]
```

Concurrency rules:

- A single monitor is never checked more than once at the same time (scheduler plus manual check guard against overlapping checks for the same monitor).
- Different monitors may be checked concurrently.

---


## 10. Incident Detection and Recovery Workflow

The incident service consumes check results:

1. `consecutive_failed_checks` increments on each failed check and resets to 0 on any non-failed check (successful or neutral).
2. The monitor status (UP/DOWN) follows the last completed check.
3. When the consecutive failure count reaches `consecutive_failure_threshold` (default 3) and no incident is open, an incident is created:
   - `start_time` = timestamp of the first failed check in the current failure streak.
   - One pending downtime notification per channel eligible at transition is created (at most one per channel).
4. While the incident is open, further failed checks do not create duplicates or repeated alerts.
5. The first non-failed check after the failure streak resolves the incident:
   - `end_time` = timestamp of that non-failed check.
   - `downtime_seconds` = `end_time - start_time` (null if unresolved).
   - One pending recovery notification per channel eligible at transition is created.
6. If no incident was created (failure streak never reached the threshold), a subsequent non-failed check simply returns the monitor status to UP; no incident resolution and no recovery notification occur.

```mermaid
stateDiagram-v2
    [*] --> NO_INCIDENT
    NO_INCIDENT --> INCIDENT_OPEN : failed check, consecutive_failed >= threshold
    INCIDENT_OPEN --> INCIDENT_OPEN : further failed check (no duplicate)
    INCIDENT_OPEN --> NO_INCIDENT : non-failed check (resolve + recovery notification)
    NO_INCIDENT --> NO_INCIDENT : non-failed check (counter reset)
```

Notification delivery records are stored (see section 13) with status `sent`, `failed`, or `pending`, an `event` of `downtime` or `recovery`, and a unique constraint on `(incident_id, event, channel)`. This permits one downtime notification and one recovery notification per channel for the same incident, while preventing duplicates within either event.

---


## 11. Notification Architecture

Channels:

- **Email** — centralized system SMTP (`backend/mailer.py`, `SYSTEM_SMTP_*` settings with `SYSTEM_SMTP_FROM` as the sender). Downtime and recovery notifications are sent to the monitor's `alert_email`, captured as an immutable notification `recipient` snapshot. Per-user SMTP settings remain stored for API compatibility but are legacy/optional and are never used for incident email delivery.
- **Telegram** — Telegram Bot API. Configuration can come from user-level settings or monitor-level `telegram` config; messages are sent to `chat_id`.
- **Webhook** — HTTP POST with a JSON payload; the URL is configured per monitor (`webhook_url`) or in user notification settings. Webhook destinations are untrusted server-side request targets and are subject to the SSRF rules in section 14.

Behavior:

- Exactly one notification per `(incident_id, event, channel)` combination: at most one downtime and one recovery notification per channel for an incident. The notification document records `event` as `downtime` or `recovery`.
- Monitor-level Telegram configuration overrides user-level Telegram configuration as a complete unit; monitor-level `webhook_url` overrides the user-level webhook URL. Email is eligible when email notifications are enabled and the monitor has a valid `alert_email`; delivery always uses centralized system SMTP (new rows snapshot `credential_source: "system"`, legacy pending rows keep their recorded source but still deliver via system SMTP to their recipient snapshot — no migration or rewrite). Every SMTP connection uses verified STARTTLS (`ssl.create_default_context()`, certificate chain + hostname verification) and authenticates only after the upgrade succeeds. Pre-dispatch failures and definitive SMTP refusals record `smtp_error`; a connection lost after DATA dispatch without a confirmable acceptance records `delivery_outcome_unknown` (at-most-once, never blindly retried). Email failure is channel-isolated and never suppresses Telegram or webhook delivery.
- Delivery failure is recorded (notification status `failed` with the sanitized error) and does not crash the platform; no automatic retry in the MVP (section 7.6 of the PRD).
- Secrets (bot tokens, SMTP passwords, webhook URLs) are stored encrypted; never logged; never returned by any API response.

---


## 12. API Design and Endpoint Responsibilities

Base path: `/api` (except the public status endpoint `/status/:username`).

Common error envelope (section 13 of the PRD):

```json
{ "error": { "code": "invalid_token", "message": "Access token is missing or invalid." } }
```

Common error codes: `invalid_token`, `token_expired`, `invalid_credentials`, `forbidden`, `not_found`, `conflict`, `validation_failed`, `rate_limit_exceeded`, `username_or_email_taken`, `database_unavailable`.

Common error responses:

| HTTP | Error code | When |
|---|---|---|
| 401 | `invalid_token` | Missing/malformed/unknown token. |
| 401 | `token_expired` | Token signature valid but `exp` passed. |
| 403 | `forbidden` | Authenticated but insufficient role (e.g., non-admin on admin endpoint). |
| 404 | `not_found` | Resource does not exist or is owned by another user (data isolation). |
| 409 | `conflict` | State conflict (e.g., pause on a paused monitor). |
| 422 | `validation_failed` | Request body/query fails schema validation. |
| 429 | `rate_limit_exceeded` | Rate limit exceeded (auth: 10 req/min; others: 100 req/min). |

Full response schemas for each endpoint are a Phase 2 specification gap (PRD section 17.3); the tables below define method, path, auth, request, and success behavior.

### 12.1 Authentication Endpoints

| Method | Path | Auth | Request | Success response | Common errors |
|---|---|---|---|---|---|
| POST | `/api/auth/register` | none | `{ "username": "str", "email": "str", "password": "str" }` | `201` with the created user object (never the password hash) | `422 validation_failed`, `409 username_or_email_taken` |
| POST | `/api/auth/login` | none | `{ "identifier": "str", "password": "str" }` | `200` with `{ "access_token": "str", "token_type": "Bearer", "expires_in": <seconds> }` | `401 invalid_credentials` |
| POST | `/api/auth/logout` | Bearer | none | `204 No Content` | `401 invalid_token` / `token_expired` |
| GET | `/api/me` | Bearer | none | Current user profile: `{ "id", "username", "email", "role", "status_page_public" }` | `401` |
| GET | `/api/me/notification-settings` | Bearer | none | Safe notification settings (enable flags, non-secret SMTP fields, `password_configured`, Telegram `chat_id`, webhook `configured`); never secrets or webhook URLs | `401` |
| PUT | `/api/me/notification-settings` | Bearer | Partial update: `{ "email_enabled"?, "telegram_enabled"?, "webhook_enabled"?, "smtp"?, "telegram"?, "webhook"? }` | The same safe settings shape as GET | `422`, `401`, `503` |

Notification-settings contract:

- Request objects use strict validation; unknown fields are rejected with `422 validation_failed`.
- Omitted fields are unchanged. A channel object set to `null` clears that channel configuration.
- Inside a provided channel object, an omitted secret is unchanged, a string replaces it, and `null` clears it. Empty-string secrets are rejected.
- `smtp` accepts `host`, `port` (1-65535), `username`, `password`, `from` (valid email), and `use_tls`.
- `telegram` accepts `bot_token` (minimum length 10) and `chat_id` (non-empty string or integer).
- `webhook` accepts `url`, validated under the outgoing-webhook SSRF rules in section 14.
- Responses expose only `configured`/`*_configured` booleans and non-secret fields. SMTP passwords, Telegram bot tokens, and webhook URLs are never returned, even masked.
- `email_enabled` defaults to `true` and takes effect whenever the monitor has a valid `alert_email` (system SMTP needs no per-user SMTP configuration); `telegram_enabled` and `webhook_enabled` default to `true` but have no effect without valid channel configuration. The `smtp` settings object is retained for compatibility and is not used for incident email delivery.
- Secret values are encrypted at rest as described in section 13.8.
- Updating settings does not cancel or retarget already-pending notification rows. See section 13.10.

The `GET /api/me` response still exposes `status_page_public`, but no endpoint is specified to update it; user-level public-page visibility remains read-only in the current contract.

### 12.2 Monitor Endpoints

| Method | Path | Auth | Request | Success response | Common errors |
|---|---|---|---|---|---|
| POST | `/api/monitors` | Bearer | Monitor fields (see PRD section 4.1/4.2): `name`, `url`, `alert_email`, optional `interval_minutes`, `timeout_seconds`, `telegram`, `webhook_url`, `success_status_codes`, `failure_status_codes`, `consecutive_failure_threshold` | `201` with the created monitor | `422`, `401` |
| GET | `/api/monitors` | Bearer | Query: `status?` (`UP`/`DOWN`/`PAUSED`), `q?` (name/url search) | `200` with list of the caller's monitors | `401` |
| GET | `/api/monitors/{id}` | Bearer | none | `200` with the monitor (owned) | `404 not_found` |
| PUT | `/api/monitors/{id}` | Bearer | Partial monitor fields | `200` with updated monitor | `404`, `422`, `401` |
| DELETE | `/api/monitors/{id}` | Bearer | none | `204 No Content` | `404`, `401` |
| POST | `/api/monitors/{id}/pause` | Bearer | none | `200` with monitor `status = "PAUSED"` | `409 conflict` (already paused), `404` |
| POST | `/api/monitors/{id}/resume` | Bearer | none | `200` with monitor `status = "UP"` | `409 conflict` (not paused), `404` |
| POST | `/api/monitors/{id}/check-now` | Bearer | none | `200` with check result: `{ "checked_at", "status_code", "latency_ms", "is_failure", "error_code" }` | `409` (paused), `404` |
| GET | `/api/monitors/{id}/checks` | Bearer | Query: `limit` (integer, default `50`, range 1-100), `offset` (integer, default `0`, minimum 0), optional `from` and `to` ISO 8601 UTC datetimes (`from` inclusive, `to` exclusive; `to` must be after `from`) | `200` with `{ "items": [...], "limit": int, "offset": int, "total": int, "has_more": bool }`; newest first by `checked_at` descending, then `_id` descending. Each item has `id` (string), `monitor_id` (string), `checked_at` (string, ISO 8601 UTC), `status_code` (integer \| null), `latency_ms` (number \| null), `is_failure` (boolean), and `error_code` (string \| null) | `401`, `404 not_found` (monitor absent or not owned), `422 validation_failed` (invalid pagination/time range), `429` |

Check-history ownership and retention: the monitor is loaded using both its `id` and the authenticated user's id; a monitor owned by another user is treated as not found. Only `ping_logs` still retained under the 30-day TTL are returned. Pagination defaults above apply to this check-history endpoint; pagination for other list endpoints remains unspecified (see PRD section 17.3).

Monitor contract limits and unresolved items:

- `status_visible` exists in the `monitors` database design (section 13.3, default `false`), but the create/update request fields above do not explicitly list it. Clients must not submit it until the request contract is finalized.
- Nested `telegram` and `webhook_url` update semantics are finalized: omitted means unchanged, `null` clears, and within `telegram` an omitted `bot_token` is unchanged, a string replaces it, and `null` clears it. `bot_token` is encrypted at rest and is never returned. Monitor responses add only `telegram_configured` and `webhook_configured` booleans.
- Monitor-list pagination parameters/defaults and default sorting remain unspecified.

### 12.3 Incident Endpoints

| Method | Path | Auth | Request | Success response | Common errors |
|---|---|---|---|---|---|
| GET | `/api/incidents` | Bearer | Query: `status?` (`OPEN`/`RESOLVED`), `monitor_id?` | `200` with list of the caller's incidents | `401` |
| GET | `/api/incidents/{id}` | Bearer | none | `200` with the incident | `404 not_found` |

Incident document fields (PRD section 6.3): `incident_id`, `monitor_id`, `user_id`, `status` (`OPEN`/`RESOLVED`), `start_time`, `end_time` (nullable), `downtime_seconds` (nullable), `created_at`, `resolved_at` (nullable). The persisted document also has the internal `notification_events` marker (section 13.5); it is not a client-controlled field.

Incident-list pagination parameters/defaults and default sorting are not specified; only the `status` and `monitor_id` filters above are documented.

### 12.4 Dashboard, Analytics, and Latency

| Method | Path | Auth | Request | Success response | Common errors |
|---|---|---|---|---|---|
| GET | `/api/me/dashboard` | Bearer | none | Dashboard summary per PRD section 8.2: `total_monitors`, `operational_monitors`, `down_monitors`, `paused_monitors`, `average_response_latency_ms`, `overall_uptime_percentage`, `recent_incidents`, `monitors[]` (id, name, url, status, last_checked_at, last_status_code, last_latency_ms), `latency_chart[]` (bucket, avg/min/max/p95 latency) | `401` |
| GET | `/api/monitors/{id}/analytics` | Bearer | Query: `window` = `24h` (default) or `7d` | `200` with `{ "monitor_id", "window", "total_checks", "failed_checks", "uptime_percentage" }` | `404`, `401` |
| GET | `/api/monitors/{id}/latency` | Bearer | Query: `window` = `24h` (default) or `7d` | `200` with latency samples: list of `{ "checked_at", "latency_ms" }` (only checks with a non-null latency) | `404`, `401` |

### 12.5 Public Status Page

| Method | Path | Auth | Request | Success response | Common errors |
|---|---|---|---|---|---|
| GET | `/status/:username` | none | Query: `window` = `24h` (default) or `7d` | Public status page data per PRD section 10.2: for each visible monitor: name, url, current status, uptime percentage for the window, active (open) incidents, and recovery information (most recent resolved incident end time and downtime duration) | `404 not_found` if the username does not exist |

Only monitors with `status_visible = true` and where the user has `status_page_public = true` are exposed. Never expose credentials or other users' data. Both visibility fields must be true; the current contracts do not specify how either field is updated through the API.

### 12.6 Admin-Only Endpoints

| Method | Path | Auth | Request | Success response | Common errors |
|---|---|---|---|---|---|
| GET | `/api/admin/metrics` | admin | none | Global platform metrics (registered users, total monitors, aggregate uptime, active incidents) | `403 forbidden` |
| GET | `/api/admin/users` | admin | none | Registered user and monitor statistics (counts per user; no credentials or secrets) | `403 forbidden` |

Admin access is limited to global aggregates; it must not expose other users' credentials, password hashes, tokens, or notification secrets.

### 12.7 Notification History Endpoints

| Method | Path | Auth | Request | Success response | Common errors |
|---|---|---|---|---|---|
| GET | `/api/notifications` | Bearer | Query: `incident_id?`, `event?` (`downtime`/`recovery`), `channel?` (`email`/`telegram`/`webhook`), `status?` (`pending`/`sent`/`failed`), `limit` (default 50, 1-100), `offset` (default 0, minimum 0) | `{ "items": [...], "limit": int, "offset": int, "total": int, "has_more": bool }`; newest first by `created_at` descending then `_id` descending | `401`, `422 validation_failed`, `503 database_unavailable` |

Each item contains `id`, `incident_id`, `event`, `channel`, `recipient`, `payload`, `status`, `sent_at`, `error`, and `created_at`. `recipient` is `"[redacted]"` for webhook notifications. `error` is a sanitized code/message, never a provider response body. Results are scoped to the authenticated user's `user_id`.

There is no notification-detail endpoint and no provider test endpoint in the MVP. Webhook signatures are excluded from the MVP; the documented webhook payload and SSRF protections remain authoritative.

---


## 13. Database Architecture

The database is MongoDB Atlas. Access is via PyMongo Async (`AsyncMongoClient`); Motor is not used. Connection settings are read from environment variables (see `backend/database.py`).

Collections: `users`, `monitors`, `ping_logs`, `incidents`, and `notifications` (the last is required because the PRD §6.5 defines notification delivery status records).

### 13.1 Data Isolation

- Every user-owned query filters by the authenticated user's `user_id` (or `sub` for the user).
- Client-supplied `user_id` values are never trusted; ownership is derived from the authenticated principal.
- Accessing another user's resource by id is treated as not found (404).
- Admin endpoints may aggregate across users but never return credentials or secrets.

### 13.2 `users`

Purpose: store user accounts and user-level notification settings.

Fields:

| Field | Type | Required | Validation / rules |
|---|---|---|---|
| `_id` | ObjectId | yes | System-generated. |
| `username` | string | yes | 3-50 chars; must match `^[A-Za-z0-9_]+$`. Unique index. |
| `email` | string | yes | Stored only after normalization with `strip().lower()`; the normalized value must be a valid email address and has a unique index. |
| `password_hash` | string | yes | Argon2id (recommended) or bcrypt (2b+) hash; never plaintext. |
| `role` | string | no | `user` or `admin`; default `user`. |
| `status_page_public` | bool | no | Default `false`. |
| `notification_settings` | object \| null | no | Optional; see below. |
| `created_at` | datetime | yes | Default = now (UTC). |
| `updated_at` | datetime | yes | Default = now (UTC). |

`notification_settings` (optional object):

| Field | Type | Required | Validation / rules |
|---|---|---|---|
| `email_enabled` | bool | no | Default `true`. |
| `telegram_enabled` | bool | no | Default `true`; delivery additionally requires a complete Telegram configuration. |
| `webhook_enabled` | bool | no | Default `true`; delivery additionally requires a webhook URL. |
| `smtp` | object \| null | no (legacy) | Retained for settings-API compatibility with `host` (string), `port` (int 1-65535, default 587), `username` (string), `password` (string; encrypted), `from` (string), `use_tls` (bool, default true). Not required for, and no longer used by, incident email delivery, which uses centralized system SMTP. |
| `telegram` | object \| null | conditional | If telegram is configured: `bot_token` (string; encrypted) and `chat_id` (int or string). |
| `webhook` | object \| null | no | If present: `url` (string; encrypted, absolute http/https URL with no whitespace or userinfo, validated under the outgoing-webhook SSRF rules in section 14). |

Relationships: `users` is the root of all ownership.

Indexes: unique on `username`; unique on normalized `email`. Registration must normalize the submitted address with `strip().lower()` before storage, and login lookup by email must apply the same normalization before querying.

Existing-email migration procedure:

1. Take a backup/snapshot and freeze registration and email-profile changes (or otherwise prevent new colliding variants) for the duration of the migration.
2. Perform a read-only audit: compute `strip().lower()` for every stored `email`, flag missing/invalid values, and group user `_id`s by normalized address.
3. Treat every group containing more than one `_id` as a collision. Do not silently overwrite, merge, disable, or delete any colliding account or its owned data. Resolve each collision explicitly after ownership verification by the account holder/administrator: for example, retain the verified address on the proven account and require the other account to move to a distinct verified normalized email, or perform an explicitly approved account-data migration. Preserve an audit record of the human resolution.
4. Normalize only non-conflicting records by setting `email` to its `strip().lower()` value while preserving all other fields. This step is idempotent; already-normalized records are unchanged.
5. Re-run validation and confirm that there are no invalid values, no normalized collisions, and every stored email equals its normalized form.
6. Only after validation passes, create the unique `email` index (or retain/replace an existing unique email index as verified). Do not create the normalized unique index before collision resolution.
7. If validation fails or a new collision is discovered, stop before index creation, leave accounts intact, resolve the conflict explicitly, and rerun the audit. Partial normalization of non-conflicting records may remain; rerunning the procedure is safe.

Example document (fake data):

```json
{
  "_id": { "$oid": "66a1b2c3d4e5f6a7b8c9d0e1" },
  "username": "jdoe",
  "email": "jdoe@example.com",
  "password_hash": "<argon2id hash>",
  "role": "user",
  "status_page_public": false,
  "notification_settings": {
    "email_enabled": true,
    "telegram_enabled": true,
    "webhook_enabled": false,
    "smtp": {
      "host": "smtp.example.com",
      "port": 587,
      "username": "pulseguard-smtp",
      "password": "<encrypted SMTP password>",
      "from": "PulseGuard <no-reply@example.com>",
      "use_tls": true
    }
  },
  "created_at": "2026-01-01T00:00:00Z",
  "updated_at": "2026-01-01T00:00:00Z"
}
```

### 13.3 `monitors`

Purpose: store monitor configurations.

Fields:

| Field | Type | Required | Validation / rules |
|---|---|---|---|
| `_id` | ObjectId | yes | System-generated. |
| `user_id` | ObjectId | yes | Must reference `users._id`; ownership enforced by filtering on the authenticated user. |
| `name` | string | yes | 1-100 chars; no control characters. |
| `url` | string | yes | Absolute http/https URL; no whitespace; length 1-2048; no userinfo; SSRF validated at creation. |
| `interval_minutes` | int | no | `1`, `5`, or `15`; default `5`. |
| `timeout_seconds` | int | no | Integer 1-30; default `5`. |
| `alert_email` | string | yes | Valid email address (recipient for email notifications). |
| `telegram` | object \| null | no | If present: `bot_token` (string; encrypted) and `chat_id` (int or string). Monitor-level configuration overrides user-level Telegram configuration as a complete unit. |
| `webhook_url` | string \| null | no | If present: encrypted at rest, absolute http/https URL with no whitespace or userinfo; validated under the outgoing-webhook SSRF rules in section 14. Monitor-level configuration overrides the user-level webhook URL. |
| `success_status_codes` | list[int] | no | Default `[200..299]`; values 100-599; no duplicates. |
| `failure_status_codes` | list[int] | no | Default `[500, 502, 503, 504]`; values 100-599; no duplicates. |
| `consecutive_failure_threshold` | int | no | Integer 1-10; default `3`. |
| `status` | string | no | `UP`, `DOWN`, or `PAUSED`; default `UP`. |
| `status_visible` | bool | no | Default `false`; controls public status page visibility (see PRD section 10). |
| `created_at` | datetime | yes | Default = now (UTC). |
| `updated_at` | datetime | yes | Default = now (UTC). |

Relationships: `monitor.user_id` → `users._id` (ownership).

Indexes: `user_id`; (`user_id`, `status`).

Example document (fake data):

```json
{
  "_id": { "$oid": "66a1b2c3d4e5f6a7b8c9d1234" },
  "user_id": { "$oid": "66a1b2c3d4e5f6a7b8c9d0e1" },
  "name": "PulseGuard API",
  "url": "https://api.pulseguard.example.com/health",
  "interval_minutes": 5,
  "timeout_seconds": 5,
  "alert_email": "jdoe@example.com",
  "telegram": null,
  "webhook_url": null,
  "success_status_codes": [200, 201, 202, 203, 204, 205, 206, 207, 208, 226],
  "failure_status_codes": [500, 502, 503, 504],
  "consecutive_failure_threshold": 3,
  "status": "UP",
  "status_visible": false,
  "created_at": "2026-01-01T00:00:00Z",
  "updated_at": "2026-01-01T00:00:00Z"
}
```

### 13.4 `ping_logs`

Purpose: store one record per executed check.

Fields:

| Field | Type | Required | Validation / rules |
|---|---|---|---|
| `_id` | ObjectId | yes | System-generated. |
| `monitor_id` | ObjectId | yes | Must reference `monitors._id`. |
| `checked_at` | datetime | yes | Check completion timestamp; used for the 30-day TTL. |
| `status_code` | int \| null | no | HTTP status code, or `null` if no response was received. |
| `latency_ms` | float \| null | no | Response latency in milliseconds; `null` if no response was received. |
| `is_failure` | bool | yes | `true` if the check is failed per the status policy (PRD section 5.4). |
| `error_code` | string \| null | no | One of: `none`, `timeout`, `connection_refused`, `connection_error`, `dns_resolution_failed`, `ssrf_violation`, `invalid_url`. |

Relationships: `ping_logs.monitor_id` → `monitors._id`.

Indexes:

- Compound: `[(monitor_id, ASCENDING), (checked_at, ASCENDING)]` for per-monitor time-series queries.
- TTL: single-field index on `checked_at` with `expireAfterSeconds = 2592000` (30 days). **This TTL index must not be combined with the compound index.**

Retention: 30 days (PRD section 12.1).

Example document (fake data):

```json
{
  "_id": { "$oid": "66a1b2c3d4e5f6a7b8c9d5678" },
  "monitor_id": { "$oid": "66a1b2c3d4e5f6a7b8c9d1234" },
  "checked_at": "2026-01-01T00:05:00Z",
  "status_code": 200,
  "latency_ms": 132.5,
  "is_failure": false,
  "error_code": "none"
}
```

### 13.5 `incidents`

Purpose: store incident records.

Fields:

| Field | Type | Required | Validation / rules |
|---|---|---|---|
| `_id` | ObjectId | yes | System-generated. |
| `monitor_id` | ObjectId | yes | Must reference `monitors._id`. |
| `user_id` | ObjectId | yes | Denormalized copy of `monitor.user_id`; used for user-scoped queries. |
| `status` | string | yes | `OPEN` or `RESOLVED`. |
| `notification_events` | list[str] | no | Default `[]`. Internal transition marker containing `downtime` and/or `recovery`; written in the same transaction as the incident transition and its notification rows. |
| `start_time` | datetime | yes | Timestamp of the first failed check in the failure streak. |
| `end_time` | datetime \| null | no | Set when resolved. |
| `downtime_seconds` | float \| null | no | `end_time - start_time`; null if unresolved. |
| `created_at` | datetime | yes | Default = now (UTC). |
| `resolved_at` | datetime \| null | no | Set when resolved. |

Relationships: `incidents.monitor_id` → `monitors._id`; `incidents.user_id` → `users._id`.

Indexes: `user_id`; (`monitor_id`, `status`, `resolved_at`); unique partial index on (`monitor_id`) where `status = "OPEN"`. The compound supports finding a monitor's open incident, filtering its incident history by status, and locating its most recently resolved incident. The `user_id` index supports ownership-scoped incident lists; the partial unique index guarantees at most one open incident per monitor.

Example document (fake data):

```json
{
  "_id": { "$oid": "66a1b2c3d4e5f6a7b8c9d9012" },
  "monitor_id": { "$oid": "66a1b2c3d4e5f6a7b8c9d1234" },
  "user_id": { "$oid": "66a1b2c3d4e5f6a7b8c9d0e1" },
  "status": "OPEN",
  "notification_events": ["downtime"],
  "start_time": "2026-01-01T00:15:00Z",
  "end_time": null,
  "downtime_seconds": null,
  "created_at": "2026-01-01T00:15:00Z",
  "resolved_at": null
}
```

### 13.6 `notifications`

Purpose: store notification delivery status per incident event and channel.

Fields:

| Field | Type | Required | Validation / rules |
|---|---|---|---|
| `_id` | ObjectId | yes | System-generated. |
| `user_id` | ObjectId | yes | Owner, denormalized from the incident; every history query filters on it. |
| `incident_id` | ObjectId | yes | Must reference `incidents._id`. |
| `event` | string | yes | `downtime` or `recovery`. |
| `channel` | string | yes | `email`, `telegram`, or `webhook`. |
| `credential_source` | string | yes | `system`, `user`, or `monitor`; identifies where delivery-time credentials are resolved. Email is `system` for new rows (legacy rows may still record `user` and deliver via system SMTP unchanged). Telegram and webhook use `monitor` when monitor-level configuration supplied the channel, otherwise `user`. |
| `recipient` | string | yes | Snapshot: email address, Telegram chat id, or encrypted webhook destination. Webhook values are never returned by the API. |
| `payload` | dict | yes | Canonical incident payload; no credentials. |
| `status` | string | yes | `pending`, `sent`, or `failed`. |
| `sent_at` | datetime \| null | no | Set when status is `sent`. |
| `error` | string \| null | no | Sanitized code/message when status is `failed`; never a provider response body. |
| `created_at` | datetime | yes | Default = now (UTC). |
| `claim_token` | ObjectId \| null | no | Fencing token for one delivery claim. |
| `claimed_at` | datetime \| null | no | Claim timestamp. |
| `claimed_by` | string \| null | no | Worker identity (`hostname:pid:uuid4`). |
| `lease_expires_at` | datetime \| null | no | Lease deadline; 60 seconds after claim. |

Relationships: `notifications.incident_id` → `incidents._id`; `notifications.user_id` → `users._id`.

Status transitions are `pending → sent` or `pending → failed`. Claiming does not change `status`; it sets the lease fields. A claimed row whose lease expires becomes `failed` with `delivery_outcome_unknown` and is never re-claimed.

Sanitized delivery error codes are `credential_unavailable` (missing, cleared, or unusable snapshotted credential source), `delivery_outcome_unknown` (claim expired and the provider outcome is uncertain), `smtp_error`, `telegram_error`, and `webhook_error`. Provider responses, tokens, passwords, webhook URLs, SMTP details, and raw exception messages are never stored.

Indexes: `incident_id`; unique compound on (`incident_id`, `event`, `channel`); (`user_id`, `created_at`) for history; (`status`, `created_at`) for claiming; (`status`, `lease_expires_at`) for expiry reconciliation.

Example document (fake data):

```json
{
  "_id": { "$oid": "66a1b2c3d4e5f6a7b8c9d3456" },
  "user_id": { "$oid": "66a1b2c3d4e5f6a7b8c9d0e1" },
  "incident_id": { "$oid": "66a1b2c3d4e5f6a7b8c9d9012" },
  "event": "downtime",
  "channel": "email",
  "credential_source": "user",
  "recipient": "jdoe@example.com",
  "payload": { "event": "downtime", "incident_id": "66a1b2c3d4e5f6a7b8c9d9012", "monitor_id": "66a1b2c3d4e5f6a7b8c9d1234", "monitor_name": "PulseGuard API", "url": "https://api.pulseguard.example.com/health", "status": "DOWN", "started_at": "2026-01-01T00:15:00Z", "ended_at": null, "downtime_seconds": null, "timestamp": "2026-01-01T00:15:00Z" },
  "status": "sent",
  "sent_at": "2026-01-01T00:15:01Z",
  "error": null,
  "created_at": "2026-01-01T00:15:00Z",
  "claim_token": null,
  "claimed_at": null,
  "claimed_by": null,
  "lease_expires_at": null
}
```

### 13.7 Index Summary and Trade-offs

| Collection | Index | Purpose | Trade-off |
|---|---|---|---|
| users | `username` (unique) | Registration uniqueness, login lookup. | Uniqueness enforcement; small cost. |
| users | `email` (unique, normalized) | Registration uniqueness and login lookup on the `strip().lower()` email value. | The unique index enforces normalized-email uniqueness at the database layer; writers and email lookups must normalize first. |
| monitors | `user_id` | Ownership-scoped queries (list/get/update/delete by owner). | Supports all user-scoped monitor queries. |
| monitors | (`user_id`, `status`) | User's monitors filtered by status. | Slightly larger index; better query filtering. |
| ping_logs | (`monitor_id`, `checked_at`) | Per-monitor time-series and window queries. | Supports monitor history queries; not used for TTL. |
| ping_logs | `checked_at` (TTL, single-field) | Enforces 30-day retention automatically. | Single-field TTL only; must not be combined with the compound index. |
| incidents | (`monitor_id`, `status`, `resolved_at`) | Finding a monitor's open incident, filtering its incident history by status, and locating its most recently resolved incident. | Prefix serves monitor-only lookups; status and `resolved_at` support the documented status/history queries without a speculative global status index. |
| incidents | `user_id` | User-scoped incident lists and dashboard recent incidents. | Supports ownership-scoped queries required for every user-owned incident query. |
| incidents | `monitor_id` (unique, partial: `status = "OPEN"`) | Guarantees at most one open incident per monitor under concurrent checks. | Requires duplicate open-incident data to be resolved before index creation. |
| notifications | `incident_id` | Delivery records for an incident. | Supports notification lookups. |
| notifications | (`incident_id`, `event`, `channel`) (unique) | Prevents duplicate notifications within the downtime or recovery event for a channel, while allowing both events. | Enforces per-event idempotency at the data layer. |
| notifications | (`user_id`, `created_at`) | Owner-scoped notification history with newest-first pagination. | Adds an index write per notification; justified by the history API. |
| notifications | (`status`, `created_at`) | Pending-row claiming in creation order. | Supports bounded delivery polling. |
| notifications | (`status`, `lease_expires_at`) | Bounded expiry reconciliation. | Supports finding abandoned claims without scans. |

### 13.8 Sensitive Data Handling

- `users.password_hash` stores only the hash (Argon2id/bcrypt). Plaintext passwords are never stored, logged, or returned.
- Notification secrets (`users.notification_settings.smtp.password`, `users.notification_settings.telegram.bot_token`, `users.notification_settings.webhook.url`, `monitors.telegram.bot_token`, `monitors.webhook_url`, and webhook notification recipients) use application-level AES-256-GCM encryption.
- AAD binds each ciphertext to the application, owner, record, field, and encryption version: `pulseguard|enc|v1|owner=<type>:<id>|record=<type>:<id>|field=<path>`. Moving ciphertext between users, records, or fields makes decryption fail.
- Envelope: `enc:v1:<key_id>:<base64url(nonce)>:<base64url(ciphertext)>`, with a 96-bit random nonce and the GCM authentication tag in the ciphertext.
- Keys come from the ordered `SECRET_ENCRYPTION_KEYS` setting (base64 32-byte keys). The first key encrypts; all keys may decrypt. Production startup fails if the setting is missing or invalid.
- Plaintext is never persisted, logged, or exposed through any API response, log, or public status page. APIs expose only `configured` booleans and non-secret fields.
- Decryption failure never falls back to plaintext. Delivery marks the notification `failed` with `credential_unavailable`; settings operations return a generic error.
- Re-encryption and key retirement follow the resumable migration in section 13.11.

### 13.9 Legacy Notification Index Migration

Deployments created by the previous `backend/database.py` may already contain the unique index on ordered keys `(incident_id, channel)`. Creating `(incident_id, event, channel)` alone does not remove that legacy index.

Safe, idempotent migration performed by database initialization:

1. Create the replacement unique index on ordered keys `(incident_id, event, channel)` first. Creating it again on a later startup is a no-op.
2. Inspect the `notifications` collection indexes and identify only a legacy candidate whose ordered keys exactly match `(incident_id, channel)` and whose `unique` option is true. The `_id` index is never a candidate.
3. Drop only that exact legacy unique index by name. Unrelated indexes—including same-key indexes unless they are the verified legacy unique index—are preserved.
4. Repeated initialization is safe: once the new index exists and the legacy index is absent, subsequent runs make no drop.

Existing-deployment procedure:

1. Back up/snapshot the database and deploy only the single MVP backend/scheduler instance; do not run multiple old/new instances concurrently during migration.
2. Before relying on `event` semantics, inventory notification documents with a missing or invalid `event`. Set it from `payload.event` only when that payload value is exactly `downtime` or `recovery`; otherwise stop for manual data resolution. Do not guess, delete, or overwrite those documents automatically. This index migration itself does not backfill notification documents.
3. Start the updated backend so `initialize_database()` creates the triple-field index and then removes the legacy index.
4. Verify from index information that `(incident_id, event, channel)` unique exists, the legacy `(incident_id, channel)` unique index is absent, and unrelated indexes remain.

Failure handling:

- If creation of the replacement index fails (for example, because duplicate `(incident_id, event, channel)` values already exist), initialization fails, the local client is closed, global database state remains uninitialized, and the legacy index is **not** dropped. Resolve the duplicate data explicitly and retry.
- If dropping the legacy index fails after the replacement succeeds, initialization also fails and closes/resets the local client. Retrying is idempotent: replacement creation is a no-op and the legacy drop is attempted again.

### 13.10 Notification Lifecycle, Snapshots, and Delivery Leases

Notification rows are created only for an actual incident transition:

1. The authoritative monitor update and incident transition run in one transaction.
2. For `downtime` or `recovery`, the incident is atomically marked with `$addToSet` on `notification_events`, conditional on the event not already being present.
3. If the marker was already present, no notification rows are created.
4. Otherwise one `pending` row per resolved channel is upserted with `$setOnInsert` on the unique `(incident_id, event, channel)` key.
5. The marker, rows, incident transition, and monitor update commit together.

`DuplicateKeyError` is never caught and ignored inside the transaction. It aborts the transaction; `with_transaction` retries only when PyMongo supplies a retry label, otherwise the error reaches the outer boundary as a safe 503.

Immutable snapshots at transition time: eligibility, event, channel, recipient, credential source (`monitor` or `user`), payload, `user_id`, and `created_at`. At delivery time, retrieve the latest credential from the already-snapshotted credential source. Do not re-evaluate current channel enable flags to cancel or suppress an existing notification. Disabling a channel affects future incident transitions only; it does not cancel existing pending rows. If the snapshotted source no longer has a usable credential, delivery fails with sanitized `credential_unavailable`, never silent deletion.

Monitor-level Telegram configuration overrides user-level Telegram configuration as a complete unit; monitor-level webhook URL overrides the user-level URL. Email always uses user SMTP credentials and the snapshotted monitor alert email.

Delivery job: the existing APScheduler instance runs `notifications:deliver` every 10 seconds with `max_instances=1` and `coalesce=True`.

Approved constants:

| Constant | Value |
|---|---|
| Poll interval | 10 seconds |
| Claim batch | 50 |
| Expiry reconciliation batch | 50 |
| Delivery lease | 60 seconds |
| Provider connect timeout | 5 seconds |
| Provider total timeout | 10 seconds |

All providers use the same bounds: SMTP connection and overall send; Telegram HTTP connect and total request; webhook HTTP connect and total request. The lease exceeds the maximum total provider duration plus a safety margin.

Claim only never-claimed pending rows (`status = "pending"`, `claim_token = null`) with an atomic `find_one_and_update`, assigning a new `claim_token`, `claimed_at`, `claimed_by`, and `lease_expires_at`. Expiry reconciliation processes at most 50 rows per poll, changing expired claimed rows to `failed` with `delivery_outcome_unknown` and clearing lease fields. Expired rows are never re-claimed.

Finalization is conditional on `_id`, `claim_token`, and `status = "pending"`. A stale worker failing that condition discards its result. Provider calls run outside database transactions.

Monitor deletion cascades to its incidents' notifications. Unclaimed notification rows are deleted, preventing future claims. A worker re-verifies its claim immediately before starting the provider request, but a deletion race can still occur after that check. An external request already in progress cannot be cancelled, and previously delivered messages cannot be retracted. Existing partial-failure cascade semantics remain; transactional deletion is not introduced.

### 13.11 Encryption Key Migration

Re-encryption is an explicit, resumable migration:

- The checkpoint identifies `collection`, `secret_field`, and `last_processed_id`, with an updated timestamp.
- Records are scanned in `_id` order in bounded batches.
- For each field, the current ciphertext is decrypted with any valid key, re-encrypted with the primary key and fresh nonce, then written with a conditional update requiring the original ciphertext to be unchanged. A concurrent credential change therefore causes a zero match and is retried or deferred, never overwritten.
- An interrupted run resumes after the checkpoint; rerunning from the beginning is also safe because updates are conditional and idempotent.
- Migrated records are identified by the current envelope version and primary `key_id`.
- Completion audit verifies zero references to old key IDs, no unexplained decrypt failures, and reconciled record counts.
- Logs contain only counts, key IDs, and operationally necessary record identifiers-never plaintext, ciphertext, nonces, or partial secrets.
- Old keys remain through the rollback window. Rollback requires code that understands the new envelope and key list. A key is retired only after a clean audit, backup expiry, and the rollback window.

### 13.12 Legacy Notification Consistency

Before enabling normal notification delivery on an existing deployment:

1. Inventory incidents with `notification_events` and notification rows grouped by `(incident_id, event)`.
2. Detect notification rows whose incident lacks the corresponding marker.
3. For each such incident/event, add the marker with a conditional `$addToSet` only after verifying the rows reference an existing owned incident and valid event.
4. Do not delete, merge, or duplicate notification rows. The unique index remains in force.
5. Report markers without notification rows and invalid/orphaned rows for manual resolution; do not fabricate recipients or channel configuration.
6. Rerun the audit until it is idempotent and clean, then enable the delivery job.


---


## 14. Security Architecture

Security requirements are inherited from the PRD section 11 and resolved decisions (section 0). Summary:

- Password hashing: Argon2id (bcrypt 2b+ fallback); only hashes stored.
- JWT: HS256; secret from environment (minimum length enforced); access-token TTL 15 minutes; claims limited to `sub`, `role`, `iat`, `exp`; logout revocation list (limitation: in-memory revocation is not persistent).
- Authorization: role checks from the JWT `role` claim; admin endpoints under `/api/admin/*` require the `admin` role; regular users get `403 forbidden`.
- Data isolation: all user-owned queries filter by the authenticated user's id; cross-user access is treated as not found (404); admin access is limited to global aggregates and never exposes credentials or secrets.
- SSRF protection for monitor target URLs: URLs must be absolute http/https with no whitespace or userinfo. Validate at monitor creation and again before each check. Reject `localhost` and any destination whose literal or resolved IP is loopback, RFC1918/private, link-local, unique-local, multicast, reserved, or otherwise internal/non-public. Redirects may be followed only up to 5 times, and every redirect target must pass the same URL and resolved-IP validation before it is requested.
- SSRF protection for outgoing webhook destinations: webhook URLs are server-side request targets and are not exempt from SSRF protection merely because the server initiates the request. URLs must be absolute http/https with no whitespace or userinfo. Validate at configuration time and again immediately before each delivery. Reject `localhost` and any destination for which any resolved IP address is loopback, RFC1918/private, link-local, unique-local, multicast, reserved, unspecified, IPv4-mapped IPv6, or otherwise non-global. Connect to a validated IP address directly (do not let the HTTP client resolve the hostname again), preserve the original hostname in the `Host` header, and for HTTPS set `sni_hostname` so SNI and certificate verification remain correct. Disable environment proxies (`trust_env=False`), disable redirects (`follow_redirects=False`), and apply a 10-second total timeout with a 5-second connection timeout. Never log credential-bearing webhook URLs or secrets, and never return webhook secrets/credentials in API responses.
- DNS rebinding protection is explicitly out of scope for the MVP for monitor-target checks and general URL validation; pre-connection resolution checks are not represented as complete DNS-rebinding protection. Webhook delivery is different: it dials the validated IP directly, so the delivered request does not perform a second hostname resolution.
- PRD section 11.13 uses the same distinction: inbound-request SSRF protection, outbound monitor-target protection, and outbound webhook-destination protection are separate controls; outgoing webhook destinations are validated as server-side request targets.
- Rate limiting: auth endpoints 10 req/min per IP; other endpoints 100 req/min per client identity.
- Input validation: Pydantic schemas; unknown fields rejected; standard error envelope.
- Secrets management: environment variables or a secret store; never committed.
- Webhook URL security is governed by the outgoing-webhook SSRF rules above; delivery failures must not expose the destination URL, embedded credentials, signing secrets, or other webhook secrets in logs or API responses.
- Logging: no passwords, password hashes, JWT secrets, bot tokens, SMTP passwords, webhook URLs/secrets, encryption keys, or ciphertext.

---


## 15. Error Handling and Logging

- All errors use the standard envelope: `{"error": {"code": "...", "message": "..."}}`.
- Error codes: `invalid_token`, `token_expired`, `forbidden`, `not_found`, `conflict`, `validation_failed`, `rate_limit_exceeded`.
- Check-level errors (timeout, connection refused, DNS failure, SSRF violation, etc.) are recorded in ping logs with `error_code` and do not fail the API request.
- Notification failures are recorded on the notification document with status `failed` and an `error` message.
- Logs must not contain secrets (passwords, password hashes, JWT secrets, bot tokens, SMTP passwords, webhook secrets/credential-bearing URLs, encryption keys, or ciphertext). Log request metadata (method, status, latency) without credentials.

---


## 16. Scheduler and Multi-Instance Strategy

- The scheduler (APScheduler) triggers checks per monitor according to `interval_minutes` (1, 5, or 15 minutes).
- Paused monitors are skipped.
- **MVP scope: single-instance only.** Exactly one backend process and one scheduler instance may be deployed. Multi-instance deployment is explicitly unsupported in the MVP because there is no implemented distributed coordination to prevent duplicate scheduled checks.
- Redis is a future enhancement only. It is not part of the current MVP stack and must not be described as implemented until its deployment, lock semantics, TTLs, failure behavior, and operational ownership are designed and implemented in a later phase.
- Within the single scheduler instance, a single monitor is never checked more than once at the same time.
- The same APScheduler instance also runs the notification delivery job `notifications:deliver` every 10 seconds with `max_instances=1` and `coalesce=True`. Registration is idempotent and uses the scheduler instance returned at startup. No second scheduler is created.
- Startup order is database, scheduler, monitor-job reconciliation, then notification-job registration. Failure at any step follows the existing startup cleanup: stop the scheduler first, then the database, preserving the original startup exception.
- Delivery claims at most 50 pending notifications per poll, reconciles at most 50 expired claims, and uses a 60-second lease, 5-second connection timeout, and 10-second total provider timeout.

---


## 17. Deployment Architecture

Design-level deployment (Docker, GitHub Actions, Render):

- **Frontend**: React/Vite static build, served by the hosting platform (Vercel-compatible) or via Docker.
- **Backend**: FastAPI application (uvicorn) packaged in a Docker container; deployed to Render or similar.
- **Database**: MongoDB Atlas; connection string provided via the `MONGODB_URI` environment variable.
- **Background jobs**: the APScheduler process runs inside the backend container (MVP assumption: a single instance).
- **External services**: SMTP server, Telegram Bot API, and webhook endpoints are called over the network; their credentials are provided via environment variables or user-level configuration.
- **Health**: the backend exposes standard API documentation endpoints (e.g., `/docs`, `/openapi.json`) if enabled.

---


## 18. Scalability and Future Improvements

Current MVP limits: single backend instance (HA not provided), in-memory logout revocation, no monitor-target DNS rebinding protection (webhook delivery pins the validated IP), no notification retry.

Future improvements (also listed in PRD section 15/16):

- Refresh tokens for longer sessions.
- Automatic retry of failed notifications with exponential backoff.
- DNS rebinding protection (validate resolved IP at connection time).
- Additional HTTP methods for monitor checks.
- High availability and multi-instance operation, including a future distributed-coordination design (for example, a Redis-based lock) before multiple scheduler instances are supported.
- Distributed multi-region monitoring.
- Advanced machine-learning anomaly detection.
- Paid subscriptions and billing.
- Mobile applications.
- Complex enterprise integrations.

---


## 19. Architectural Decisions and Trade-offs

| Decision | Options | Chosen | Trade-off / reason |
|---|---|---|---|
| Password hashing | Argon2id, bcrypt | Argon2id (bcrypt 2b+ fallback) | Argon2id is recommended and memory-hard; cost is acceptable for MVP. |
| JWT | HS256, RS256 | HS256 | Simpler for a single-backend MVP; secret from environment. |
| JWT expiry / refresh | 15 min access token, no refresh | 15 min; no refresh tokens | Matches PRD; short-lived tokens reduce risk. |
| Logout | Revocation list | Revocation list (limitation: in-memory not persistent) | Guarantees invalidation only with a persistent store. |
| Monitor deletion | Cascade vs. retain | Cascade | Keeps data consistent across ping logs, incidents, and notification history; ping logs already expire in 30 days. Existing partial-failure semantics remain. |
| Status classification | success / failure / neutral | Neutral for unlisted codes | Prevents 4xx from being an outage; configurable via status code lists. |
| Scheduler deployment scope | Single instance vs. Redis-coordinated multi-instance | Single backend/scheduler instance only for the MVP | Multi-instance deployment is unsupported until distributed coordination is implemented; Redis is a future enhancement and is not in the current stack. |
| Notification retry | Automatic vs. none | None in MVP | Avoids duplicate spam; failures recorded. |
| SSRF / DNS rebinding | Full protection vs. URL/IP validation for monitor targets and webhook destinations | Monitor target validation plus dedicated outgoing-webhook SSRF validation with validated-IP connection pinning; webhook redirects disabled; monitor-target rebinding protection remains future work | Both URL classes initiate server-side requests and require validation; webhook delivery pins the validated IP while general monitor-target rebinding protection remains out of scope. |
| Concurrency | Per-monitor serialization vs. global serialization | Per-monitor serialization | Allows concurrent checks across monitors while preventing duplicate checks for one monitor. |

## 20. Hybrid AIOps Foundation (Prompt 1)

Preserved unchanged: PyMongo Async/`AsyncMongoClient` (no Motor
migration), the FastAPI factory/lifespan, Argon2id + HS256 JWT auth,
AES-256-GCM AAD-bound secrets, SSRF-safe pinned-IP checking,
transactional incident boundaries, and the fenced at-most-once
notification state machine (`pending`/`sent`/`failed`).

### 20.1 New collections and retention (D6)

- `agent_metrics`: `(monitor_id, recorded_at)` compound index; TTL on
  `recorded_at` (30 days). Agent-supplied timestamps are bounded
  (±5 min future skew) at ingestion.
- `otp_codes`: `email` index; TTL on `expires_at` (300 s). MongoDB TTL
  deletion is asynchronous — expiry is also enforced in code.
- `monitor_daily_stats`: unique `(monitor_id, date)`; TTL on `date`
  (90 days). Document shape (written by the Prompt 2 aggregation job;
  Prompt 1 defines schema/indexes and pure consumers only):
  `monitor_id, date, uptime_seconds, downtime_seconds, total_checks,
  successful_checks, failed_checks, latency aggregates
  (avg/min/max/p95 or sums/counts), Apdex aggregates
  (satisfied/tolerating/frustrated counts)`.
- `monitors.agent_key_hash`: sparse index supporting ingest lookup.

Raw `ping_logs` remain 30-day TTL; therefore monthly SLA and 90-day
reporting must read daily aggregates, never expired raw logs.

### 20.2 OTP lifecycle (D2)

Codes are six digits from `secrets`, stored only as HMAC-SHA256 keyed
by the JWT secret, valid 5 minutes, maximum 3 attempts enforced by an
atomic `find_one_and_update` increment before constant-time
comparison, 30-second resend cooldown, consumed on success. Delivery
uses the dedicated system mailer (`backend/mailer.py`); the console
fallback is development-only, explicitly flagged, and rejected in
production configuration. Password registration/login are unchanged;
OTP verification is an email-possession sign-in for existing
accounts and returns the normal access token only after success.
Unknown emails receive the identical public `send-otp` response.

### 20.3 Predictor contract (`backend/predictor.py`)

Pure standard-library functions returning, per metric: `metric,
current_value, mean, standard_deviation` (population),
`velocity_per_minute` (endpoint slope), `estimated_minutes_to_threshold`
(never negative; `None` when not approaching), `z_score,
consecutive_trend, confidence` (documented sample-count/volatility
heuristic, not a calibrated probability), `status`
(`insufficient_data|normal|anomaly|degrading|threshold_approaching`),
and `reasons[]`. Minimum 10 usable samples by default. The module
triggers no notifications or remediation.

### 20.4 SRE metrics (`backend/sre_metrics.py`)

Apdex with configurable target `T` (satisfied `<=T`, tolerating
`<=4T`, frustrated `>4T`; failed/no-latency checks count frustrated in
the sample helper; empty input yields `score=None`). Error budget
defaults to 99.9% over explicit UTC calendar-month boundaries
(allowed downtime = month seconds × 0.001); absent measurements yield
`insufficient_data`, never an assumed zero. MTTR is the mean persisted
`downtime_seconds` over resolved incidents in a caller window (the
persisted downtime runs from failure-streak start to the recovery
check, so it includes threshold-crossing time).

### 20.5 SSL/security auditor (`backend/auditor.py`)

Isolated primitives: certificate expiry classification and
`ssl_days_remaining` from a `getpeercert()` mapping; header presence
for HSTS/CSP/X-Frame-Options (CSP `frame-ancestors` satisfies frame
protection); grading rubric A+–D (certificate health 50/35/20 points,
HSTS 20, CSP 20, frame protection 10; non-OK/expired certificates
force D). The standalone probe resolves only through the SSRF-safe
pinned resolver, connects to a validated public IP, and keeps SNI +
hostname verification via a verifying context. Capturing headers/
certificates inside the streaming checker is a Prompt 2 integration
(dependency recorded in the module docstring).

### 20.6 Agent authentication (D3)

Keys are `pgagent_` + 32 random bytes (urlsafe), returned once by
`POST /api/monitors/{id}/agent-key` (also rotation; previous key
invalid immediately). Only the SHA-256 hash is stored; verification
is constant-time. `DELETE .../agent-key` revokes. `POST
/api/agent/ingest` (`X-Agent-Key`) appends telemetry for the key's
monitor only — no settings read/write authority. The standalone
client in `agent/pulse_agent.py` (psutil pinned in
`agent/requirements.txt`, verified on CPython 3.11) sends every 30 s
by default, refuses plain HTTP to non-local endpoints, and retries
transient failures with capped backoff. Monitor deletion cascades to
`agent_metrics`. Ingestion writes the telemetry and a fenced monitor
update in one transaction, so deletion or key rotation and ingestion
serialize; a losing request persists no telemetry. Per D5, no
shared-HTTP-client refactor was done in
Prompt 1 (superseded by §21.3 in Prompt 2); per D7, auto-healing
remains future work with its own execution state separate from
notification statuses.

## 21. Prompt 2: Aggregation, Assertions, Audit Capture, Shared Client

### 21.1 Daily aggregation (`backend/aggregation_service.py`)

`aggregate_monitor_day(monitor_id, day)` streams that UTC day's
`ping_logs` (cursor, O(1) memory) and upserts one
`monitor_daily_stats` record: `total/successful/failed_checks`,
`uptime_percentage` (existing failed-check semantics),
`avg/min/max_latency_ms` + `latency_count`, `downtime_seconds`,
`downtime_is_estimated`, `uptime_seconds` (complete days only,
else null), `data_quality`, `coverage_ratio`, `generated_at`.
Recomputation is wholesale from source logs, so late records are
picked up by re-running; the unique `(monitor_id, date)` index plus
upsert makes concurrent/duplicate runs converge to one record.
Downtime is the sum of failed-run spans (first failed check →
next non-failed check, clamped to the day; open runs end at
midnight and are flagged estimated). Coverage uses the monitor's
configured interval. A weaker recomputation never overwrites a
complete/partial record; monitor deletion cascades to aggregates.
Scheduler: one idempotent cron job `aggregation:daily` at 00:05
UTC (`max_instances=1`, coalesce), registered in lifespan beside
the notification poll; per-monitor failures are logged and isolated.

### 21.2 Assertions (D4)

Monitor fields `assertion_type` (`keyword|json`), `expected_keyword`
(≤500 chars), `expected_json_path` (dotted keys/indices, ≤200),
`expected_json_value` (≤500) are strictly validated on
create/update (merged-config validation on update; explicit nulls
clear fields; `{"assertion_type": null}` clears all). During a
check, only for responses whose status is in the monitor's success
codes, at most `ASSERTION_MAX_BODY_BYTES` (default 65,536) are
stream-read (+1 byte to detect truncation, then reading stops).
Keyword search runs on that prefix; JSON requires a complete
(non-truncated) valid document. Failure yields
`error_code="assertion_failed"` with a bounded diagnostic that
never contains body content; the check flows through the unchanged
`check_service`/`incident_service` path (DOWN + threshold +
incident lifecycle). Monitors without assertions never read bodies.

### 21.3 Shared HTTP client and the keepalive trade-off (D5)

One `httpx.AsyncClient` is created in the FastAPI lifespan
(`configure_monitoring_runtime`), stored on `app.state.http_client`
and in a module registry used by scheduler-triggered checks, and
closed on shutdown after the scheduler stops. Limits:
`HTTP_MAX_CONNECTIONS` (default 150), `HTTP_MAX_KEEPALIVE_CONNECTIONS`
(**default 0**). Rationale, verified against installed httpcore
1.0.9: the connection pool reuses idle connections by IP `Origin`
only (`can_handle_request: origin == self._origin`), ignoring
hostname/SNI. With pinned-IP requests, two hostnames on one CDN IP
would share a TLS session validated for the first hostname,
weakening certificate verification for the second. Keepalive 0
restores per-connection SNI/cert validation while
`max_connections` still bounds connection count; operators may
raise keepalive only accepting that trade-off. Per-request
timeout travels via httpx request extensions
(`timeout.as_dict()`, httpx 0.28 has no `send(timeout=...)`),
preserving each monitor's `timeout_seconds` on the shared client.
Explicit test `transport=` injection keeps legacy per-check
clients. Concurrency is bounded by a per-event-loop
`asyncio.Semaphore` (`MONITOR_CHECK_CONCURRENCY`, default 50)
around check execution; waiting cancellation consumes no slot and
one check's failure cannot affect others. These are initial
values, **not** validated capacity claims.

### 21.4 Certificate/header capture

For each final response the checker records security-header
presence and, for HTTPS when the transport exposes the peer
certificate (`ssl_object`/`network_stream` extensions; otherwise
"not captured", never fabricated), certificate expiry/days and the
Prompt 1 grade. Fields are persisted on `ping_logs` and mirrored
on the monitor (`ssl_days_remaining`, `certificate_expiry`,
`security_grade`, `hsts_present`, `x_frame_options_present`,
`csp_present`), exposed additively in `MonitorResponse` and
`MonitorCheckResponse`. Audit outcomes never alter availability
classification, and no extra network request is made.

## 22. Prompt 6 remediation control plane

Auto-healing is an opt-in, owner-scoped control plane in
`backend/remediation.py`, deliberately separated from monitoring,
incident, and notification state machines. **No real execution
adapter exists in this deployment**: the catalog
(`restart_service`, `purge_cache`, `rotate_tls_certificate`) is
dry-run/NOT_CONFIGURED-only, and the sole future extension point is
the narrow `RemediationAdapter` interface accepting signed,
catalogued envelopes — never caller commands. Decisions are claimed
atomically on a per-monitor coordinator document (cooldown + attempt
window) with unique nonce/idempotency indexes, executed under
fenced leases (monotonic token, capped heartbeats, token-conditioned
completion), optionally gated by expiring human approval bound to
execution + policy version, and verified against subsequent real
monitoring checks (`execution_result` ≠ `service_recovered`).
HMAC-SHA256 envelopes use the dedicated `REMEDIATION_SIGNING_KEY(S)`
config (never the JWT secret) with 300 s TTL and constant-time
verification. A 3-failure circuit breaker (1 h open) and the
`REMEDIATION_KILL_SWITCH` env kill switch fail closed server-side. A
1-minute scheduler evaluation job consumes open incidents plus
AIOps anomaly evidence only — predictions alone never trigger, and
evaluation failures are isolated from the check path. Full contract:
`docs/API_CONTRACT.md` §20.

## 23. Prompt 7 Docker restart adapter

`backend/docker_adapter.py` implements the first real
`RemediationAdapter` for `restart_service` only, speaking the Docker
Engine API over a Unix socket via httpx `uds` transport (no CLI).
Targets come exclusively from the server-side
`DOCKER_REMEDIATION_TARGETS` mapping (full 64-hex container IDs bound
to monitor IDs); each restart is preceded by an inspect enforcing
exact ID, `com.pulseguard.managed=true` /
`com.pulseguard.monitor_id=<monitor>` labels (plus optional
configured expected labels), and running state. The sole mutating
call is bounded `POST /containers/{id}/restart?t=…`. Inspect-phase
failures are known not-executed; post-send timeouts/connection loss
are `docker_outcome_unknown` and are never retried. Success enters
the existing verification-pending lifecycle — the adapter never
resolves incidents. Availability is reported dynamically in the
catalog; the daemon socket is documented as host-root-equivalent
access requiring a hardened deployment (ideally a restricted proxy).
Full contract: `docs/API_CONTRACT.md` §21.

## 24. Prompt 17 account management

Account lifecycle lives in `backend/account.py` (profile,
password, verified email change, deletion) on top of the existing
`auth.py`/`security.py` primitives — no duplicate hashing or token
code. Two mechanisms carry the design:

- **Token versioning.** JWTs carry a `tv` claim; `get_current_user`
  compares it with the stored `users.token_version` (absent = 0, so
  pre-Prompt-17 tokens and records keep working). Password changes
  and verified email changes increment the stored version, which
  invalidates every outstanding session — including the caller's —
  without introducing a session store or weakening the existing
  process-local revocation list (the presented token is still revoked
  explicitly). The supported topology remains one backend process
  (see §16), so version checks are always against the same database.
- **Transactional deletion.** `POST /api/me/delete` verifies the
  password and typed confirmation, refuses (`409`) while any owned
  remediation execution is in a state that could still act
  (`PENDING`/`AWAITING_APPROVAL`/`APPROVED`/`RUNNING`) or holds an
  unexpired lease; the check is repeated inside the transaction so
  `with_transaction` retries re-evaluate it. It then runs one MongoDB
  transaction that owner-tombstones remediation audit
  executions (tombstone owner, approver removed, signed payload
  untouched — retention policy undecided, see
  `docs/SECURITY_OPERATIONS.md` §4) and deletes all owner-scoped
  operational data (notifications, incidents, policies, cooldowns,
  email-change requests, OTP codes, per-monitor logs/metrics/daily
  stats, monitors — which also revokes agent keys — and finally the
  user record; embedded notification settings die with the user).
  Retained executions receive `account_deleted_at`, which
  `remediation.acquire_lease` requires to be absent; a worker can no
  longer lease an execution after the deletion check. The final user
  delete is compare-and-set on the verified password hash and token
  version, so a concurrent password/verified-email change returns
  `409 account_changed` and rolls back the transaction. The unique
  `(user_id)` index on `email_change_requests` makes concurrent email
  change starts deterministic. The signed execution envelope remains
  immutable and may contain the original owner id; this is an explicit
  audit-retention limitation, not a claim of full anonymization.
  Scheduler reconciliation and late-monitor/artifact cleanup are
  post-commit, best-effort side effects because they cannot join the
  transaction; stale jobs no-op, late owner-scoped rows are removed, and
  startup reconciliation converges. Full contract:
  `docs/API_CONTRACT.md` §23.
