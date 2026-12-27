# PulseGuard Screen Specifications

- **Status:** Phase 3 design documentation
- **Product:** PulseGuard — API Uptime & Performance Monitoring SaaS
- **Tagline:** Monitor. Detect. Alert. Recover.
- **Source of truth:** `docs/PRD.md` and `docs/ARCHITECTURE.md`
- **Scope:** Screen behavior and navigation only. This document does not implement frontend code or change approved APIs.

---

## 1. Navigation model

### 1.1 Route classification

UI routes below are presentation routes for the future frontend. Backend API paths remain authoritative in `docs/ARCHITECTURE.md` section 12.

| UI route | Screen | Access |
|---|---|---|
| `/login` | Login | Public (unauthenticated) |
| `/register` | Registration | Public (unauthenticated) |
| `/dashboard` | Dashboard | Authenticated |
| `/monitors` | Monitor list | Authenticated |
| `/monitors/new` | Create monitor | Authenticated |
| `/monitors/{id}/edit` | Edit monitor | Authenticated, owner only |
| `/monitors/{id}` | Monitor details and check history | Authenticated, owner only |
| `/incidents` | Incident list | Authenticated |
| `/incidents/{id}` | Incident details | Authenticated, owner only |
| `/admin` | Admin dashboard | Authenticated, admin only |
| `/settings/notifications` | Notification settings | Authenticated |
| `/settings` | User settings/profile | Authenticated |
| `/status/{username}` | Public status page | Public |

### 1.2 Authenticated application shell

Desktop layout:

- Left sidebar with PulseGuard identity and primary navigation:
  - Dashboard
  - Monitors
  - Incidents
  - Notification settings
  - User settings
- Header or sidebar footer with current username, role label when relevant, theme toggle, and Logout.
- Main content area with one page heading, primary action where applicable, and consistent content width.

Mobile layout:

- Compact top bar with PulseGuard identity, theme toggle, and a hamburger button that opens the primary navigation in a menu panel. This is the single MVP mobile-navigation pattern; no bottom navigation bar is used.
- Dashboard, Monitors, Incidents, Notification settings, and User settings remain reachable through that panel. The Admin dashboard item appears only for an authenticated admin profile.
- Page-level primary actions remain visible without requiring horizontal scrolling.

“Create monitor” is a contextual primary button on Dashboard and Monitor list, not a permanent primary navigation item.

### 1.3 Public shell

Public and unauthenticated pages do not show authenticated navigation, account actions, monitor-management controls, logout, or another user’s data. The public status page uses the PulseGuard identity and the shared PulseGuard visual language only.

### 1.4 Roles and guarded navigation

- Regular users see only their own data.
- An `admin` role is recognized from the authenticated profile. PRD §2.2 explicitly permits admins to access the administrative dashboard/global metrics, and Architecture §12.6 specifies the corresponding read endpoints; the MVP therefore includes the admin-only Admin dashboard screen in section 14. It is limited to those documented read operations and does not invent platform-resource management controls.
- A missing, malformed, revoked, or expired token (`401`) returns the user to Login. Refresh-token renewal is out of scope for the MVP.
- A `403` response is shown as insufficient permission for that action.
- Another user’s monitor or incident is treated as not found (`404`), consistent with data-isolation rules.

---

## 2. Login

**Access:** Public (unauthenticated)

### Purpose

Authenticate a registered user with a short-lived JWT access token.

### Layout structure

- Centered authentication card, maximum width about 400px.
- PulseGuard wordmark and the short tagline “Monitor. Detect. Alert. Recover.”
- Page heading “Sign in.”
- Login form.
- Link to Registration: “Create an account.”

### Main components

- Identifier input (username or email).
- Password input with show/hide control.
- Form-level error alert.
- Primary “Sign in” button.
- Registration link.

### Information displayed

- No private data before authentication.
- Field labels and validation guidance.
- API error copy for the approved codes: `invalid_credentials`, `validation_failed`, `invalid_token`, `token_expired`, and `rate_limit_exceeded` where applicable.

### User actions

- Submit credentials.
- Show/hide password.
- Navigate to registration.
- Retry after a network/API error.

### States

- **Loading:** Sign-in button shows a spinner and “Signing in…”; inputs and submission are disabled.
- **Empty:** Idle form with empty fields.
- **Error:** Invalid credentials use one generic message; field errors remain attached to fields; rate-limit errors advise retrying later.
- **Success:** Navigate to Dashboard. The UI design intent is to keep the access token in memory only; the concrete browser storage mechanism remains a Phase 4 security decision and is not specified by the Architecture.

### Mobile behavior

- Card spans the available width with page padding.
- Input font size and 44px primary action prevent unwanted zoom and support touch.

### API dependencies

