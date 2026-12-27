# PulseGuard PRD Audit & Quality Review

- **Audit date:** 2026-12-20
- **Auditor role:** Senior Product Manager / Software Requirements Analyst
- **Scope:** `docs/PRD.md` (Phase 1 requirements document)
- **Method:** Full document inspection against the Phase 1 requirement checklist, incident lifecycle verification, security review, data/retention review, API contract gap analysis, and NFR review.

---

## 1. Overall PRD quality assessment

The PRD is well structured, comprehensive, and largely testable. It covers all 16 required Phase 1 sections plus definitions/assumptions, and it uses tables, explicit defaults, error codes, and measurable acceptance criteria (AC-1 … AC-12). The most significant weaknesses found during this audit were ambiguities around the incident lifecycle (monitor status vs. incident creation), unspecified notification retry behavior, an incomplete URL validation cross-reference, a few formatting inconsistencies (missing horizontal rules), and a complete absence of an API contract summary.

The document is suitable for Phase 2 planning after the corrections listed in section 7 have been applied.

---

## 2. Sections that are complete

| Section | Status | Notes |
|---|---|---|
| 0. Definitions and Assumptions | Complete | Definitions and assumptions are explicit. |
| 1. Product Overview | Complete | Purpose, vision, objectives, target users, use cases, problems. |
| 2. User Roles and Permissions | Complete | Role matrix, RBAC, data isolation rules. |
| 3. Authentication Requirements | Complete | Registration, login, hashing, JWT, protected endpoints, expiry handling, logout limitation, role-based authorization. |
| 4. Monitor Management (CRUD) | Complete | Model fields, validation rules table, operation/behavior table (create, list, get, update, delete, pause, resume, check-now). |
| 5. Website Monitoring Engine | Complete | Check execution, result recording, error codes, status policy (success/failure/neutral), paused handling, concurrency, UP/DOWN/PAUSED definitions. |
| 6. Stateful Incident Detection & Anti-Spam Alerting | Complete after corrections | State machine, anti-spam rules, incident record, notification delivery status; new subsection 6.2.1 clarifies status vs. incident transitions and temporary-failure behavior. |
| 7. Notification System | Complete after corrections | Email, Telegram, Webhook, preferences, credential security; new subsection 7.6 states that no automatic retry is performed in the MVP. |
| 8. Dashboard Requirements | Complete | All required dashboard data, latency chart, manual Check Now reference. |
| 9. Monitor History and Analytics | Complete | Ping logs, latency history, uptime formula, incident history, downtime duration, retention, availability vs. latency distinction. |
| 10. Public Status Page | Complete | Endpoint, visibility rules, data shown, privacy rules. |
| 11. Security and Non-Functional Requirements | Complete after corrections | All required security topics; DNS rebinding limitation added; testing and MVP availability bullets added. |
| 12. Data Retention and Operational Requirements | Complete after corrections | Retention, deletion behavior, background reliability, scheduler ownership; new subsection 12.5 (indexes and query expectations). |
| 13. Error Handling Requirements | Complete | Scenario/error-code/HTTP-status table. |
| 14. Acceptance Criteria | Complete | 12 measurable ACs (AC-1 … AC-12). |
| 15. Out of Scope (Initial Version) | Complete | Includes DNS rebinding protection and automatic notification retry as out of scope. |
| 16. MVP Development Priorities | Complete | Must / Should / Could Have lists. |
| 17. API Contract Summary (Current State and Gaps) | Added in this audit | Consolidates specified endpoints; enumerates missing contract items. |

---

## 3. Missing or unclear requirements

### 3.1 Incident lifecycle ambiguities (corrected)

- **Issue:** The requirement "UP → DOWN: Create incident and send downtime notification" was ambiguous because the PRD also requires consecutive failure confirmation. It was not explicit whether the monitor status change (first failed check) coincides with incident creation.
- **Resolution:** Added section 6.2.1 "Status vs Incident Transition Semantics" in `docs/PRD.md`: monitor status follows the last completed check; the incident (and its downtime notification) is created only when the consecutive failure threshold is reached; a single failed check below the threshold makes the monitor status DOWN without creating an incident or sending any notification.

### 3.2 Behavior during temporary network failures (corrected)

- **Issue:** A single failed check (below threshold) had no explicit behavior.
- **Resolution:** Section 6.2.1 now states that a temporary failure (below threshold) makes the monitor status DOWN but creates no incident and sends no notification; the monitor returns to UP on the next non-failed check without any notification.

### 3.3 Notification retry behavior (clarified)

- **Issue:** It was unclear whether failed notifications are retried.
- **Resolution:** Added section 7.6 "Retry Policy": no automatic retry in the MVP; failures are recorded with status `failed` and the error; automatic retry is listed as a future enhancement.

### 3.4 URL validation cross-reference (corrected)

- **Issue:** Section 11.1 says monitor URLs are validated at creation referencing section 4, but section 4.2 did not include the SSRF rule for `url`.
- **Resolution:** Section 4.2 `url` rule now includes the SSRF validation requirement (section 11.1).

### 3.5 `invalid_url` error code (corrected)

