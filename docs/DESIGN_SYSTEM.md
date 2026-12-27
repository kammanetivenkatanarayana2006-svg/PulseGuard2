# PulseGuard UI/UX Design System

- **Status:** Phase 3 design documentation
- **Product:** PulseGuard — API Uptime & Performance Monitoring SaaS
- **Tagline:** Monitor. Detect. Alert. Recover.
- **Source of truth:** `docs/PRD.md` and `docs/ARCHITECTURE.md`
- **Scope:** Design tokens and component behavior only. This document does not implement frontend code.

---

## 1. Purpose and scope

This design system defines the visual language and interaction patterns for the PulseGuard MVP web application. It supports both roles in the PRD (`user` and `admin`) and both authenticated and public experiences, while avoiding features outside the approved MVP.

The design system is intentionally restrained: a modern, professional SaaS dashboard with clear status communication, readable operational data, consistent spacing, and minimal decorative motion.

### Non-goals

- No mobile application design.
- No billing, subscription, team/RBAC-management, or enterprise-integration interfaces.
- No multi-region monitoring or anomaly-detection visualizations.
- No new backend behavior, API endpoints, or data models.

---

## 2. Product design philosophy

1. **Operational clarity first.** A user should answer “Is it up, how fast is it, and has anything happened?” within seconds.
2. **Status is never color alone.** Every status uses color, a dot or icon, and a text label.
3. **Calm under failure.** Downtime is important but should be presented factually, without alarmist decoration or repeated animations.
4. **Data honesty.** Missing latency, empty periods, and unknown states must remain visibly unknown; gaps are never silently converted to zero.
5. **Consistency over novelty.** Reuse tokens and patterns across authentication, dashboard, monitors, incidents, settings, and public status screens.
6. **Secure by presentation.** Secrets are masked, stored values are not echoed back, and public screens never reveal private configuration.

---

## 3. Color palette and themes

Use semantic tokens in screens. Raw palette values below define those tokens; feature screens should reference token names such as `surface`, `text-primary`, `status-up`, or `danger`.

### 3.1 Light theme

| Token | HEX | Purpose |
|---|---|---|
| `bg` | `#F8FAFC` | Application background |
| `surface` | `#FFFFFF` | Cards, tables, modal surfaces |
| `surface-subtle` | `#F1F5F9` | Table header, quiet panels, disabled surfaces |
| `border` | `#E2E8F0` | Default borders and dividers |
| `border-strong` | `#CBD5E1` | Emphasized separators and control borders |
| `text-primary` | `#0F172A` | Headings and primary content |
| `text-secondary` | `#475569` | Supporting text and labels |
| `text-muted` | `#64748B` | Captions, timestamps, secondary metadata |
| `primary` | `#4F46E5` | Primary actions and links |
| `primary-hover` | `#4338CA` | Primary hover state |
| `primary-active` | `#3730A3` | Primary pressed state |
| `primary-foreground` | `#FFFFFF` | Text/icons on primary |
| `primary-soft` | `#EEF2FF` | Selected navigation and subtle highlights |
| `focus-ring` | `#6366F1` | Visible keyboard focus |
| `success-text` | `#047857` | UP / recovered / successful text |
| `success-bg` | `#ECFDF5` | Success badge/banner background |
| `success-border` | `#A7F3D0` | Success border |
| `success-strong` | `#059669` | Status dot and chart success accents |
| `danger-text` | `#B91C1C` | DOWN / destructive text |
| `danger-bg` | `#FEF2F2` | Danger badge/banner background |
| `danger-border` | `#FECACA` | Danger border |
| `danger-strong` | `#DC2626` | Status dot and destructive action |
| `warning-text` | `#B45309` | Warning text |
| `warning-bg` | `#FFFBEB` | Warning background |
| `warning-border` | `#FDE68A` | Warning border |
| `warning-strong` | `#D97706` | Warning indicator |
| `paused-text` | `#475569` | PAUSED text |
| `paused-bg` | `#F1F5F9` | PAUSED background |
| `paused-border` | `#CBD5E1` | PAUSED border |
| `paused-dot` | `#64748B` | PAUSED indicator |
| `info-text` | `#0369A1` | Informational text |
| `info-bg` | `#F0F9FF` | Informational background |
| `info-border` | `#BAE6FD` | Informational border |

### 3.2 Dark theme