- `POST /api/auth/login` with `{ "identifier", "password" }`.
- Success response: `{ "access_token", "token_type": "Bearer", "expires_in" }`.
- No registration, password-reset, or refresh-token behavior is documented.

---

## 3. Registration

**Access:** Public (unauthenticated)

### Purpose

Create a regular user account.

### Layout structure

- Centered authentication card, maximum width about 400px.
- PulseGuard identity and heading “Create your account.”
- Registration form.
- Link back to Login: “Sign in.”

### Main components

- Username input.
- Email input.
- Password input with show/hide control.
- Form-level and field-level error regions.
- Primary “Create account” button.
- Login link.

There is no password-confirmation field because the approved registration request contains only `username`, `email`, and `password`.

### Information displayed

- Username rule: 3–50 characters, letters/digits/underscore only.
- Password rule: minimum 8 characters.
- Email must be valid and is normalized by the backend design using `strip().lower()` before storage.

### User actions

- Enter account details.
- Submit registration.
- Navigate to Login.

### States

- **Loading:** submit button spins and duplicate submission is prevented.
- **Empty:** blank form.
- **Error:** `422` field errors are shown beside fields; `409 username_or_email_taken` is shown without exposing another account’s data; `429` advises retrying later.
- **Success:** Show a success banner and navigate to Login. The approved documents do not specify automatic login after registration, so this specification does not assume a token is issued by the registration response.

### Mobile behavior

- Single-column card and full-width fields/buttons.

### API dependencies

- `POST /api/auth/register` with `{ "username", "email", "password" }`.
- Success: `201`.
- Duplicate username/email: `409 username_or_email_taken`.

---

## 4. Dashboard

**Access:** Authenticated

### Purpose

Give the signed-in user an immediate operational overview: monitor counts by status, average latency, overall uptime, recent incidents, the monitor table, and a 24-hour latency chart.

### Layout structure

- Application shell with page heading “Dashboard” and primary “Create monitor” action.
- KPI card row.
- Secondary metric row for average response latency and overall uptime.
- 24-hour latency chart card.
- Monitor status table card.
- Recent incidents card or section.

### Main components

- Total monitors KPI.
- Operational monitors KPI (`UP` count).
- Down monitors KPI (`DOWN` count).
- Paused monitors KPI (`PAUSED` count).
- Average response latency KPI.
- Overall uptime KPI (last 24 hours).
- Latency chart with labeled time buckets and latency values.
- Monitor status table.
- Recent incidents list (latest 10 supplied by the dashboard API).
- Row actions for View details and Check now; Pause/Resume is available contextually on monitor screens.

### Information displayed

For each monitor row: name, URL, status badge, last checked time, last status code, and last latency. Null last-check/latency values display as “Not checked yet” or “—”, as applicable.

Dashboard KPIs use these conditions:

- Average latency is `null` when no qualifying recent latency exists.
- Overall uptime is `null` when there are no checks in the 24-hour window.
- Null values are never rendered as zero.

### User actions

- Create a monitor.
- Open monitor details.
- Run “Check now” for a non-paused monitor.
- Open an incident.
- Retry loading after an API/network failure.

### States

- **Loading:** KPI skeletons, chart skeleton, and table skeleton rows preserve layout.
- **All operational:** counts show zero down monitors; if incidents exist historically, recent incidents can still be shown without implying a current outage.
- **One or more down:** Down KPI and affected rows use danger styling. The UI must not claim an incident or alert exists for every DOWN monitor: a monitor can be DOWN after a failed check before the consecutive-failure threshold creates an incident.
- **No monitors:** empty state explains that no monitors exist and offers “Create your first monitor.”
- **No incidents:** recent-incidents area shows “No incidents recorded” only when the returned list is empty.
- **Error:** page-level error with Retry; partial stale data is not presented as current.
- **Success:** normal dashboard render after `200`.

### Mobile behavior

- KPI cards become two columns, then one column on narrow screens.
- Chart remains full width with reduced tick density.
- Monitor table becomes stacked cards or a labeled scrollable table; status and primary action stay visible.

### API dependencies

- Primary: `GET /api/me/dashboard`.
- Row actions use the monitor endpoints in Architecture §12.2, including `POST /api/monitors/{id}/check-now`.

---

## 5. Monitor list

**Access:** Authenticated, owner’s monitors only

### Purpose

Browse, search, filter, and manage the current user’s monitors.

### Layout structure

- Page heading “Monitors” and primary “Create monitor” action.
- Toolbar with search field, status filter, and result count where available.
- Monitor table on desktop; stacked monitor cards on mobile.

### Main components

- Search input for monitor name or URL (`q`).
- Status filter for `UP`, `DOWN`, and `PAUSED`.
- Monitor rows/cards.
- Row actions: View, Edit, Check now, Pause/Resume, and Delete (delete only through a confirmation flow).

### Information displayed