- **Issue:** Section 5.3 lists `invalid_url` among possible `error_code` values, but the error mapping table had no row for it.
- **Resolution:** Added a mapping row for `invalid_url`.

### 3.6 Webhook payload semantics (corrected)

- **Issue:** The example payload showed `"status": "UP"` alongside `"event": "downtime"`, and the semantics of `started_at`, `ended_at`, and `downtime_seconds` were undefined.
- **Resolution:** Example updated to `"status": "DOWN"` for a `downtime` event; bullets added defining `status` per event and the lifecycle semantics of the timestamp/duration fields.

### 3.7 `average_response_latency_ms` wording (corrected)

- **Issue:** "average of `latency_ms` over the most recent 100 checks ... that have a latency" was ambiguous.
- **Resolution:** Reworded to "the 100 most recent checks ... that have a non-null latency".

### 3.8 Missing horizontal rules (corrected)

- Added missing `---` separators before "## 9. Monitor History and Analytics" and "## 15. Out of Scope (Initial Version)".

### 3.9 Missing index/query expectations (added)

- **Gap:** Section 12 did not specify required indexes or query expectations.
- **Resolution:** Added section 12.5 "Required Indexes and Query Expectations".

### 3.10 Testing expectations and MVP availability limitation (added)

- **Gap:** Section 11.15 lacked testing expectations and an explicit MVP availability limitation.
- **Resolution:** Added **Testing** and **Availability (MVP limitation)** bullets to section 11.15.

### 3.11 API contract gaps (documented as gaps)

- **Gap:** No consolidated endpoint list; no response schemas; no pagination/filtering rules; no admin endpoint specification; no check history endpoint specification.
- **Resolution:** Added section 17 "API Contract Summary (Current State and Gaps)" with a consolidated endpoint table (17.1), a summary of already-specified contract details (17.2), and an explicit list of missing items (17.3).

### 3.12 Webhook URL security wording (superseded by Phase 2 final correction)

- **Original issue:** Section 11.13 said "SSRF validation applies to outgoing webhooks as well", which could be misread as requiring the webhook target to be publicly reachable.
- **Original Phase 1 resolution (superseded):** Reworded: webhook URLs must be absolute http/https with no whitespace or embedded credentials; they are user-provided and not subject to inbound request SSRF blocking.
- **Current resolution:** PRD §11.13 now distinguishes inbound-request SSRF protection, outbound monitor-target URL protection, and outbound webhook-destination URL protection. Outgoing webhook destinations are explicitly subject to SSRF validation at configuration and immediately before delivery, with redirects disabled or every redirect target validated and a request timeout applied. This aligns the PRD with `docs/ARCHITECTURE.md` section 14.

---

## 4. Security issues and recommendations

