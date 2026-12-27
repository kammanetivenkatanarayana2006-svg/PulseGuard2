# PulseGuard Security Operations (Prompt 11)

Covers audit-record retention and the Docker restricted-proxy assessment.
Nothing here enables automatic deletion or new privileged access; these
are documented policies and recommendations until approved.

## 1. Audit record retention and storage governance

Collections holding security/operational history (no TTL is applied to
any of them today; all are append-only or narrowly mutable, and none may
be deleted automatically without an approved policy):

| Collection | Purpose | Sensitivity | Mutability | Existing indexes | Retention today |
|---|---|---|---|---|---|
| `remediation_executions` | Execution/approval/verification audit | High (policy versions, adapter summaries; no secrets/envelopes in responses) | State machine updates; records kept | unique `nonce`, unique `idempotency_key`, `(user_id, monitor_id, created_at)`, `(state, lease_expires_at)`, `(monitor_id, created_at)` | Indefinite |
| `remediation_policies` | Current policy + circuit state | Medium | Mutable (versioned) | unique `(user_id, monitor_id)` | Indefinite (current state) |
| `remediation_cooldowns` | Atomic claim coordinator | Low | Mutable | unique `monitor_id` | Indefinite (bounded by monitor count) |
| `notifications` | Delivery attempts, outcome, payload snapshot | High (recipient, redacted webhook recipient) | Status transitions only | `incident_id`, `(user_id, created_at)`, `(status, claim_token, created_at)`, `(status, lease_expires_at)`, unique `(incident_id, event, channel)` | Indefinite |
| `incidents` | Incident lifecycle | Medium | Status transitions | `(monitor_id, status, resolved_at)`, `user_id`, partial unique open | Indefinite |
| `users` | Accounts (security events such as logins are not separately persisted) | High | Mutable | unique username/email | Indefinite |
| `otp_codes` | One-time codes | High | Consumed | `email` | 5 min TTL |
| `ping_logs` | Checks + audit fields | Medium | Append-only | `(monitor_id, checked_at)` | 30 days TTL |
| `agent_metrics` | Telemetry | Medium | Append-only | `(monitor_id, recorded_at)` | 30 days TTL |
| `monitor_daily_stats` | Daily aggregates | Low | Recomputed | unique `(monitor_id, date)` | 90 days TTL |

**Growth risks:** `notifications` and `remediation_executions` grow without
bound with incident/remediation frequency; `incidents` grows with outages.

**Recommended policy (not yet applied):** retain `remediation_executions`
and `notifications` for at least 12 months (they are the evidence trail for
approvals and at-most-once delivery), and incidents for 24 months. Archive
to cold storage (Atlas Online Archive or a `mongodump` export) before any
deletion. Any TTL would require an approved policy plus a documented
backup/restore drill first; **no TTL has been added**.

**Efficient time queries:** the existing compound indexes already cover
per-owner/per-monitor time-ordered reads (`(user_id, monitor_id, created_at)`,
`(monitor_id, created_at)`, `(user_id, created_at)` on notifications). If a
global retention/archival job is later approved, add a `(created_at)` index
on `remediation_executions` and `notifications` at that time. Pagination and
bounded limits are sufficient for investigation today.

**Backup/restore:** include all of the above in the database backup (see
`docs/DEPLOYMENT.md`); restoring requires the same `SECRET_ENCRYPTION_KEYS`
for encrypted settings. Agent key hashes cannot be reversed (keys must be
reissued after restore if agents need to continue).

## 2. Docker restricted API proxy assessment

**Existing architecture:** the backend adapter (`backend/docker_adapter.py`)
talks directly to the daemon socket with only two operations: `GET
/containers/{id}/json` (inspect) and `POST /containers/{id}/restart?t=N`.
Targets come solely from server configuration, and labels/state are
revalidated before restart. The residual risk is that the backend process
holds the daemon socket, which is host-root-equivalent.

**Decision: document only (not implemented in this phase).** A proxy
sidecar is new infrastructure that cannot be safely built/tested against a
real daemon in this environment, and the existing adapter is already
endpoint-restricted. Keep direct socket access as the documented fallback
(disabled by default, kill switch on) until a proxy is implemented and
tested.

**Threat model:** compromise of the backend process → full host container
control; SSRF-style tricks cannot reach the socket (it is a filesystem
path, not an HTTP endpoint, and no API accepts a path); a malicious
container could only be restarted if it were mapped *and* labelled.

