# PulseGuard Release Checklist (Prompt 12)

Single-instance production release. Statuses are evidence-based:
VERIFIED (executed evidence in this repository's test runs),
NOT VERIFIED (no evidence yet), BLOCKED (environment missing),
NOT APPLICABLE.

## Application
| Item | Status | Evidence |
|---|---|---|
| Backend health (`/health`) | VERIFIED | Production container smoke |
| Readiness (`/readyz`, DB + scheduler) | VERIFIED | Production container smoke: 200 ready |
| Frontend availability / SPA fallback | VERIFIED | nginx container smoke |
| Authentication (password, OTP, JWT) | VERIFIED | Backend suite |
| Monitoring & SSRF-safe checks | VERIFIED | Backend suite |
| Incident management | VERIFIED | Backend suite + Prompt 8 live run |
| Notifications (at-most-once, fencing) | VERIFIED | Backend suite |
| Analytics / SLA / AIOps | VERIFIED | Backend suite |
| Agent telemetry | VERIFIED | Backend suite; transactional monitor fence + deterministic deletion-race test |
| Remediation control plane | VERIFIED | Backend suite |
| Docker restart adapter | VERIFIED | Stage 7 E2E: one owner-approved real restart of the disposable `pulseguard-e2e-target` container (isolated WSL2) |
| Real Docker Auto-Healing E2E (isolated WSL2) | VERIFIED | Stage 7.2–7.2.2: HMAC-signed, owner-approved execution `6b2a897406d5313f06bbf0aa`; container `StartedAt`/PID change; 2 post-restart checks; `VERIFIED`/`recovered`; policy `6b2a8694a3cfe55a1cbbd9eb` disabled afterwards; see `docs/FINAL_RELEASE_STATUS.md` §7 |
| Browser remediation UI (dry-run) | VERIFIED | Playwright `e2e/remediation.spec.js` (mocked API) |
| Browser remediation UI against live backend (dry-run) | VERIFIED | Stage 8.8 real-Chrome E2E against the isolated WSL backend: incident-linked dry-run proposal approved in the browser (`SUCCEEDED`/`succeeded_dry_run`, no Docker action) and a separate proposal rejected (`CANCELLED`/`rejected_by_owner`); kill switch restored ON afterwards. Dry-run is simulation only — not a real restart (real restart evidence is Stage 7 above) |
| AIOps overview & incident intelligence (real backend) | VERIFIED | Stage 8.9 real-Chrome E2E: genuine ACTIVE anomalies/baselines/predictions matched API values; insufficient-data states honest; real backend-failure/retry state verified |

## Security
| Item | Status | Evidence |
|---|---|---|
| Secrets configured | VERIFIED | Production smoke with env-only secrets; fail-closed tests |
| JWT secret required in production | VERIFIED | `test_prompt9_hardening.py` |
| AES-256-GCM encryption keys | VERIFIED | `test_secret_store.py` |
| Remediation signing key | VERIFIED | `test_prompt6_remediation.py` (HMAC cases) |
| Trusted hosts | VERIFIED | `test_prompt9_hardening.py` |
| CORS restrictive | VERIFIED | Config validation rejects wildcards |
| HTTPS | NOT VERIFIED | Local smoke is HTTP; TLS terminates at operator proxy |
| SSRF protection | VERIFIED | Loopback/private rejection, redirect revalidation suite |
| Rate limits | VERIFIED | `test_rate_limit.py` (process-local, documented) |
| Docker access restrictions | VERIFIED | Mapping/labels/allowlisted ops; socket risk documented |
| Kill switch default-on | VERIFIED | Compose/env defaults + tests |
| Account management (Prompt 17) | VERIFIED | Profile/password/email-change/deletion: `test_account_management.py` (38 tests) + `UserSettingsPage.test.jsx` (12 tests); token-version session invalidation; lease-fenced, transactional deletion with owner-minimized remediation audit; deterministic email-change races |
| Backup strategy | VERIFIED | `docs/DEPLOYMENT.md`; restore drill executed (Prompt 10) |

## Operations
| Item | Status | Evidence |
|---|---|---|
| Single scheduler instance | VERIFIED | `SINGLE_INSTANCE_ATTESTED` enforcement + one-worker Dockerfile |
| MongoDB Atlas connectivity | VERIFIED | Smoke readiness + restore drill (Prompt 10) |
| Database backups | VERIFIED | Documented; drill against staging copy |
| Restore procedure | VERIFIED | Prompt 10 drill (11 collections, 0 mismatches) |
| SMTP staging verification | NOT VERIFIED | No staging mailbox; mocked SMTP tests only |
| Log monitoring | VERIFIED | Structured request-ID logs implemented |
| Audit archival decision | BLOCKED | Policy documented; no approved retention decision |
| Incident response procedure | NOT VERIFIED | Operator runbook outside repository scope |

## Release
| Item | Status | Evidence |
|---|---|---|
| Backend dependency audit (pip-audit) | VERIFIED | No known vulnerabilities |
| Frontend dependency audit (npm audit) | VERIFIED (with documented advisories) | 8 vulnerable package records / 19 unique GHSA advisories (1 low, 12 moderate, 2 high, 4 critical); React 18 stack preserved |
| Backend tests | VERIFIED | 753 passed, 5 skipped (Stage 8.10 audit, Python 3.11.9; skips are the opt-in live Atlas/Docker integration tests) |
| Frontend tests | VERIFIED | 135 passed (25 files; Stage 8.10 audit) |
| Frontend lint | VERIFIED | `npm run lint` clean, exit 0 (Stage 8.10 audit) |
| Frontend build | VERIFIED | `npm run build` successful, exit 0 (Stage 8.10 audit) |
| Playwright | VERIFIED | Mocked UI suites (`frontend/e2e/`): 9 passed. Real-backend suites (`frontend/e2e-real/`, Stages 8.1–8.9, zero route interception) verified per-stage; see `docs/FINAL_RELEASE_STATUS.md` and the Stage 8.10 audit |
| Docker image builds | VERIFIED | backend + frontend images built |
| Production smoke test | VERIFIED | health/readyz/docs-off/headers/request-ID |
| Rollback procedure | VERIFIED | Documented in `docs/DEPLOYMENT.md` |
| Known limitations | VERIFIED | Documented below and in SECURITY_OPERATIONS |
| Git repository initialized | VERIFIED | Empty repo at project root (no files added, no commit); `.env*` ignored, templates trackable |

## Known limitations
- Single-instance scheduler only; no distributed coordination or multi-instance support.
- Rate limiting is process-local.
- Docker daemon socket is host-root-equivalent; restricted proxy is documented but not implemented.
- SMTP live delivery pending staging mailbox.
- Eight frontend npm advisories remain (dev tooling chains requiring vitest 4, plus react-router fixes only in v7).
- Audit archival policy not yet approved; no automatic deletion.
- `purge_cache` and `rotate_tls_certificate` have no adapter.
- Docker auto-healing E2E covered one disposable container in isolated WSL2/Linux only; container-hop TLS was not tested and production deployment is unverified.
