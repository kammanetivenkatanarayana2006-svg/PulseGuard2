# PulseGuard — Final Release Status

Submission snapshot prepared at final project closure. This is a
college-submission readiness record, **not** a claim of production
deployment. Evidence labels: **Verified** = exercised by automated
tests (fake DB / mocked transports) or a successful local build in
this closure pass; **Configured, not live-tested** = implemented and
wired in configuration, but the live external service was not
exercised; **External setup required** = needs an account/credential/
infrastructure that is not part of the repo.

## 1. Verified features

- Registration/login, Argon2id hashing, JWT round-trip/expiry/
  algorithm-rejection/revocation, generic credential errors.
- OTP: 5-min TTL, 3-attempt cap, 30s resend cooldown, HMAC-hashed
  codes, centralized system SMTP path (mocked transport).
- Monitors: owner-scoped CRUD, SSRF-pinned checks with redirect
  revalidation (source-inspected + existing suites), assertions,
  SSL/security audits.
- Incidents: failure streak opens exactly one incident (including
  concurrent duplicates), recovery resolves it, stale failures do not
  reopen, foreign-owner monitors ignored.
- Notifications: centralized system SMTP for OTP/DOWN/RECOVERED with
  verified STARTTLS (`CERT_REQUIRED` + hostname), auth only after
  STARTTLS, immutable recipient snapshots, legacy `user` rows still
  deliverable, `smtp_error` vs `delivery_outcome_unknown`, at-most-once
  claim/fencing/lease guarantees, Telegram/webhook channel isolation.
- AIOps: prediction minimum samples (10) with `insufficient_data`,
  baseline trust thresholds (10 learning / 30 ready), anomaly rules,
  owner/cross-owner isolation.
- Remediation: policy defaults disabled + dry-run, kill switch blocks,
  approval flow (+reject/expiry/version-mismatch), Docker adapter
  disabled/kill-switch/wrong-monitor rejections, restart timeout →
  outcome-unknown (not retried), verification only from ≥2 subsequent
  real checks, `restart_service` is the only real action.
- Auto-Healing end-to-end (Stage 7): one real, owner-approved Docker
  `restart_service` against an isolated disposable container in WSL2,
  followed by monitoring-based recovery (`VERIFIED` / `recovered`).
  Details and limitations in §7.
- Frontend: all routes present behind auth guards (`frontend/src/App.jsx`),
  production build succeeds locally.
- Production configuration guards: single-instance attestation,
  reject wildcard CORS/debug/short keys/missing secrets in production,
  docs/OpenAPI disabled in production, `/health` + `/readyz` endpoints.

## 2. Important test results (this closure pass)

Backend (fake in-memory DB; mocked SMTP/HTTP/Docker — no live services):

| Command | Result |
|---|---|
| `python -m pytest tests/test_auth.py tests/test_incident_service.py -q` | **64 passed** |
| `python -m pytest tests/test_notification_delivery.py -k "email or smtp or claim or lease or fenc" -q` | **34 passed** (36 deselected) |
| `python -m pytest tests/test_prompt4_intelligence.py -k "owner or insufficient or prediction or isolation" -q` | **7 passed** (9 deselected) |
| `python -m pytest tests/test_prompt6_remediation.py -k "kill_switch or approval or disabled or defaults" -q` | **5 passed** (14 deselected) |
| `python -m pytest tests/test_prompt7_docker.py -k "restart" -q` | **4 passed** (10 deselected) |
| `python -m pytest tests/test_prompt7_docker.py::test_wrong_monitor_and_disabled_and_kill_switch -q` | **1 passed** |

Frontend: `npm run build` in `frontend/` → **succeeded** (Vite build,
no errors). Previously run in the Prompt 14 pass and still valid for
the unchanged notification/settings APIs:
`tests/test_notification_delivery.py + tests/test_prompt11_release.py`
**77 passed**; `tests/test_notification_settings.py +
tests/test_prompt1_otp.py + tests/test_account_management.py`
**83 passed**. Full-suite results from earlier prompts are recorded in
the respective prompt reports/docs and were not re-run (per closure
instructions to run only the smallest critical groups).