- Monitor name.
- URL.
- Status badge.
- Last checked time.
- Last HTTP status code when available.
- Last latency when available.

### User actions

- Search by `q`.
- Filter by status.
- Create a monitor.
- Open details or edit.
- Run Check now.
- Pause or resume.
- Delete after confirmation.

### States

- **Loading:** table/card skeletons and disabled toolbar actions.
- **Empty—no monitors:** “No monitors yet” with “Create monitor.”
- **Empty—no filter results:** “No monitors match these filters” with a Clear filters action.
- **Error:** page-level error and Retry; an API `500`/`503` must not be displayed as monitor downtime.
- **Success:** refreshed rows after an action; Check now updates the row only from returned/updated monitor data.

### Mobile behavior

- Search and filter stack vertically.
- Each monitor becomes a card with name, URL, status, and key metrics first; secondary actions move into an accessible menu.

### API dependencies

- `GET /api/monitors` with optional `status` and `q` query parameters.
- `POST /api/monitors/{id}/check-now`.
- `POST /api/monitors/{id}/pause`.
- `POST /api/monitors/{id}/resume`.
- `DELETE /api/monitors/{id}`.

Pagination parameters and defaults for this list are not specified in the approved Architecture and remain unresolved; the UI must not claim server pagination until that contract is finalized.

---

## 6. Create monitor

**Access:** Authenticated

### Purpose

Create a monitor for one absolute HTTP/HTTPS URL with scheduling, alerting, and status-classification configuration.

### Layout structure

- Page heading “Create monitor.”
- Form sections:
  1. Basics.
  2. Schedule.
  3. Status policy (advanced).
  4. Notifications.
  5. Visibility, subject to the unresolved API-field note below.
- Sticky or bottom action bar on mobile with Cancel and Create monitor.

### Main components and fields

Basics:

- Monitor name (required, 1–100 characters).
- URL (required, absolute HTTP/HTTPS, 1–2048 characters, no whitespace or userinfo).
- Alert email (required, valid email).

Schedule:

- Check interval as a segmented/select control with exactly `1`, `5`, or `15` minutes; default `5`.
- Timeout in seconds, integer 1–30, default `5`.

Status policy:

- Success status codes.
- Failure status codes.
- Consecutive failure threshold, integer 1–10, default `3`.

The API represents status-code policies as integer lists. The precise text-input representation is a frontend implementation detail; validation must reject values outside 100–599 and duplicates before submission.

Notifications:

- Alert email is shown in Basics because it is required for email alerts.
- Optional Telegram configuration: enabled state implied by completing the fields, bot token as a password-type secret input, and chat ID.
- Optional webhook URL, validated as an outbound server-side destination under the Architecture SSRF rules.

Visibility:

- The database design includes `status_visible`, default `false`, for public-page eligibility.
- **Unresolved:** Architecture §12.2 does not explicitly list `status_visible` as a create/update request field. The UI may show a “Share on public status page” switch only after the API contract confirms that field; until then it must not submit an invented field.

### Information displayed

- Defaults and constraints beside relevant fields.
- A note that monitor status starts as `UP` before the first check.
- A note that an incident and downtime alert are created only after the consecutive-failure threshold is reached; a single failed check can make status `DOWN` without creating an incident.

### User actions

- Complete or leave optional sections blank.
- Enable optional Telegram/webhook by providing their required values.
- Cancel without saving.
- Submit Create monitor.

### States

- **Loading:** submit button spins; all form actions lock.
- **Empty:** initial form with defaults.
- **Validation error:** field-level `422` messages mapped to fields; URL SSRF rejection is shown as a URL field error without exposing internal resolver details.
- **API/network error:** form-level alert with Retry; entered non-secret values remain available for correction.
- **Conflict:** `409` is not documented for monitor creation; any conflict response uses the standard error copy without inventing a duplicate-monitor rule.
- **Success:** navigate to the created monitor’s details or the monitor list with a success message such as “Monitor created.” The exact post-create destination is a UX presentation decision, while the API success contract is `201` with the monitor.

### Mobile behavior

- Sections stack vertically.
- Schedule options remain large touch targets.
- Advanced status-policy fields remain collapsed by default only if the summary shows the defaults are active.

### API dependencies

- `POST /api/monitors`.
- Request fields are those documented in Architecture §12.2 and PRD §4.1/4.2.
- No URL-testing/preview endpoint is documented, so the form must not offer a “test URL” action.

---

## 7. Edit monitor

**Access:** Authenticated, owner only

### Purpose

Update an existing monitor’s configuration.

### Layout structure

- Page heading “Edit monitor.”
- The same section order as Create monitor.
- A separate danger-zone card at the bottom for deletion.
- Pause/Resume state action near the monitor identity or form actions, reflecting current status.

### Main components

