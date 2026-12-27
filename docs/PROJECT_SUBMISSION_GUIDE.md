# PulseGuard — Project Submission Guide

Final-year college project submission document. For exact API shapes see
`docs/API_CONTRACT.md`; for design rationale see `docs/ARCHITECTURE.md`;
for deployment see `docs/DEPLOYMENT.md`; for test evidence and current
status see `docs/FINAL_RELEASE_STATUS.md`.

## 1. Project overview

PulseGuard is an API uptime and performance monitoring platform with
predictive AIOps and a secure, opt-in auto-remediation control plane:
**Monitor. Detect. Alert. Recover.** Users register monitors for HTTP(S)
endpoints, PulseGuard checks them on a schedule with SSRF-safe
pinned-IP requests, opens incidents on failure streaks, resolves them on
recovery, and notifies owners by email, Telegram, and webhooks. On top
of raw checks it layers SSL/security auditing, SLA/SRE metrics, daily
analytics, baselines/anomaly detection, incident correlation, and
trend predictions — all presented through a React dashboard. An
optional host agent reports system telemetry per monitor.

## 2. Objectives

- Reliable owner-scoped uptime/latency monitoring with correct incident
  lifecycle (open once per failure streak, resolve on recovery).
- Trustworthy alerting: authenticated users, email OTP login, and
  notification delivery with at-most-once semantics and no blind retries.
- Honest intelligence: predictions/baselines/anomalies report
  `insufficient_data` below minimum sample thresholds instead of
  fabricating numbers.
- Safe automation: remediation is a control plane with approval, HMAC
  signing, fencing, cooldowns, and a global kill switch; real Docker
  execution is disabled by default and limited to `restart_service`
  on server-mapped, correctly labelled containers.
- Security-first defaults: verified TLS everywhere outbound (including
  SMTP STARTTLS), SSRF-pinned monitoring, encrypted secrets at rest,
  and production configuration that fails closed.

## 3. Major modules

| Module | Responsibility |
|---|---|
| Auth (`backend/auth.py`, `otp.py`, `security.py`, `account.py`) | Registration/login, Argon2id password hashing, HS256 JWTs (15-min default expiry, revocation list + token versioning), email OTP (5-min TTL, 3 attempts, 30s resend cooldown), account management. |
| Monitoring (`monitors.py`, `monitoring.py`, `check_service.py`, `auditor.py`, `url_validation.py`) | Monitor CRUD (owner-scoped), SSRF-safe pinned-IP checks with per-hop redirect revalidation, assertions, SSL/security-header audits. |
| Incidents (`incident_service.py`, `incidents.py`) | Failure-streak → single OPEN incident; first success → resolve; transactionally deduplicated. |
| Notifications (`notification_service.py`, `notification_providers.py`, `mailer.py`) | Incident-triggered rows with immutable recipient snapshots; fenced claimed delivery (60s leases, at-most-once); centralized system SMTP for all email; Telegram/webhook adapters with channel isolation. |
| Analytics/SRE (`aggregation_service.py`, `sre_metrics.py`, `analytics.py`, `dashboard.py`) | Daily rollups, SLA/uptime, Apdex, error budgets, MTTR, latency charts. |
| Intelligence/AIOps (`predictor.py`, `baseline_engine.py`, `anomaly_detector.py`, `correlation_engine.py`, `intelligence.py`, `aiops.py`) | Trend prediction (≥10 samples), winsorized baselines (≥10/30 samples), anomaly detection, correlation — owner-isolated, `insufficient_data` instead of invented values. |
| Remediation (`remediation.py`, `docker_adapter.py`) | Policies, approval workflow, HMAC-signed executions, nonce/idempotency, fenced leases, cooldowns, circuit breaker, global kill switch; Docker adapter performs only `restart_service`; recovery verified from subsequent real checks (≥2), never by directly resolving incidents. |
| Agent (`agent.py`, `agent/pulse_agent.py`) | Per-monitor agent keys, telemetry ingestion (clock-skew bounded), host metrics. |
| Frontend (`frontend/src/`) | React SPA: landing, login/register/OTP, dashboard, monitors, incidents, notifications + settings, AIOps, remediation views, user settings, public status pages; route guards and dark/light theme. |

## 4. Technology stack

- **Backend:** Python 3.11, FastAPI, Uvicorn (exactly 1 worker), MongoDB
  (Atlas in deployment; fake in-memory DB in tests), APScheduler
  (in-process), httpx (pinned-IP transport), PyJWT (HS256), Argon2id,
  cryptography (AES-GCM secret encryption).
