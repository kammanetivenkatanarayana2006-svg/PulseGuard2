# PulseGuard Phase 2 Review

- **Review date:** 2026-12-20
- **Reviewer role:** Senior Software Architect / Backend Technical Lead
- **Scope:** Phase 2 — System Architecture & Database Design, executed on top of `docs/PRD.md` and `docs/PRD_REVIEW.md`.

---

## 1. Files created or modified

Created:

- `docs/ARCHITECTURE.md` — full architecture and database design document (all 19 required sections plus section 0 "Resolved Architectural Decisions").
- `backend/database.py` — database bootstrap only (connection lifecycle, idempotent index creation, TTL index, collection access).

Modified:

- None in the original Phase 2 pass (PRD.md and PRD_REVIEW.md were not modified in that pass).
- Final Phase 2 corrections: `docs/ARCHITECTURE.md`, `backend/database.py`, and this `docs/PHASE2_REVIEW.md` were modified as described in section 8.
- Remaining-issues follow-up: `docs/PRD.md` §11.13 and `docs/PRD_REVIEW.md` §3.12 were also modified to remove the webhook SSRF contradiction described below.

Removed (temporary assembly files used to build `docs/ARCHITECTURE.md`):

- `docs/ARCHITECTURE_part1.md`, `docs/ARCHITECTURE_part2.md`, `docs/ARCHITECTURE_part3.md`, `docs/ARCHITECTURE_part4.md`
- `tmp_fix_rules.ps1`

Final workspace contents:

```
.
├── backend/
│   └── database.py
└── docs/
    ├── ARCHITECTURE.md
    ├── PHASE2_REVIEW.md
    ├── PRD.md
    └── PRD_REVIEW.md
```

---

## 2. Architecture decisions and reasons

All eight required decisions were evaluated. None conflicts with the PRD; all selected approaches are consistent with the PRD (and with `docs/PRD_REVIEW.md`).

| # | Decision | Options considered | Selected | Rationale |
|---|---|---|---|---|
| 1 | Password hashing | Argon2id, bcrypt (2b+) | Argon2id (recommended); bcrypt (2b+) accepted as fallback. | Argon2id is recommended by the PRD; only hashes are stored. |
| 2 | JWT | HS256, RS256; secret from env; access TTL 15 min; no refresh; logout revokes via revocation list. | HS256; secret from environment (minimum length enforced); access-token TTL 15 minutes; no refresh tokens in the MVP; logout adds the token to a revocation list (limitation: in-memory revocation is not persistent). | HS256 is sufficient for a single-backend MVP; no refresh tokens are explicitly out of scope in the PRD; short-lived tokens reduce risk. |
| 3 | Monitor deletion | Cascade vs. retain | Cascade (delete ping logs and incidents). | Ping logs already expire in 30 days; incident records are meaningless without their monitor; matches the PRD assumption. |
| 4 | HTTP status classification | success / failure / neutral | Neutral for status codes in neither `success_status_codes` nor `failure_status_codes` (default: 3xx and unconfigured 4xx). | Prevents every 4xx from being classified as an outage, as required by the PRD. |
| 5 | Scheduler deployment scope | Single instance vs. Redis-coordinated multi-instance | Single backend/scheduler instance only for the MVP; multi-instance deployment is unsupported until distributed coordination is implemented. Redis is a future enhancement and is not part of the current stack. | Matches the PRD MVP single-instance assumption and does not claim unimplemented coordination. |
| 6 | Notification retry | Automatic vs. none | None in the MVP; failures recorded as `failed`. | Listed as a future enhancement in the PRD/PRD_REVIEW; avoids duplicate spam. |
| 7 | SSRF / DNS rebinding / redirects | Separate monitor-target and webhook-destination validation | Monitor targets: validate URL/resolved IPs at creation and before each check and validate every redirect target (max 5). Webhook destinations: validate URL/resolved IPs at configuration and immediately before delivery, disable redirects (`follow_redirects=False`), and apply a 10-second timeout. DNS rebinding protection remains out of scope for the MVP. | Both user-controlled URL classes initiate server-side requests and require SSRF validation; disabling webhook redirects avoids a second, unvalidated destination. |
| 8 | Concurrency, timeouts, resource limits | Per-monitor serialization; concurrent checks across monitors; timeout = `timeout_seconds`. | A monitor is never checked more than once at a time; different monitors may be checked concurrently; timeout = `timeout_seconds` (1-30, default 5). | Matches the PRD concurrency and timeout requirements. |