- Prefilled Basics, Schedule, Status policy, and Notification fields.
- Current status badge.
- Pause or Resume button.
- Delete monitor button opening a confirmation modal.
- Cancel and Save changes actions.

### Information displayed

- Existing non-secret configuration.
- Telegram/webhook configured state without revealing stored secrets.
- Current monitor status and schedule.
- Deletion consequence: associated ping logs, incident records, and notification history are deleted with the monitor.

### User actions

- Modify supported fields.
- Pause or resume.
- Save partial updates.
- Delete after confirmation.
- Cancel back to monitor details.

### States

- **Loading initial data:** form skeleton; controls disabled until the owned monitor loads.
- **Not found/unowned:** `404` page state with a link to Monitor list; the screen does not reveal whether another user owns the ID.
- **Saving:** button spinner and duplicate-save prevention.
- **Validation error:** `422` errors mapped to fields.
- **State conflict:** pause/resume `409` refreshes status and explains the current state.
- **Network/API error:** form-level retry message; unsaved non-secret input remains in the form.
- **Success:** return to monitor details with “Monitor updated.”
- **Delete success:** return to Monitor list with “Monitor deleted.”

Secret handling:

- Secret fields start blank.
- The form must not render an existing Telegram bot token or other secret value.
- An omitted secret keeps the stored value, `null` clears it, and an empty string is rejected. The UI labels the field "leave blank to keep" and provides an explicit Clear control rather than treating an empty string as destructive.

### Mobile behavior

- Form sections and danger zone stack; sticky save actions remain reachable without covering fields.

### API dependencies

- `GET /api/monitors/{id}`.
- `PUT /api/monitors/{id}` for partial updates.
- `DELETE /api/monitors/{id}`.
- `POST /api/monitors/{id}/pause`.
- `POST /api/monitors/{id}/resume`.

Visibility remains unresolved: do not submit `status_visible` unless the approved monitor API contract explicitly supports it.

---

## 8. Monitor details and check history

**Access:** Authenticated, owner only

### Purpose

Show one monitor’s configuration, current status, analytics, latency history, check history, and related incidents.

### Layout structure

- Header with monitor name, status badge, URL, and actions (Edit, Check now, Pause/Resume).
- Summary KPI/card row.
- Analytics section with window selector.
- Latency chart section.
- Check-history table section.
- Related incidents section.

Sections may be tabs on smaller screens, but the same information order and labels are retained.

### Main components

- Status badge.
- Last checked time.
- Last HTTP status code.
- Last latency, or “—” when no response has been received.
- Check interval and timeout.
- Alert email and configured/not-configured indicators for Telegram/webhook.
- Uptime percentage for the selected 24-hour or 7-day window.
- Total and failed check counts for the selected window.
- Latency chart.
- Paginated check-history table.
- Related incidents list linking to incident details.

### Information displayed

Check-history rows include:

- `id` (technical identifier may be visually de-emphasized).
- `monitor_id`.
- `checked_at`.
- `status_code` or `—`.
- `latency_ms` or `—` when no response was received.
- `is_failure` as Failed/Not failed text, not color alone.
- `error_code` in human-readable form with the raw code available in details where useful.

Analytics distinguish availability from latency:

- Uptime is based on failed versus non-failed checks.
- Neutral checks count as uptime and do not create failures.
- Missing latency is shown as a gap/null, never zero.

### User actions

- Edit monitor.
- Pause or resume.
- Run Check now (disabled with explanation while paused).
- Switch analytics/latency window between `24h` and `7d` where supported by the selected endpoint.
- Filter check history by `from`/`to`.
- Page through check history.
- Open a related incident.

### States

- **Loading:** summary, chart, and table skeletons.
- **Not checked yet:** last-check fields show “Not checked yet”; uptime/latency are null rather than zero. This can occur immediately after creation before the first check.
- **Empty check history:** “No checks recorded for this monitor yet” within the retained data period.
- **Empty filtered history:** “No checks match this time range” with a clear-filter action.
- **Paused:** status is PAUSED, scheduled-check explanation is shown, and Check now is disabled because the API returns `409` for a paused monitor.
- **Down without incident:** status may be DOWN while no open incident exists if the failure threshold has not been reached; copy must not claim an alert was sent.
- **Down with open incident:** related incidents show the open incident and its start time.
- **Recovered:** latest incident appears resolved with end time/duration; current status may be UP.
- **Error:** section-level or page-level error with Retry. A failed analytics request must not be represented as zero uptime or zero latency.
- **Success:** updated metrics/history after Check now or refresh.

### Mobile behavior

- Header actions wrap below the title.
- KPI cards stack or use two columns.
- Chart remains full width.
- Check-history table becomes stacked cards with checked time, status, latency, and failure state first.

### API dependencies

