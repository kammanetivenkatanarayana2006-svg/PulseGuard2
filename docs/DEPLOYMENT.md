# PulseGuard Deployment Guide (Prompt 9)

PulseGuard is deployed as **exactly one backend process** plus a static
frontend behind a reverse proxy, using external MongoDB Atlas. This
topology is not optional: the scheduler, rate limiter, and several
in-process guards are process-local (see "Single-instance constraint").

The recommended managed deployment is the **Render Blueprint** in
`render.yaml`: one paid Render Docker web service for the backend, one
free Render static site for the built frontend, and a free MongoDB Atlas
M0 cluster. See "Recommended production hosting: Render" below.

## Local development setup

Prerequisites: **Python 3.11**, **Node.js 22** with npm (matching the
Docker images), and a MongoDB **replica set** (local replica set or a
development Atlas cluster; MongoDB transactions used by incidents,
notifications, and agent ingestion require a replica set). Docker is
optional for local development.

Backend (run from the repository root; imports resolve `backend.*`):

```bash
python3.11 -m venv .venv && . .venv/bin/activate
pip install -r backend/requirements.txt
cp backend/.env.example backend/.env
# Edit backend/.env locally: set MONGODB_URI, a >=32-char JWT_SECRET,
# and SECRET_ENCRYPTION_KEYS (base64 32-byte keys). Never commit it.
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --workers 1
```

`backend/.env.example` ships with `APP_ENV=development` and CORS origins
matching the `backend/config.py` defaults (`localhost:5173`,
`127.0.0.1:5173`, `127.0.0.1:5174`, `localhost:3000`,
`127.0.0.1:3000`). On Windows PowerShell activate the venv with
`.venv\Scripts\Activate.ps1`.

Frontend (set the API base URL to the local backend):

```bash
cd frontend
cp .env.example .env        # VITE_API_BASE_URL=http://127.0.0.1:8000
npm ci
npm run dev                 # http://localhost:5173
```

Local verification commands: `python -m pytest tests -q` from the
repository root (uses the in-memory fake database and mocked
transports), and from `frontend`: `npm test`, `npm run lint`,
`VITE_API_BASE_URL=http://127.0.0.1:8000 npm run build`, and
`npx playwright install chrome && npm run test:e2e`. The stateful
`npm run test:e2e:real` suite requires a separately started isolated
backend/database on port 8001 (see `frontend/playwright.real.config.js`)
and must never target production data.

## Recommended production hosting: Render

**Choice: Render (paid Starter backend + free static frontend) with
MongoDB Atlas M0.** It is the fastest path to a stable public URL with
managed TLS, Git deploys, Docker support, health checks, and simple logs
for a portfolio/internship project.

| Option | Fit for PulseGuard | Main trade-off |
|---|---|---|
| **Render (recommended)** | Blueprint in `render.yaml`; backend Docker service honors `$PORT`; static CDN frontend supports SPA rewrites and custom headers; automatic HTTPS; one dashboard for logs/deploys/rollback | Free web services spin down after 15 minutes idle and block outbound SMTP; reliable always-on scheduling/email needs the paid Starter backend (~US$7/month, checked Dec 2026). Shared outbound IPs complicate Atlas IP allowlisting. |
| Railway | Easy Git deploys and simple pricing UX | Outbound SMTP requires a paid/Pro plan; this app still must run exactly one instance; less direct fit for a free static frontend + paid API split. |
| AWS (ECS/Lambda/Amplify/etc.) | Maximum control and enterprise networking | Much more setup (IAM, networking, TLS, load balancer, scheduler topology, billing alarms); slower and easier to misconfigure for a single-process app. Not recommended for this timeline. |

### What the Blueprint provisions

- `pulseguard-api` — Render **Docker web service**, plan `0.5c-512mb`
  (paid, 0.5 CPU / 512 MB, always on), `backend/Dockerfile`, health check
  `/readyz`, exactly one container/process/worker. `backend/Dockerfile`
  binds `0.0.0.0:$PORT` (Render injects `PORT=10000`; default stays 8000
  locally/Compose) and its Docker health check uses the same `$PORT`.