| Token | HEX | Purpose |
|---|---|---|
| `bg` | `#020617` | Application background |
| `surface` | `#0F172A` | Cards, tables, modal surfaces |
| `surface-subtle` | `#1E293B` | Table header and quiet panels |
| `border` | `#334155` | Default borders and dividers |
| `border-strong` | `#475569` | Emphasized separators/control borders |
| `text-primary` | `#F8FAFC` | Headings and primary content |
| `text-secondary` | `#CBD5E1` | Supporting text |
| `text-muted` | `#94A3B8` | Captions and timestamps |
| `primary` | `#6366F1` | Primary actions |
| `primary-hover` | `#818CF8` | Primary hover state |
| `primary-active` | `#4F46E5` | Primary pressed state |
| `primary-foreground` | `#FFFFFF` | Text/icons on primary |
| `primary-soft` | `#1E1B4B` | Selected navigation/subtle highlights |
| `focus-ring` | `#A5B4FC` | Keyboard focus |
| `success-text` | `#6EE7B7` | UP / recovered text |
| `success-bg` | `#064E3B` | Success background |
| `success-border` | `#065F46` | Success border |
| `success-strong` | `#34D399` | Status dot |
| `danger-text` | `#FCA5A5` | DOWN/destructive text |
| `danger-bg` | `#450A0A` | Danger background |
| `danger-border` | `#7F1D1D` | Danger border |
| `danger-strong` | `#F87171` | Status dot/destructive action |
| `warning-text` | `#FCD34D` | Warning text |
| `warning-bg` | `#451A03` | Warning background |
| `warning-border` | `#92400E` | Warning border |
| `warning-strong` | `#FBBF24` | Warning indicator |
| `paused-text` | `#CBD5E1` | PAUSED text |
| `paused-bg` | `#1E293B` | PAUSED background |
| `paused-border` | `#475569` | PAUSED border |
| `paused-dot` | `#94A3B8` | PAUSED indicator |
| `info-text` | `#7DD3FC` | Informational text |
| `info-bg` | `#082F49` | Informational background |
| `info-border` | `#075985` | Informational border |

### 3.3 Theme strategy

- Default follows the operating-system `prefers-color-scheme` setting.
- A manual theme toggle may be provided in the application header/user menu.
- The selected preference persists locally and does not require a backend field; no such profile field is documented in the Architecture.
- Status, chart, form-error, focus, and badge meanings must remain equivalent in both themes.
- Theme changes must not animate rapidly or flash status colors.

### 3.4 Status color semantics

| Meaning | Light/dark pairing | Required non-color cue |
|---|---|---|
| `UP`, operational, recovered, successful check | success tokens | Dot + “UP”/“Operational” label |
| `DOWN`, open incident, failed check | danger tokens | Dot + “DOWN”/“Open” label |
| `PAUSED` | neutral/paused tokens | Dot + “PAUSED” label; never use danger styling |
| Warning or recoverable issue | warning tokens | Warning icon + explanatory text |
| Informational/neutral check | info or neutral tokens, depending on context | Text such as “Neutral response”; never imply downtime |

A neutral HTTP response is not a failed check and must not be displayed as DOWN or as an incident.

### 3.5 Chart palette

Charts use the theme’s primary accent for the main latency series. Additional series use these theme-specific equivalents:

| Series | Light theme | Dark theme |
|---|---|---|
| Primary | `#4F46E5` | `#818CF8` |
| Blue | `#2563EB` | `#60A5FA` |
| Violet | `#7C3AED` | `#A78BFA` |
| Teal | `#0F766E` | `#2DD4BF` |
| Amber | `#D97706` | `#FBBF24` |
| Pink | `#DB2777` | `#F472B6` |
| Slate | `#64748B` | `#94A3B8` |

Series are identified by legend labels and values, not color alone. These HEX values are design tokens, not proof of contrast compliance; chart text, gridlines, focus indicators, and essential series must be contrast-verified during frontend implementation in both themes.

---

## 4. Typography

Preferred font family: **Inter**, falling back to the operating-system sans stack (`-apple-system`, `Segoe UI`, Roboto, Arial, sans-serif). Monospace is reserved for URLs, identifiers, status codes, and other technical values where scanning alignment helps.

| Style | Size / line height | Weight | Usage |
|---|---:|---:|---|
| Display | 28px / 34px | 600 | Public status heading, major empty states |
| Heading 1 | 24px / 32px | 600 | Page title |
| Heading 2 | 20px / 28px | 600 | Card/section title |
| Heading 3 | 16px / 24px | 600 | Subsection title |
| Body | 16px / 24px | 400 | Primary prose and form values |
| Body small | 14px / 20px | 400 | Tables, navigation, dashboard text |
| Caption | 12px / 16px | 400/500 | Timestamps, helper text, metadata |
| Button | 14px / 20px | 500 | All button variants |
| Mono | 13px / 20px | 400/500 | URLs, IDs, status codes, durations |