- `GET /api/monitors/{id}`.
- `GET /api/monitors/{id}/analytics?window=24h|7d`.
- `GET /api/monitors/{id}/latency?window=24h|7d`.
- `GET /api/monitors/{id}/checks` with `limit`, `offset`, `from`, and `to`.
- `GET /api/incidents?monitor_id={id}` for related incidents.
- `POST /api/monitors/{id}/check-now`, `POST /api/monitors/{id}/pause`, and `POST /api/monitors/{id}/resume`.

Check history is limited to ping logs retained for 30 days.
---

## 9. Incident list

**Access:** Authenticated, owner’s incidents only

### Purpose

Browse open and resolved incidents across the current user’s monitors.

### Layout structure

- Page heading “Incidents.”
- Filter toolbar.
- Incident table on desktop and incident cards on mobile.

### Main components

- Status filter: All, Open, Resolved.
- Monitor filter populated from the current user’s monitors.
- Incident rows/cards.
- Row action: View details.

### Information displayed

- Incident status badge (`OPEN` or `RESOLVED`).
- Monitor name when the monitor can be loaded; otherwise monitor ID as fallback technical text.
- Start time.
- End/recovery time for resolved incidents.
- Downtime duration for resolved incidents.
- “Ongoing” or elapsed presentation for open incidents, without presenting the API’s null `downtime_seconds` as zero.

### User actions

- Filter by status.
- Filter by monitor.
- Clear filters.
- Open incident details.
- Open the related monitor from details.

### States

- **Loading:** table/card skeletons.
- **No incidents:** “No incidents recorded” when the unfiltered list is empty.
- **No filter results:** “No incidents match these filters” with Clear filters.
- **Open incident:** danger status styling with start time.
- **Resolved incident:** success/neutral resolved styling with end time and duration.
- **Error:** page error with Retry.
- **Success:** filtered list rendered from API data.

Pagination and default sort order for this list are not specified in the Architecture; the UI must not claim a finalized pagination contract until it is specified.

### Mobile behavior

- Filters stack above cards.
- Status and monitor name remain first; timing details follow.

### API dependencies

- `GET /api/incidents` with optional `status` and `monitor_id`.
- `GET /api/monitors` may supply monitor names/filter options.

---

## 10. Incident details

**Access:** Authenticated, owner only

### Purpose

Show one incident’s lifecycle, timing, related monitor, and recovery outcome.

### Layout structure

- Header with “Incident details,” status badge, and link/action to the related monitor.
- Summary card for monitor, status, start time, end time, and downtime duration.
- Timeline section:
  1. Failure streak began (`start_time`).
  2. Incident created after consecutive-failure confirmation.
  3. Recovery check (`end_time`) when resolved.
- Related monitor summary.

### Main components

- Status badge (`OPEN`/`RESOLVED`).
- Monitor name and URL link to monitor details.
- Start time.
- End time or “Ongoing.”
- Downtime duration or “Ongoing” for an open incident.
- Recovery information for a resolved incident.

### Information displayed

- `start_time` is the first failed check in the failure streak, not necessarily the check at which the threshold was reached.
- `end_time` is the first non-failed check after the streak.
- `downtime_seconds` is null while unresolved and must not be rendered as `0`.
- No incident-detail copy may imply repeated downtime alerts: one downtime notification is sent per incident event per channel, and one recovery notification is sent on resolution.

### User actions

- Return to incident list.
- Open the related monitor.
- Retry after an API/network error.

There is no manual resolve, reopen, acknowledge, comment, or escalation action in the approved MVP.

### States

- **Loading:** detail skeletons.
- **Open:** danger styling, “Ongoing,” start time, and no end/duration values presented as completed.
- **Resolved/recovered:** resolved styling, end time, and duration.
- **Not found/unowned:** `404` state with a link to Incidents.
- **Error:** retryable page error.
- **Success:** incident details rendered from API data.

Notification delivery history is available through the approved list-only `GET /api/notifications` endpoint, which supports an `incident_id` filter. The MVP intentionally does not specify a delivery-history UI panel; that is a UI scope decision, not an absent API contract. This screen must not invent a delivery-log panel.

### Mobile behavior

- Summary fields stack.
- Timeline remains vertical and readable.

### API dependencies

- `GET /api/incidents/{id}`.
- `GET /api/monitors/{id}` for the related monitor summary/link context.

---

## 11. Notification settings

**Access:** Authenticated

### Purpose

Configure account-level notification delivery defaults. Per-monitor recipients and overrides remain on the monitor form.

### Layout structure

- Page heading “Notification settings.”
- Account email section.
- Telegram section.
- Webhook section.
- Note section explaining that alert email and optional Telegram/webhook destination are also configured per monitor.

### Main components

Account-level:

- Enable switches for email, Telegram, and webhook.
- SMTP host, port, username, password, sender address, and TLS switch.
- Telegram bot token (password-type) and chat ID.
- User-level webhook URL.