| Area | Finding | Recommendation |
|---|---|---|
| Password hashing | PRD requires Argon2id (recommended) or bcrypt (2b+). | Keep Argon2id as the recommended default; bcrypt remains an accepted alternative. (Decision #1 in section 6.) |
| JWT | PRD allows HS256 or RS256 and does not state a minimum secret length. | Recommend HS256 with a server-side secret of at least 32 random characters; RS256 only if asymmetric keys/rotation are required. (Decision #2 in section 6.) |
| SSRF | Monitor URL validation at creation and per-check IP blocking are specified; DNS rebinding is explicitly out of scope for the MVP. | Keep the MVP scope; DNS rebinding protection is listed under Could Have/section 15. |
| Private/internal IP blocking | Specified (loopback, RFC1918, link-local, unique-local, multicast, reserved). | Confirm implementation uses these categories at check time, not only at creation. |
| Redirect validation | Specified (max 5 redirects; each target must pass SSRF validation). | No change. |
| Secret handling | Env vars / secret store; secrets never logged or returned. | No change; consider a secrets manager requirement if the deployment platform supports it. |
| Public status page | Only explicitly visible monitors and the public status page setting are exposed. | No change. |
| Rate limiting | Auth endpoints 10 req/min; other endpoints 100 req/min. | No change; ensure the limit keys on client identity. |

---

## 5. Contradictions or ambiguous requirements

1. **"UP → DOWN" vs consecutive failure confirmation** — reconciled in section 6.2.1 (status vs. incident semantics). Previously ambiguous.
2. **HTTP 404 / neutral status codes** — the status policy defines "neutral" (not failed, counts as uptime). This is consistent with the requirement not to classify every 4xx as an outage; it is now stated in section 5.4 and in section 13.
3. **Monitor deletion** — cascade is stated consistently in section 4.3, section 12.2, and the indexes section; no contradiction.
4. **Retry** — previously implied by "Could Have: Automatic retry of failed notifications" while section 7.4 said failures are recorded; now explicitly resolved by section 7.6 (no retry in MVP). The "Could Have" entry is consistent.
5. **Section 15 out-of-scope list vs. section 16 Could Have** — both list DNS rebinding protection, automatic retry, refresh tokens, etc. They are consistent (same items).

---

## 6. Unresolved decisions with recommendations

| # | Decision | Current PRD position | Recommendation | MVP or future |
|---|---|---|---|---|
| 1 | Password hashing: Argon2id or bcrypt? | Argon2id recommended; bcrypt (2b+) accepted as alternative. | Argon2id (recommended, memory-hard); bcrypt (2b+) as fallback. | MVP requirement (already required). |
| 2 | JWT signing algorithm and secret management | HS256 (or RS256); secret from env; TTL 15 min. | HS256 with a server-side secret of at least 32 random characters; RS256 only if asymmetric keys are required. | MVP requirement (already required). |
| 3 | Monitor deletion: delete or retain associated ping logs and incidents? | Cascade (delete). | Cascade: keeps data consistent, ping logs are already retained only 30 days, and incident records are meaningless without their monitor. | MVP requirement (already decided). |
| 4 | Status code neither in success_status_codes nor in failure_status_codes? | "Neutral": not a failure, counts as uptime. | Neutral: prevents 3xx/4xx (default) from being classified as an outage. | MVP requirement (already decided). |
| 5 | Duplicate scheduled checks when multiple backend instances run? | Distributed lock (e.g., Redis `SET NX`) keyed by `monitor_id`; TTL > max check duration. | Keep the distributed lock approach; it is the simplest correct solution for the MVP. | MVP requirement (already decided). |
| 6 | Notification retry behavior? | No automatic retry in the MVP; failures recorded as `failed`. | Keep no retry in the MVP; add retry only after delivery semantics and backoff requirements are specified in a future phase. | Future enhancement (already listed under Could Have). |

---

## 7. Changes made to `docs/PRD.md`

1. **Section 4.2** — `url` validation rule now includes the SSRF validation requirement at creation.
2. **Section 5.3** — added the missing `invalid_url` row to the error mapping table.
3. **Section 6.2.1 (new)** — added "Status vs Incident Transition Semantics": clarifies UP→DOWN (status change on first failed check), incident creation gated by the consecutive failure threshold, temporary-failure behavior (no incident, no notification below threshold), and resolution semantics.
4. **Section 7.4** — corrected the webhook JSON example (`status: "DOWN"` for `downtime`) and defined `status`, `started_at`, `ended_at`, `downtime_seconds` semantics.
5. **Section 7.6 (new)** — "Retry Policy": no automatic retry in the MVP.
6. **Section 8.2** — clarified `average_response_latency_ms` (100 most recent checks with non-null latency).
7. **Section 11.1** — added the DNS rebinding limitation statement.
8. **Section 11.13** — reworded webhook URL security requirement.
9. **Section 11.15** — added Testing and Availability (MVP limitation) bullets.
10. **Section 12.5 (new)** — Required Indexes and Query Expectations, including the per-event notification uniqueness rule on (`incident_id`, `event`, `channel`) and scoped incident indexes justified by the documented incident queries.
11. **Formatting** — added missing `---` separators before "## 9." and "## 15.".
12. **Section 17 (new)** — API Contract Summary: consolidated endpoint table (17.1), summary of already-specified contract details (17.2), and missing API contract items (17.3).
13. **Table of Contents** — updated with entries for sections 9–17.

---

## 8. Remaining risks before architecture design

1. **API contract details** (response schemas, pagination defaults, admin endpoint paths, check history endpoints) are still unspecified; they are enumerated in section 17.3 and must be resolved before implementation.
2. **Scheduler implementation choice** (APScheduler vs. custom loop) is intentionally not prescribed; the PRD only requires interval-based, misfire-tolerant behavior.
3. **Notification delivery semantics** (HTTP status codes, Telegram API error handling) need product decisions for retry/timeouts.
4. **Multiple-instance duplicate prevention** assumes a distributed lock (e.g., Redis) is available; the MVP assumption is a single instance.
5. **Exact user-visible field names and response shapes** for the dashboard and public status page are not yet fixed; only the semantic fields are specified.
6. **Account management** (e.g., password reset, account deletion requests) is out of scope and not specified.

---

## 9. Final readiness assessment

**Label: READY AFTER CORRECTIONS**

The PRD now covers all 16 required Phase 1 sections plus definitions, and the audit findings have been addressed. The remaining gaps are explicitly listed in section 17.3 and are Phase 2 specification inputs. No backend/frontend code, architecture documents, or database implementation files were created or modified.

---

## Audit Checklist Summary

| Area | Verdict |
|---|---|
| 1. Product Requirements | Mostly complete; minor wording fixes applied. |
| 2. Monitoring Engine | Complete; temporary-failure behavior now explicit (section 6.2.1). |
| 3. Incident Lifecycle | Transitions, start time, resolution time, duration now clearly defined; status vs. incident semantics clarified. |
| 4. Notification Requirements | Complete; retry policy clarified (no MVP retry). |
| 5. Security Requirements | Complete after corrections (SSRF at creation, DNS rebinding limitation, webhook URL wording). |
| 6. Data and Retention | Complete after adding required indexes/query expectations (12.5). |
| 7. API Contract Clarity | Gaps identified and enumerated (section 17); endpoint list consolidated. |
| 8. Non-Functional Requirements | Complete after adding testing and availability limitations. |