---

## 3. Database design summary

Collections (all in MongoDB Atlas, accessed via PyMongo Async):

1. `users` — user accounts and user-level notification settings.
   - Fields: `_id`, `username`, `email`, `password_hash`, `role`, `status_page_public`, `notification_settings`, `created_at`, `updated_at`.
   - Indexes: unique on `username`; unique on normalized `email` (values stored after `strip().lower()`).
2. `monitors` — monitor configurations.
   - Fields: `_id`, `user_id`, `name`, `url`, `interval_minutes`, `timeout_seconds`, `alert_email`, `telegram`, `webhook_url`, `success_status_codes`, `failure_status_codes`, `consecutive_failure_threshold`, `status`, `status_visible`, `created_at`, `updated_at`.
   - Indexes: `user_id`; (`user_id`, `status`).
3. `ping_logs` — one record per executed check.
   - Fields: `_id`, `monitor_id`, `checked_at`, `status_code`, `latency_ms`, `is_failure`, `error_code`.
   - Indexes: compound (`monitor_id`, `checked_at`); TTL index on `checked_at` (single-field, `expireAfterSeconds = 2592000` = 30 days). The TTL index is intentionally not combined with the compound index.
4. `incidents` — incident records.
   - Fields: `_id`, `monitor_id`, `user_id`, `status` (`OPEN`/`RESOLVED`), `start_time`, `end_time`, `downtime_seconds`, `created_at`, `resolved_at`.
   - Indexes: `user_id`; (`monitor_id`, `status`, `resolved_at`) for open-incident lookup, per-monitor status history, and most-recent-resolved lookup.
5. `notifications` (additional collection, required by PRD §6.5) — notification delivery status.
   - Fields: `_id`, `incident_id`, `event` (`downtime`/`recovery`), `channel`, `recipient`, `payload`, `status` (`pending`/`sent`/`failed`), `sent_at`, `error`, `created_at`.
   - Indexes: `incident_id`; unique compound (`incident_id`, `event`, `channel`), allowing one downtime and one recovery notification per channel while preventing duplicates within either event.

Data isolation: every user-owned query filters by the authenticated user's id; client-supplied `user_id` is never trusted.

Sensitive data: `password_hash`, SMTP passwords, and Telegram bot tokens are stored encrypted; never in API responses, logs, or public status pages.

`backend/database.py` creates one client from `MONGODB_URI`, serializes concurrent initialization with an asyncio lock, verifies connectivity, creates all indexes idempotently, migrates the legacy notification unique index only after creating `(incident_id, event, channel)`, cleans up and resets state if ping/index creation fails or initialization is cancelled, exposes async-typed `get_database()` / `get_collection(name)`, and provides repeat-safe `initialize_database()` / `shutdown_database()` lifecycle functions without exposing credentials in error messages. Cancellation is re-raised after cleanup. During shutdown, the client reference is cleared only after `close()` succeeds; a close failure or cancellation retains that same client for a retry and blocks replacement initialization until shutdown completes.

---

## 4. API contract coverage

`docs/ARCHITECTURE.md` section 12 defines the API contract for (aligned with the PRD):

- Authentication: `POST /api/auth/register`, `POST /api/auth/login`, `POST /api/auth/logout`, `GET /api/me`, `PUT /api/me/notification-settings`.
- Monitor CRUD: `POST /api/monitors`, `GET /api/monitors`, `GET /api/monitors/{id}`, `PUT /api/monitors/{id}`, `DELETE /api/monitors/{id}`, `POST /api/monitors/{id}/pause`, `POST /api/monitors/{id}/resume`, `POST /api/monitors/{id}/check-now`, and protected check history `GET /api/monitors/{id}/checks`.
- Incidents: `GET /api/incidents`, `GET /api/incidents/{id}`.
- Dashboard: `GET /api/me/dashboard`.
- Analytics and latency: `GET /api/monitors/{id}/analytics` (window `24h`|`7d`), `GET /api/monitors/{id}/latency` (window `24h`|`7d`).
- Public status page: `GET /status/:username`.
- Admin-only: `GET /api/admin/metrics`, `GET /api/admin/users`.

Common error envelope and error codes are defined once in section 12.

---

## 5. Security review