Monitor-level reminder:

- Alert email is required on each monitor.
- Optional monitor Telegram configuration has bot token and chat ID fields on the monitor form.
- Optional monitor webhook URL is configured on the monitor form.

### Information displayed

- Enable state for email, Telegram, and webhook.
- Configured/not-configured state for each channel without revealing secret values.
- Existing secrets are never rendered back into fields.
- Notification history is available through `GET /api/notifications`; no dedicated notification-history screen is specified in the MVP, so this screen does not render delivery history.

### User actions

- Enable/disable email, Telegram, and webhook.
- Update SMTP settings.
- Update Telegram settings.
- Update the user-level webhook URL.
- Save settings.
- Cancel/return without saving.

### States

- **Loading:** settings skeleton.
- **Empty/unconfigured:** optional sections show blank secret fields and “Not configured” helper text where determinable from the API response.
- **Validation error:** `422` messages map to SMTP, Telegram, or webhook fields. A webhook SSRF rejection is shown as a webhook field error without internal resolver details.
- **API/network error:** form-level alert with Retry; non-secret entered values remain available.
- **Success:** “Notification settings saved.”
- **Secret handling:** secret fields start blank and are never echoed. An omitted field keeps the stored value, `null` clears it, and an empty string is rejected.

Secret and channel-state semantics:

| Input/action | Documented behavior | UI rule |
|---|---|---|
| Leave a secret field empty | Omitted field keeps the stored value. | Label it "leave blank to keep"; do not submit an empty string. |
| Enter a new secret value | Replaces the stored secret after server-side validation and encryption. | Never echo the prior value; clear the field after a successful submit. |
| Clear an existing secret | Send `null` for that secret, or `null` for the whole channel object. | Provide an explicit Clear control with confirmation. |
| Disable email | `email_enabled = false`; affects future incident transitions. | Existing pending notifications are not cancelled. |
| Disable Telegram/webhook | `telegram_enabled = false` or `webhook_enabled = false`; affects future incident transitions. | Existing pending notifications are not cancelled. |

### Mobile behavior

- Sections stack.
- switches and primary save action remain full-width touch targets.

### API dependencies

- Primary read/write: `GET /api/me/notification-settings` and `PUT /api/me/notification-settings` with partial `{ "email_enabled"?, "telegram_enabled"?, "webhook_enabled"?, "smtp"?, "telegram"?, "webhook"? }`.
- `GET /api/notifications` provides read-only delivery history; no notification-history screen is specified in the MVP.
- Responses never include SMTP passwords, Telegram bot tokens, or webhook URLs.

Monitor-level Telegram and webhook configuration overrides user-level configuration as a complete unit. Email uses user SMTP credentials and the monitor's alert email.

---

## 12. User settings

**Access:** Authenticated

### Purpose

Show the current user’s profile identity and provide access to notification settings and logout.

### Layout structure

- Page heading “User settings.”
- Profile card.
- Public-status visibility card.
- Notification settings link/card.
- Session card with Logout.

### Main components

- Username.
- Email.
- Role label (`user` or `admin`) when returned by the profile API.
- Public status state (`status_page_public`) as read-only information unless a future approved contract adds an update operation.
- Link to Notification settings.
- Logout button.

### Information displayed

- Profile fields returned by `GET /api/me`.
- Whether the public status page is enabled for the account.
- A link to the public status page only as a navigation aid where the username is known; page content remains governed by the public endpoint.

### User actions

- View profile information.
- Open Notification settings.
- Log out.
- Return to Dashboard.

### States

- **Loading:** profile skeleton.
- **Error:** retryable page error.
- **Success:** profile rendered from `GET /api/me`.
- **Session expired:** redirect to Login following the global authentication behavior.

No password-change, email-change, account-deletion, theme-persistence backend, or profile-edit endpoint is documented. Those controls must not be presented as functional MVP features.

### Mobile behavior

- Cards stack; logout remains clearly separated from routine navigation.

### API dependencies

- `GET /api/me`.
- `POST /api/auth/logout`.
- `PUT /api/me/notification-settings` is reached through the Notification settings screen.

The Architecture returns `status_page_public` in the profile response but does not specify an update endpoint. The UI therefore presents it as read-only; any toggle/update requires a future approved contract.

---

## 13. Public status page

**Access:** Public; no login required

### Purpose

Show only explicitly shared monitors and their public availability/recovery information.

### Layout structure

- Minimal PulseGuard header with product identity.
- Heading showing the username’s public status, for example “{username} status.”
- Optional window selector (`24h` default, `7d` alternative).
- Overall public summary only if it can be derived from returned visible monitors/incidents without inventing an aggregate API field.
- One card per visible monitor.

### Main components per monitor

