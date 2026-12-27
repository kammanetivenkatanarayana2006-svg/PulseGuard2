# PulseGuard

API uptime & performance monitoring SaaS with predictive AIOps and a secure,
opt-in Docker auto-remediation control plane.

**Monitor. Detect. Alert. Recover.**

## Highlights

- Scheduled HTTP(S) monitoring with SSRF-safe pinned-IP checks, assertions,
  SSL/security-header audits, and incident management.
- Owner-scoped APIs: auth (password + email OTP), monitors, SLA/SRE
  (Apdex, error budget, MTTR), daily analytics, agent telemetry,
  predictive insights, baselines/anomaly detection/correlation, and
  notification history/settings (email, Telegram, webhook).
- Remediation control plane: disabled and dry-run by default, HMAC-signed
  executions, atomic cooldowns, fenced leases, human approval, circuit
  breaker, global kill switch — with a real Docker Engine adapter that can
  restart only server-authorized, correctly labelled containers.
- Public status pages, dark/light themes, responsive dashboard.

## Screenshots

Captured from the real running application in a local, isolated demo
environment (disposable test account, safe public test endpoints) - not
production captures.

### Dashboard

![PulseGuard dashboard](https://raw.githubusercontent.com/kammanetivenkatanarayana2006-svg/PulseGuard2/main/docs/screenshots/github-showcase/02-dashboard.png)

### Login

![PulseGuard login page](https://raw.githubusercontent.com/kammanetivenkatanarayana2006-svg/PulseGuard2/main/docs/screenshots/github-showcase/01-login.png)

### Monitors

![Monitor list](https://raw.githubusercontent.com/kammanetivenkatanarayana2006-svg/PulseGuard2/main/docs/screenshots/github-showcase/03-monitors.png)

### Monitor details and analytics

![Monitor details and analytics](https://raw.githubusercontent.com/kammanetivenkatanarayana2006-svg/PulseGuard2/main/docs/screenshots/github-showcase/04-monitor-details-analytics.png)

### Incidents

![Incident management](https://raw.githubusercontent.com/kammanetivenkatanarayana2006-svg/PulseGuard2/main/docs/screenshots/github-showcase/05-incidents.png)

### AIOps

![AIOps overview](https://raw.githubusercontent.com/kammanetivenkatanarayana2006-svg/PulseGuard2/main/docs/screenshots/github-showcase/06-aiops.png)

### Remediation

![Remediation control panel](https://raw.githubusercontent.com/kammanetivenkatanarayana2006-svg/PulseGuard2/main/docs/screenshots/github-showcase/07-remediation.png)

### Notification settings

![Notification settings](https://raw.githubusercontent.com/kammanetivenkatanarayana2006-svg/PulseGuard2/main/docs/screenshots/github-showcase/08-notification-settings.png)

### Public status page

![Public status page](https://raw.githubusercontent.com/kammanetivenkatanarayana2006-svg/PulseGuard2/main/docs/screenshots/github-showcase/09-public-status-page.png)

### Mobile dashboard (390px)

![Mobile dashboard](https://raw.githubusercontent.com/kammanetivenkatanarayana2006-svg/PulseGuard2/main/docs/screenshots/github-showcase/10-mobile-dashboard.png)

Responsive layout was checked at 1440px, 1280px, 1024px, 768px, 390px,
and 360px on the dashboard, monitors, incidents, AIOps, notifications,
settings, and admin routes; no horizontal overflow was detected.
## Architecture summary

The React SPA talks to the FastAPI backend over owner-scoped REST APIs
(Bearer JWT; the stored database role/status is authoritative on every
request). The backend runs a process-local APScheduler that executes
SSRF-safe pinned-IP monitor checks, persists results transactionally,
opens/resolves incidents on failure streaks, and feeds daily
aggregation, SLA/SRE metrics, and statistical AIOps (linear-extrapolation
threshold analysis and robust z-score anomaly detection — heuristic
signals, not machine learning). Notifications fan out through a
centralized system-SMTP mailer plus per-user Telegram/webhook
providers; the remediation control plane (catalog, signed executions,
fenced leases, human approval, kill switch) stays disabled/dry-run
unless an operator deliberately enables it. The Admin Portal
(dashboard, user management, invitations, system health, audit logs)
sits behind the same authentication infrastructure with an additional
server-side admin gate.

## Technology stack

- **Frontend:** React 18, Vite 6, React Router 6, Tailwind CSS, Recharts,
  lucide-react (dark/light themes, responsive layouts).
- **Backend:** Python 3.11, FastAPI, Pydantic 2, Uvicorn, APScheduler,
  PyJWT (HS256), Argon2id password hashing (`argon2-cffi`), `cryptography`.
- **Database:** MongoDB via PyMongo (async); privilege-changing
  operations and check persistence use multi-document transactions, so
  a replica-set-shaped deployment (Atlas or single-node replica set)
  is required for those paths.
- **Delivery:** Docker (non-root backend image, nginx-served frontend),
  Docker Compose reference stack, Render Blueprint (`render.yaml`),
  GitHub Actions CI.

## Run locally

Backend (Python **3.11**). Run from the **repository root** (the code
imports the `backend` package; starting inside `backend/` cannot
resolve `backend.main`):

```bash
python3.11 -m venv .venv && . .venv/bin/activate
pip install -r backend/requirements.txt
cp backend/.env.example backend/.env   # fill in MongoDB/JWT/encryption secrets
uvicorn backend.main:app --port 8000 --workers 1
```

On Windows PowerShell, activate with `.venv\Scripts\Activate.ps1`
instead of the `source` line. Exactly one worker/process is required
(the scheduler and rate limiter are process-local; see
`SINGLE_INSTANCE_ATTESTED` in `docs/DEPLOYMENT.md`).

Frontend:

```bash
cd frontend && npm install && npm run dev   # http://localhost:5173
```

## Production deployment

See **[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)** — topology (exactly one
backend process), environment variables, Docker Compose reference
deployment, Docker socket security, backup/restore, and rollback.

API contract: [docs/API_CONTRACT.md](docs/API_CONTRACT.md) ·
Architecture: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) ·
Security operations (audit retention, Docker proxy assessment, SMTP status):
[docs/SECURITY_OPERATIONS.md](docs/SECURITY_OPERATIONS.md)

## Project structure

- `backend/` — FastAPI application (auth/OTP, monitors, incidents,
  notifications, AIOps/intelligence, remediation, agent ingestion) plus
  `backend/requirements.txt` (Python 3.11 pins) and `backend/Dockerfile`.
- `frontend/` — React + Vite SPA (`src/pages`, `src/components`,
  `src/auth`, `src/api`), built to static assets served by nginx in
  Docker (`frontend/Dockerfile`).
- `agent/` — optional host agent (`pulse_agent.py`) reporting telemetry
  with a per-monitor agent key.
- `docs/` — API contract, architecture, deployment, security operations,
  and the submission documents below.
- `tests/` — backend pytest suites (fake in-memory MongoDB, mocked
  SMTP/Telegram/webhook/Docker transports; no real email is sent).

## Environment configuration (placeholders only — never commit secrets)

Copy `backend/.env.example` (local) or `.env.production.example`
(production) and fill in: `MONGODB_URI`, `MONGODB_DATABASE`,
`JWT_SECRET` (≥32 chars), `SECRET_ENCRYPTION_KEYS` (base64 32-byte
keys), `CORS_ALLOW_ORIGINS`, `TRUSTED_HOSTS`, and the centralized
system SMTP settings `SYSTEM_SMTP_HOST`, `SYSTEM_SMTP_PORT`,
`SYSTEM_SMTP_USERNAME`, `SYSTEM_SMTP_PASSWORD`, `SYSTEM_SMTP_FROM`
(all PulseGuard email — OTP and incident notifications — uses this
sender over verified TLS: STARTTLS on port 587, implicit TLS on 465). Production additionally requires
`SINGLE_INSTANCE_ATTESTED=true` (exactly one backend process) and
supports `REMEDIATION_KILL_SWITCH` (Compose defaults it to `true`) and
`DOCKER_REMEDIATION_ENABLED` (defaults to `false`). Optional outbound
`REMEDIATION_SIGNING_KEY(S)` (never the JWT secret) are required before
real Docker remediation can run. See `docs/DEPLOYMENT.md` for the full
annotated list.

## Testing

```bash
# Backend (from the repository root; fake DB + mocked transports)
python -m pytest tests/test_auth.py tests/test_incident_service.py -q
python -m pytest tests/test_notification_delivery.py tests/test_prompt11_release.py -q

# Frontend production build
cd frontend && npm run build
```

Interactive API docs are available in development at
`http://localhost:8000/docs` (disabled when `APP_ENV=production`).
Health/readiness: `GET /health`, `GET /readyz`.

## Submission documents

- [docs/PROJECT_SUBMISSION_GUIDE.md](docs/PROJECT_SUBMISSION_GUIDE.md) —
  overview, objectives, modules, architecture, security, limitations.
- [docs/PROJECT_DEMO_GUIDE.md](docs/PROJECT_DEMO_GUIDE.md) — a safe
  10–15 minute demonstration sequence.
- [docs/FINAL_RELEASE_STATUS.md](docs/FINAL_RELEASE_STATUS.md) — verified
  features, test results, deployment status, known limitations.

## Limitations (honest scope)

Single-instance backend only (process-local scheduler/rate limiter);
live SMTP, live Telegram/webhook delivery, MongoDB Atlas, and cloud
deployment were **not** live-verified for this submission (verified by
mocked-transport tests and config inspection). Real Docker
auto-healing was verified end-to-end **only** against one disposable
container in isolated WSL2 (owner-approved `restart_service` plus
monitoring-based recovery), not in a production deployment — see
`docs/FINAL_RELEASE_STATUS.md`. All email uses
centralized system SMTP with mandatory certificate/hostname
verification; per-user SMTP settings are retained only for
settings-API compatibility. Remediation stays disabled/dry-run unless
an operator explicitly enables it with signing keys, target mappings,
approval, and the kill switch off.

## Security notes

- Passwords are hashed with Argon2id; roles are read from the database
  on every request (never trusted from JWT claims or client input),
  and `token_version` invalidation kills sessions after password
  changes/resets, suspension, and role changes.
- OTP, password-reset, and admin-invitation codes are stored only as
  HMAC hashes, with expiry, attempt caps, and atomic single-use
  consumption; responses are enumeration-safe.
- The first administrator is created only via the operator CLI
  bootstrap (`python -m backend.admin_bootstrap`, env-gated and
  audited — see `docs/ADMIN.md`); there is no public admin
  registration. Additional admins join by single-use, email-bound
  invitations.
- Privilege changes (suspend/reactivate/role/bootstrap) run in
  transactions serialized through a database guard document so
  concurrent operations cannot leave zero active administrators, and
  every change is written to the immutable admin audit log.
- The OTP console fallback is rejected in production; SMTP always
  uses verified certificate/hostname checking.

## Author

**Project:** PulseGuard<br>
**Project Author:** Venkata Narayana Kammaneti