- Passwords are hashed (Argon2id; bcrypt 2b+ fallback); plaintext is never stored.
- JWT: HS256; secret from environment; claims `sub`, `role`, `iat`, `exp`; access TTL 15 minutes; logout revocation list (in-memory revocation is not persistent — documented limitation).
- RBAC: `admin` role required for `/api/admin/*`; regular users get `403 forbidden`.
- Data isolation: all user-owned queries filter by the authenticated user; cross-user access is treated as not found.
- SSRF protection for monitor targets: URL/hostname and resolved-IP validation at creation and before each check; block loopback/RFC1918/link-local/unique-local/multicast/reserved and other internal/non-public IPs; validate every redirect target (max 5).
- SSRF protection for webhook destinations: validate absolute http/https URLs and resolved IPs at configuration and immediately before delivery; reject localhost and any destination resolving to an internal/non-public address; disable redirects; apply a 10-second timeout; never expose webhook secrets or credential-bearing URLs in logs or API responses.
- DNS rebinding protection: explicitly out of scope for the MVP.
- Rate limiting: auth endpoints 10 req/min; other endpoints 100 req/min.
- Input validation: Pydantic schemas; unknown fields rejected; standard error envelope.
- Secrets: environment variables or secret store; bot tokens and SMTP passwords stored encrypted; never logged or exposed.
- Webhook URLs are governed by the outgoing-webhook SSRF rules above and must be absolute http/https with no whitespace or embedded credentials.

---

## 6. Unresolved questions and blockers

1. **Full response schemas** remain incomplete for most endpoints (PRD section 17.3 gap), although check history now has specified response fields, pagination, filters, ownership behavior, and errors. This does not block `backend/database.py`, but the remaining schemas are required before Phase 3 endpoint implementation.
2. **Pagination defaults for other list endpoints** (for example, `GET /api/monitors` and `GET /api/incidents`) remain unspecified; check-history pagination is now specified in `docs/ARCHITECTURE.md`.
3. **Admin endpoint paths** were chosen as `GET /api/admin/metrics` and `GET /api/admin/users`; the PRD only requires "global platform metrics" and "registered user and monitor statistics".
4. **Normalized email handling:** the design now resolves case-insensitive uniqueness by storing `strip().lower()` values under a unique index. Future registration/login code must normalize before storage/lookup; `backend/database.py` intentionally does not implement that business logic.
5. **`notifications` collection** was added beyond the four collections listed in the task, because the PRD §6.5 requires notification delivery status records.
6. **PyMongo version selection:** real import/integration execution was not performed. The available Python 3.11 environment has PyMongo 4.6.0, which does not provide `pymongo.asynchronous`; Phase 3 dependency selection must pin a PyMongo version that provides `AsyncMongoClient` and the awaitable async `create_index` API.
7. **Scheduler scope:** multi-instance deployment remains unsupported in the MVP. Redis or another distributed-coordination mechanism is a future enhancement and is not in the current stack.
8. **DNS rebinding:** pre-connection IP validation is specified, but complete DNS-rebinding protection remains out of scope and requires a future design/implementation decision.
9. **Legacy notification event values:** existing documents with missing/invalid `event` require the documented preflight classification/manual-resolution procedure; the index migration code does not silently backfill or delete them.
10. **Existing-email migration:** the normalization/collision-resolution procedure is documented only; no registration, authentication, or account-migration business logic was implemented in this phase.

No blockers for the corrected Phase 2 deliverables. The items above are implementation prerequisites or future enhancements, not silently resolved requirements.

---

## 7. PRD inconsistencies discovered

1. **Section 0.2 assumption vs. section 12.4:** The assumption and §11.15 support a single-instance MVP, while §12.4 describes conditional future coordination when multiple instances are deployed. The final Phase 2 scope is single-instance only; Redis/distributed coordination is a future enhancement and is not claimed as implemented.
2. **Section 4.3 vs. URL validation:** Section 4.3's URL rule was completed in Phase 2 (SSRF validation at creation) to remove a dangling cross-reference.
3. **Notification retry:** The PRD lists "Automatic retry of failed notifications" under Could Have, while §7.4/PRD_REVIEW say no retry in the MVP; the architecture resolves this with section 7.6 (no retry in MVP) and lists retry as a future enhancement.
4. **PRD §11.13 webhook wording (resolved):** earlier PRD wording exempted user-provided webhook URLs from inbound-request SSRF blocking, while the architecture required outbound SSRF validation. PRD §11.13 has now been amended to distinguish inbound-request protection, outbound monitor-target protection, and outbound webhook-destination protection, aligning it with `docs/ARCHITECTURE.md` section 14.