- Monitor name.
- Monitor URL.
- Status badge (`UP`, `DOWN`, or `PAUSED`).
- Uptime percentage for the selected window, or “—” when null.
- Active/open incidents for that monitor.
- Most recent recovery information: end time and downtime duration.
- Last checked time only if returned by the public endpoint contract; if absent, it must not be fabricated.

### Information displayed

A monitor appears only when both conditions hold:

- the user’s `status_page_public` is true; and
- the monitor’s `status_visible` is true.

Never display:

- private monitors;
- email addresses or alert destinations;
- Telegram, SMTP, webhook, JWT, password, or other credentials;
- another user’s data;
- internal IPs, network topology, or system details.

### User actions

- Switch the displayed window between `24h` and `7d`.
- Refresh the public view through normal browser reload/retry behavior.

No signup call-to-action, settings link, monitor-management action, or application navigation is specified for this public screen.

### States

- **Loading:** status-card skeletons.
- **Operational:** visible monitors show UP badges and uptime values.
- **Down:** affected monitors show DOWN badges and active incident information.
- **Paused:** PAUSED badge is neutral; paused does not imply downtime.
- **No public monitors:** “No public monitors are currently shared.” This state is used when the endpoint returns an empty visible set, including when public sharing is disabled, so private configuration is not disclosed.
- **User not found:** generic not-found state.
- **API/network error:** retryable public error state without exposing internal details.
- **Success:** rendered public cards.

### Mobile behavior

- Monitor cards stack.
- Window selector remains full width or compact above cards.
- URLs wrap or truncate with accessible full text.

### API dependencies

- `GET /status/{username}` with optional `window=24h|7d` in the Architecture contract.
- No authentication header is required.

---

## 14. Admin dashboard

**Access:** Authenticated, `admin` role only

### Purpose

Provide the PRD’s administrative view of global platform metrics and registered-user/monitor statistics, using only the read endpoints specified in Architecture §12.6.

### Layout structure

- Authenticated application shell with page heading “Admin dashboard.”
- Global metrics KPI row.
- Registered user and monitor statistics table/cards.
- No platform-resource management controls are specified.

### Main components

- Registered users metric.
- Total monitors metric.
- Aggregate uptime metric.
- Active incidents metric.
- Per-user statistics rows containing counts only.
- Retry action for failed reads.

### Information displayed

- Global aggregates returned by `GET /api/admin/metrics`.
- Per-user registered/monitor statistics returned by `GET /api/admin/users`.
- No passwords, password hashes, JWT secrets, tokens, SMTP passwords, Telegram bot tokens, webhook secrets, or another user’s private monitor/incident content.

### User actions

- Refresh/retry the read queries.
- Navigate back to the regular Dashboard.

No create/update/delete user, platform-resource edit, credential reset, or other management action is specified by the Architecture endpoints above, so none is presented as functional.

### States

- **Loading:** KPI/table skeletons.
- **Empty:** zero-valued metrics are shown only when returned as zero; null metrics remain “—.”
- **Forbidden:** a non-admin direct visit receives the standard insufficient-permission state after a `403`; the navigation item is hidden for regular users.
- **Error:** retryable page-level error.
- **Success:** metrics and statistics rendered from documented responses.

### Mobile behavior

- KPI cards stack or use two columns.
- Statistics table becomes stacked cards.

### API dependencies

- `GET /api/admin/metrics` (admin).
- `GET /api/admin/users` (admin).

---

## 15. Important UI state examples

### 15.1 All monitors operational

- Dashboard counts show `down_monitors = 0`.
- Monitor badges are UP.
- Recent incidents may still include older resolved incidents; copy distinguishes current operational state from history.
- No downtime banner is shown.

### 15.2 One or more monitors down

- Down KPI and affected rows use danger styling with DOWN labels.
- If an incident is open, incident UI links to it.
- If the monitor is DOWN but no incident exists yet, the UI shows the DOWN check status without claiming that an incident was created or an alert was sent. This follows the consecutive-failure confirmation rule.

### 15.3 Paused monitor

- Badge is PAUSED with neutral styling.
- Scheduler explanation states checks are not running.
- Check now is disabled/explains `409` behavior; Resume is the primary recovery-from-pause action.

### 15.4 No monitors configured

- Dashboard KPIs show zero counts where returned; latency/uptime are null and displayed as “—,” not zero.
- Empty state offers “Create monitor.”
- Monitor list shows the no-monitors empty state, distinct from filtered-empty results.

### 15.5 No incidents

- Incident list and Dashboard recent-incident area show an empty incidents state.
- This does not alter current monitor statuses.

### 15.6 Incident recovery

- Incident detail changes from OPEN to RESOLVED.
- End time and downtime duration become visible.
- Monitor status returns to UP only when the underlying check result is non-failed.
- Recovery copy may state the incident resolved; it must not imply another still-down monitor recovered.

### 15.7 Monitor creation failure