- `pulseguard-web` — Render **static site** (`rootDir: frontend`) built
  with `npm ci && npm run build`, published from `./dist`, with:
  - SPA rewrite `/*` → `/index.html` (Render still serves real files such
    as `/assets/*` directly).
  - Security headers matching `frontend/nginx.conf`: CSP, HSTS,
    `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, and
    `Permissions-Policy`.
  - Long-lived immutable caching for `/assets/*`; no-store/no-cache for
    `index.html` and `/`.
- **MongoDB Atlas M0** (external, created manually in Atlas; not
  provisioned by `render.yaml`).

### Cost and free-tier limits (verify current pricing before upgrading)

- Render paid Starter web service: about **US$7/month** (0.5 CPU /
  512 MB); required for no idle spin-down and outbound SMTP on ports
  465/587.
- Render static site: **$0**; Hobby workspace includes monthly build
  minutes and outbound bandwidth allowances (5 GB bandwidth / 500 build
  minutes when checked Dec 2026 — confirm in Render's current pricing).
- MongoDB Atlas M0: **$0** (512 MB shared storage; no automated cloud
  backup snapshots on M0).
- Optional custom domain: registrar fee only (usually ~US$10–15/year).
- Render blocks outbound port 25 on all plans; Starter/paid allow
  465/587 for Gmail-style STARTTLS SMTP. Free web services both idle-spin
  down (breaking scheduled checks) and block SMTP, so **do not deploy the
  backend on the Free plan**.

### Known production limitations of this topology

- **Single instance only.** The scheduler and rate limiter are
  process-local. Keep exactly one replica/container and `--workers 1`;
  do not enable autoscaling.
- **Rate-limit identity behind Render's proxy (open production blocker for
  high-traffic public use).** Render forwards through its edge/Cloudflare,
  so the backend's socket peer is a proxy IP. With `TRUSTED_PROXY_CIDRS`
  unset (the safe default in `render.yaml`), all visitors share one
  process-local rate-limit bucket per scope. `X-Forwarded-For` is
  client-appendable/spoofable on Render, so it must not be trusted. Render
  does not publish a stable, supported inbound proxy CIDR list (its
  documented outbound ranges are unrelated shared egress ranges), and the
  Cloudflare-maintained visitor headers sometimes visible on Render
  (`CF-Connecting-IP`/`True-Client-IP`) are not a documented Render app
  transport contract; this app therefore does not trust them automatically.
  Catch-all trust (`TRUSTED_PROXY_CIDRS=0.0.0.0/0` or `::/0`) is rejected
  at startup. Account/identifier-scoped login-failure, OTP-mail, email-change,
  and per-monitor agent budgets still work independently of the shared IP
  bucket. Distributed limiting is not required for the supported
  single-instance topology; do not add Redis or paid infrastructure without
  a demonstrated need. To close the blocker, deploy behind an operator-owned
  reverse proxy/load balancer with known source CIDRs (and configure those
  exact `TRUSTED_PROXY_CIDRS`) or wait for a Render-supported authenticated
  client-identity contract, or keep usage low-volume/private until then.
- **Shared outbound IPs.** Render web services use shared/dynamic egress
  ranges. Atlas IP allowlisting therefore either allows broad access
  (commonly `0.0.0.0/0` with a strong scoped DB user, accepted as a
  risk) or requires a paid static-egress option (Render dedicated IPs
  are a Pro+ add-on; QuotaGuard static IP is another option). Do not
  claim a static egress IP on the Hobby/Starter setup.
- **Atlas M0 has no automated backups.** Run periodic manual
  `mongodump` backups (see "Data retention, backup, and restore").
- **CSP header sync.** Render static-site headers are literal values in
  `render.yaml` (no Blueprint variable interpolation). `VITE_API_BASE_URL`
  (compiled into the bundle) and the `Content-Security-Policy`
  `connect-src` origin must be updated together whenever the API URL or
  service names change. `frontend/src/security/cspConfig.test.js` checks
  that `render.yaml` matches `frontend/scripts/render-nginx-config.mjs`
  for the committed `onrender.com` names.

### Render deployment walkthrough (manual, in order)

1. **Push the repository to GitHub/GitLab/Bitbucket.** The deployment
   platform builds from Git; commit and push the deployment files
   (`render.yaml`, `backend/Dockerfile`, `frontend/`, `docs/`). Never
   commit `.env`, `.env.production`, SMTP passwords, MongoDB URIs, or
   generated secrets.
2. **Create MongoDB Atlas M0.**
   - Create a free M0 cluster (a region close to your Render region;
     `render.yaml` uses `oregon`).
   - Create a database user scoped to the `pulseguard` database with a
     strong generated password (URL-encode special characters when
     building the URI).
   - Network Access: add the Render backend egress ranges, or
     temporarily allow `0.0.0.0/0` and record that as an accepted risk;
     credentials remain the primary control. Prefer a paid static egress
     option if IP restriction is required.
   - Copy the SRV connection string into `MONGODB_URI` (for example
     `mongodb+srv://<user>:<password>@<cluster-host>/pulseguard?retryWrites=true&w=majority`).
3. **Create the Render Blueprint.**
   - In Render Dashboard: **New → Blueprint**, connect the repository,
     confirm it detects `render.yaml`.
   - Keep the backend plan on **0.5c-512mb** (paid Starter), not Free.
   - When prompted for `sync: false` variables, enter:
     `MONGODB_URI`, `SYSTEM_SMTP_USERNAME`, `SYSTEM_SMTP_PASSWORD`,
     `SYSTEM_SMTP_FROM` (see SMTP step below). Render generates
     `JWT_SECRET` and `SECRET_ENCRYPTION_KEYS`; copy/store
     `SECRET_ENCRYPTION_KEYS` in your password manager for backup/restore
     (losing it makes stored encrypted notification credentials
     unrecoverable).
   - Apply the Blueprint and wait for both services to deploy. If
     Render renames a service because a name is taken, update every URL
     below to the actual service URLs.
4. **Configure the system mailer (Gmail example).** Enable Google
   2-Step Verification, create an App Password, and set the backend
   service environment variables in Render Dashboard:
   `SYSTEM_SMTP_HOST=smtp.gmail.com`, `SYSTEM_SMTP_PORT=587`,
   `SYSTEM_SMTP_USE_TLS=true`, `SYSTEM_SMTP_USERNAME=<gmail address>`,
   `SYSTEM_SMTP_PASSWORD=<16-char app password>`,
   `SYSTEM_SMTP_FROM=<gmail address or approved alias>`. Save and let
   the backend redeploy. The paid Render plan must be active; free
   instances cannot connect to SMTP ports.
5. **Verify the default URLs.** With the committed service names:
   - API: `https://pulseguard-api.onrender.com`
   - Web: `https://pulseguard-web.onrender.com`
   - `APP_BASE_URL` and `CORS_ALLOW_ORIGINS` must be exactly
     `https://pulseguard-web.onrender.com` (no trailing slash);
     `TRUSTED_HOSTS` must be `pulseguard-api.onrender.com`;
     `VITE_API_BASE_URL` and CSP `connect-src` must be
     `https://pulseguard-api.onrender.com`.
6. **Optional custom domains.** In Render, add the custom domain to
   each service and create the DNS records Render shows (usually a
   `CNAME` to the `onrender.com` host; root domains follow Render's
   instructions). Render-managed TLS certificates are automatic after
   DNS verification. Then update and redeploy:
   - Backend env: `APP_BASE_URL=https://app.<domain>`,
     `CORS_ALLOW_ORIGINS=https://app.<domain>`,
     `TRUSTED_HOSTS=api.<domain>`.
   - Frontend build env: `VITE_API_BASE_URL=https://api.<domain>`.
   - `render.yaml` frontend CSP `connect-src` to include
     `https://api.<domain>` (replace the old API origin; commit and
     redeploy), or edit the Content-Security-Policy header in the Render
     static site dashboard to the same value. Rebuild/redeploy the
     frontend after changing `VITE_API_BASE_URL`.
7. **Post-deploy smoke tests.** Run from any machine (replace with your
   real URLs):

   ```bash
   API_URL=https://pulseguard-api.onrender.com
   WEB_URL=https://pulseguard-web.onrender.com

   curl -fsS "$API_URL/health"
   curl -fsS "$API_URL/readyz"
   curl -fsSI "$API_URL/health" | grep -iE 'x-content-type-options|x-frame-options|content-security-policy|strict-transport-security'
   curl -fsSI "$WEB_URL/" | grep -iE 'content-security-policy|x-content-type-options|x-frame-options|strict-transport-security|referrer-policy|permissions-policy'
   curl -fsS "$WEB_URL/" | head
   curl -fsS "$WEB_URL/dashboard" | head   # SPA rewrite, must not 404
   curl -i -X OPTIONS "$API_URL/api/auth/login" \
     -H "Origin: $WEB_URL" \
     -H "Access-Control-Request-Method: POST" \
     -H "Access-Control-Request-Headers: content-type"
   ```

   Confirm the frontend CSP `connect-src` lists only `'self'` and the
   exact API origin (never wildcards or broad `https:`/`http:`), and
   `/readyz` returns `200` with `"database": true` and
   `"scheduler": true`. Then in a browser: register/login with a test
   mailbox (OTP + welcome email), create a temporary monitor/check,
   refresh a deep link, and verify the DevTools console has no CSP/CORS
   errors. Never run destructive remediation/delete tests against
   production.
8. **Logs and monitoring.** Use Render Dashboard → service → Logs/Events
   (stdout/stderr; structured lines with `request_id=`). Check Events
   for failed builds/health checks and Metrics for CPU/memory. Keep
   alerting on `/readyz` failures; do not log secrets or tokens.
9. **Rollback.** Render Dashboard → Deploys → select the previous
   successful deploy → Rollback (or revert the commit and push). If env
   vars changed, restore the previous values before/with rollback.
   `VITE_API_BASE_URL`/CSP changes require a frontend rebuild, not just
   an env reload. Verify `/readyz` and smoke tests after rollback.
10. **Backup and restore.** On Atlas M0, run manual `mongodump` on a
    schedule (store encrypted off-platform) and test `mongorestore` into
    a non-production database/cluster. Keep `SECRET_ENCRYPTION_KEYS`
    safe and unchanged to decrypt stored secrets; restoring without the
    same key makes encrypted fields unreadable. Never restore over the
    live database without explicit approval; validate `/readyz` after a
    restore.

## Architecture

```
                HTTPS (443, Render edge TLS or your reverse proxy)
                              │
                    ┌─────────▼─────────┐
                    │  frontend           │  Render static CDN (or nginx):
                    │  Vite SPA build     │  SPA fallback + security headers
                    └─────────┬───────────┘
                              │ HTTPS API calls (CORS)
                    ┌─────────▼─────────┐
                    │ backend (uvicorn) │  exactly 1 process / 1 worker
                    └──┬───────────────┬┘
              Atlas TLS│               │ Unix socket (only with the
                       ▼               ▼ docker-compose.docker.yaml override)
                 MongoDB Atlas    Docker Engine (inspect + restart only)
```

## Supported topology & single-instance constraint

- Run **one** backend replica with `--workers 1`. Two processes sharing
  the same database would duplicate scheduled checks, aggregation,
  remediation evaluations, and notification polls. Notification
  delivery and remediation fencing/cooldowns are DB-atomic and would
  not corrupt state, but monitoring would double-check and race
  process-local guards.
- Production startup **fails closed** unless
  `SINGLE_INSTANCE_ATTESTED=true`, proving the operator chose this
  topology deliberately. `WEB_CONCURRENCY>1` logs a loud warning.
- Do not scale horizontally until a distributed scheduler (e.g. a
  MongoDB-backed job store with leader election) is implemented and
  tested. Rate limits are likewise process-local: effective limits
  multiply by replica count if you ignore this constraint.

## Backend (Python 3.11)

The pinned `backend/requirements.txt` targets **Python 3.11** (wheels
exist for all pins; newer Pythons may need source builds — the Prompt 8
WSL harness used Python 3.14 with unpinned equivalents for live testing
only and is not a supported production combination).

Run from the **repository root** (the application imports the
`backend` package; starting inside `backend/` cannot resolve
`backend.main`):

```bash
python3.11 -m venv .venv && . .venv/bin/activate
pip install -r backend/requirements.txt
uvicorn backend.main:app --host 0.0.0.0 --port 8000 --workers 1
```

Or with Docker: `backend/Dockerfile` (python:3.11-slim, non-root user,
healthcheck on `/health`, one worker).

Dependency security baseline (Prompt 10): `backend/requirements.txt`
was re-audited with pip-audit; Starlette/FastAPI, PyJWT, pymongo,
cryptography, pytest, and python-dotenv were moved to patched releases
(Starlette 1.11.2, PyJWT 2.15.1, pymongo 4.20.3, cryptography 51.0.1),
verified against the full backend suite on Python 3.11, and the audit
now reports no known vulnerabilities. Re-run `pip-audit -r
backend/requirements.txt` before each release; do not upgrade blindly.

## Environment variables

See `.env.production.example` for the full annotated list. Production
startup requires: `MONGODB_URI`, `JWT_SECRET` (≥32 chars),
`SECRET_ENCRYPTION_KEYS` (base64 32-byte keys), `CORS_ALLOW_ORIGINS`
(explicit origins; wildcards rejected), and
`SINGLE_INSTANCE_ATTESTED=true`. Optional but documented:
`TRUSTED_HOSTS`, `TRUSTED_PROXY_CIDRS` (only if behind a trusted
proxy — otherwise `X-Forwarded-For` is ignored), `MAX_REQUEST_BODY_BYTES`
via `max_request_body_bytes` (default 1 MiB), system SMTP vars for all
email (OTP and incident notifications, verified STARTTLS), and the remediation/Docker vars below. Secrets come from the
environment only - never bake them into images or commit them.

### Production environment variable reference (names only)

Names only — never put real values in documentation, workflow files, or
images. The template is `.env.production.example` at the repository
root, copied to a local untracked `.env.production`.

| Group | Variables |
|---|---|
| Runtime mode | `APP_ENV` (must be `production`), `SINGLE_INSTANCE_ATTESTED` (must be `true`), `DEBUG` (`false`), `OTP_CONSOLE_FALLBACK` (`false`; `true` is rejected in production), `PORT` (injected by Render; Docker image defaults to 8000) |
| Public URLs / origins | `APP_BASE_URL` (public https frontend URL; loopback/private hosts and plaintext http rejected in production), `VITE_API_BASE_URL` (public API origin; compiled into the frontend bundle and into the nginx CSP `connect-src` and Render Blueprint CSP), `CORS_ALLOW_ORIGINS` (comma-separated explicit `https://host[:port]` public origins, never `*`, no paths/loopback/private hosts in production), `TRUSTED_HOSTS` (comma-separated bare API hostnames), `TRUSTED_PROXY_CIDRS` (only if behind a trusted proxy) |
| Persistence | `MONGODB_URI` (Atlas connection string), `MONGODB_DATABASE` |
| Authentication / secrets | `JWT_SECRET` (>=32 chars), `JWT_ALGORITHM` (`HS256` only), `ACCESS_TOKEN_EXPIRE_MINUTES`, `SECRET_ENCRYPTION_KEYS` (ordered comma-separated base64 32-byte keys; first encrypts, all decrypt) |
| Remediation | `REMEDIATION_KILL_SWITCH` (Compose defaults to `true`), `REMEDIATION_SIGNING_KEY` / `REMEDIATION_SIGNING_KEYS` (dedicated >=32-char keys, never the JWT secret), `DOCKER_REMEDIATION_ENABLED`, `DOCKER_REMEDIATION_TARGETS`, `DOCKER_SOCKET_PATH`, `DOCKER_API_VERSION`, `DOCKER_REQUEST_TIMEOUT_SECONDS`, `DOCKER_RESTART_TIMEOUT_SECONDS` |
| System SMTP | `SYSTEM_SMTP_HOST`, `SYSTEM_SMTP_PORT`, `SYSTEM_SMTP_USERNAME`, `SYSTEM_SMTP_PASSWORD`, `SYSTEM_SMTP_FROM`, `SYSTEM_SMTP_USE_TLS` (all OTP, incident, and login email uses this centralized sender) |
| Compose-only binding | `FRONTEND_BIND` (frontend publish address, default loopback-only) |
| Optional limits | `HTTP_MAX_CONNECTIONS`, `HTTP_MAX_KEEPALIVE_CONNECTIONS`, `MONITOR_CHECK_CONCURRENCY`, `ASSERTION_MAX_BODY_BYTES`, `MAX_REQUEST_BODY_BYTES` |

Production startup fails closed when `APP_ENV=production` and required
secrets/attestation are missing or weak, or when forbidden production
options are enabled. In production, `CORS_ALLOW_ORIGINS` must contain only
exact `https://host[:port]` public origins with no path/trailing slash,
credentials, query/fragment, or loopback/private hostnames; plaintext
HTTP and development origins are rejected at startup. `PORT` is injected
by Render (backend image defaults to 8000 for Compose/local use).

## Frontend

```bash
cd frontend && npm ci
VITE_API_BASE_URL=https://api.your-domain.example npm run build
```

Serve `dist/` with any static host; `frontend/nginx.conf` (used by
`frontend/Dockerfile`) is a template containing the
`__PULSEGUARD_CONNECT_SRC__` placeholder. The Docker build renders it
with `frontend/scripts/render-nginx-config.mjs` before nginx loads it;
if serving `dist/` outside that image, render the template with the same
script or set an equivalent CSP on your static host. The template
provides SPA fallback, immutable asset caching, and security headers.
For **Render static sites**, `render.yaml` reproduces these behaviors
(the SPA `/*` → `/index.html` rewrite, security/CSP headers, and asset
caching). Render static headers are literal, not templated: whenever the
frontend's `VITE_API_BASE_URL` or API service hostname changes, update
the Blueprint's `Content-Security-Policy` `connect-src` to the same exact
origin and redeploy; the CSP test suite checks the committed Blueprint.
Frontend dependencies are audited with `npm audit`
(Prompt 11): runtime packages (axios, react-router-dom) were upgraded to
patched releases with the full Vitest/Playwright/build suite re-run.
The current audit reports **8 vulnerable package records** (19 unique
GHSA advisories: 1 low, 12 moderate, 2 high, 4 critical). Two records are
runtime packages: `react-router-dom`/`react-router` 6.30.6, whose
remaining advisories are fixed only in v7 and whose vulnerable paths
(user-controlled `redirect()` destinations, SSR `deserializeErrors`) are
not used by this SPA (the ReDoS advisory is client-side only). The other
six records are development tooling (vitest/vite-node/vite/esbuild/
tinypool/@vitest/mocker) that requires a vitest major upgrade and is not
shipped in the production bundle. See `docs/SECURITY_OPERATIONS.md`. Terminate HTTPS at your reverse proxy and set
`CORS_ALLOW_ORIGINS`/`TRUSTED_HOSTS` to the public hostnames. The
browser only ever sees the public API base URL — no backend secrets.

### Production CSP and required `VITE_API_BASE_URL` value

`VITE_API_BASE_URL` is the single required deployment value for the
frontend build. In Docker, the `VITE_API_BASE_URL` build argument is
compiled into the bundle and also passed to
`frontend/scripts/render-nginx-config.mjs`, which validates it and
renders every nginx CSP header as `connect-src 'self' <api-origin>;`.
The production value must be the exact public API origin, for example
`https://api.your-domain.example` (placeholder). Accepted forms: an
`https://` URL (path is ignored for the CSP origin), a loopback
`http://localhost...`/`http://127.0.0.1...`/`http://[::1]...` URL for
local Docker testing, a same-origin path such as `/api`, or empty
(renders `connect-src 'self'` only). Wildcards, broad `http:`/`https:`
schemes, credentials, query/fragment components, quotes, semicolons,
and non-loopback plaintext `http://` are rejected and fail the image
build. If you serve `dist/` outside Docker/nginx, configure an
equivalent restrictive CSP header on your static host.

## Docker Compose (reference deployment)

```bash
cp .env.production.example .env.production   # fill in real secrets locally
docker compose --env-file .env.production --profile app up -d --build
# With Docker remediation socket mounted into the backend only:
docker compose -f docker-compose.yml -f docker-compose.docker.yaml \
  --env-file .env.production --profile app up -d --build
```

Compose requires `VITE_API_BASE_URL` (it fails fast if unset) and passes
it to the frontend image build so the bundle and CSP stay aligned.
The backend binds `127.0.0.1:8000` and the frontend `127.0.0.1:8080` by
default on the host — put your TLS reverse proxy in front. MongoDB is
external (Atlas); it is never published by this Compose file. The
Docker socket override mounts `/var/run/docker.sock` into the backend
only, and only when you explicitly include
`docker-compose.docker.yaml`. On Render, the platform injects `PORT`
(default 10000) and the backend Dockerfile binds `0.0.0.0:$PORT`; the
Compose file continues to use port 8000.

## Docker remediation in production

The daemon socket is effectively host-root. Before enabling:

1. Prefer a **restricted Docker API proxy** (or isolated remediation
   sidecar) exposing only `GET /containers/{id}/json` inspect and
   `POST /containers/{id}/restart` for the mapped IDs, over raw socket
   access. If you mount the socket directly, accept that the backend
   process can control the host's containers.
2. Label target containers `com.pulseguard.managed=true` and
   `com.pulseguard.monitor_id=<monitor-id>`; map them server-side via
   `DOCKER_REMEDIATION_TARGETS` (full 64-hex IDs).
3. Keep `REMEDIATION_KILL_SWITCH=true` until you intentionally run
   real executions; set a dedicated `REMEDIATION_SIGNING_KEY(S)`
   (never the JWT secret; rotate by prepending, restart, then retire).
4. Create per-monitor policies in the UI/API (dry-run first, approval
   required for HIGH actions) — remediation is opt-in per monitor.

## Health, logging, and observability

- `GET /health` — liveness only (process up).
- `GET /readyz` — readiness: MongoDB ping (2 s bound) **and** scheduler
  running; returns 503 with boolean checks only (no internal details).
  Docker/SMTP absence does not fail readiness (optional capabilities).
- Logs are structured text lines with timestamps and a per-request
  correlation ID (`X-Request-ID` echoed/generated, logged as
  `request_id=…`); bodies, queries, and auth headers are never logged.
  Ship stdout/stderr via your platform's log collector; the optional
  `./backend/logs` mount in Compose is read-only reference only.
- Security headers on API responses: `nosniff`, `DENY` framing,
  `no-referrer`, HSTS, and a `default-src 'none'` CSP on API paths
  (docs pages excluded; docs themselves are disabled in production).

## MongoDB Atlas connection and network access

1. Create a dedicated Atlas cluster and a database user scoped to the
   `pulseguard` database (or the configured `MONGODB_DATABASE`). Use a
   strong generated password stored only in the deployment secret
   environment (`MONGODB_URI`; placeholders like
   `mongodb+srv://<user>:<password>@<cluster-host>/`).
2. Network access: add the backend host's **static egress IP(s)** to the
   Atlas IP access list, or use a VPC/peering/private endpoint if your
   provider supports it. Render web services use shared/dynamic outbound
   ranges (no dedicated static IP on Hobby/Starter), so for Render you
   must either accept a broad allowlist such as `0.0.0.0/0` with a strong
   scoped database user (documented risk) or buy a static-egress option
   (Render dedicated IPs on Pro+, or an outbound static-IP proxy service).
   Avoid `0.0.0.0/0` unless unavoidable and explicitly accepted as a risk.
   The backend container does not expose MongoDB; only outbound TLS to
   Atlas is needed.
3. Use a replica-set connection (Atlas default). Multi-document
   transactions used by incident/notification creation, notification
   claims, and agent ingestion require a replica set; a standalone
   `mongod` is not supported.
4. Verify connectivity from inside the deployed backend network before
   starting traffic: a bounded `GET /readyz` must return 200 with
   `checks.database=true`. Startup index creation is idempotent and
   creates the required TTL/unique indexes.

## Gmail SMTP setup (system mailer)

All PulseGuard email (OTP codes, incident downtime/recovery
notifications, and login welcome/welcome-back emails) uses the
centralized system SMTP configuration, never per-user settings. For
Gmail:

1. Enable 2-Step Verification on the Google account and create a
   Google **App Password** (do not use the account password).
2. Set `SYSTEM_SMTP_HOST` to `smtp.gmail.com` (placeholder provider
   value), `SYSTEM_SMTP_PORT` to `587`, `SYSTEM_SMTP_USE_TLS` to `true`,
   `SYSTEM_SMTP_USERNAME` to the Gmail address, `SYSTEM_SMTP_PASSWORD`
   to the app password, and `SYSTEM_SMTP_FROM` to the same address (or
   an approved alias).
3. The backend connects with a verified TLS context and mandatory
   STARTTLS before authenticating. Firewall egress must allow outbound
   TCP 587. On Render, free web services block outbound SMTP (and spin
   down when idle), and port 25 is blocked on every plan; the paid
   Starter backend plan allows outbound 465/587. Do not commit the app
   password or put it in workflow files.
4. Verify with a non-production mailbox: request an OTP through the UI
   or API and confirm delivery, and check backend logs for safe
   `smtp_error` codes without secrets. Failures return generic responses
   to prevent account enumeration.

Port/TLS modes: port **587** uses STARTTLS (the universal default);
port **465** uses implicit TLS (SMTPS) with the same verified
certificate/hostname checks. `SYSTEM_SMTP_USE_TLS=false` does **not**
disable encryption — TLS is always on; the flag is retained for
configuration compatibility only.

### One-time controlled live SMTP test (operator CLI)

To verify a real deployment's SMTP path without involving user
accounts, send exactly one harmless connectivity email from your
operator shell (never an HTTP endpoint, never during the test suite):

```powershell
$env:PULSEGUARD_SMTP_LIVE_TEST = "1"
$env:PULSEGUARD_SMTP_TEST_RECIPIENT = "you@example.com"   # an inbox you control
python -m backend.smtp_live_test
```

(Settings are loaded exactly as the application loads them; credentials
come from your shell/deployment environment or local `backend/.env` —
never print them.) Without **both** variables the command prints
`BLOCKED` and sends nothing. Output is limited to safe metadata
(host, port, TLS mode, recipient *domain*, timestamp, run id, and
acceptance/error category); the full recipient address and credentials
are never printed or logged. **SMTP acceptance is not inbox
arrival** — confirm delivery by checking the recipient inbox (and
spam/junk folder) yourself. Common failure categories:
`smtp_error` (connection/TLS/auth/refusal before dispatch) and
configuration errors (missing/incomplete `SYSTEM_SMTP_*` values →
check the deployment's environment, not the values in chat/logs).
On Render, confirm the paid Starter plan (free services block
outbound SMTP) and that secrets were entered via the dashboard
(`sync: false` in `render.yaml`) rather than committed anywhere.

## HTTPS, custom domain, and DNS

- Point DNS for the frontend hostname (e.g. `app.your-domain.example`
  placeholder) and API hostname (`api.your-domain.example` placeholder)
  at your chosen reverse proxy / load balancer (`A`/`AAAA` records, or
  `CNAME` to your provider target). Exact records are provider-specific
  placeholders; PulseGuard does not assume a hosting provider.
- Terminate TLS at the reverse proxy with a valid certificate for both
  hostnames (ACME/Let's Encrypt or provider-managed certificate),
  redirect HTTP to HTTPS, and forward to the loopback-bound services
  (`127.0.0.1:8000` backend, `127.0.0.1:8080` frontend by default). Pass
  the original `Host` header and, only if the proxy is in
  `TRUSTED_PROXY_CIDRS`, the client forwarding headers.
- Keep HSTS enabled (the backend and nginx send
  `Strict-Transport-Security`). The browser's API origin is
  `VITE_API_BASE_URL`; the public app URL is `APP_BASE_URL`; both must
  use the real HTTPS hostnames in production.

## CORS, TRUSTED_HOSTS, APP_BASE_URL, and VITE_API_BASE_URL

- `CORS_ALLOW_ORIGINS`: exact comma-separated browser origins allowed to
  call the API, e.g. the public frontend origin (placeholder
  `https://app.your-domain.example`). Wildcards, including `*`, are
  rejected at startup. In production only exact HTTPS public origins
  (`https://host[:port]`, no path/trailing slash, credentials,
  query/fragment, or loopback/private hosts) are accepted; include only
  origins you control. Local development defaults are documented in
  `backend/.env.example`.
- `TRUSTED_HOSTS`: exact comma-separated bare hostnames accepted in the
  HTTP `Host` header by `TrustedHostMiddleware` (placeholder
  `api.your-domain.example`). Do not include schemes, ports, paths, or
  spaces. Leave empty only when another layer strictly enforces host
  validation.
- `APP_BASE_URL`: absolute public HTTPS URL of the frontend used in
  post-login email links. Production rejects plaintext `http`, loopback,
  private, link-local, `.local`, and `.internal` hosts. If unset,
  login emails are skipped safely.
- `VITE_API_BASE_URL`: public API origin compiled into the frontend and
  used to render the nginx CSP `connect-src`. Must match the deployed
  API origin and the origin allowed by `CORS_ALLOW_ORIGINS` (same
  scheme, host, and port). Changing it requires rebuilding the frontend
  image.
- `TRUSTED_PROXY_CIDRS`: leave empty unless the backend is behind a
  trusted reverse proxy; otherwise `X-Forwarded-For` is ignored. Set
  exactly the proxy source CIDRs so rate-limit identities are correct.
  Catch-all values (`0.0.0.0/0`, `::/0`) are rejected at startup. Do not
  configure this for Render's shared edge without a supported, stable
  proxy CIDR list.

## Deployment smoke tests

Run after each staging deployment (replace placeholder hostnames; do not
use production data for write tests):

```bash
# Backend liveness and readiness through the TLS proxy
curl -fsS https://api.your-domain.example/health
curl -fsS https://api.your-domain.example/readyz

# Security headers and restrictive CSP on API/frontend responses
curl -fsSI https://api.your-domain.example/health | grep -iE 'x-content-type-options|x-frame-options|content-security-policy|strict-transport-security'
curl -fsSI https://app.your-domain.example/ | grep -iE 'content-security-policy|x-content-type-options'
# CSP connect-src must list only 'self' and the exact configured API origin,
# never "https:" or "http:" broadly or a wildcard.

# CORS preflight from the configured frontend origin
curl -i -X OPTIONS https://api.your-domain.example/api/auth/login \
  -H "Origin: https://app.your-domain.example" \
  -H "Access-Control-Request-Method: POST" \
  -H "Access-Control-Request-Headers: content-type"

# Frontend SPA and asset serving
curl -fsS https://app.your-domain.example/ | head
```

Also verify in a browser: load the SPA, register/login (or OTP with a
test mailbox), create a temporary monitor and check, confirm no CSP or
CORS errors in the console, and confirm the public status page loads
without private fields. Never run destructive remediation or delete
tests against production.

## Data retention, backup, and restore

Retention governance, the Docker proxy assessment, and SMTP staging
status are documented in `docs/SECURITY_OPERATIONS.md`; no automatic
audit-record deletion is enabled.

- TTLs: `ping_logs` 30 d, `agent_metrics` 30 d, `otp_codes` 5 min,
  `monitor_daily_stats` ~90 d from `date`. Policies, executions,
  incidents, notifications, and users have **no TTL** (audit history);
  plan storage growth accordingly.
- Backup: use Atlas scheduled snapshots where the cluster tier supports
  them (M0 does **not** include automated cloud backup snapshots), or
  `mongodump` of the `pulseguard` database (all collections are
  self-contained; secrets at rest are encrypted with
  `SECRET_ENCRYPTION_KEYS`, and agent keys exist only as hashes). Keep
  dumps encrypted and off-platform; test periodic restores into a
  non-production database. Restore by pointing a fresh deployment's
  `MONGODB_URI` at the restored cluster and `SECRET_ENCRYPTION_KEYS` at
  the same keys. MongoDB transactions (incident/notification
  creation) require a replica set — Atlas provides this; a standalone
  `mongod` will fail those paths.
- Never run destructive migrations against production data; index
  creation is idempotent at startup (`ensure_indexes`).
- Recovery considerations: document an owned restore procedure before
  go-live. Restore into a fresh database/cluster, keep the same
  `SECRET_ENCRYPTION_KEYS` to decrypt stored notification credentials,
  point `MONGODB_URI` at the restored cluster, then validate
  `GET /readyz` and read-only API smoke tests before routing traffic.
  Test restores periodically against a non-production database and
  record recovery time objectives; do not restore over a live cluster
  without explicit operator approval. Keep backups encrypted and access
  restricted, and never expose database dumps or encryption keys in
  logs/artifacts.

## Rollback

Backend/frontend images are immutable and versioned by build; roll
back by redeploying the previous image tag and repointing env as
needed. On Render, use Dashboard → Deploys → Rollback to the previous
successful deploy (or revert the Git commit and push); environment
changes are restored separately. Database schema changes are additive (new collections/indexes
only in recent phases), so older binaries tolerate newer data;
`notification_migration` reconciles legacy records idempotently at
delivery time. Keep the previous `.env.production` values to restore
secrets exactly - rotating `JWT_SECRET` or `SECRET_ENCRYPTION_KEYS`
invalidates existing sessions/encrypted secrets respectively.
If a frontend rollback changes `VITE_API_BASE_URL`, rebuild/redeploy
that image revision so the nginx CSP and bundle match; do not hand-edit
the container config. After any rollback re-run the deployment smoke
tests and check `GET /readyz` and notification delivery logs.

## Safe secret rotation

- Never commit secrets or place them in CI workflow files; inject them
  from the deployment platform's secret store/env at runtime.
- `SECRET_ENCRYPTION_KEYS`: prepend a newly generated base64 32-byte key
  (comma-separated), deploy/restart, allow new writes to use the new
  primary key, then retire old keys only once no stored envelopes
  reference them. Removing a key still needed to decrypt stored secrets
  breaks delivery; keep an offline recovery plan.
- `REMEDIATION_SIGNING_KEY(S)`: same prepend-then-retire pattern; keep
  keys until envelopes signed with them have expired (5-minute TTL).
- `JWT_SECRET`: rotating it invalidates every existing access token and
  OTP HMAC, forcing re-login; do it in a maintenance window, update the
  deployment secret atomically, restart once, and verify `/readyz`.
- `SYSTEM_SMTP_PASSWORD` (e.g. Gmail app password): revoke/regenerate
  at the provider, update the secret env, restart the single backend
  process, and send a test OTP/login email.
- `MONGODB_URI`: create a new scoped database user/password, update the
  Atlas access list if the egress IP changes, deploy the new URI,
  verify readiness, then disable the old credential.
- `CORS_ALLOW_ORIGINS` / `TRUSTED_HOSTS` / `APP_BASE_URL`: update with
  the exact intended hostnames, redeploy, and run the smoke tests; never
  fall back to `*` or broad host matching.

## Troubleshooting

- **Startup fails with "Invalid backend configuration"**: a required
  production secret/attestation is missing — check
  `SINGLE_INSTANCE_ATTESTED`, `JWT_SECRET` length, encryption keys,
  and CORS origins in `.env.production`.
- **`/readyz` 503**: database ping or scheduler down; check Atlas
  network access (IP allowlist) and backend logs by `request_id`.
- **Catalog says Docker not configured**: check
  `DOCKER_REMEDIATION_ENABLED`, target mapping JSON validity, socket
  existence/permissions inside the backend, and signing key presence.
- **Duplicate checks after scaling**: you violated the single-instance
  topology — return to one replica/worker.
- **OTP mail failing**: system SMTP vars are unset; OTP send returns
  the generic accepted response but no code is delivered (by design,
  enumeration-safe). The console fallback is dev-only and rejected in
  production.
- **Browser shows CORS errors against the local API**: the origin
  string must match exactly. Defaults allow `http://localhost:5173`;
  opening the app at `http://127.0.0.1:5173` is a different origin and
  is rejected. Use `http://localhost:5173`, or add the exact origin via
  `CORS_ALLOW_ORIGINS` (never a wildcard).
- **"Too many requests" while browsing locally**: the authenticated API
  limit is 100 requests/minute per IP (process-local). Monitor-detail
  pages fan out many read requests and React StrictMode doubles effects
  in development, so long test journeys can exhaust it. The UI now
  labels this accurately (it is not a session failure). Rate-limit
  policy is a deliberate security setting and was not raised; use the
  Retry button after the window resets.
- **`npm run test:e2e:real` fails on one journey**: it creates users and
  monitors against the isolated `pulseguard_integration_test` database
  on port 8001. The long monitor-lifecycle journey can exceed the API
  rate limit under StrictMode double-invocation; short journeys pass.
  The Vite server is deliberately not reused so tests can never target
  the main database.
- **Render backend spins down / scheduled checks stop**: the service is
  on the Free plan. Switch `pulseguard-api` to the paid Starter plan
  (`0.5c-512mb`) and redeploy.
- **Render deploy fails health check**: confirm `healthCheckPath` is
  `/readyz`, `MONGODB_URI` is valid and Atlas permits the connection,
  and the backend honors `$PORT` (the committed Dockerfile binds
  `0.0.0.0:$PORT`). Check Logs for `Invalid backend configuration` or
  database/scheduler readiness failures.
- **Render OTP/incident email not delivered**: confirm the backend is
  paid (free instances block SMTP), `SYSTEM_SMTP_*` are all set, the
  Gmail App Password is current, and outbound 587 is allowed. Do not
  enable `OTP_CONSOLE_FALLBACK` in production (rejected by config).
- **Browser blocked by CSP on Render**: the static-site
  `Content-Security-Policy` `connect-src` does not match the deployed API
  origin, or `VITE_API_BASE_URL` changed without rebuilding the frontend.
  Update both to the exact API origin and redeploy.
- **CORS errors after Render service rename/custom domain**: update
  `CORS_ALLOW_ORIGINS` (exact `https://app...` origin, no trailing
  slash), `APP_BASE_URL`, `VITE_API_BASE_URL`, `TRUSTED_HOSTS`, and the
  static-site CSP to the new hostnames; production rejects plaintext
  HTTP, paths, and localhost/private origins at startup.
- **All users hit rate limits together on Render**: the process-local
  limiter sees Render's proxy peer IP because `TRUSTED_PROXY_CIDRS` is
  intentionally empty (Render does not publish a supported stable inbound
  proxy CIDR list, and `X-Forwarded-For` is spoofable; catch-all trust is
  rejected). Treat this as an open blocker for high-traffic public use;
  close it with an operator-owned reverse proxy in front of the app using
  its exact source CIDRs, a future Render-supported authenticated edge-IP
  contract, or keep traffic low-volume/private. Account-scoped login/OTP/
  agent budgets remain effective.
- **Atlas connection fails from Render**: shared Render egress IPs
  change; update the Atlas IP access list (or use an accepted broad
  allowlist with a scoped DB user / paid static egress) and re-run
  `/readyz`.

## Portfolio presentation checklist

- Share the **frontend URL** (`https://pulseguard-web.onrender.com` or
  your custom domain) and repository link; keep the API URL and
  architecture notes in the README.
- Seed/use a **demo account** and a small set of harmless monitored URLs
  with a public status page; never expose real user data, `.env` files,
  database dumps, or API/SMTP secrets in screenshots or the repo.
- Document that the project runs on a single backend instance (by
  design), that Docker remediation is disabled/dry-run unless explicitly
  configured, and that SMTP/Atlas were configured by the owner in the
  hosting dashboards.
- Capture screenshots/GIFs of the dashboard, monitor checks, incident
  timeline, and public status page from the deployed site only after the
  smoke tests pass; label the deployment date and hosting stack.
