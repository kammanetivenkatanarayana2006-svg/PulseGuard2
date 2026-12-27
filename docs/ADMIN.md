# PulseGuard Administration

## Roles

PulseGuard has two stored roles on the user record: `user` (default) and
`admin`. The role is authoritative in the database and is re-read on
every authenticated request; a role claim inside a JWT or a field sent
by the browser is never trusted. Public registration always creates a
`user` — there is no public endpoint that can create or promote an
administrator.

## Bootstrapping the first administrator (project owner)

Promotion is an operator-only CLI action, never an HTTP request:

1. Register your owner account normally (web UI or API) and confirm you
   can log in.
2. From the **repository root**, with the backend environment configured
   (the command reads `backend/.env` if present; variables already set
   in your shell take precedence), run:

   ```bash
   # PowerShell
   $env:ADMIN_BOOTSTRAP_ENABLED = "true"
   python -m backend.admin_bootstrap --email you@example.com --confirm you@example.com

   # bash
   ADMIN_BOOTSTRAP_ENABLED=true python -m backend.admin_bootstrap \
     --email you@example.com --confirm you@example.com
   ```

   `--confirm` must repeat the exact email — a deliberate operator
   action. The command refuses to run unless `ADMIN_BOOTSTRAP_ENABLED`
   is `true` in the environment, refuses to promote suspended accounts,
   and is idempotent (promoting an existing admin changes nothing).
3. Immediately disable the gate again (`ADMIN_BOOTSTRAP_ENABLED=false`
   or just close the shell). Leave it `false` in `.env` files and in
   production environment templates.
4. Log in as the owner account. The sidebar now shows the
   **Administration** section (dashboard, user management, system
   health, audit logs). Existing sessions are not affected by the
   promotion itself; role changes made later through the admin UI do
   invalidate the target's sessions.

A sanitized `admin_bootstrap` record is written to the audit log for
every actual promotion (no passwords, tokens, or secrets are stored).

## Signing in to the Admin Portal

Use the dedicated **Admin Login** page (`/admin/login`) — reachable
from the "Platform administrator?" links on the normal login page.
It uses the same backend authentication and session storage as normal
login; after signing in, the backend's authoritative role for the
account is checked. Only accounts whose stored role is `admin` enter
the portal. A normal user who signs in there sees
"Access denied: this account does not have administrator privileges."
and their session is ended immediately. Suspended or deleted accounts
are denied by the backend as usual. (Visiting `/admin/login` alone
grants nothing.)

## Inviting another administrator

Existing administrators can issue **single-use, email-bound
invitations** from **Administration → Admin invitations**
(`/admin/invitations`):

1. Enter the invitee's email and an expiry (24 hours – 30 days), then
   **Create invitation**. The raw token is displayed **once** — copy
   it immediately and deliver it through a secure channel. Only its
   cryptographic hash is stored; it is never shown again.
2. The invitee opens **Admin Register** (`/admin/register` — linked
   from the login page), enters a username, the **same email the
   invitation was bound to**, a password, and the token.
3. On success the account is created with role `admin` and the
   invitation becomes consumed (it cannot be reused). The invitee
   then signs in via **Admin Login**.
4. **Revoke** stops a pending invitation immediately (reason
   required, audited). Expired/revoked/consumed/mismatched tokens are
   all rejected with the same generic error.

Invitation creation, revocation, and consumption are recorded in the
audit log. There is no public administrator registration: without a
valid invitation the endpoint always rejects. Inviting an email that
already belongs to an account fails with a conflict and does **not**
consume the invitation or promote the existing account — use the
Admin Dashboard's role change for existing users instead.

## Admin module behavior

- **Authorization:** every `/api/admin/*` endpoint requires a valid
  session whose stored role is `admin`. Normal users receive `403`,
  unauthenticated callers `401`, and database failures fail closed
  with `503`. Authenticated denials are recorded as `access_denied`
  audit events.
- **Dashboard:** live counts (users by status, admins, monitors,
  incidents, registrations in the last 7 days) plus backend/database/
  scheduler health. Unavailable services are reported as such, never
  as zero or healthy.
- **User management:** search by username/email, filter by role and
  account status, paginate, view safe account details (never password
  hashes, OTP data, tokens, or per-user notification secrets).
- **Suspension:** requires a reason, bumps `token_version` so every
  outstanding session is rejected on the next request, blocks login
  and OTP sign-in, and is enforced centrally in `get_current_user`.
  Reactivation restores the ability to log in (a fresh token is
  required; pre-suspension tokens stay invalid).
- **Safeguards:** an admin cannot suspend themselves, change their own
  role, or demote/suspend the last active administrator. Role changes
  bump `token_version` so demotion takes effect immediately.
- **Concurrency:** suspend/reactivate/role changes and the bootstrap
  CLI run in MongoDB transactions serialized through a shared guard
  document, so concurrent operations cannot leave zero active
  administrators; the audit record commits atomically with the
  change. This requires a replica-set MongoDB (Atlas or a single-node
  replica set in development) — without transaction support these
  operations fail closed with `503` rather than proceeding unsafely.
- **System health:** backend/database/scheduler states, environment
  name, and application version when configured. Environment variable
  values and connection details are never returned.
- **Audit logs:** persistent `admin_audit_logs` collection
  (event type, actor, target, sanitized reason, request correlation
  id, timestamp), newest-first with pagination. There is no API to
  modify or delete audit records.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `ADMIN_BOOTSTRAP_ENABLED` | `false` | Operator-shell gate for the bootstrap CLI only. Keep `false` everywhere else. |

See `backend/.env.example` for the full environment reference and
`docs/DEPLOYMENT.md` for deployment topology.

## Verifying the bootstrap reached the right database

The CLI and the running application must use the **same** MongoDB
database (same `MONGODB_URI` host/cluster **and** same
`MONGODB_DATABASE` name). The CLI reads variables already set in your
shell first, then falls back to `backend/.env`. To verify:

1. Start the backend the way you normally run it and note its
   configured database name (development default: `pulseguard`).
2. Run the bootstrap with that same database name set, e.g. in
   PowerShell: `$env:MONGODB_DATABASE = "pulseguard"` before the
   command (only if your deployment overrides it).
3. Immediately log in through the web UI: if the account exists there
   but the role did not change, the CLI pointed at a different
   database — re-run with the application's database name.

## Troubleshooting

- **`Refusing: set ADMIN_BOOTSTRAP_ENABLED=true ...`** — the gate env
  var is missing/false in the shell running the command. Set it as in
  the steps above.
- **`No account exists for that email; register the account first.`** —
  no user with that (normalized, lower-case) email exists in the
  configured database. Register the account in the web UI first, or
  fix the database mismatch above. The CLI never creates accounts.
- **`Refusing to promote a suspended account.`** — reactivate the
  account (as an existing admin) or use a different account.
- **Bootstrap succeeded but Admin Login denies access** — you are
  probably signing in with a different account than the one
  promoted, or the promotion hit a different database (see above).
  Confirm the exact email shown by the CLI output.
- **Invitation rejected at Admin Register** — check the email matches
  the invitation exactly, it has not expired/been revoked/used, and
  paste the token exactly as shown at creation. All failure cases
  return the same generic message by design.
- **Promoted in the UI but the user still lacks admin access** —
  role changes bump `token_version`; the user must log out and log in
  again (old sessions intentionally stop working).