**Recommended proxy architecture:** a tiny local sidecar (e.g. based on
`wollomatic/socket-proxy` or a custom FastAPI/nginx service) bound to a
private Docker network only, exposing exactly:

- `GET /containers/{allowed_id}/json`
- `POST /containers/{allowed_id}/restart`

with `ALLOW_START=0 ALLOW_STOP=0 ALLOW_RESTARTS=1`, an explicit container
ID allowlist, no exec/images/volumes/networks, no TCP publishing, and
authentication via a private network shared only with the backend. The
backend would point `DOCKER_SOCKET_PATH`/transport at the proxy and keep
all existing mapping, label, HMAC, fencing, approval, and kill-switch
checks (defence in depth). The frontend never receives proxy access.

**Security tests required before adopting a proxy:** reject every
unapproved method/path; reject non-allowlisted container IDs; verify
create/delete/exec/image/volume/network requests fail; timeout and
unknown-outcome handling; backend cannot reach the raw socket anymore.

## 3. Centralized system SMTP (all email delivery)

OTP, incident-down, and incident-recovery email all use the single
SMTP implementation in `backend/mailer.py` (`SmtpSystemMailer`), with
sender identity `SYSTEM_SMTP_FROM` and system credentials from
`SYSTEM_SMTP_HOST`, `SYSTEM_SMTP_PORT`, `SYSTEM_SMTP_USERNAME`, and
`SYSTEM_SMTP_PASSWORD`. Incident recipients are the immutable
`notification.recipient` snapshots (`monitor.alert_email`); new email
rows snapshot `credential_source: "system"` and legacy pending rows
(`credential_source: "user"`) deliver through the same system sender
with no migration. Per-user SMTP settings in notification settings are
legacy/optional compatibility data (encrypted at rest, unchanged API);
they are never loaded or decrypted for email delivery and are not
required for a user to receive incident email.

**TLS is mandatory and verified.** Every connection issues STARTTLS
with `ssl.create_default_context()` passed explicitly; certificate
chain verification (`CERT_REQUIRED`) and hostname verification must
both be on, and SMTP authentication happens only after STARTTLS
succeeds — a STARTTLS or certificate failure prevents login and message
dispatch. There is no plaintext-auth fallback (`SYSTEM_SMTP_USE_TLS`
is retained for configuration compatibility and cannot disable TLS).

**Failure classification.** Connection, STARTTLS/certificate,
authentication, and envelope failures, and any definitive SMTP refusal
(sender/recipient/DATA rejection codes), are known failures recorded
as `smtp_error`. If the connection is lost after DATA dispatch without
a confirmable final acceptance response, the outcome is
`delivery_outcome_unknown`: the row is finalized as failed, is never
blindly retried (at-most-once semantics unchanged), and is never
recorded as sent. Success is reported only on the server's positive
final acceptance response. Bounded connect (5s) and total (10s)
timeouts apply; a total timeout while the SMTP thread may still be
dispatching is also `delivery_outcome_unknown`. Passwords, OTPs, and
message bodies are never logged.

**SMTP staging verification status:** no dedicated staging mailbox or
SMTP credentials were available in this environment, so **live SMTP
delivery was not verified** and no personal mailbox was used. The real
`SmtpSystemMailer` code path is instead covered by mocked-transport
tests (connection parameters, verified STARTTLS context, auth only
after STARTTLS, definitive-refusal vs unknown classification, failure
without credential leakage, timeout).

**To complete live verification (staging only):** configure a dedicated
staging mailbox and app password via `SYSTEM_SMTP_*` environment variables
(never committed), send an OTP to that mailbox, confirm receipt, then
verify the code through `POST /api/auth/verify-otp`. Do not change OTP
expiry, resend cooldown, or attempt limits for testing. Deployment
must set all `SYSTEM_SMTP_*` variables (`SYSTEM_SMTP_USE_TLS=true` in
the shipped examples); without them OTP mail is unavailable and
incident email fails safely as `credential_unavailable`.

## 4. Account-management security (Prompt 17)

**Password change** (`POST /api/me/change-password`): requires the
current password (Argon2id verify), enforces the registration policy
(minimum 8 characters, must differ from current), stores the new hash
via a compare-and-set update keyed on the verified old hash, bumps
`token_version` (invalidating every session, including the caller's —
reauthentication is mandatory), and revokes the presented token in
the process-local list. Failed attempts change nothing. The endpoint
shares the strict auth rate limit (10/min/IP).