Rules:

- Do not use all-caps body copy; status labels may be uppercase through badge styling.
- Headings use sentence case unless they reproduce a user-entered monitor name.
- Numbers in tables and KPI cards use tabular figures where available.
- Latency is displayed in milliseconds (`ms`); uptime is displayed as a percentage with one or two decimal places consistently across a screen.
- Timestamps show the user’s local date/time, with an accessible exact time representation. Missing timestamps display “Not checked yet” rather than a fabricated value.

---

## 5. Spacing, layout, radius, and shadows

### 5.1 Spacing scale

Use multiples of 4px:

| Token | Value | Typical use |
|---|---:|---|
| `space-1` | 4px | Icon gaps, tight inline spacing |
| `space-2` | 8px | Badge padding, compact gaps |
| `space-3` | 12px | Control padding and stacked fields |
| `space-4` | 16px | Card padding, form gaps |
| `space-5` | 20px | Section gaps |
| `space-6` | 24px | Page gutters and card groups |
| `space-8` | 32px | Major section separation |
| `space-10` | 40px | Authentication/public page breathing room |
| `space-12` | 48px | Large empty-state separation |

Authenticated content uses a maximum width of approximately 1280px with 24px desktop gutters and 16px mobile gutters.

### 5.2 Border radius

| Token | Value | Usage |
|---|---:|---|
| `radius-sm` | 6px | Inputs, small buttons, badges |
| `radius-md` | 8px | Buttons, menus, dropdowns |
| `radius-lg` | 12px | Cards and modal panels |
| `radius-pill` | 999px | Status badges and toggles |

### 5.3 Shadows

| Token | Usage |
|---|---|
| `shadow-none` | Default cards inside the application surface |
| `shadow-sm` | Subtle separation for sticky table headers |
| `shadow-md` | Dropdowns |
| `shadow-lg` | Modals |

Avoid heavy shadows on ordinary dashboard cards; borders carry most separation.

---

## 6. Buttons and actions

| Variant | Appearance | Usage |
|---|---|---|
| Primary | Solid primary background, white text | Main safe action such as Save, Create monitor, Sign in |
| Secondary | Surface background, border, primary/neutral text | Cancel, Pause/Resume, secondary navigation actions |
| Ghost | Transparent background | Low-emphasis row or toolbar actions |
| Destructive | Danger background/border | Delete monitor and other irreversible actions |
| Link | Text styled as a link | Inline navigation and recovery actions |

Sizes:

- Small: 32px height for dense table tools.
- Medium: 40px default.
- Large: 44px for authentication and prominent empty-state actions.

States and behavior:

- `hover`: subtle background shift only.
- `focus-visible`: 2px focus ring with offset; never remove the outline without a replacement.
- `active`: slightly darker background; no layout movement.
- `disabled`: muted colors and `not-allowed` cursor; disabled controls are not focusable.
- `loading`: spinner plus label such as “Saving…” or “Checking…”; duplicate submission is prevented.
- Destructive actions require confirmation in a modal that restates the consequence.
- Icon-only buttons require an accessible label and tooltip.

---

## 7. Form controls and validation

Controls include text, email, password, number/select, textarea, checkbox, switch, and grouped option controls.

Rules:

- Every field has a visible label; placeholder text is not a label.
- Helper text explains constraints before submission where the rule is not obvious.
- Required fields are marked in text, not by color alone.
- Validation occurs on blur and submission; server `422` field errors are mapped back to the corresponding field.
- Error state uses danger border/text, an error icon, and concise text such as “Enter a valid HTTPS URL.”
- Success state is used sparingly after a completed action and does not persist as a permanent green field.
- Disabled explanation text remains readable.
- Passwords and secrets use password-type inputs, optional show/hide control, autocomplete attributes appropriate to the form, and are cleared after successful submission where applicable.
- Existing secrets are never displayed back to the user. Secret fields begin empty and must not imply a keep/clear effect: the current API contracts do not define whether omitting a field, sending `null`, or sending an empty string preserves, replaces, clears, or rejects the stored value. UI copy and submit behavior for replacement/clearing must wait for that contract decision; entering a new value may be presented only as providing a candidate replacement where the finalized contract accepts the field.
- Selects show the approved options only. Monitor interval options are exactly 1, 5, and 15 minutes.
- Numeric constraints from the PRD are shown before submission where practical: timeout 1–30 seconds and consecutive-failure threshold 1–10.
- Form-level errors appear in an alert region and receive focus or are announced accessibly.

