# PulseGuard Backend API Contract

- **Status:** Implementation-verified contract for frontend integration
- **Backend source of truth:** `backend/main.py` and registered routers
- **Verification method:** Route introspection from the constructed FastAPI application plus direct inspection of Pydantic models and handlers
- **Base API path:** `/api` except `/status/{username}` and `/health`

This document describes what the backend actually implements. Documented-but-unimplemented PRD/Architecture behavior is listed under [Known limitations](#known-limitations-and-unsupported-operations), not as an available endpoint.

## 1. Conventions

- Requests and responses use JSON unless the response is `204 No Content`.
- Object identifiers are returned as strings, even though they are stored as MongoDB `ObjectId` values.
- Timestamps are ISO 8601 date-time strings. The backend stores UTC datetimes; clients should treat returned values as UTC.
- `null` is meaningful: it is not zero and must not be rendered as zero.
- Authenticated requests send `Authorization: Bearer <access_token>`.
- All application errors use:

```json
{"error": {"code": "error_code", "message": "Human-readable message."}}
```

- FastAPI request-validation errors are converted to the same envelope with HTTP `422` and code `validation_failed`.
- A malformed path/query identifier can be `404 not_found` or `422 validation_failed` depending on the endpoint, as documented below.
- Boolean latency-like values, negative latency values, and non-numeric persisted latency values are excluded by analytics calculations.

## 2. Endpoint inventory

The constructed application has **61 HTTP route entries**: **57 API/health operations** (49 paths) and 4 documentation routes (`/docs`, `/docs/oauth2-redirect`, `/openapi.json`, `/redoc`). The OpenAPI document contains 49 paths and 57 operations. (Prompt 17 added 5 account-management operations; see §23. Prompt 4/5/6/7 endpoints added later are listed in this inventory and contracted in §16–§23.)

| Method | Path | Authentication | Ownership / access | Purpose |
|---|---|---|---|---|
| GET | `/health` | None | Public | Liveness response |
| GET | `/readyz` | None | Public | Readiness (database + scheduler checks) |
| POST | `/api/auth/register` | None | Public | Create account |
| POST | `/api/auth/login` | None | Public | Obtain access token |
| POST | `/api/auth/send-otp` | None | Public | Request an email OTP code |
| POST | `/api/auth/verify-otp` | None | Public | Verify an OTP code; obtain access token |
| POST | `/api/auth/logout` | Bearer required | Caller token | Revoke presented token |
| GET | `/api/me` | Bearer required | Caller | Current user profile |
| PATCH | `/api/me` | Bearer required | Caller | Update username only (Prompt 17) |
| POST | `/api/me/change-password` | Bearer required | Caller | Change password; invalidates all sessions (Prompt 17) |
| POST | `/api/me/delete` | Bearer required | Caller | Delete account transactionally (Prompt 17) |
| POST | `/api/me/email-change/start` | Bearer required | Caller | Start verified email change (Prompt 17) |
| POST | `/api/me/email-change/verify` | Bearer required | Caller | Complete verified email change (Prompt 17) |
| PUT | `/api/me/status-page` | Bearer required | Caller | Update public status-page settings |
| GET | `/api/me/dashboard` | Bearer required | Caller-scoped data | Dashboard summary |
| GET | `/api/me/notification-settings` | Bearer required | Caller | Safe notification settings |
| PUT | `/api/me/notification-settings` | Bearer required | Caller | Partial settings update |
| POST | `/api/monitors` | Bearer required | Monitor created for caller | Create monitor |
| GET | `/api/monitors` | Bearer required | Caller's monitors only | List monitors |
| GET | `/api/monitors/{monitor_id}` | Bearer required | Owner only | Get monitor |
| PUT | `/api/monitors/{monitor_id}` | Bearer required | Owner only | Partial monitor update |
| DELETE | `/api/monitors/{monitor_id}` | Bearer required | Owner only | Delete monitor and cascade |
| POST | `/api/monitors/{monitor_id}/pause` | Bearer required | Owner only | Pause monitor |
| POST | `/api/monitors/{monitor_id}/resume` | Bearer required | Owner only | Resume monitor |
| POST | `/api/monitors/{monitor_id}/check-now` | Bearer required | Owner only | Execute an immediate check |
| GET | `/api/monitors/{monitor_id}/checks` | Bearer required | Owner only | Check history |
| GET | `/api/monitors/{monitor_id}/analytics` | Bearer required | Owner only | Uptime/latency summary |
| GET | `/api/monitors/{monitor_id}/latency` | Bearer required | Owner only | Latency samples |
| POST | `/api/monitors/{monitor_id}/agent-key` | Bearer required | Owner only | Create/rotate the monitor agent key |
| DELETE | `/api/monitors/{monitor_id}/agent-key` | Bearer required | Owner only | Revoke the monitor agent key |
| POST | `/api/agent/ingest` | Agent key | Monitor agent | Ingest one agent telemetry sample |
| GET | `/api/monitors/{monitor_id}/agent/metrics` | Bearer required | Owner only | Agent telemetry history |
| GET | `/api/monitors/{monitor_id}/agent/latest` | Bearer required | Owner only | Latest agent telemetry sample and status |
| GET | `/api/monitors/{monitor_id}/daily-analytics` | Bearer required | Owner only | Daily uptime aggregates |
| GET | `/api/monitors/{monitor_id}/sla` | Bearer required | Owner only | Monthly SLA/SRE summary |
| GET | `/api/monitors/{monitor_id}/prediction` | Bearer required | Owner only | Trend prediction for one metric |
| GET | `/api/monitors/{monitor_id}/security-history` | Bearer required | Owner only | Historical TLS/header audit from stored checks |
| GET | `/api/monitors/{monitor_id}/baselines` | Bearer required | Owner only | Per-metric baselines vs latest observed |
| GET | `/api/monitors/{monitor_id}/anomalies` | Bearer required | Owner only | Anomaly timeline (computed on demand) |
| GET | `/api/monitors/{monitor_id}/anomalies/active` | Bearer required | Owner only | Currently active anomalies |
| GET | `/api/monitors/{monitor_id}/anomalies/{anomaly_id}` | Bearer required | Owner only | Single anomaly detail |
| GET | `/api/monitors/{monitor_id}/correlations` | Bearer required | Owner only | Potential same-monitor correlations (not root causes) |
| GET | `/api/remediation-catalog` | None | Public | Remediation action catalog and adapter availability |
| GET | `/api/monitors/{monitor_id}/remediation-policy` | Bearer required | Owner only | Get remediation policy |
| PUT | `/api/monitors/{monitor_id}/remediation-policy` | Bearer required | Owner only | Create/update remediation policy (version-checked) |
| DELETE | `/api/monitors/{monitor_id}/remediation-policy` | Bearer required | Owner only | Delete remediation policy |
| POST | `/api/monitors/{monitor_id}/remediation-policy/disable` | Bearer required | Owner only | Immediately disable remediation policy |
| POST | `/api/monitors/{monitor_id}/remediation-executions/evaluate` | Bearer required | Owner only | Evaluate the policy trigger now |
| GET | `/api/monitors/{monitor_id}/remediation-executions` | Bearer required | Owner only | Remediation execution history |
| GET | `/api/remediation-executions/{execution_id}` | Bearer required | Owner only | Single remediation execution |
| POST | `/api/remediation-executions/{execution_id}/approve` | Bearer required | Owner only | Approve a pending execution (policy-version bound) |
| POST | `/api/remediation-executions/{execution_id}/reject` | Bearer required | Owner only | Reject/cancel a pending execution |
| GET | `/api/incidents` | Bearer required | Caller's incidents only | Incident list |
| GET | `/api/incidents/{incident_id}` | Bearer required | Owner only | Incident detail |
| GET | `/api/incidents/{incident_id}/intelligence` | Bearer required | Owner only | Statistical anomaly context for one incident |
| GET | `/api/notifications` | Bearer required | Caller's notifications only | Notification history |
| GET | `/status/{username}` | None | Public visibility rules | Public status page |
| GET | `/docs` | None | Public | Swagger UI |
| GET | `/docs/oauth2-redirect` | None | Public | Swagger OAuth helper |
| GET | `/openapi.json` | None | Public | OpenAPI schema |
| GET | `/redoc` | None | Public | ReDoc UI |

**Routes requiring frontend authentication:** 48 operations — all API operations except the 8 public ones (`/health`, `/readyz`, register, login, OTP send/verify, public status, remediation catalog) and agent-key-authenticated ingestion.

## 3. Authentication and session contract

### Register

`POST /api/auth/register`

Request (`RegisterRequest`, unknown fields rejected):

```json
{"username": "alice", "email": "alice@example.com", "password": "minimum-8-characters"}
```

- `username`: 3–50 characters, `^[A-Za-z0-9_]+$`.
- `email`: valid email; normalized with `strip().lower()` before storage.
- `password`: minimum 8 characters, write-only.

Success `201` (`UserResponse`):

```json
{
  "id": "66a1b2c3d4e5f6a7b8c9d0e1",
  "username": "alice",
  "email": "alice@example.com",
  "role": "user",
  "status_page_public": false
}
```

Errors: `409 username_or_email_taken`, `422 validation_failed`, `503 database_unavailable`.

### Login

`POST /api/auth/login`

```json
{"identifier": "alice", "password": "minimum-8-characters"}
```

`identifier` accepts username or email; email is normalized. Success `200` (`TokenResponse`):

```json
{"access_token": "<jwt>", "token_type": "Bearer", "expires_in": 900}
```

Errors: `401 invalid_credentials`, `422 validation_failed`, `503 database_unavailable`.

### Authenticated requests

Send `Authorization: Bearer <access_token>` on every protected request.

### Current user

`GET /api/me` returns the `UserResponse` shape above.

### Logout

`POST /api/auth/logout` with the Bearer token returns `204 No Content`. Revocation is in-memory and process-local in the MVP; it is lost on restart.

### Authentication failures

- Missing, malformed, invalid, or revoked token: `401 {"error":{"code":"invalid_token","message":"Access token is missing or invalid."}}`
- Expired token: `401` with code `token_expired`.
- Insufficient role: `403` with code `forbidden` (no admin endpoints are currently implemented).
- Token lifetime defaults to 15 minutes (`ACCESS_TOKEN_EXPIRE_MINUTES`).

Frontend handling: clear stored session state and redirect to login on `401`; show a permission error on `403`; do not treat `404` as proof that a foreign resource exists.

## 4. Monitor contracts

### Monitor response (`MonitorResponse`)

Used by create, get, list, update, pause, and resume:

```json
{
  "id": "66a1b2c3d4e5f6a7b8c9d1234",
  "name": "Primary API",
  "url": "https://api.example.com/health",
  "alert_email": "owner@example.com",
  "interval_minutes": 5,
  "timeout_seconds": 5,
  "success_status_codes": [200, 201],
  "failure_status_codes": [500, 502, 503, 504],
  "consecutive_failure_threshold": 3,
  "status": "UP",
  "telegram_configured": false,
  "webhook_configured": false,
  "created_at": "2026-01-01T00:00:00Z",
  "updated_at": "2026-01-01T00:00:00Z"
}
```

- `status`: `UP`, `DOWN`, or `PAUSED`.
- Secrets and webhook URLs are never returned; only `telegram_configured` and `webhook_configured` booleans are exposed.
- `status_visible` is not an accepted create/update field and is not returned.

### Create monitor

`POST /api/monitors`

```json
{
  "name": "Primary API",
  "url": "https://api.example.com/health",
  "alert_email": "owner@example.com",
  "interval_minutes": 5,
  "timeout_seconds": 5,
  "success_status_codes": [200, 201],
  "failure_status_codes": [500, 502, 503, 504],
  "consecutive_failure_threshold": 3,
  "telegram": {"bot_token": "<secret>", "chat_id": "123"},
  "webhook_url": "https://hooks.example.com/path"
}
```

- Required: `name`, `url`, `alert_email`.
- Defaults: `interval_minutes=5`, `timeout_seconds=5`, success codes `200..299`, failure codes `[500,502,503,504]`, threshold `3`.
- `interval_minutes` must be `1`, `5`, or `15`; timeout `1..30`; threshold `1..10`; status-code lists must contain unique values `100..599`.
- `telegram` and `webhook_url` are optional. Their destinations are SSRF-validated and secrets encrypted at rest.
- Success `201` with `MonitorResponse`.
- Errors: `401`, `422`, `503 database_unavailable`, `503 scheduler_unavailable` (the monitor may already be saved; scheduling sync failed).

### List monitors

`GET /api/monitors?status=UP|DOWN|PAUSED&q=<text>`

- Both filters optional. `q` searches name/URL case-insensitively.
- Returns a JSON array of `MonitorResponse`, caller-scoped.
- No pagination is implemented; the contract is unpaginated.

### Get monitor

`GET /api/monitors/{monitor_id}` → `MonitorResponse`; foreign, missing, or malformed IDs are `404 not_found`.

### Update monitor

`PUT /api/monitors/{monitor_id}`

Accepts any of: `name`, `url`, `alert_email`, `interval_minutes`, `timeout_seconds`, `success_status_codes`, `failure_status_codes`, `consecutive_failure_threshold`, `telegram`, `webhook_url`.

- Omitted ordinary field: unchanged.
- Explicit `null` for ordinary fields: `422 validation_failed`.
- `telegram: null` clears monitor Telegram configuration.
- `webhook_url: null` clears monitor webhook configuration.
- Within `telegram`, omitted `bot_token` keeps it, a string replaces it, and `null` clears it. `chat_id` follows the same omitted/null behavior.
- Empty-string secrets are rejected.
- Success `200` with `MonitorResponse`; errors `401`, `404`, `422`, `503`.

### Pause / resume

- `POST /api/monitors/{monitor_id}/pause` → `200 MonitorResponse` with `status="PAUSED"`; already paused → `409 conflict`.
- `POST /api/monitors/{monitor_id}/resume` → `200 MonitorResponse` with `status="UP"`; not paused → `409 conflict`.
- Both are owner-scoped (`404` for foreign/missing) and can return `503 scheduler_unavailable`.

### Check now

`POST /api/monitors/{monitor_id}/check-now`

Success `200` (`MonitorCheckResponse`):

```json
{
  "checked_at": "2026-01-01T00:10:00Z",
  "status_code": 200,
  "latency_ms": 132.5,
  "is_failure": false,
  "error_code": "none"
}
```

- `status_code`, `latency_ms`, and `error_code` may be `null`/string depending on the check.
- Paused monitor: `409 conflict`.
- Missing/foreign monitor: `404 not_found`.
- Overlapping check: `409 conflict`.
- The endpoint delegates to the approved check/persistence service; it does not duplicate HTTP logic.

### Delete monitor

`DELETE /api/monitors/{monitor_id}` → `204 No Content`.

Cascades to ping logs, incidents, and those incidents' notifications. External messages already delivered are not retractable. Owner-scoped; `404` if missing/foreign. Existing non-transactional cascade semantics mean partial failure can return `503 database_unavailable`.

## 5. Check history, analytics, and latency

### Check history

`GET /api/monitors/{monitor_id}/checks`

Query parameters:

| Name | Type | Default | Rules |
|---|---|---|---|
| `from` | ISO date-time | none | Inclusive; capped to the 30-day retention window |
| `to` | ISO date-time | none | Exclusive; must be after `from` |
| `limit` | integer | 50 | 1–100 |
| `offset` | integer | 0 | ≥ 0 |

Response (`CheckHistoryResponse`):

```json
{
  "items": [
    {
      "id": "66a1b2c3d4e5f6a7b8c9d5678",
      "monitor_id": "66a1b2c3d4e5f6a7b8c9d1234",
      "checked_at": "2026-01-01T00:05:00Z",
      "status_code": 200,
      "latency_ms": 132.5,
      "is_failure": false,
      "error_code": "none"
    }
  ],
  "limit": 50,
  "offset": 0,
  "total": 1,
  "has_more": false
}
```

Ordering: `checked_at` descending, then `_id` descending. Foreign monitor → `404`; invalid range → `422`.

### Analytics

`GET /api/monitors/{monitor_id}/analytics?window=24h|7d`

```json
{
  "monitor_id": "66a1b2c3d4e5f6a7b8c9d1234",
  "window": "24h",
  "total_checks": 3,
  "failed_checks": 1,
  "uptime_percentage": 66.66666666666666,
  "average_latency_ms": 15.0
}
```

- `window` defaults to `24h`; `7d` is supported.
- Neutral checks count as uptime (not failures).
- Metrics are `null` for an empty window.
- `average_latency_ms` is an additive implementation field.

### Latency

`GET /api/monitors/{monitor_id}/latency?window=24h|7d&limit=1000`

```json
{
  "monitor_id": "66a1b2c3d4e5f6a7b8c9d1234",
  "window": "24h",
  "samples": [
    {"checked_at": "2026-01-01T00:05:00Z", "latency_ms": 132.5}
  ]
}
```

- `limit`: default 1000, 1–5000.
- Fetches the newest `limit` samples and returns them in chronological order.
- Only finite, non-negative numeric latency values are returned.

## 6. Incidents

### List

`GET /api/incidents?status=OPEN|RESOLVED&monitor_id=<id>`

Returns a JSON array of `IncidentResponse`. The list is caller-scoped, sorted by `start_time` descending then `_id` descending, and is **not paginated** in the current contract.

### Detail

`GET /api/incidents/{incident_id}` → `IncidentResponse`; `404` for missing/foreign/malformed IDs.

```json
{
  "id": "66a1b2c3d4e5f6a7b8c9d9012",
  "monitor_id": "66a1b2c3d4e5f6a7b8c9d1234",
  "status": "OPEN",
  "start_time": "2026-01-01T00:15:00Z",
  "end_time": null,
  "downtime_seconds": null,
  "created_at": "2026-01-01T00:15:00Z",
  "resolved_at": null
}
```

`end_time`, `downtime_seconds`, `created_at`, and `resolved_at` may be `null`. Internal `notification_events` is never returned.

## 7. Notification settings and history

### Get settings

`GET /api/me/notification-settings`

```json
{
  "email_enabled": true,
  "telegram_enabled": true,
  "webhook_enabled": true,
  "system_email_configured": true,
  "smtp": {
    "configured": true,
    "host": "smtp.example.com",
    "port": 587,
    "username": "smtp-user",
    "from": "no-reply@example.com",
    "use_tls": true,
    "password_configured": true
  },
  "telegram": {"configured": true, "chat_id": "123"},
  "webhook": {"configured": true}
}
```

Channel objects are `null` when unconfigured. SMTP password, Telegram bot token, and webhook URL are never returned. `system_email_configured` is a read-only boolean indicating whether centralized system SMTP is configured; it never exposes host, username, sender, or credentials and is rejected if sent in an update.

The per-user `smtp` object above is **legacy/optional compatibility data**: its endpoints and encrypted storage are unchanged, but it is no longer used to deliver incident email. All PulseGuard email — OTP, incident-down, and incident-recovery — is sent through the centralized system SMTP sender (`SYSTEM_SMTP_HOST/PORT/USERNAME/PASSWORD/FROM`, sender identity `SYSTEM_SMTP_FROM`) over STARTTLS with mandatory certificate and hostname verification; SMTP authentication happens only after verified STARTTLS succeeds. Incident email eligibility requires only `email_enabled` plus a valid monitor `alert_email` (snapshotted immutably as the notification `recipient`); new email notifications carry `credential_source: "system"`, while older pending rows with `credential_source: "user"` remain deliverable through system SMTP with no migration. A failure before message dispatch, or a definitive SMTP refusal, is recorded as `smtp_error`; a loss of the connection after DATA dispatch without a confirmable acceptance response is recorded as `delivery_outcome_unknown` and is never blindly retried. Success requires the server's positive final acceptance response.

### Update settings

`PUT /api/me/notification-settings`

```json
{
  "email_enabled": true,
  "telegram_enabled": false,
  "smtp": {"port": 2525, "password": "<secret>"},
  "telegram": {"bot_token": "<secret>", "chat_id": "123"},
  "webhook": {"url": "https://hooks.example.com/path"}
}
```

- Omitted field: unchanged.
- `null` on a channel object: clears that channel.
- `null` on a nested secret/non-secret field: clears that field.
- Empty or whitespace-only Telegram `bot_token` / webhook `url`: keeps the existing secret (the frontend omits blank secrets).
- New Telegram bot tokens and webhook URLs are encrypted before persistence and are never returned; only safe `configured` metadata is exposed.
- Legacy plaintext Telegram/webhook secrets are lazily encrypted at first successful delivery using a conditional compare-and-set update; malformed `enc:` envelopes fail closed as unavailable credentials.
- `webhook.url` is SSRF-validated; private/loopback/non-global destinations are rejected with a generic `422`.
- Unknown fields → `422`.
- Success returns the same safe shape as GET.
- Concurrent updates use versioned optimistic concurrency and bounded retries; exhausted conflicts return `409 conflict`.

### Notification history

`GET /api/notifications?incident_id=&event=downtime|recovery&channel=email|telegram|webhook&status=pending|sent|failed&limit=50&offset=0`

Response:

```json
{
  "items": [
    {
      "id": "66a1b2c3d4e5f6a7b8c9d3456",
      "incident_id": "66a1b2c3d4e5f6a7b8c9d9012",
      "monitor_id": "66a1b2c3d4e5f6a7b8c9d1234",
      "event": "downtime",
      "channel": "email",
      "credential_source": "system",
      "recipient": "owner@example.com",
      "payload": {
        "event": "downtime",
        "incident_id": "66a1b2c3d4e5f6a7b8c9d9012",
        "monitor_id": "66a1b2c3d4e5f6a7b8c9d1234",
        "monitor_name": "Primary API",
        "url": "https://api.example.com/health",
        "status": "DOWN",
        "started_at": "2026-01-01T00:15:00Z",
        "ended_at": null,
        "downtime_seconds": null,
        "timestamp": "2026-01-01T00:15:00Z"
      },
      "status": "sent",
      "sent_at": "2026-01-01T00:15:01Z",
      "error": null,
      "created_at": "2026-01-01T00:15:00Z"
    }
  ],
  "limit": 50,
  "offset": 0,
  "total": 1,
  "has_more": false
}
```

Webhook `recipient` is `"[redacted]"`. Claim/lease fields are never returned. Invalid enum/ObjectId/pagination values → `422`.

## 8. Dashboard

`GET /api/me/dashboard`

```json
{
  "total_monitors": 3,
  "operational_monitors": 1,
  "down_monitors": 1,
  "paused_monitors": 1,
  "average_response_latency_ms": 20.0,
  "overall_uptime_percentage": 66.66666666666666,
  "recent_incidents": [
    {
      "id": "66a1b2c3d4e5f6a7b8c9d9012",
      "monitor_id": "66a1b2c3d4e5f6a7b8c9d1234",
      "status": "OPEN",
      "start_time": "2026-01-01T00:15:00Z",
      "end_time": null,
      "downtime_seconds": null,
      "created_at": "2026-01-01T00:15:00Z",
      "resolved_at": null
    }
  ],
  "monitors": [
    {
      "id": "66a1b2c3d4e5f6a7b8c9d1234",
      "name": "Primary API",
      "url": "https://api.example.com/health",
      "status": "UP",
      "last_checked_at": "2026-01-01T00:10:00Z",
      "last_status_code": 200,
      "last_latency_ms": 132.5
    }
  ],
  "latency_chart": [
    {
      "bucket": "2026-01-01T00:00:00Z",
      "avg_latency_ms": null,
      "min_latency_ms": null,
      "max_latency_ms": null,
      "p95_latency_ms": null
    }
  ]
}
```

- Exactly 24 hourly UTC buckets are returned.
- Metrics are `null` when no qualifying data exists; never zero as a substitute.
- `recent_incidents` is limited to 10.

## 9. Public status

`GET /status/{username}?window=24h|7d`

```json
{
  "username": "alice",
  "window": "24h",
  "monitors": [
    {
      "id": "66a1b2c3d4e5f6a7b8c9d1234",
      "name": "Primary API",
      "url": "https://api.example.com/health",
      "status": "UP",
      "uptime_percentage": 50.0,
      "active_incidents": [
        {"id": "66a1b2c3d4e5f6a7b8c9d9012", "start_time": "2026-01-01T00:15:00Z"}
      ],
      "latest_recovery": {
        "incident_id": "66a1b2c3d4e5f6a7b8c9d9001",
        "end_time": "2026-01-01T00:10:00Z",
        "downtime_seconds": 120.0
      }
    }
  ]
}
```

- Invalid or unknown username → `404 not_found`.
- Existing user with public status disabled → `200` with `monitors: []`.
- Only monitors with `status_visible=true` are included when `status_page_public=true`.
- `uptime_percentage` is `null` with no checks in the window.
- No email, credentials, notification settings, tokens, webhook URLs, or internal markers are returned.

## 10. Error responses

| HTTP | Code | Typical cause |
|---|---|---|
| 400 | CORS middleware body | Disallowed Origin on preflight; not the API envelope |
| 401 | `invalid_token` / `token_expired` / `invalid_credentials` | Missing/invalid/expired token or bad login |
| 403 | `forbidden` | Insufficient role (no admin endpoints currently implemented) |
| 404 | `not_found` | Missing, foreign, or malformed resource ID |
| 409 | `conflict` | Already paused/not paused, overlapping check, concurrent settings update |
| 422 | `validation_failed` | Body/query/path validation failure |
| 429 | `rate_limit_exceeded` | Rate limit exceeded |
| 503 | `database_unavailable` / `scheduler_unavailable` | Dependency failure |
| 500 | `internal_error` | Handled application error in specific services; unhandled exceptions may use the framework default |

Example:

```json
{"error": {"code": "not_found", "message": "Monitor not found."}}
```

Rate-limited example (includes `Retry-After`):

```json
{"error": {"code": "rate_limit_exceeded", "message": "Too many requests."}}
```

## 11. Pagination, filtering, and sorting

| Endpoint | Pagination | Filters | Ordering |
|---|---|---|---|
| `GET /api/monitors` | None | `status`, `q` | Unspecified |
| `GET /api/monitors/{id}/checks` | `limit`, `offset` | `from`, `to` | `checked_at` desc, `_id` desc |
| `GET /api/monitors/{id}/latency` | `limit` (1–5000) | `window` | Chronological after newest-limit selection |
| `GET /api/monitors/{id}/analytics` | None | `window` | Not applicable |
| `GET /api/incidents` | None | `status`, `monitor_id` | `start_time` desc, `_id` desc |
| `GET /api/notifications` | `limit`, `offset` | `incident_id`, `event`, `channel`, `status` | `created_at` desc, `_id` desc |

Monitor-list and incident-list pagination/sorting contracts remain unresolved in the approved documentation; the implementation above is the actual behavior.

## 12. CORS, environment, and network configuration

Environment variables (Pydantic settings, case-insensitive):

| Variable | Default | Purpose |
|---|---|---|
| `CORS_ALLOW_ORIGINS` | `http://localhost:5173,http://localhost:3000` | Comma-separated explicit origin allowlist |
| `CORS_ALLOW_CREDENTIALS` | `false` | Enables credentialed CORS with explicit origins |
| `TRUSTED_PROXY_CIDRS` | empty | Comma-separated trusted proxy IP/CIDR allowlist; catch-all `0.0.0.0/0`/`::/0` rejected |
| `MONGODB_URI` | unset | MongoDB connection URI (legacy alias `MONGO_URI` accepted) |
| `MONGODB_DATABASE` | `pulseguard` | MongoDB database name (legacy alias `DB_NAME` accepted) |
| `JWT_SECRET` | unset | JWT signing secret (minimum 32 characters); required in production |
| `SECRET_ENCRYPTION_KEYS` | unset | Ordered base64 32-byte keys; required in production |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `15` | Access-token lifetime |
| `APP_ENV` | `development` | `development`, `production`, or `test` |

CORS behavior:

- Allowed methods: `GET`, `POST`, `PUT`, `PATCH`, `DELETE`, `OPTIONS`.
- Allowed headers: `Authorization`, `Content-Type`.
- Wildcard `*` origins are rejected at startup.
- Credentials are only sent when `CORS_ALLOW_CREDENTIALS=true` and the origin is explicitly allowed.
- Preflight `OPTIONS` is handled by CORS and is not rate-limited.
- CORS wraps the rate limiter, so an allowed-origin `429` response includes CORS headers and can be read by the browser.
- Local development frontend origins are the two localhost defaults above. Production must provide the deployed frontend origin explicitly; no production domain is hardcoded.

Rate limits (process-local sliding window, keyed by client IP unless a trusted proxy chain is configured):

| Scope | Limit |
|---|---|
| `/api/auth/register`, `/api/auth/login` | 10/minute |
| `/status/{username}` | 60/minute |
| `*/check-now` | 10/minute |
| Other `/api/*` | 100/minute |

`X-Forwarded-For` is used only when the immediate peer is inside `TRUSTED_PROXY_CIDRS`; the chain is walked right-to-left and malformed chains fall back to the peer address. Catch-all trust (`0.0.0.0/0` or `::/0`) is rejected at startup because it would make every direct peer trusted.

## 13. Frontend integration notes

- Treat `null` latency/uptime/downtime values as unknown, not zero.
- A monitor can be `DOWN` without an open incident when the consecutive-failure threshold has not been reached.
- `telegram_configured`/`webhook_configured` mean the stored secret is present and decryptable; they do not return the secret.
- Secret form fields must start blank; send a new value to replace, omit to keep, or send `null` to clear. Never render stored secrets.
- Disabling a channel affects future incident notifications only; existing pending notifications are not cancelled.
- The public status page is fully server-filtered; do not add client-side filtering as the privacy mechanism.
- On `401`, clear session state and return to login. On `403`, show an authorization error. On `404`, show the same UI for missing and unowned resources.
- Notification history is list-only; no detail endpoint exists.
- Admin dashboard screens have no implemented admin API endpoints yet.

## 14. OpenAPI verification

The application exposes `/openapi.json`; the schema can be generated without external services:

```bash
python -c "from backend.main import app; import json; print(json.dumps(app.openapi(), indent=2))"
```

Verified discrepancies between the generated OpenAPI schema and actual behavior:

1. **No security scheme is declared.** OpenAPI shows `security: null` for protected operations because authentication is a custom `Request` dependency, not an HTTP bearer security scheme. Actual routes require Bearer tokens for 19 operations.
2. **Error responses are under-described.** OpenAPI lists mostly `200`/`201`/`204` and automatic `422`, but omitting `401`, `403`, `404`, `409`, `429`, `503`, and `500` envelopes that the implementation can return.
3. **The automatic 422 schema is wrong for this API.** OpenAPI references `HTTPValidationError` with `{"detail": [...]}`; the application's handler returns `{"error": {"code": "validation_failed", "message": "Request validation failed."}}`.
4. **`MonitorUpdateRequest` shows nullable ordinary fields.** The handler rejects explicit `null` for ordinary fields with `422`; only `telegram` and `webhook_url` implement clear-on-null.
- **Chat ID constraints are not represented.** OpenAPI shows integer/string, while runtime validation enforces signed 64-bit integers or 1–64 character Telegram identifiers.
- **Secret write-only fields and redaction are represented only partially.** OpenAPI marks secret inputs write-only, but safe response indicators and never-returned webhook URLs are contract behavior beyond the schema.

## 15. Known limitations and unsupported operations

- No admin API endpoints are implemented despite documented admin dashboard screens.
- Monitor and incident list pagination/default sorting remain unresolved.
- `status_visible` and `status_page_public` are updated via the Prompt 1 contracts in section 16 (previously unsupported).
- No notification-detail endpoint or provider test endpoint exists.
- No notification-history UI screen is specified.
- Webhook signatures are not implemented.
- Rate limiting and overlap protection are process-local only; no distributed guarantees are made.
- Scheduler synchronization failures can return `503` after the database mutation has committed.
- No real MongoDB or external-provider integration tests exist in the suite.
- `is_up` is not a backend field; use monitor `status` and check `is_failure`.

## 16. Prompt 1 Foundation Contracts (Implemented)

All endpoints below are implemented. Planned Prompt 2–5 capabilities
(shared client, assertions, auto-healing, Slack/Discord, sandbox,
PDF) are **not** implemented and must not be called by clients yet.

### Monitor response fields

`MonitorResponse` now also returns nullable `last_checked_at`
(datetime), `last_status_code` (integer), and `last_latency_ms`
(number), consistently on create/list/get/update responses. They are
`null` until a monitor's first applied check.

### Public-status visibility

- `PUT /api/me/status-page` (Bearer) — body
  `{"status_page_public": <bool>}` (`extra=forbid`, strict bool);
  returns the `UserResponse` shape. Owner-only by token subject.
- Monitor `status_visible` is set only by an explicit owner
  `PUT /api/monitors/{id}` containing `{"status_visible": <bool>}`;
  creation still rejects it, and unrelated updates never change it.
  A monitor is public only when both flags are true (existing rule).

### Email OTP

- `POST /api/auth/send-otp` — body `{"email": <email>}`; always
  responds `200 {"status":"accepted"}` for known and unknown emails.
  For existing accounts a hashed six-digit code is stored (5-minute
  TTL, 3 attempts, 30-second resend cooldown) and mailed via the
  dedicated system mailer. Auth rate-limit rule applies (10/min/IP).
- `POST /api/auth/verify-otp` — body
  `{"email": <email>, "code": "<6 digits>"}`; on success returns the
  login `TokenResponse` (`access_token`, `token_type`, `expires_in`)
  and consumes the code. All failures return the generic
  `401 invalid_otp`. The OTP is never returned by any endpoint.

### Agent keys and ingestion

- `POST /api/monitors/{monitor_id}/agent-key` (Bearer, owner) —
  creates or rotates the key; `201 {"monitor_id", "agent_key",
  "key_created_at"}`. The plaintext is shown only here; only its
  hash is stored and monitor read responses never include either.
- `DELETE /api/monitors/{monitor_id}/agent-key` (Bearer, owner) —
  `204`; subsequent ingestion with that key returns `401`.
- `POST /api/agent/ingest` — header `X-Agent-Key: pgagent_…`; body
  (strict) `cpu_percent`, `ram_percent`, `disk_percent` (0–100),
  `net_connections` (0–1,000,000), optional `recorded_at`.
  `201 {"status":"accepted","monitor_id":…}`. Invalid/revoked keys
  `401 invalid_agent_key`; paused monitor `409 conflict`; malformed
  payloads `422`. Dedicated rate-limit rule: 120/min/IP. The telemetry
  insert and a fenced monitor update share one MongoDB transaction, so
  concurrent monitor/account deletion or key rotation serializes with
  ingestion; a request that loses writes no telemetry.

### Internal (non-HTTP) contracts

`backend/predictor.py`, `backend/sre_metrics.py`, and
`backend/auditor.py` are pure libraries (see Architecture §20.3–20.5);
they expose no endpoints in Prompt 1.

## 17. Prompt 2 Contracts (Implemented)

### Assertion configuration (monitor create/update)

Optional, mutually exclusive fields on monitor create/update
(omitted = unchanged on update; explicit `null` clears a field;
`{"assertion_type": null}` alone clears the whole assertion):

- `assertion_type`: `"keyword"` or `"json"`.
- `expected_keyword`: string, 1–500 chars (required for `keyword`).
- `expected_json_path`: dotted path, 1–200 chars, segments are
  `[A-Za-z0-9_]+` separated by single dots, numeric segments index
  arrays (required for `json`).
- `expected_json_value`: string ≤500 chars (required for `json`;
  compared as: exact string, `"true"/"false"` for booleans,
  `"null"` for null, numeric equality for numbers).

Invalid/conflicting combinations return `422 validation_failed`.
On checks, assertion failure responds as a failed check:
monitor `DOWN`, `ping_logs.error_code="assertion_failed"`, bounded
diagnostic in the internal error message (never body content),
counted toward the consecutive-failure threshold. Monitors without
assertions behave exactly as before.

### Audit fields (additive responses)

`MonitorResponse` and `MonitorCheckResponse` now include nullable
`ssl_days_remaining` (number), `certificate_expiry` (datetime),
`security_grade` (`A+|A|B|C|D`), `hsts_present`,
`x_frame_options_present`, `csp_present` (booleans). `null` means
not captured (no final response yet, non-HTTPS for certificate
fields, or a transport that did not expose the peer certificate).
The same fields are stored per-check in `ping_logs`. Audit results
never change availability classification.

### Daily aggregates

No new endpoints in Prompt 2. `monitor_daily_stats` records are
produced by the internal aggregation service/scheduler job
(Architecture §21.1); endpoints consuming them arrive in later
prompts. Empty days have no record; `data_quality` distinguishes
`complete|partial|insufficient`.

## 18. Prompt 4 Contracts (Implemented)

All endpoints below are authenticated (`Authorization: Bearer`) and
owner-scoped (foreign/missing monitor IDs return `404 not_found`).
They are read-only: none alters monitor state, incidents, or
notification delivery.

### Daily analytics

`GET /api/monitors/{monitor_id}/daily-analytics?days=7|30|90`
(default `30`; other values `422`). Returns one item per UTC calendar
day in the window ending today, explicitly marking days with no
aggregate as `is_missing=true, data_quality="missing"` with null
metrics — missing days are never treated as 100% uptime. Observed
days expose `total_checks`, `successful_checks`, `failed_checks`,
`uptime_percentage`, `avg_latency_ms`, `min/max_latency_ms`,
`downtime_seconds`, `downtime_is_estimated`, `uptime_seconds`,
`data_quality` (`complete|partial|insufficient`), and coverage as both
`coverage_ratio` (0–1) and `coverage_percentage`. Summary fields
weight uptime by observed checks only. Note: daily aggregates are
retained ~90 days (TTL on `date`); raw `ping_logs` expire after 30
days, so older detail comes only from aggregates.

### Monthly SLA / SRE

`GET /api/monitors/{monitor_id}/sla[?year=YYYY&month=M][&apdex_target_ms=T]`
(current UTC calendar month by default; `year`/`month` must be given
together). SLA target is the documented `99.9%` default from
`sre_metrics` (no per-monitor target is configured anywhere in the
system); `apdex_target_ms` defaults to a documented `500` ms and must
be in `(0, 60000]`. Returns observed (aggregate-weighted) uptime,
error budget allowed/consumed/remaining, data completeness,
`downtime_seconds_estimate` with `downtime_basis` and
`downtime_is_estimated`, Apdex (from in-period `ping_logs`, newest
5000 sampled — unavailable for months beyond the 30-day raw-log
retention), and MTTR over incidents resolved in-period with usable
`downtime_seconds` (open incidents excluded; `count=0`,
`mean_seconds=null` when none). Empty months return
`status="insufficient_data"` with null metrics, never 100%.

### Agent telemetry history

`GET /api/monitors/{monitor_id}/agent/metrics[?from=&to=&limit=&offset=]`
— `limit` 1–500 (default 100), newest first, max range 30 days
(older `from` values are clamped to retention), `422` for
`to <= from`. Items contain only `recorded_at`, `cpu_percent`,
`ram_percent`, `disk_percent`, `net_connections` (invalid stored
values become `null`). `GET .../agent/latest` returns
`status` ∈ `ok|stale|no_data|not_configured|revoked` (stale =
newest sample older than 300 s at the documented ~30 s agent
cadence) plus `sample_age_seconds`. Neither endpoint returns agent
keys or hashes. Ingestion (`POST /api/agent/ingest`, key
create/rotate/revoke) is unchanged.

### Predictive insights

`GET /api/monitors/{monitor_id}/prediction?metric=latency_ms|cpu_percent|ram_percent|disk_percent[&threshold=]`
— last-7-days window, newest 1000 samples, minimum **10** usable
samples from `predictor.analyze_metric`. Below that the response is
`status="insufficient_data"` with `sample_count` and
`required_samples=10` and no prediction. Thresholds: latency default
documented `1000 ms`; resource default `90%` (predictor default);
request-supplied thresholds are validated (latency `(0, 600000]`,
percent `(0, 100]`, otherwise `422`). Response includes mean,
population SD, z-score, endpoint velocity, trend direction,
time-to-threshold `eta_status` (`available|unavailable` with a
reason — zero/negative velocity yields unavailable), and a
`confidence` that is a heuristic in `[0, 0.9]`, **not** a calibrated
probability. Predictions never alter monitor or incident state and
trigger no notifications or remediation.

### Historical security audit

`GET /api/monitors/{monitor_id}/security-history[?from=&to=&limit=&offset=&sort=]`
— `sort=asc` (default) chronological ascending, `sort=desc` newest
first; the database sorts by `(checked_at, _id)` in the requested
direction before `skip`/`limit`, so `sort=desc&limit=500` bounds the
newest 500 matching checks. `limit` 1–500, capped to the 30-day
`ping_logs` retention. Per check: certificate fields with
`certificate_status` ∈ `captured|not_captured|not_applicable`
(non-HTTPS monitors), `security_grade`, and header statuses
`present|not_present|not_captured` for HSTS/CSP/X-Frame-Options.
Missing values mean not captured, never a security failure. The same
audit fields were added additively to `CheckHistoryItem` in
`GET /api/monitors/{monitor_id}/checks`. No additional network
requests are made to populate history.

### Monitor visibility contract

`MonitorResponse` (owner-facing only) now includes `status_visible`
(bool, persisted since Prompt 1; creation still defaults it to
`false` and only an explicit owner `PUT` changes it) and
`agent_configured` (bool; never the key/hash). The public status
endpoint is unchanged: it still requires both account- and
monitor-level flags and exposes no visibility/private metadata.

### Demo login isolation (not implemented)

No demo-login endpoint exists. Per decision D1, demo authentication
requires a separate isolated process/database with production
disabled; the current single-process architecture (shared
`APP_ENV`, MongoDB database, JWT secret, and scheduler) cannot
verifiably provide that isolation, so no token bypass, hardcoded
credential, or demo endpoint was added. `Settings.demo_login_enabled`
(default `false`) records intent for a future isolated deployment
and is **rejected at configuration time when `APP_ENV=production`**
(mirroring the OTP console-fallback guard). A future demo deployment
must provide: a separate process and `MONGODB_DATABASE`, independent
`JWT_SECRET`/encryption keys, demo-only seeded data, production
rejecting demo-issued tokens (distinct secret/issuer), and its own
CORS/scheduler/notification configuration with mail/webhook egress
disabled or sandboxed.

## 19. Prompt 5 AIOps Contracts (Implemented)

All endpoints below are authenticated, owner-scoped, read-only, and
bounded (max 30-day range, max 1000-sample series). Intelligence is
computed **on demand** from stored `ping_logs` / `agent_metrics` by
pure modules (`baseline_engine`, `anomaly_detector`,
`correlation_engine`); no anomaly collection is persisted (see
"Persistence decision" below). A statistical anomaly, a predictive
estimate, an operational incident, and a confirmed root cause are
four distinct concepts and are never presented as interchangeable:
anomalies never create/modify incidents or notifications.

### Baselines

`GET /api/monitors/{id}/baselines?window=24h|7d[&metric=]`
Winsorized mean/SD (values beyond median ± 5·1.4826·MAD clipped and
counted), median, MAD, min/max, p50, p90 (≥10 samples), p95 (≥20
samples), coverage vs expected samples, baseline age, and `status` ∈
`insufficient_data` (<10 samples) | `learning` (10–29) | `ready`
(≥30, coverage ≥50%, CV ≤2) | `degraded` (coverage <50% or CV >2 —
not trustworthy). Metrics: `latency_ms`, derived hourly
`failure_rate` (buckets need ≥5 checks), and agent
`cpu/ram/disk_percent`, `net_connections` when an agent is
configured. No seasonal/weekly learning is claimed. Each baseline
also returns `latest_value`/`latest_at` from stored data.

### Anomalies

`GET /api/monitors/{id}/anomalies[?metric=&severity=&status=&from=&to=&limit=&offset=]`,
`.../anomalies/active`, and `.../anomalies/{anomaly_id}`.
Detection: rolling median/MAD robust z-score (classic z reported;
zero-variance fallback scale = 5% of max(1,|median|)), upward only,
candidate z ≥ 3 against a ≥10-sample preceding window (max 200).
Severity: INFO (z≥3 single) → LOW (z≥4 or 2 consecutive) → MEDIUM
(z≥3×3 consecutive or z≥6) → HIGH (z≥6×2 or z≥8) → CRITICAL (z≥8×3,
z≥12, or sudden spike z≥10). Kinds: `spike|sustained|gradual|deviation`.
Events group candidates whose gaps stay ≤30 min with <2 in-band
observations intervening (anomaly-level deduplication, separate from
notification idempotency); 2 consecutive in-band observations mark
`RECOVERED` with `recovered_at`; severity escalation updates the
event instead of being hidden. IDs are deterministic hashes of
(monitor, metric, category, first-seen), so recomputation is
idempotent and no duplicate active event exists per fingerprint.
`evidence_quality` (`moderate|high`) reflects baseline size only —
never a probability. Stale agent telemetry is not special-cased as
zero anywhere; absent agent data simply yields no agent series/anomalies.

### Correlations

`GET /api/monitors/{id}/correlations[?window_minutes=1..120]`
Rules (same monitor, overlapping/within-window events only):
latency+CPU, latency+failure-rate, latency+memory, memory+CPU,
disk+failure-rate, network+latency. Wording is always "potential
correlation detected". Score =
`min(0.9, 0.35 + 0.10·mean(severity weights) + 0.10 if sustained)` —
evidence strength, not a probability. Cross-monitor correlation is
explicitly unsupported (no relationship metadata exists).

### Incident intelligence

`GET /api/incidents/{incident_id}/intelligence` — owner-scoped
read-only summary: anomalies overlapping the incident window
(24 h look-back, retention-capped), highest severity, correlations
among them, recovery evidence, timeline, and data quality. It never
mutates the incident and its absence/presence does not affect the
incident lifecycle, thresholds, or notifications.

### Persistence decision, retention, performance

No new collection/index/migration: raw logs/agent metrics already
have (monitor_id, timestamp) indexes and 30-day TTLs, which bound
every query above; storing derived events would duplicate TTL'd
data and add concurrency risk without adding truth. Lifecycle uses
only `ACTIVE|RECOVERED` (no ACKNOWLEDGED write API is offered).
Measured locally (1000-sample series, this machine): full detector
scan ≈0.57 s, single baseline ≈0.003 s. Known false-positive limits:
flat/repeating synthetic-like series can flag small absolute changes
once variance is near zero (mitigated by the 5%-of-median scale
floor); hourly failure-rate buckets are coarse for 15-minute
monitors; gradual drift is detected only once it crosses z ≥ 3
against the rolling window.

## 20. Prompt 6 Remediation Contracts (Implemented — Control Plane Only)

**Adapter availability: none.** This deployment has no trusted
remediation integration, so every catalogued action reports
`adapter_status="not_configured"`. Dry-run executions simulate and
are labelled dry-run end-to-end (never "successful remediation");
real-mode attempts terminate as `FAILED/adapter_not_configured`.
`GET /api/remediation-catalog` returns the catalog:
`restart_service` (HIGH, approval always), `purge_cache` (MEDIUM),
`rotate_tls_certificate` (HIGH, approval always) — each with risk,
verification method (≥2 successful post-execution checks), and
timeout. No arbitrary commands/scripts are accepted anywhere;
future adapters must implement `RemediationAdapter.execute(envelope)`
and accept only these catalogued envelopes.

### Policies (`remediation_policies`, unique `(user_id, monitor_id)`)

`GET|PUT|DELETE /api/monitors/{id}/remediation-policy` and
`POST .../remediation-policy/disable` (immediate owner kill).
Absent policy reads as `enabled=false, dry_run=true, version=0`
(disabled by default). Strict `extra=forbid` validation: actions
must be catalogued/unique; severity `INFO..CRITICAL`; consecutive
failures 1–10; attempts 1–10 per 15–1440 min window; cooldown
60–86400 s; timeout 5–300 s; approval timeout 15–1440 min; optional
UTC maintenance window `HH:MM`. Real mode requires
`confirm_real_execution=true`. `expected_version` gives optimistic
concurrency (stale → 409); every save increments `version`.
Responses include circuit state and `global_kill_switch_active`.
Policy changes/approvals share a dedicated 20/min rate-limit rule
(`remediation` paths).

### Executions, approval, verification

`GET /api/monitors/{id}/remediation-executions`,
`GET /api/remediation-executions/{id}`,
`POST .../approve`, `POST .../reject`,
`POST /api/monitors/{id}/remediation-executions/evaluate`
(owner-triggered evaluation; a 1-minute scheduler job also evaluates
enabled policies from open incidents + anomaly evidence — prediction
alone never triggers). States: `PENDING → RUNNING →
VERIFICATION_PENDING → VERIFIED`, plus `AWAITING_APPROVAL →
APPROVED`, `SUCCEEDED` (dry-run terminal), `FAILED`, `TIMED_OUT`,
`CANCELLED`. `execution_result` (adapter outcome) and
`recovery_result`/`service_recovered` (monitoring evidence) are
separate fields: a succeeded adapter yields `VERIFICATION_PENDING`,
and only ≥2 subsequent successful checks produce `VERIFIED`;
insufficient evidence stays `unknown`. Approvals are bound to the
exact execution + policy version, expire after the policy approval
timeout (lazy transition to `CANCELLED/approval_expired`), and are
race-safe via conditional updates. Execution responses never expose
envelopes, signatures, lease owners, or fencing tokens.

### HMAC envelopes, cooldown, fencing

Each running execution is signed (HMAC-SHA256 over canonical JSON:
execution/nonce, monitor, owner, action, policy version, fencing
token, issued/expires with a 300 s TTL) with the dedicated
`REMEDIATION_SIGNING_KEY(S)` (≥32 chars each; first signs, all
verify — rotation = prepend new key, restart, drop old after TTL;
revocation = remove the key). The JWT secret is never reused.
Verification is constant-time and rejects expired/future/tampered
payloads; `nonce` (= execution ID) has a unique index, so replayed
envelopes cannot create a second execution. Cooldown + attempt
window are claimed by **one atomic conditional update** on the
per-monitor `remediation_cooldowns` coordinator (unique
`(monitor_id)` index; idempotency key unique index on executions) —
correct across processes sharing MongoDB; DB errors fail closed
(503, no execution). Leases are fenced: monotonic `fencing_token`,
120 s TTL, heartbeats capped at acquisition + 480 s, and every
completion is conditioned on `(token, lease_owner, RUNNING)`, so a
stale worker's write is rejected; cancellation requested before
completion wins over the completion claim.

### Circuit breaker & kill switch

3 consecutive failed executions open the circuit for 3600 s
(`circuit_open` 409 for new triggers; visible in policy reads);
success resets the counter. `REMEDIATION_KILL_SWITCH=true` blocks
all triggers/executions server-side (`remediation_disabled_globally`).
Owner disable (`.../disable`) increments the policy version and
blocks new executions immediately; in-flight executions complete or
cancel per the fencing/cancellation rules above. No TTL is placed
on policies/executions/cooldowns (audit retention); index growth is
a documented operational consideration.

## 21. Prompt 7 Docker Restart Adapter (Implemented, Disabled by Default)

`restart_service` is now backed by a real Docker Engine adapter
(`backend/docker_adapter.py`) when — and only when — the deployment
enables it. `purge_cache` and `rotate_tls_certificate` remain
`not_configured`. The catalog (`GET /api/remediation-catalog`)
reports `restart_service` as `adapter_status="configured"` only when
`DOCKER_REMEDIATION_ENABLED=true`, at least one enabled target
mapping parses, the socket path exists, and a remediation signing
key is present; otherwise `not_configured` with a safe
`unavailable_reason` (`docker_disabled|no_target_mappings|
invalid_target_mapping|socket_unavailable|signing_not_configured`).
`real_execution_available` mirrors that state. Socket paths,
container IDs, and daemon details are never exposed.

Target authorization is server-side only:
`DOCKER_REMEDIATION_TARGETS` is a strict JSON array of
`{monitor_id (24-hex), container_id (full 64-hex), enabled,
expected_labels?}` supplied via protected deployment configuration —
never writable through monitor/remediation APIs and never chosen by
the frontend or an execution request. Before restarting, the adapter
inspects the exact configured container over a Unix socket
(httpx `uds` transport, bounded timeouts, no CLI/subprocess) and
requires: inspected `Id` equals the configured ID, labels
`com.pulseguard.managed=true` and
`com.pulseguard.monitor_id=<monitor>`, all configured
`expected_labels`, and `State` running. The only mutating call is
`POST /containers/{id}/restart?t=<bounded stop timeout>`. No exec,
create, delete, pull, build, volume/network, or generic proxy
operation exists.

Failure semantics: inspect-phase failures are known not-executed
failures (`docker_unavailable`, container/label/state rejections);
a restart response (204) is execution success → existing
`VERIFICATION_PENDING` lifecycle (≥2 successful checks → `VERIFIED`;
incidents are never resolved by the adapter). A timeout/connection
loss *after* the restart request was sent is
`docker_outcome_unknown` — recorded as failed with that category,
never retried blindly and never reported as success or as
not-executed. HMAC verification (including fencing token, policy
version, kill switch, and policy-enabled checks in the Prompt 6
framework) happens before any Docker access; stale/expired/replayed
envelopes and wrong monitor/owner bindings are rejected without
contacting Docker.

Deployment requirements: a Linux host (or container) where the
backend can reach the Docker daemon Unix socket, with the target
container carrying the required labels. **Socket security:** access
to `/var/run/docker.sock` is effectively host-root; mount it only in
dedicated hardened deployments, keep `DOCKER_REMEDIATION_ENABLED`
off unless intentionally deploying the adapter, and prefer a
restricted Docker API proxy / isolated remediation service exposing
only inspect+restart for the mapped containers where possible.
Enabling requires valid targets and an absolute socket path at
configuration time (fail-closed), plus the Prompt 6 signing key for
real execution. Config: `DOCKER_REMEDIATION_ENABLED=false`,
`DOCKER_SOCKET_PATH=/var/run/docker.sock`, `DOCKER_API_VERSION=v1.43`,
`DOCKER_REQUEST_TIMEOUT_SECONDS=10`,
`DOCKER_RESTART_TIMEOUT_SECONDS=10`, `DOCKER_REMEDIATION_TARGETS=[...]`
(see `backend/.env.example`).

Live evidence (2026-12-21): the adapter was exercised against a real
Docker Engine (29.10.2) from Ubuntu WSL2 via `/var/run/docker.sock`
against a disposable, correctly labelled Alpine container created
for the test: a wrong-monitor envelope was rejected before any
Docker call, the authorized restart was accepted (HTTP 204), and the
container's `StartedAt` advanced accordingly; the test container was
then removed. The pre-existing placeholder-labelled container was
not touched. A gated reproduction test lives at
`tests/test_docker_integration_live.py` (skipped unless
`PULSEGUARD_DOCKER_LIVE_TEST=1` with explicit monitor/container IDs).
Full-stack (backend + MongoDB + tunnel) live recovery verification
remains a deployment exercise; adapter-level live restart is proven.

## 22. Prompt 9 Production Hardening

- `GET /readyz` (new): readiness = MongoDB ping (2 s bound) **and**
  scheduler running; 200/503 with boolean `checks` only. `/health`
  remains liveness-only. Docker/SMTP are optional capabilities and do
  not affect readiness.
- All responses carry `X-Request-ID` (echoed if supplied ≤128 chars,
  else generated), `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, HSTS, and
  (non-docs paths) `Content-Security-Policy: default-src 'none'`.
  Access logs are structured with the request ID and never include
  query strings, bodies, or auth headers.
- Request bodies are bounded by `max_request_body_bytes`
  (default 1 MiB, config range 1 KiB–10 MiB); oversized requests get
  `413 payload_too_large` in the standard error envelope.
- Interactive docs (`/docs`, `/redoc`, `/openapi.json`) are disabled
  when `APP_ENV=production`.
- `TRUSTED_HOSTS` (config, comma-separated bare hostnames) enables
  `TrustedHostMiddleware` when set; empty keeps local-dev behaviour.
- Production startup additionally requires
  `SINGLE_INSTANCE_ATTESTED=true`: the supported topology is exactly
  one backend process (uvicorn `--workers 1`), because the scheduler
  and rate limiter are process-local. See `docs/DEPLOYMENT.md`.
- `python-dotenv` is now a pinned requirement (fresh installs load
  `backend/.env` as documented instead of silently skipping it).

Full-stack evidence (2026-12-21, Ubuntu WSL2 backend + Atlas +
Cloudflare quick tunnel + disposable labelled Alpine container):
health endpoint killed inside the container → real 502s through the
tunnel → 3 consecutive failed checks → monitor DOWN + incident
opened by the normal lifecycle → policy evaluation (blocked 409
while the kill switch was armed, then `AWAITING_APPROVAL` after
controlled disarm) → other-user approval rejected (404), owner
approval succeeded → fenced/HMAC execution → Docker accepted the
restart (container `StartedAt` advanced) → `VERIFICATION_PENDING`
→ two successful post-restart checks → `VERIFIED` with
`service_recovered=true` and the incident resolved by the normal
monitoring lifecycle. Test monitor/container/policy were then
removed via the APIs; the execution record remains as audit.

## 23. Prompt 17 Account Management Contracts

All endpoints require a Bearer token; identity comes only from the
verified JWT subject. All four sensitive POST endpoints share the
strict auth rate-limit bucket (10/min/IP, same as login/OTP). Errors
use the standard envelope. Request models reject unknown fields
(`extra="forbid"`).

### Token versioning (applies to login, OTP, password, email change)

Access tokens carry a `tv` (token version) claim. Tokens issued before
Prompt 17 decode as version 0. `GET /api/me` and every authenticated
endpoint reject a token whose `tv` differs from the user's stored
`token_version` with `401 invalid_token`. Password changes and
verified email changes increment `token_version`, invalidating **every**
outstanding session including the caller's; the client must
reauthenticate. There is no supported way to keep the current session.

### `PATCH /api/me`

Request: `{"username": "alice_2"}` — `username` is the **only** editable
field (3–50 chars, `^[A-Za-z0-9_]+$`). `email`, `role`,
`password_hash`, `token_version`, `status_page_public`, `id`, and any
other field are rejected with `422 validation_failed`; see the email
flow below for email changes and `PUT /api/me/status-page` for the
public-status flag. Success `200` returns the safe `UserResponse`
(never includes hashes/secrets). Duplicate username (including the
unique-index race) returns `409 username_taken`. Re-submitting the
current username is an idempotent `200`.

### `POST /api/me/change-password`

Request: `{"current_password": "...", "new_password": "..."}`.
`new_password` follows the registration policy (minimum 8 characters);
it must differ from the current password (`422 password_unchanged`).
Wrong current password returns `401 invalid_credentials` and changes
nothing. On success the new Argon2id hash is stored via a
compare-and-set update keyed on the previously verified hash (a
concurrent change wins; the loser gets `409
password_changed_concurrently`), `token_version` is incremented, the
presented token is revoked, and the response is
`200 {"status": "password_changed"}`. Passwords are never stored or
logged in plaintext. Profile-update endpoints cannot change passwords.

### `POST /api/me/email-change/start` and `/verify`

Email is a verified login identity: it changes **only** after a
six-digit code mailed to the new address verifies.

- `start` request: `{"new_email": "new@example.com"}` (normalized
  `strip().lower()`). Same as current email → `422 email_unchanged`.
  Owned by another account → `409 email_in_use`. Otherwise a pending
  request is stored in `email_change_requests` with only an
  HMAC-SHA256 hash of the code (keyed by the JWT secret, same primitive
  as login OTP), 5-minute expiry, 3-attempt cap, 30-second resend
  cooldown (a resend inside the cooldown silently keeps the existing
  code), and the code is mailed via the system mailer
  (console fallback in local development, otherwise system SMTP;
  `503 email_unavailable` if mail cannot be delivered — the pending
  code is deleted so an undelivered code can never verify). Success
  `200 {"status": "accepted"}` never contains the code.
- `verify` request: `{"code": "123456"}`. Attempts are incremented
  atomically before comparison; failures return the generic
  `401 invalid_code`, and the third failure deletes the pending
  request. On success the target email's ownership is re-checked
  (unique-index race → `409 email_in_use`), the email is replaced via
  a compare-and-set update on the current email, `token_version` is
  incremented (all sessions must reauthenticate with the new email),
  pending requests are cleared, the presented token is revoked, and
  the response is `200 {"status": "email_changed"}`.

### `POST /api/me/delete`

Request: `{"password": "...", "confirmation": "DELETE"}` — both are
required; any other confirmation returns `422
confirmation_mismatch`, a wrong password returns `401
invalid_credentials`, and a client-supplied `user_id` is rejected
(`422`). Identity is the JWT subject only; one user cannot delete
another account. If the caller owns a remediation execution in
`PENDING`, `AWAITING_APPROVAL`, `APPROVED`, or `RUNNING`, deletion
returns `409 remediation_active` and preserves the account untouched
(the check is repeated inside the transaction, and `with_transaction`
retries re-run it). `VERIFICATION_PENDING` does not block: the external
action already happened and only a read-only recovery check remains.
An unexpired remediation lease blocks regardless of state.

Deletion runs in a single MongoDB transaction (`run_in_transaction`):
remediation executions are **owner-tombstoned, not deleted** (`user_id` →
all-zero ObjectId tombstone, `approved_by` removed; signed envelope
payload preserved byte-for-byte, per the retention policy in
`docs/SECURITY_OPERATIONS.md` §1 — no retention period is invented
and no audit record is silently destroyed); the immutable signed
envelope can itself contain the original owner id, which is retained
for HMAC integrity pending the audit-retention decision;
notifications, incidents,
remediation policies, email-change requests, OTP codes for the user's
email, and the user's own record are deleted; `ping_logs`,
`agent_metrics`, `monitor_daily_stats`, and `remediation_cooldowns`
are deleted by the user's monitor ids; monitors are deleted last
before the user record, which revokes agent keys (key hashes live on
the monitor documents) and stops future telemetry/scheduling. Every
query is owner-scoped (`user_id` from the token or monitor ids owned
by the user); no unscoped collection-wide delete is used. After
commit the presented token is revoked and scheduler jobs are
reconciled best-effort (a stale job for a deleted monitor no-ops;
reconcile also runs at startup). Idempotent post-commit cleanup also
re-queries the deleted owner's monitors, deletes any late-created
monitor, and removes its monitor-scoped artifacts. The transaction writes
`account_deleted_at` to retained executions; `acquire_lease` requires
that field to be absent, so a racing worker cannot obtain a new lease
after the deletion check. The final user delete is a compare-and-set on
the verified password hash and token version: a concurrent password or
verified-email change aborts with `409 account_changed` and rolls the
whole transaction back. Success is `204 No Content`. A repeat
request with the same token returns `401` because the user no longer
exists. The username/email become available for a fresh registration,
which creates a brand-new account id; the deleted account's tokens and
agent keys remain invalid, and the new account has no access to the old
one (this is the explicit existing lifecycle, not identity resurrection).
Transaction failure after
retries returns `503 database_unavailable` with no partial deletion
(Atlas transaction rollback).
