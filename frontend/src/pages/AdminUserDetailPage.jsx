import { useCallback, useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { ArrowLeft } from 'lucide-react'
import PageHeader from '../components/PageHeader'
import { ErrorState, LoadingState, Notice } from '../components/States'
import { calls } from '../api/endpoints'
import { isCanceledError } from '../api/client'
import { formatDateTime } from './lib/format'

function Row({ label, value }) {
  return (
    <div className="flex items-baseline justify-between gap-4 border-b border-pg-border py-2 last:border-0">
      <dt className="text-sm text-slate-500 dark:text-slate-400">{label}</dt>
      <dd className="text-right text-sm font-medium text-slate-800 dark:text-slate-100">{value ?? '—'}</dd>
    </div>
  )
}

export default function AdminUserDetailPage() {
  const { id } = useParams()
  const [user, setUser] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [notice, setNotice] = useState(null)
  const [pending, setPending] = useState(null)
  const [reason, setReason] = useState('')
  const [newRole, setNewRole] = useState('user')
  const [busy, setBusy] = useState(false)
  const [actionError, setActionError] = useState(null)
  const [reloadKey, setReloadKey] = useState(0)

  const load = useCallback(() => setReloadKey((k) => k + 1), [])

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError(null)
    calls.adminUser(id, { signal: controller.signal })
      .then((response) => {
        setUser(response.data)
        setNewRole(response.data.role === 'admin' ? 'user' : 'admin')
      })
      .catch((err) => {
        if (!isCanceledError(err)) setError(err)
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [id, reloadKey])

  async function runAction(fn, successMessage) {
    setBusy(true)
    setActionError(null)
    try {
      await fn()
      setNotice(successMessage)
      setPending(null)
      setReason('')
      load()
    } catch (err) {
      setActionError(err)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div>
      <Link className="mb-4 inline-flex items-center gap-1 text-sm font-medium text-cyan-700 hover:underline dark:text-cyan-300" to="/admin/users">
        <ArrowLeft className="h-4 w-4" aria-hidden="true" /> All users
      </Link>
      <PageHeader title={user ? user.username : 'User details'} description="Safe account details only — credentials and secrets are never displayed." />
      {notice ? <Notice tone="success">{notice}</Notice> : null}
      {loading ? <LoadingState label="Loading user…" /> : null}
      {!loading && error ? <ErrorState error={error} onRetry={load} title="User could not be loaded" /> : null}
      {!loading && !error && user ? (
        <div className="grid gap-6 lg:grid-cols-2">
          <section className="card pg-hover-card p-5" aria-label="Account details">
            <h2 className="mb-2 text-base font-semibold text-slate-900 dark:text-white">Account</h2>
            <dl>
              <Row label="Username" value={user.username} />
              <Row label="Email" value={user.email} />
              <Row label="Role" value={user.role} />
              <Row label="Status" value={user.account_status} />
              <Row label="Joined" value={formatDateTime(user.created_at)} />
              <Row label="First login" value={formatDateTime(user.first_login_at)} />
              <Row label="Last updated" value={formatDateTime(user.updated_at)} />
              <Row label="Public status page" value={user.status_page_public ? 'Enabled' : 'Disabled'} />
              <Row label="Monitors" value={user.monitors_count} />
              <Row label="Open incidents" value={user.open_incidents_count} />
              {user.account_status === 'suspended' ? (
                <>
                  <Row label="Suspended at" value={formatDateTime(user.suspended_at)} />
                  <Row label="Suspension reason" value={user.suspension_reason} />
                </>
              ) : null}
            </dl>
          </section>

          <div className="space-y-6">
            <section className="card pg-hover-card p-5" aria-label="Account status actions">
              <h2 className="text-base font-semibold text-slate-900 dark:text-white">Account status</h2>
              {pending?.kind === 'status' ? (
                <form className="mt-3" onSubmit={(e) => {
                  e.preventDefault()
                  const trimmed = reason.trim()
                  if (!trimmed) return
                  if (pending.action === 'suspend') {
                    runAction(() => calls.adminSuspendUser(user.id, { reason: trimmed }), 'User suspended and signed out everywhere.')
                  } else {
                    runAction(() => calls.adminReactivateUser(user.id, { reason: trimmed }), 'User reactivated.')
                  }
                }}>
                  <p className="text-sm text-slate-500 dark:text-slate-400">
                    {pending.action === 'suspend' ? 'Suspending invalidates all existing sessions immediately.' : 'Reactivation lets the user log in again. This is audited.'}
                  </p>
                  <label className="mt-3 block text-sm text-slate-600 dark:text-slate-300">
                    Reason (required)
                    <textarea className="input mt-1 w-full" value={reason} onChange={(e) => setReason(e.target.value)} rows={2} maxLength={500} required />
                  </label>
                  {actionError ? <div className="mt-3"><ErrorState error={actionError} title="Action failed" /></div> : null}
                  <div className="mt-3 flex gap-2">
                    <button type="submit" className={pending.action === 'suspend' ? 'btn-danger' : 'btn-primary'} disabled={busy || !reason.trim()}>
                      {busy ? 'Working…' : pending.action === 'suspend' ? 'Confirm suspension' : 'Confirm reactivation'}
                    </button>
                    <button type="button" className="btn-secondary" disabled={busy} onClick={() => { setPending(null); setReason(''); setActionError(null) }}>Cancel</button>
                  </div>
                </form>
              ) : user.account_status === 'suspended' ? (
                <button type="button" className="btn-primary mt-3" onClick={() => { setPending({ kind: 'status', action: 'reactivate' }); setReason(''); setActionError(null) }}>Reactivate user</button>
              ) : (
                <button type="button" className="btn-danger mt-3" onClick={() => { setPending({ kind: 'status', action: 'suspend' }); setReason(''); setActionError(null) }}>Suspend user</button>
              )}
            </section>

            <section className="card pg-hover-card p-5" aria-label="Role management">
              <h2 className="text-base font-semibold text-slate-900 dark:text-white">Role</h2>
              {pending?.kind === 'role' ? (
                <form className="mt-3" onSubmit={(e) => {
                  e.preventDefault()
                  const trimmed = reason.trim()
                  if (!trimmed) return
                  runAction(
                    () => calls.adminChangeUserRole(user.id, { role: newRole, reason: trimmed }),
                    `Role changed to ${newRole}. Existing sessions were invalidated.`,
                  )
                }}>
                  <p className="text-sm text-slate-500 dark:text-slate-400">
                    Change role to <strong>{newRole}</strong>? The user must log in again. This is audited.
                  </p>
                  <label className="mt-3 block text-sm text-slate-600 dark:text-slate-300">
                    Reason (required)
                    <textarea className="input mt-1 w-full" value={reason} onChange={(e) => setReason(e.target.value)} rows={2} maxLength={500} required />
                  </label>
                  {actionError ? <div className="mt-3"><ErrorState error={actionError} title="Action failed" /></div> : null}
                  <div className="mt-3 flex gap-2">
                    <button type="submit" className="btn-primary" disabled={busy || !reason.trim()}>{busy ? 'Working…' : 'Confirm role change'}</button>
                    <button type="button" className="btn-secondary" disabled={busy} onClick={() => { setPending(null); setReason(''); setActionError(null) }}>Cancel</button>
                  </div>
                </form>
              ) : (
                <div className="mt-3 flex flex-wrap items-end gap-2">
                  <label className="text-sm text-slate-600 dark:text-slate-300">
                    New role
                    <select className="input mt-1" value={newRole} onChange={(e) => setNewRole(e.target.value)}>
                      <option value="admin">Admin</option>
                      <option value="user">User</option>
                    </select>
                  </label>
                  <button type="button" className="btn-secondary" onClick={() => { setPending({ kind: 'role' }); setReason(''); setActionError(null) }}>Change role</button>
                </div>
              )}
            </section>
          </div>
        </div>
      ) : null}
    </div>
  )
}