Validation examples follow PRD rules, including username format, minimum password length, valid URLs/emails, interval values, status-code ranges/uniqueness, and required Telegram fields when Telegram is enabled for a monitor.

---

## 8. Cards, tables, badges, tooltips, modals, and menus

### 8.1 Cards

- Surface background, 1px border, 12px radius, and 16–24px padding.
- Card titles use Heading 3; supporting values use Body small or Caption.
- KPI cards show label, value, and optional quiet context. A null KPI displays an em dash or “—” with explanatory caption, never `0` unless the API actually returns zero.

### 8.2 Tables

- Header row uses `surface-subtle`, Body small/500 text, and a bottom border.
- Rows use 48–56px desktop height and clear horizontal dividers.
- Status, name, URL, last checked, last status code, and latency are the default monitor-table columns.
- URLs truncate middle-out where necessary and expose the full value through title/tooltip and details view.
- Numeric columns align consistently; timestamps align left unless the column is compact.
- Row actions are text or icon buttons with labels.
- On mobile, tables transform into stacked row cards or horizontally scrollable regions with a visible scroll cue; primary status and name remain visible without horizontal scrolling.
- Check-history pagination is specified by the Architecture. Other list pagination remains an unresolved API detail and must not be invented as implemented behavior.

### 8.3 Badges and status indicators

Badges are pill-shaped and include:

- a status dot;
- the exact status label (`UP`, `DOWN`, `PAUSED`, `OPEN`, `RESOLVED`); and
- semantic background/border/text colors.

Never rely on a colored dot alone.

### 8.4 Tooltips

- Use for supplementary information such as full URLs, exact timestamps, latency definitions, and icon-only actions.
- Appear on hover and keyboard focus.
- Do not place essential instructions or errors only in a tooltip.
- Dismiss on blur or Escape.

### 8.5 Modals

- Use for destructive confirmation and focused decisions, not ordinary create/edit forms unless a compact confirmation is required.
- Modal title states the action; body states the consequence; actions appear with Cancel before the confirming/destructive button.
- Focus moves into the modal, remains trapped while open, returns to the invoking control on close, and Escape cancels unless an in-progress request must finish.
- Background content is inert while the modal is open.

### 8.6 Dropdowns and menus

- Use for navigation actions, filters, and row actions.
- Support mouse, touch, Enter/Space, arrow keys, Home/End where appropriate, Escape, and focus return.
- The selected option is indicated by text/icon and `aria-selected` where applicable.
- Menus close after selection or outside activation.

---

## 9. Icons

- Use a consistent 24px outline icon grid with a 1.5px stroke.
- Default display size is 20px; inline/small contexts use 16px.
- Icons supplement labels and never replace important text labels on primary actions.
- Status icons pair with text:
  - UP: check or operational dot.
  - DOWN: alert/octagon or filled danger dot with “DOWN.”
  - PAUSED: pause bars with “PAUSED.”
  - OPEN incident: alert indicator.
  - RESOLVED/recovered: check indicator.
- Avoid emoji as UI status icons.
- Decorative icons are hidden from assistive technology; meaningful icons receive accessible names.

---

## 10. Charts and data visualization

- Latency charts label the axis/unit as milliseconds and identify the selected window (24 hours or 7 days where supported).
- Missing samples are gaps or null buckets, never zero-filled.
- Average, minimum, maximum, and p95 values require legends or tooltips; color alone is insufficient.
- Tooltips show bucket time and exact values.
- Uptime percentage is a numeric KPI and is distinct from latency. Null uptime/latency remains null.
- A single failed check can make monitor status DOWN without an incident. Charts and incident lists must not imply that every DOWN sample created an incident.
- Recovery is shown from incident records only: resolved state, end time, and downtime duration.
- Charts remain readable at mobile widths through fewer ticks, horizontal labels where necessary, and no reliance on hover alone.

---

## 11. Feedback states

### Loading

- Page shells and KPI cards use skeletons that preserve layout dimensions.
- Buttons show an inline spinner and disable duplicate submission.
- Table loading uses skeleton rows rather than a blank panel.
- Live regions announce completion politely where useful.

### Empty

