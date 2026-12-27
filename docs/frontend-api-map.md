# PulseGuard Frontend API Map

- **Status:** Implementation-verified against the registered backend routes
- **Sources:** `docs/SCREEN_SPECIFICATIONS.md` and `docs/API_CONTRACT.md`
- **Rule:** No backend capability is invented here. Missing capabilities are called out explicitly.

## Screen-to-endpoint summary

| Screen | Backend endpoints | Access |
|---|---|---|
| Login | `POST /api/auth/login` | Public |
| Registration | `POST /api/auth/register` | Public |
| Dashboard | `GET /api/me/dashboard`; monitor action endpoints | Bearer |
| Monitor list | `GET /api/monitors`; pause/resume/check-now/delete | Bearer |
| Create monitor | `POST /api/monitors` | Bearer |
| Edit monitor | `GET/PUT/DELETE /api/monitors/{id}`; pause/resume | Bearer, owner |
| Monitor details and check history | `GET /api/monitors/{id}`; analytics; latency; checks; incidents filtered by monitor; check-now/pause/resume | Bearer, owner |
| Incident list | `GET /api/incidents`; `GET /api/monitors` for names | Bearer |
| Incident details | `GET /api/incidents/{id}`; `GET /api/monitors/{id}` | Bearer, owner |
| Notification settings | `GET/PUT /api/me/notification-settings`; `GET /api/notifications` for read-only history | Bearer |
| User settings | `GET /api/me`; `POST /api/auth/logout` | Bearer |
| Public status page | `GET /status/{username}?window=24h|7d` | Public |
| Admin dashboard | **None implemented** | Blocked |

## 1. Login

- **Required calls:** `POST /api/auth/login` with `{identifier, password}`.
- **Loading:** spinner and "Signing in…"; disable inputs/submission.
- **Empty:** blank form.
- **Errors:** `401 invalid_credentials` generic message; `422` field errors; `429` with `Retry-After`; network error retry.
- **Actions:** submit credentials (`POST`); show/hide password (client only); navigate to registration.
- **Success:** store the returned access token according to the approved session mechanism and navigate to Dashboard.
- **Missing fields:** none; `TokenResponse` provides `access_token`, `token_type`, `expires_in`.

## 2. Registration

- **Required calls:** `POST /api/auth/register`.
- **Loading:** spinning submit button; prevent duplicate submission.
- **Empty:** blank form.
- **Errors:** `422` field errors; `409 username_or_email_taken`; `429`; network retry.
- **Actions:** submit (`POST`); navigate to Login.
- **Success:** show success and return to Login; no automatic login is documented.
- **Missing fields:** none in the documented registration contract (no password confirmation field).

## 3. Dashboard

- **Required calls:** `GET /api/me/dashboard`; row actions use monitor endpoints.
- **Loading:** KPI, chart, and table skeletons.
- **Empty:** no monitors → "Create your first monitor"; no incidents → empty recent-incidents state.
- **Errors:** page-level retry; `401` → login; `503` → retryable service error.
- **Actions:** open monitor details (`GET`); check now (`POST /api/monitors/{id}/check-now`); open incident; create monitor.
- **Missing fields:** none from the documented dashboard contract. `latency_chart` always provides 24 buckets with nullable metrics.

## 4. Monitor list

- **Required calls:** `GET /api/monitors?status=&q=`.
- **Row actions:** `POST /{id}/check-now`, `POST /{id}/pause`, `POST /{id}/resume`, `DELETE /{id}`.
- **Loading:** table/card skeletons; disabled toolbar actions.
- **Empty:** no monitors vs. no filter results are distinct.
- **Errors:** page-level retry; `401`; `503`; action errors (`409` state conflict, `404` missing/foreign, `503 scheduler_unavailable`).
- **Missing fields:** server pagination is not implemented; the endpoint returns the full caller-scoped list.

## 5. Create monitor

- **Required calls:** `POST /api/monitors`.
- **Loading:** submit spinner; lock actions.
- **Empty:** initial form with defaults (`interval_minutes=5`, `timeout_seconds=5`, threshold `3`).
- **Errors:** `422` field errors, including URL/SSRF and webhook validation; `503`; network retry.
- **Actions:** submit (`POST`); optional Telegram/webhook configuration; cancel.
- **Missing fields:** no `status_visible` input exists in the approved API; do not submit it.

## 6. Edit monitor

- **Required calls:** `GET /api/monitors/{id}`; `PUT /api/monitors/{id}`; optional `DELETE`, pause/resume.
- **Loading:** form skeleton until the owned monitor loads.
- **Errors:** `404` for missing/foreign; `422`; `409` for pause/resume; `503` for scheduler sync; network retry.
- **Actions:** save partial update (`PUT`); pause (`POST /pause`); resume (`POST /resume`); delete (`DELETE`); cancel.
- **Missing fields:** `status_visible` is not an accepted field. Existing Telegram/webhook values are not returned; only configured booleans are available.