One documentation blocker was found and fixed in this pass: the
backend start command documented as `cd backend && uvicorn
backend.main:app` cannot resolve the `backend` package (verified
empirically); README and `docs/DEPLOYMENT.md` now instruct running
from the repository root. No application code defect required a fix.

## 3. Deployment status

**A. Already verified by existing reports / current safe checks**

- `backend/Dockerfile` (python:3.11-slim, non-root, 1 worker,
  `/health` healthcheck), `frontend/Dockerfile` (Vite build → nginx),
  and `docker-compose.yml` (single backend behind loopback ports,
  `app` profile; Docker socket only under an explicit opt-in profile,
  backend-only) inspected for coherence — no Docker commands were run.
- `.env.production.example` / `backend/.env.example` placeholder sets
  cover MongoDB, JWT, encryption keys, SMTP, signing keys, CORS/
  trusted hosts, and the kill-switch/Docker flags; Compose fails fast
  (`:?`) on missing `MONGODB_URI`, `JWT_SECRET`,
  `SECRET_ENCRYPTION_KEYS`, `CORS_ALLOW_ORIGINS`.
- Dependency declarations present and pinned (`backend/requirements.txt`,
  `frontend/package.json` + lockfile); frontend production build passes.

**B. Configured but not live-tested**

- MongoDB Atlas connectivity and index creation at runtime.
- Live system-SMTP delivery (OTP and incident email) — mocked only.
- Live Telegram/webhook delivery — mocked only.
- Real Docker `restart_service` execution and socket access — mock
  transport in the standard suites; **E2E-verified only** in Stage 7
  (isolated WSL2 + one disposable container, see §7). Production Docker
  socket access and deployment remain unverified; disabled by default.
- Cloud deployment (AWS/Render/Railway/etc.) — artifacts prepared,
  never deployed.

**C. Requires an external service, account, credential, or infrastructure**

- MongoDB Atlas cluster + credentials (`MONGODB_URI`).
- SMTP server/account for `SYSTEM_SMTP_*` (host, port, username,
  password, verified sender domain/SPF-DKIM as applicable).
- `JWT_SECRET` (≥32 chars) and base64 32-byte `SECRET_ENCRYPTION_KEYS`
  generated per deployment; dedicated `REMEDIATION_SIGNING_KEY(S)`
  (≥32 chars, never the JWT secret) before real remediation.
- Optional: Telegram bot token/chat id, webhook endpoints, Docker
  Engine host + labelled target containers (only for real remediation).

## 4. Known limitations

- Single backend process/replica only (`SINGLE_INSTANCE_ATTESTED`,
  `--workers 1`); scheduler/rate-limit/revocation are process-local.
- No live verification of SMTP/Telegram/webhook/Atlas/cloud in this
  submission (see §3B). Docker auto-healing is E2E-verified only in the
  isolated Stage 7 harness (§7), not in a production deployment.
- Stage 7 E2E used **one disposable Docker container in isolated
  WSL2/Linux** only. The E2E monitoring transport uses a plain HTTP hop
  to the disposable container; container-hop TLS was not tested. That
  transport is test-harness-only and does not weaken production SSRF
  protections.
- WSL used **Python 3.14**; the baseline Windows environment uses
  Python 3.11.
- Manual Docker restart evidence uses the container `StartedAt` and PID
  change; Docker `RestartCount` remained zero (Docker does not
  increment it for manual restarts).
- Scheduler and other coordination remain single-instance/process-local.
- The Stage 7 E2E signing key remains in `/tmp` with mode 600; it is an
  E2E test key, not a production key. The remediation policy remains
  stored but **disabled**; the global kill switch is **ON** and the
  Docker adapter is **disabled** after testing.
- Stage 7 E2E does **not** establish production deployment readiness or
  distributed remediation safety.
- Per-user SMTP settings are legacy/compatibility only; all email uses
  centralized system SMTP. `SYSTEM_SMTP_USE_TLS` cannot disable TLS.
- Notifications are at-most-once by design (no automatic retry);
  `delivery_outcome_unknown` rows are terminal.
- Docker socket access is host-root-equivalent — use a restricted
  Docker API proxy for any real deployment (`SECURITY_OPERATIONS.md` §2).
- AIOps honesty thresholds: predictions/baselines report
  `insufficient_data` below sample minimums (by design).

## 5. Remaining external setup requirements

