# PulseGuard — Project Demo Guide (10–15 minutes)

A safe demonstration sequence using the locally running app (or the
existing test/dev data). **Do not** enable real Docker remediation,
send mail to real recipients, or point monitors at production systems
during the demo. Everything below is read-only or uses throwaway local
test data unless explicitly marked.

## Minute 0–1 — Landing and framing

- Open `/` (landing page). State the problem: teams need to know when
  an API is down, why, and whether automation can safely recover it.
- Note the stack badges: FastAPI + MongoDB backend, React/Vite frontend.

## Minute 1–3 — Authentication

- Open `/register`, create a fresh demo account (throwaway email).
- Log in at `/login`; if OTP login is configured locally, show
  `/login/otp` and explain the 5-minute expiry, 3-attempt cap, and
  30s resend cooldown (console fallback only in local development —
  do not send real OTP mail on stage).
- Expected outcome: you land on `/dashboard`. Mention Argon2id hashing,
  15-minute JWTs, and logout revocation if asked.

## Minute 3–5 — Dashboard and monitors

- Walk the dashboard: uptime/SLA cards, latency chart, recent incidents.
  Point out that sparse data honestly shows insufficient-data states.
- Open `/monitors`; create a monitor for a **local/staging-only** URL
  you control (e.g. a localhost test target), with your demo
  `alert_email`. Show owner scoping: “these monitors belong only to
  this account.”
- Open the monitor detail page: checks history, SSL/security audit,
  assertions (keyword/JSON), and scheduling interval.
- Expected outcome: first checks appear within one interval
  (use the shortest interval the UI allows for the demo).

## Minute 5–7 — Incident lifecycle

- Show `/incidents` with existing test data (prefer pre-seeded demo
  data): one OPEN incident, its timeline, and downtime duration.
- If a safe local target is available, pause/stop it briefly and wait
  for the failure streak → OPEN incident; restore it → recovery
  resolution. **Use only a target you own locally; never the college
  or any third-party production URL.**
- Expected outcome: exactly one incident per outage (mention
  duplicate prevention), resolved on recovery.

## Minute 7–9 — Notifications

- Open `/notifications`: channel rows (email/telegram/webhook), status
  (`sent`/`failed`), and sanitized error codes.
- Open `/settings/notifications`: enable flags, Telegram/webhook
  config, and the legacy per-user SMTP fields. Explain the Prompt 14
  design: incident email now always uses centralized system SMTP
  (verified STARTTLS, `SYSTEM_SMTP_FROM` sender, immutable recipient
  snapshot); per-user SMTP is retained only for compatibility.
  Explain `delivery_outcome_unknown` vs `smtp_error` in one sentence:
  “unknown means the mail may have been sent, so we never blindly retry.”
- Expected outcome: an email-channel failure (if shown) does not stop
  Telegram/webhook rows — channel isolation.

## Minute 9–12 — AIOps

- Open `/aiops`: predictions, baselines, anomalies, correlations for
  your monitor. Show the minimum-sample rule live: with few samples
  the UI/API reports `insufficient_data` rather than inventing a
  forecast; with seeded history it shows trend + explanation.
- Expected outcome: numbers always carry sample counts/explanations;
  another account’s data is never visible (owner isolation).

## Minute 12–14 — Remediation (dry-run only)

- On a monitor’s remediation view, show the policy: **disabled by
  default**, dry-run mode, approval required, cooldown, and
  `global_kill_switch_active` state.
- Walk an execution timeline in dry-run/AWAITING_APPROVAL state:
  created → approval → (dry-run) succeeded. Explain HMAC signing,
  fencing, and that real `restart_service` needs server-side
  monitor→container mapping + labels, and recovery is verified from
  real subsequent checks — remediation never closes incidents itself.
- Expected outcome: audience sees a complete audit trail with **no
  real container restarted**.

## Optional minute — Auto-Healing evidence (Stage 7, present from records)

Real remediation stays **off** during the demo. Present the recorded
Stage 7 E2E evidence (isolated WSL2, one disposable container) instead of
repeating it live:

1. **Controlled failure** — show the persisted timeout ping log for the
   dedicated monitor (`is_failure=true`, monitor DOWN).
2. **Proposal and owner approval** — exactly one execution proposal,
   `AWAITING_APPROVAL` → `APPROVED` by the owner.
3. **Actual Docker restart evidence** — adapter summary "Docker Engine
   accepted the restart request for the authorized container";
   container `StartedAt` moved from `13:32:47.224Z` to `14:31:19.677Z`
   (PID 829 → 1433; `RestartCount` stays 0 for manual restarts).
4. **Two successful post-restart checks** — HTTP 200 persisted at
   `14:31:52.166Z` and `14:31:52.912Z`.
5. **`VERIFIED / recovered`** — execution state `VERIFIED`,
   `recovery_result=recovered`, `service_recovered=true`.
6. **Containment** — kill switch restored **ON** and the policy
   **disabled** (retained for audit with its execution and cooldown).

State clearly that this was an isolated E2E test against one disposable
container and does not demonstrate production or distributed readiness.

## Minute 14–15 — Wrap-up

- Show the public status page (`/status/<username>`) and theme toggle.
- Close with limitations (single-instance; live SMTP/cloud not verified;
  Docker auto-healing verified end-to-end only in the isolated Stage 7
  E2E harness, not in production) and point to
  `docs/FINAL_RELEASE_STATUS.md`.

## Actions to avoid during the demonstration

- Do **not** set `DOCKER_REMEDIATION_ENABLED=true`, disarm the kill
  switch on a production-like setup, or approve a real execution
  against a real container.
- Do **not** send OTP/email to real inboxes or trigger real Telegram
  messages; use local console fallback / mocked or pre-seeded data.
- Do **not** monitor third-party or college production URLs, and do
  not use real credentials on screen — `.env` files stay closed.
- Do **not** restart backend/frontend processes or run Docker commands
  live; if the app is down, narrate from the docs/tests instead.
