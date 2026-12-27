import { useCallback, useEffect, useState } from 'react'
import PageHeader from '../components/PageHeader'
import { EmptyState, ErrorState, LoadingState, Notice } from '../components/States'
import { calls } from '../api/endpoints'
import { getApiError, isCanceledError } from '../api/client'
import { formatDateTime } from './lib/format'

const PAGE_SIZE = 20

function statusTone(status) {
  if (status === 'pending') return 'font-semibold text-emerald-600 dark:text-emerald-300'
  if (status === 'consumed') return 'font-semibold text-cyan-700 dark:text-cyan-300'
  if (status === 'revoked') return 'font-semibold text-rose-600 dark:text-rose-300'
  return 'font-semibold text-amber-600 dark:text-amber-300'
}

export default function AdminInvitationsPage() {
  const [page, setPage] = useState(1)
  const [result, setResult] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [reloadKey, setReloadKey] = useState(0)
  const load = useCallback(() => setReloadKey((k) => k + 1), [])

  const [email, setEmail] = useState('')
  const [hours, setHours] = useState('72')
  const [created, setCreated] = useState(null)
  const [createError, setCreateError] = useState(null)
  const [creating, setCreating] = useState(false)

  const [pendingRevoke, setPendingRevoke] = useState(null)
  const [revokeReason, setRevokeReason] = useState('')
  const [revokeError, setRevokeError] = useState(null)
  const [revoking, setRevoking] = useState(false)
  const [notice, setNotice] = useState(null)

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError(null)
    calls.adminInvitations({ page, page_size: PAGE_SIZE }, { signal: controller.signal })
      .then((response) => setResult(response.data))
      .catch((err) => {
        if (!isCanceledError(err)) setError(err)
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [page, reloadKey])

  async function createInvitation(event) {
    event.preventDefault()
    if (creating || !email.trim()) return
    setCreating(true)
    setCreateError(null)
    setCreated(null)
    try {
      const response = await calls.adminCreateInvitation({
        email: email.trim(),
        expires_in_hours: Number(hours),
      })
      setCreated(response.data)
      setEmail('')
      load()
    } catch (err) {
      setCreateError(getApiError(err))
    } finally {
      setCreating(false)
    }
  }

  async function confirmRevoke(event) {
    event.preventDefault()
    if (!pendingRevoke || revoking || !revokeReason.trim()) return
    setRevoking(true)
    setRevokeError(null)
    try {
      await calls.adminRevokeInvitation(pendingRevoke.id, { reason: revokeReason.trim() })
      setNotice(`Invitation for ${pendingRevoke.email} revoked.`)
      setPendingRevoke(null)
      setRevokeReason('')
      load()
    } catch (err) {
      setRevokeError(getApiError(err))
    } finally {
      setRevoking(false)
    }
  }

  const items = result?.items || []

  return (
    <div>
      <PageHeader
        title="Admin invitations"
        description="Issue single-use invitations bound to an email address. The raw token is shown only once, at creation."
      />
      {notice ? <Notice tone="success">{notice}</Notice> : null}
      <form className="card pg-hover-card mb-6 grid gap-3 p-4 sm:grid-cols-[1fr_180px_auto] sm:items-end" onSubmit={createInvitation}>
        <label className="text-sm text-slate-600 dark:text-slate-300">
          Invitee email
          <input className="input mt-1 w-full" type="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="future-admin@example.com" required />
        </label>
        <label className="text-sm text-slate-600 dark:text-slate-300">
          Expires in
          <select className="input mt-1 w-full" value={hours} onChange={(e) => setHours(e.target.value)}>
            <option value="24">24 hours</option>
            <option value="72">72 hours</option>
            <option value="168">7 days</option>
            <option value="720">30 days</option>
          </select>
        </label>
        <button type="submit" className="btn-primary" disabled={creating || !email.trim()}>
          {creating ? 'Creating…' : 'Create invitation'}
        </button>
        {createError ? <p className="text-sm text-rose-600 dark:text-rose-300 sm:col-span-3" role="alert">{createError.message}</p> : null}
      </form>

      {created ? (
        <section className="card mb-6 border-amber-400/60 p-4 dark:border-amber-500/40" aria-label="New invitation token">
          <h2 className="text-base font-semibold text-slate-900 dark:text-white">
            Invitation created for {created.email} — copy the token now
          </h2>
          <p className="mt-1 text-sm text-slate-500 dark:text-slate-400">
            This token is shown only once and is never stored or displayed again. Deliver it to the invitee through a secure channel; it expires {formatDateTime(created.expires_at)}.
          </p>
          <input className="input mt-3 w-full font-mono text-xs" readOnly value={created.invitation_token} aria-label="Invitation token (shown once)" onFocus={(e) => e.target.select()} />
          <button type="button" className="btn-secondary mt-3" onClick={() => setCreated(null)}>Done — token copied</button>
        </section>
      ) : null}

      {pendingRevoke ? (
        <form className="card mb-6 border-rose-300 p-4 dark:border-rose-500/40" onSubmit={confirmRevoke} aria-label="Revoke invitation confirmation">
          <h2 className="text-base font-semibold text-slate-900 dark:text-white">Revoke invitation for {pendingRevoke.email}?</h2>
          <p className="mt-1 text-sm text-slate-500 dark:text-slate-400">The invitation will stop working immediately. This action is audited.</p>
          <label className="mt-3 block text-sm text-slate-600 dark:text-slate-300">
            Reason (required)
            <textarea className="input mt-1 w-full" value={revokeReason} onChange={(e) => setRevokeReason(e.target.value)} rows={2} maxLength={500} required />
          </label>
          {revokeError ? <p className="mt-3 text-sm text-rose-600 dark:text-rose-300" role="alert">{revokeError.message}</p> : null}
          <div className="mt-3 flex gap-2">
            <button type="submit" className="btn-danger" disabled={revoking || !revokeReason.trim()}>{revoking ? 'Working…' : 'Confirm revocation'}</button>
            <button type="button" className="btn-secondary" disabled={revoking} onClick={() => { setPendingRevoke(null); setRevokeReason(''); setRevokeError(null) }}>Cancel</button>
          </div>
        </form>
      ) : null}

      {loading ? <LoadingState label="Loading invitations…" /> : null}
      {!loading && error ? <ErrorState error={error} onRetry={load} title="Invitations could not be loaded" /> : null}
      {!loading && !error && items.length === 0 ? (
        <EmptyState title="No invitations yet" description="Create an invitation above to onboard another administrator." />
      ) : null}
      {!loading && !error && items.length > 0 ? (
        <section className="card pg-hover-card overflow-x-auto p-0" aria-label="Administratives invitations">
          <table className="w-full min-w-[720px] text-left text-sm">
            <thead>
              <tr className="border-b border-pg-border text-[11px] uppercase tracking-[0.14em] text-slate-500 dark:text-slate-400">
                <th className="px-4 py-3">Email</th><th className="px-4 py-3">Status</th><th className="px-4 py-3">Created</th><th className="px-4 py-3">Expires</th><th className="px-4 py-3 text-right">Actions</th>
              </tr>
            </thead>
            <tbody>
              {items.map((inv) => (
                <tr key={inv.id} className="border-b border-pg-border last:border-0">
                  <td className="px-4 py-3 font-medium">{inv.email}</td>
                  <td className={`px-4 py-3 capitalize ${statusTone(inv.status)}`}>{inv.status}</td>
                  <td className="px-4 py-3">{formatDateTime(inv.created_at)}</td>
                  <td className="px-4 py-3">{formatDateTime(inv.expires_at)}</td>
                  <td className="px-4 py-3 text-right">
                    {inv.status === 'pending' ? (
                      <button type="button" className="btn-danger" onClick={() => { setPendingRevoke(inv); setRevokeReason(''); setRevokeError(null) }}>Revoke</button>
                    ) : (
                      <span className="text-xs text-slate-400">—</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      ) : null}
      {result ? (
        <div className="mt-4 flex items-center justify-between text-sm text-slate-500 dark:text-slate-400">
          <span>Page {result.page} of {result.pages || 1} · {result.total} invitations</span>
          <span className="flex gap-2">
            <button type="button" className="btn-secondary" disabled={page <= 1 || loading} onClick={() => setPage((p) => Math.max(1, p - 1))}>Previous</button>
            <button type="button" className="btn-secondary" disabled={!result.pages || page >= result.pages || loading} onClick={() => setPage((p) => p + 1)}>Next</button>
          </span>
        </div>
      ) : null}
    </div>
  )
}