1. Provision MongoDB Atlas; set `MONGODB_URI`/`MONGODB_DATABASE`.
2. Generate `JWT_SECRET` and `SECRET_ENCRYPTION_KEYS`; set CORS/
   trusted-host values for the real frontend origin.
3. Provision the system SMTP account; fill `SYSTEM_SMTP_*`; verify
   with a staging mailbox before production use.
4. Set `SINGLE_INSTANCE_ATTESTED=true` with exactly one backend
   process; keep `REMEDIATION_KILL_SWITCH=true` and
   `DOCKER_REMEDIATION_ENABLED=false` unless intentionally enabling
   remediation with signing keys + target mappings.
5. (Optional) Configure Telegram/webhook channels per user; enable
   the Docker-remediation Compose profile only behind a restricted
   Docker proxy.

## 6. Final submission checklist

- [x] Source review of auth, monitoring/incidents, notifications,
      AIOps, remediation, and production config — no application-code
      blocker found (one docs start-command blocker fixed).
- [x] Critical backend test groups pass (see §2); frontend builds.
- [x] README accurate (structure, env placeholders, run/test commands,
      limitations); submission, demo, and this status guide present.
- [x] No real email/OTP sent in the submission environment and no
      production DB writes; the only real Docker remediation was the
      owner-authorized Stage 7 E2E restart of the disposable test
      container (§7) - no production container was restarted.
- [x] Git index/working tree untouched by this pass (read-only status
      checks only); no staging/commits.
- [ ] Presenter rehearses `docs/PROJECT_DEMO_GUIDE.md` on local/staging
      data only, using safe demo accounts/targets.
- [ ] External services (§5) provisioned only if a live deployment is
      desired beyond the college submission.

## 7. Stage 7 Auto-Healing E2E closure (verified)

Performed in an isolated Linux/WSL2 environment against one disposable
Docker container (`pulseguard-e2e-target`, endpoint `127.0.0.1:18080`)
with a dedicated E2E database and signing key. This is evidence of the
control plane working end to end, **not** a production deployment.

**Completed stages:** 7.0 Auto-Healing readiness audit · 7.1 isolated
Linux/WSL2 and disposable Docker environment preparation · 7.1.1
restricted transport security audit · 7.1.2 immutable monitor-ID binding
hardening · 7.1.3 hardened Linux backend reload verification · 7.2 real
Docker Auto-Healing E2E verification · 7.2.1 post-execution containment
and evidence reconciliation · 7.2.2 timestamp and evidence consistency
audit.

**Verified lifecycle (Stage 7.2, owner-authorized):**
1. The dedicated monitor detected a controlled timeout failure
   (persisted ping log, `is_failure=true`, monitor DOWN).
2. A narrowly scoped real-mode remediation policy evaluated the failure.
3. Exactly one execution proposal was created
   (`remediation_executions` total = 1).
4. Owner approval was obtained through the approval workflow.
5. HMAC signature, nonce (= execution ID), 300 s TTL, fencing token and
   policy-version checks passed (signature independently re-verified).
6. Exactly one real Docker `restart_service` succeeded; the container
   `StartedAt` moved from `13:32:47.224Z` to `14:31:19.677Z` (PID
   829 → 1433).
7. Two subsequent monitoring checks returned HTTP 200 and were
   persisted (`14:31:52.166Z`, `14:31:52.912Z`).
8. Execution verification became `VERIFIED`.
9. Recovery result became `recovered` (`service_recovered=true`);
   remediation did not resolve any incident directly (none was open).
10. The global kill switch was restored to **ON**.
11. The policy was **disabled** (version 2) and retained for audit
    together with its execution and cooldown records.

**Audit identifiers:** execution `6b2a897406d5313f06bbf0aa`, policy
`6b2a8694a3cfe55a1cbbd9eb` (dedicated monitor
`6b2a7bdccaad2a645f81ea00`).

**Closure statement:** Real Docker Auto-Healing has been verified
end-to-end against one isolated disposable container, including
owner-approved restart and monitoring-based recovery. Production
infrastructure and distributed deployment remain separately unverified.

This Stage 7 result does not change the release verdict of this
document: PulseGuard remains a submission-ready project with documented
limitations, not a claim of production deployment.