- Distinguish “no data exists” from “no results match the current filters.”
- Empty states include a concise explanation and the next valid action, such as creating the first monitor.
- A public status page with no public monitors must not imply that the user has no private monitors.

### Success

- Page-level success appears in a dismissible success banner or toast and, for form persistence actions, returns the user to the relevant list/detail context.
- Success copy states what happened, for example “Monitor created.”
- Recovery messaging applies only to an actually resolved incident.

### Warning

- Warning banners use the warning icon and text describing the non-blocking issue.
- Expiring-session states, when implemented as a UX decision, must be clear that 401 expiry redirects to login rather than silently refreshing; refresh tokens are out of scope for the MVP.

### Error

- Field errors remain attached to fields.
- Page errors provide a retry action when the request can safely be repeated.
- Authentication errors use specific copy for `invalid_credentials`, `invalid_token`, and `token_expired` without revealing whether an account exists beyond the approved API contract.
- `403 forbidden` states that the current role cannot perform the action.
- `404 not_found` uses the same user-facing treatment for missing and unowned resources.
- `422` validation errors map to fields where the API provides field details.
- `429` states that the request was rate-limited and should be retried later.
- Errors never expose stack traces, credentials, secrets, or internal URLs.

---

## 12. Responsive breakpoints

| Breakpoint | Range | Behavior |
|---|---|---|
| Mobile | `<640px` | Single-column content; compact top app bar with a hamburger button that opens the primary navigation in a menu panel (the one MVP mobile-navigation pattern); tables become cards or scrollable regions; forms stack labels above controls. No bottom navigation bar is used in the MVP pattern. |
| Small tablet | `640–767px` | Two-column KPI grids where space permits; tables may scroll horizontally; secondary columns can hide. |
| Tablet | `768–1023px` | Collapsed sidebar or compact navigation; two/three-column KPI grids; tables retain primary columns. |
| Desktop | `1024–1279px` | Full sidebar, four-column KPI grid where appropriate, full tables and charts. |
| Large desktop | `≥1280px` | Content capped at about 1280px; additional columns/utilities may appear only if already specified. |

Touch targets are at least 40px high in dense controls and 44px for primary mobile actions. Horizontal page scrolling is not acceptable at mobile widths.

---

## 13. Accessibility guidelines

- WCAG 2.2 AA is the target, not a claim established by token selection alone. Text, essential controls, focus indicators, status badges, and chart labels must be contrast-verified in both themes during frontend implementation and corrected if a token pairing fails.
- Every interactive element is reachable and operable by keyboard.
- Focus is always visible, logical, and returned correctly after menus/modals.
- Status is conveyed by text and iconography in addition to color.
- Forms use programmatic labels, required indicators, helper text, and `aria-describedby`/`aria-invalid` associations.
- Errors are announced and associated with fields; page-level errors use an appropriate alert/live region.
- Modals trap focus, support Escape, and restore focus.
- Menus/dropdowns support arrow-key navigation and Escape.
- Tables use semantic headers and do not encode meaning by color alone.
- Motion respects `prefers-reduced-motion`; loading skeletons must not flash rapidly.
- Charts provide text summaries or accessible data alternatives for key values.
- Public pages use semantic landmarks, a single page heading, and clear status text.
- Icon-only controls have accessible names and visible tooltips/labels where space permits.

---

## 14. Content and formatting conventions

- Page titles are concise and action-oriented: “Dashboard,” “Monitors,” “Monitor details,” “Incidents,” “Notification settings.”
- Status labels use the approved values `UP`, `DOWN`, `PAUSED`, `OPEN`, and `RESOLVED`.
- Latency uses `ms`; durations use a human-readable format such as “4m 12s” with exact seconds available in details/tooltip where useful.
- Relative times may supplement, but not replace, exact timestamps for incidents and checks.
- Null metrics display as “—” with context such as “No data in this window.”
- Confirmation copy for monitor deletion states that ping logs and incident records are deleted with the monitor.
- Public copy never reveals credentials, notification destinations, internal addresses, or private monitor configuration.

---

## 15. Consistency rules

- All screens consume the same semantic tokens and component states.
- The same status always has the same color, icon/dot, label, and wording in both themes.
- Tables use the same header, row, action, empty-state, loading, and error patterns.
- Forms use the same label, helper, error, pending, and success behavior.
- Navigation labels remain stable across desktop and mobile.
- Authenticated and public pages share the visual language, but public pages contain no application navigation actions beyond safe public links explicitly supported by the design.
- Any departure from these tokens requires a documented design decision in `docs/PHASE3_REVIEW.md`.