- `422` errors attach to fields.
- URL SSRF failures are field errors without internal network details.
- Entered non-secret values are retained.
- No success banner or navigation occurs.

### 15.8 API or network error

- Page-level error with Retry for safe reads.
- Form-level error for submissions.
- Loading ends; stale content is labeled or replaced rather than presented as current.
- `401 token_expired` directs the user to Login.
- `403` explains insufficient permission.
- `404` uses the same treatment for missing and unowned resources.

### 15.9 Loading dashboard

- Skeleton KPI cards, chart placeholder, and table rows preserve layout.
- Actions that depend on dashboard data remain disabled until loading completes.

### 15.10 Empty check history

- Monitor details show “No checks recorded yet” or “No checks match this time range” according to whether filters are active.
- Latency chart shows no-data state rather than a zero line.

### 15.11 Public status with no public monitors

- Shows “No public monitors are currently shared.”
- Does not reveal whether the user has private monitors or whether sharing is disabled.

---

## 16. API dependency matrix

| Screen | Primary API dependencies | Access |
|---|---|---|
| Login | `POST /api/auth/login` | Public |
| Registration | `POST /api/auth/register` | Public |
| Dashboard | `GET /api/me/dashboard`; monitor action endpoints from rows | Authenticated |
| Monitor list | `GET /api/monitors`; pause/resume/check-now/delete | Authenticated |
| Create monitor | `POST /api/monitors` | Authenticated |
| Edit monitor | `GET /api/monitors/{id}`; `PUT /api/monitors/{id}`; delete/pause/resume | Authenticated owner |
| Monitor details | `GET /api/monitors/{id}`; analytics; latency; checks; incidents filtered by monitor | Authenticated owner |
| Incident list | `GET /api/incidents`; `GET /api/monitors` for filter names | Authenticated |
| Incident detail | `GET /api/incidents/{id}`; related monitor `GET /api/monitors/{id}` | Authenticated owner |
| Notification settings | `GET /api/me/notification-settings`; `PUT /api/me/notification-settings`; `GET /api/notifications` for read-only history | Authenticated |
| User settings | `GET /api/me`; `POST /api/auth/logout` | Authenticated |
| Admin dashboard | `GET /api/admin/metrics`; `GET /api/admin/users` | Admin only |
| Public status | `GET /status/{username}` | Public |

---

## 17. Consistency requirements for implementation planning

- Use the design tokens in `docs/DESIGN_SYSTEM.md` on every screen.
- Keep status labels and meanings identical across Dashboard, Monitor list, Monitor details, Incidents, and Public status.
- Keep form validation, loading, disabled, error, and success behavior consistent.
- Keep table headers, row density, actions, empty states, and mobile transformations consistent.
- Use specified check-history pagination. Other list pagination must remain marked unresolved until the Architecture specifies it.
- Keep authenticated navigation separate from public-page presentation.
- Apply accessibility requirements from the design system to every screen, including keyboard operation and non-color status cues.

---

## 18. Unresolved decisions and conflicts

1. **Status visibility fields:** the database design includes monitor `status_visible`, and the user profile includes `status_page_public`, but Architecture §12.2 does not explicitly list `status_visible` as a monitor create/update request field and no endpoint is specified for updating `status_page_public`. The exact UI controls depend on resolving those contracts.
2. **Notification history UI:** `GET /api/notifications` is approved as the list-only history API, but no notification-history screen is specified for the MVP. This is an intentional UI scope limitation, not a missing API contract.
3. **Webhook signatures:** excluded from the MVP. Adding them later requires a new payload/header and secret-management contract.
4. **List pagination and sorting:** Architecture specifies pagination for check history, but monitor/incident list pagination and default sorting remain unspecified in the Architecture. UI pagination patterns can be designed, but implementation must wait for the API contract.
5. **Response schemas:** several Architecture success responses remain semantic summaries rather than complete schemas. Screen fields above are limited to documented fields.
6. **Admin resource management beyond read endpoints:** the admin dashboard read screens are specified from Architecture §12.6, but platform-resource management operations, their request/response contracts, and any destructive controls remain unspecified and are not presented as functional.
7. **Token storage:** no refresh token exists in the MVP. The concrete browser token-storage mechanism is a Phase 4 security/implementation decision, not specified by the PRD or Architecture.
8. **Post-registration destination:** automatic login is not documented. Registration therefore returns to Login with a success message in this specification.
9. **Crash delivery outcome:** the MVP uses at-most-once delivery. A crash after a claim can mark a notification `failed` with `delivery_outcome_unknown` even if the provider may have accepted it. Revisit only if the product approves stronger delivery semantics.
10. **PRD §17.3 consistency:** PRD §17.3 remains authoritative for genuinely unresolved response schemas and list pagination. Approved notification settings and list-only history contracts are documented and are not listed as missing.