- **Frontend:** React 18, Vite 6, React Router 6, Tailwind CSS, Recharts,
  Lucide icons; production build served by nginx.
- **Deployment artifacts:** `backend/Dockerfile` (python:3.11-slim,
  non-root, healthcheck), `frontend/Dockerfile` (node:22 build →
  nginx:1.27), `docker-compose.yml` (single-instance `app` profile;
  Docker-remediation socket only via an explicit opt-in profile).
- **External services (configuration, not bundled):** MongoDB Atlas,
  system SMTP server, Telegram Bot API (user-configured bots), webhook
  endpoints (user-configured), Docker Engine (only if remediation is
  explicitly enabled).

## 5. Architecture explanation

The backend is a single FastAPI process (the scheduler, rate limiter,
and token-revocation list are process-local, so production requires
`SINGLE_INSTANCE_ATTESTED=true` and `--workers 1`). Scheduled monitor
checks run through an SSRF-safe transport that resolves hostnames once
to public IPs, pins the connection to a validated IP with SNI/Host
intact, verifies TLS, and revalidates every redirect hop. Check results
feed the incident service inside MongoDB transactions: an incident and
its notification rows are created exactly once per transition.
Notifications are claimed by a worker with fenced leases
(claim token + expiry + final atomic authorization immediately before
dispatch) and finalized exactly once. Email — OTP and incident — goes
through one sender, `backend/mailer.py`: verified STARTTLS
(`ssl.create_default_context()`, `CERT_REQUIRED` + hostname checks),
authentication only after the upgrade, `SYSTEM_SMTP_FROM` identity, and
recipients taken from immutable notification snapshots. AIOps reads
only the caller’s own monitors/logs and reports data-quality honestly.
Remediation executions are HMAC-signed envelopes executed under fenced
leases; the Docker adapter accepts only the `restart_service` action
for server-side monitor→container mappings with expected labels,
behind the kill switch and approval gates. The React SPA talks to the
API with a Bearer token; secrets are never returned by the API.

## 6. Security features

- Argon2id password hashing; generic login errors; JWT expiry,
  algorithm allow-list (HS256), revocation, and token-version
  invalidation on password/email change.
- OTP: HMAC-hashed at rest, 5-minute expiry, 3-attempt cap, 30-second
  resend cooldown, codes never returned over HTTP; console fallback is
  development-only and rejected in production.
- Centralized SMTP security: mandatory verified STARTTLS, send-stage
  outcome classification (`smtp_error` for pre-dispatch/definitive
  refusals vs `delivery_outcome_unknown` after DATA dispatch without
  confirmable acceptance — never blindly retried, never false success).
- SSRF defenses on monitor checks and webhooks (public-IP pinning,
  redirect revalidation, no ambient proxy trust).
- Secrets encrypted at rest (per-user/per-monitor contexts), never
  serialized or logged; production rejects wildcard CORS, debug mode,
  short JWT/signing keys, missing encryption keys, and OTP console
  fallback; API docs/OpenAPI are disabled in production.
- Remediation: disabled by default (`DOCKER_REMEDIATION_ENABLED=false`;
  Compose production example arms `REMEDIATION_KILL_SWITCH=true`),
  HMAC-signed envelopes with dedicated keys, approval + expiry,
  nonce/idempotency, fencing tokens, cooldowns, circuit breaker, and
  recovery verification from real subsequent checks.

## 7. Limitations

- **Single-instance only:** no horizontal scaling (process-local
  scheduler/rate limiter/revocation list).
- **Not live-verified in this submission:** real SMTP delivery,
  Telegram/webhook delivery, MongoDB Atlas operations, and cloud
  deployment (verified instead by mocked-transport tests and
  configuration inspection). Real Docker auto-healing was verified
  end-to-end only in an isolated WSL2 E2E harness against one
  disposable container (owner-approved `restart_service` plus
  monitoring-based recovery); production Docker deployment and
  distributed remediation remain unverified. See
  `docs/FINAL_RELEASE_STATUS.md` §7.
- Per-user SMTP settings are legacy compatibility data; incident email
  always uses centralized system SMTP (recipients still need a valid
  monitor `alert_email`).
- Predictions require ≥10 usable samples and baselines ≥10 (learning)
  / ≥30 (ready) samples; sparse monitors legitimately show
  `insufficient_data`.
- Docker socket access is host-root-equivalent; real deployments
  should use a restricted Docker API proxy (see
  `docs/SECURITY_OPERATIONS.md`).
- No automatic notification retry (by design, at-most-once delivery).