## 8. Commands/checks actually executed and their results

- `Get-Content -Path "docs/PRD.md"` / `Measure-Object -Line` → 501 (under-counted because blank lines can be `$null`).
- `(Get-Content -Path "docs/PRD.md").Count` → 714 (correct count after Phase 1 edits).
- `Get-Content -Path "docs/PRD.md" | Select-String -Pattern "^#{1,3} "` → all expected headings (0–16 + TOC).
- After Phase 2 edits: `(Get-Content -Path "docs/PRD.md").Count` → 793.
- `(Get-Content -Path "docs/ARCHITECTURE.md").Count` → 839 after the remaining-issues corrections.
- `Select-String -Pattern '^```mermaid'` on ARCHITECTURE.md → 4 Mermaid blocks (overall system architecture, monitor check lifecycle, incident state transitions, authentication flow).
- Heading scan of ARCHITECTURE.md → sections 0–19 present.
- `Test-Path` checks → `docs/PRD.md`, `docs/PRD_REVIEW.md`, `docs/ARCHITECTURE.md`, `backend/database.py` all exist.
- Python 3.11.9 AST syntax parse of `backend/database.py` (read with `utf-8-sig`) passed. Real PyMongo import/integration was not run: the available Python 3.11 environment has PyMongo 4.6.0, which lacks `pymongo.asynchronous`, and dependency installation was out of scope.
- A temporary fake-async-client harness outside the workspace exercised `backend/database.py` initialization logic and passed: concurrent initialization created one client; repeated shutdown closed it once; simulated ping failure and simulated index failure both cleaned up/reset state without leaking the fake secret marker and allowed retry; the fake client's recorded calls included the unique `(incident_id, event, channel)` notification index. This was not a MongoDB integration test, and the temporary harness was removed after execution.
- Remaining-issues fake-client harness (also temporary and removed): verified creation of the triple-field notification index before dropping only the exact legacy unique `(incident_id, channel)` index; verified unrelated and same-key non-unique indexes were preserved; verified a simulated triple-index creation failure retained the legacy index and allowed a successful retry; and verified cancellation during ping and during index creation closed the local client, reset global state, propagated `asyncio.CancelledError`, and allowed a subsequent successful retry. This was not a MongoDB integration test.
- Final consistency fake-client checks passed: the recorded incident index calls included `(monitor_id, status, resolved_at)`; a simulated close failure retained the same client, cleared the database handle, prevented replacement initialization, and allowed a successful shutdown retry; a simulated cancelled close behaved the same and propagated cancellation; a repeated successful shutdown was a no-op. This was not a MongoDB integration test, and the temporary harness was removed after execution.
- Final text searches over `docs/ARCHITECTURE.md` and `backend/database.py` found the new event/normalized-email/webhook/single-instance/check-history wording and no remaining requirement defining `(incident_id, channel)` as the current unique index outside the legacy-migration context, sync `Database`/`Collection` return annotations, or inaccurate `Tuple[str, str]` index-direction typing.
- Overall architecture Mermaid correction (follow-up): defined the previously undefined `PublicStatus` node inside the existing Backend subgraph in `docs/ARCHITECTURE.md` section 3 as `PublicStatus[Public status endpoint<br/>GET /status/:username]`. The existing `API -->|/status/:username| PublicStatus` edge and the documented architecture were not changed. The diagram node definitions (`FE`, `API`, `Sched`, `Check`, `Inc`, `Notif`, `PublicStatus`, `DB`) were compared with every edge endpoint in that diagram; no undefined node references remain. No Mermaid runtime/render test was run.

## 9. Final readiness assessment

**Label: READY AFTER CORRECTIONS**

The architecture document contains all 19 required sections plus section 0, the four required Mermaid diagrams, the corrected database design (including per-event notification idempotency and legacy-index migration, normalized-email migration rules, webhook SSRF rules, check-history API specification, and single-instance scheduler scope), and the API contract coverage. The overall architecture diagram's previously undefined `PublicStatus` node has been defined without changing the documented architecture. `backend/database.py` remains limited to connection lifecycle and idempotent index creation/migration, with concurrency- and cancellation-safe initialization/cleanup and async PyMongo types. PRD §11.13 and the architecture now use consistent webhook SSRF wording. Remaining limitations and decisions are explicitly listed in section 6 of this review; no MongoDB integration test was run.

STOP after Phase 2. No Phase 3 work was started.