## 7. Monitor details and check history

- **Required calls:**
  - `GET /api/monitors/{id}`
  - `GET /api/monitors/{id}/analytics?window=24h|7d`
  - `GET /api/monitors/{id}/latency?window=24h|7d&limit=...`
  - `GET /api/monitors/{id}/checks?limit=&offset=&from=&to=`
  - `GET /api/incidents?monitor_id={id}`
  - `POST /api/monitors/{id}/check-now`, `/pause`, `/resume`
- **Loading:** summary, chart, and table skeletons.
- **Empty:** not-checked-yet, empty check history, empty filtered history.
- **Errors:** section/page retry; `401`; `404`; `409` on check-now while paused/overlapping; `503`.
- **Missing fields:** no `is_up` field exists; use `status` and `is_failure`. Check-history and latency contracts are implemented; incident-list pagination is not.

## 8. Incident list

- **Required calls:** `GET /api/incidents?status=&monitor_id=`; `GET /api/monitors` for names/filter options.
- **Loading:** table/card skeletons.
- **Empty:** no incidents vs. no filter results.
- **Errors:** page retry; `401`; `422` for invalid filters.
- **Actions:** filter (`GET` query); open incident details.
- **Missing fields:** no pagination or default-sort contract is approved; the endpoint returns the full caller-scoped list sorted by `start_time` descending.

## 9. Incident details

- **Required calls:** `GET /api/incidents/{id}`; `GET /api/monitors/{monitor_id}` for monitor context.
- **Loading:** detail skeleton.
- **Empty:** not applicable; open incident shows `end_time=null`, `downtime_seconds=null`.
- **Errors:** `404` for missing/foreign; `401`; retry.
- **Actions:** return to list; open related monitor.
- **Missing fields:** notification delivery history is available only through the list-only `GET /api/notifications?incident_id=` API; no incident-detail delivery panel or detail endpoint is specified in the MVP.

## 10. Notification settings

- **Required calls:** `GET /api/me/notification-settings`; `PUT /api/me/notification-settings`; optionally `GET /api/notifications`.
- **Loading:** settings skeleton.
- **Empty:** unconfigured channels show `null`/`configured:false`.
- **Errors:** `422` field errors (including webhook SSRF rejection), `401`, `409` concurrent update, `503`.
- **Actions:** enable/disable channels; update SMTP/Telegram/webhook settings; save (`PUT`); cancel.
- **Secret behavior:** omitted field = keep; `null` = clear; empty string = reject; new value = replace. Existing secrets are never rendered.
- **Missing fields:** no notification-history screen is specified. Disabling a channel does not cancel already-pending notifications.

## 11. User settings

- **Required calls:** `GET /api/me`; `POST /api/auth/logout`.
- **Loading:** profile skeleton.
- **Empty:** not applicable.
- **Errors:** `401` → login; retryable network error.
- **Actions:** open notification settings; logout (`POST`, then clear session).
- **Missing fields:** `status_page_public` is read-only; no update endpoint exists. No profile-edit, password-change, or account-deletion API is documented.

## 12. Public status page

- **Required calls:** `GET /status/{username}?window=24h|7d`.
- **Loading:** status-card skeletons.
- **Empty:** `monitors: []` when the user exists but has no visible public monitors; the UI must not disclose private configuration.
- **Errors:** `404` for invalid/unknown username; retryable public error; no auth header.
- **Actions:** switch window; refresh.
- **Missing fields:** no aggregate overall-status field is provided; derive only what the returned visible monitors support. No email, credentials, or private monitor data is available.

## 13. Admin dashboard

- **Required calls:** none implemented.
- **Status:** blocked for frontend integration.
- **Missing backend capabilities:** `GET /api/admin/metrics` and `GET /api/admin/users` are documented in the Architecture but are not registered, and their exact response schemas are unapproved. The screen cannot be implemented against real APIs yet.
- **Expected UI behavior:** hide the admin navigation item unless the profile role is `admin`; if visited without a backend, show an unavailable state rather than fabricated metrics.

## Cross-cutting frontend requirements

- Attach `Authorization: Bearer <token>` to every protected call.
- Treat `null` as unknown, never zero.
- On `401`, clear session and redirect to Login; on `403`, show permission error; on `404`, do not reveal whether the resource exists for another user.
- Read `Retry-After` on `429`.
- The API is CORS-enabled only for explicitly configured origins; local defaults are `http://localhost:5173` and `http://localhost:3000`.
- Do not display secrets, webhook URLs, or encrypted envelopes; use `configured` indicators.