**Token versioning:** HS256 tokens carry a `tv` claim; missing = 0
(legacy compatibility). `get_current_user` rejects any token whose
`tv` differs from the stored `token_version`. This is a database
check on the same single-instance topology already required for the
scheduler/rate limiter; it does not make revocation distributed-safe
beyond that topology, and the process-local revocation list is
unchanged. No weaker validation path was introduced: signature,
algorithm allowlist (HS256 only), expiry, and revocation checks all
still apply before the version comparison.

**Verified email change:** the login email is never edited through
profile update (`PATCH /api/me` accepts only `username`; all other
fields, including `role`, `password_hash`, and `token_version`, are
rejected). A change requires a six-digit code mailed to the new
address (HMAC-hashed at rest with the JWT secret, 5-minute expiry,
3 atomic attempts, 30-second resend cooldown — the same properties
audited for login OTP). The current email is replaced only after
verification, with ownership re-checked against the unique index;
success bumps `token_version` like a password change. Codes are never
returned over HTTP. A unique `(user_id)` index on
`email_change_requests` allows at most one pending request per account.
Concurrent starts use compare-and-set (or lose the unique insert), so
exactly one request sends mail and losers receive an idempotent accepted
response. If the system mailer
is unavailable the start request returns `503 email_unavailable` and no
usable code exists.

**Account deletion** (`POST /api/me/delete`): password
reauthentication plus the typed confirmation `DELETE`; identity from
the JWT only (a client-supplied `user_id` is rejected). Deletion is
refused with `409 remediation_active` while any owned execution is
`PENDING`, `AWAITING_APPROVAL`, `APPROVED`, or `RUNNING` — checked
before and inside the transaction — so no worker can be left
authorized to execute after the account is gone; fencing, HMAC,
approval, cooldown, kill-switch, and Docker restrictions are untouched
and are never bypassed by deletion. `VERIFICATION_PENDING` executions
(the external action already occurred; only read-only recovery
verification remains) do not block. An unexpired lease also blocks,
regardless of state. The transaction writes `account_deleted_at` to
retained executions; `acquire_lease` requires it absent, closing the
race where a worker could lease after the state check; the worker also
re-checks the policy after leasing and cancels without invoking an
adapter if it was removed, disabled, or version-changed. The final user
delete is compare-and-set on the verified password hash and token
version: a concurrent credential change returns `409
account_changed` and rolls everything back. Retained executions keep
their signed envelope (and possibly the original owner id) unchanged.

**Audit retention decision (still pending operator approval):** no
retention period has been invented. Account deletion owner-minimizes
instead of deleting `remediation_executions`: `user_id` becomes the
all-zero tombstone ObjectId and `approved_by` is removed, while the
signed envelope and outcome fields are preserved byte-for-byte, so
the evidence trail in §1 remains intact and attributable to "a deleted
account" through its top-level fields; the signed envelope itself may
still attribute the record to the original account. This is
owner-field minimization, not
complete erasure: the HMAC-signed envelope is immutable and may itself
contain the original owner id, which must be weighed against audit
integrity. Operational data (monitors, logs,
incidents, notifications, policies, cooldowns, OTP/email-change
codes, agent keys via monitor deletion, and the user record including
embedded notification settings) is hard-deleted owner-scoped in the
same transaction; Atlas rollback guarantees no partial deletion.
Operators must still decide the long-term retention/archival policy
for the owner-minimized execution records and for incidents before any
automatic expiry is introduced.

**In-flight work limitation:** an external side effect already
authorized outside the database transaction cannot be recalled. A
notification provider request that started before commit may complete
afterwards; notification rows are deleted and are never retried or
redelivered, and the worker's fenced finalization becomes a no-op.
Agent ingestion is transactionally fenced with a monitor update:
concurrent monitor/account deletion either aborts the ingest or forces
deletion to retry and remove the committed sample. Post-commit cleanup
re-queries the deleted owner's monitors, revokes any late-created monitor,
and removes its scoped artifacts; it is idempotent defense in depth. The
deleted account can
initiate no new work because its monitors, agent key hashes, and
remediation policies are gone. Scheduler reconciliation runs after
commit and is best-effort; stale jobs reload a missing monitor and
no-op.
