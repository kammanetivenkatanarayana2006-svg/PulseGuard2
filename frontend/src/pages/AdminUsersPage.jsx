import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import PageHeader from '../components/PageHeader'
import { EmptyState, ErrorState, LoadingState, Notice } from '../components/States'
import { calls } from '../api/endpoints'
import { isCanceledError } from '../api/client'
import { formatDate } from './lib/format'

const PAGE_SIZE = 20

export default function AdminUsersPage() {
  const [search, setSearch] = useState('')
  const [role, setRole] = useState('')
  const [status, setStatus] = useState('')
  const [page, setPage] = useState(1)
  const [result, setResult] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [notice, setNotice] = useState(null)
  const [pending, setPending] = useState(null) // { user, action }
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [actionError, setActionError] = useState(null)
  const [reloadKey, setReloadKey] = useState(0)

  const load = useCallback(() => setReloadKey((k) => k + 1), [])

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError(null)
    const params = { page, page_size: PAGE_SIZE }
    if (search.trim()) params.search = search.trim()
    if (role) params.role = role
    if (status) params.status = status
    calls.adminUsers(params, { signal: controller.signal })
      .then((response) => setResult(response.data))
      .catch((err) => {
        if (!isCanceledError(err)) setError(err)
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [search, role, status, page, reloadKey])

  async function confirmPending() {
    if (!pending || !reason.trim()) return
    setBusy(true)
    setActionError(null)
    try {
      const payload = { reason: reason.trim() }
      if (pending.action === 'suspend') {
        await calls.adminSuspendUser(pending.user.id, payload)
        setNotice(`Suspended ${pending.user.username}. Their existing sessions were invalidated.`)
      } else {
        await calls.adminReactivateUser(pending.user.id, payload)
        setNotice(`Reactivated ${pending.user.username}.`)
      }
      setPending(null)
      setReason('')
      load()
    } catch (err) {
      setActionError(err)
    } finally {
      setBusy(false)
    }
  }

  const items = result?.items || []

  return (
    <div>
      <PageHeader title="User management" description="Search, filter, and manage registered accounts. Passwords and secrets are never shown." />
      {notice ? <Notice tone="success">{notice}</Notice> : null}
      <div className="card pg-hover-card mb-6 grid gap-3 p-4 sm:grid-cols-3">
        <label className="text-sm text-slate-600 dark:text-slate-300">
          Search
          <input
            className="input mt-1 w-full"
            type="search"
            value={search}
            placeholder="Username or email"
            onChange={(e) => { setSearch(e.target.value); setPage(1) }}
          />
        </label>
        <label className="text-sm text-slate-600 dark:text-slate-300">
          Role
          <select className="input mt-1 w-full" value={role} onChange={(e) => { setRole(e.target.value); setPage(1) }}>
            <option value="">All roles</option>
            <option value="user">User</option>
            <option value="admin">Admin</option>
          </select>
        </label>
        <label className="text-sm text-slate-600 dark:text-slate-300">
          Status
          <select className="input mt-1 w-full" value={status} onChange={(e) => { setStatus(e.target.value); setPage(1) }}>
            <option value="">All statuses</option>
            <option value="active">Active</option>
            <option value="suspended">Suspended</option>
          </select>
        </label>
      </div>

      {pending ? (
        <form
          className="card mb-6 border-rose-300 p-4 dark:border-rose-500/40"
          onSubmit={(e) => { e.preventDefault(); confirmPending() }}
          aria-label={`${pending.action} confirmation`}
        >
          <h2 className="text-base font-semibold text-slate-900 dark:text-white">
            {pending.action === 'suspend' ? 'Suspend' : 'Reactivate'} {pending.user.username}?
          </h2>
          <p className="mt-1 text-sm text-slate-500 dark:text-slate-400">
            {pending.action === 'suspend'
              ? 'The user will be signed out immediately and cannot log in until reactivated. This action is audited.'
              : 'The user will be able to log in again with a fresh session. This action is audited.'}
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
            <button type="button" className="btn-secondary" disabled={busy} onClick={() => { setPending(null); setReason(''); setActionError(null) }}>
              Cancel
            </button>
          </div>
        </form>
      ) : null}

      {loading ? <LoadingState label="Loading users…" /> : null}
      {!loading && error ? <ErrorState error={error} onRetry={load} title="Users could not be loaded" /> : null}
      {!loading && !error && items.length === 0 ? (
        <EmptyState title="No users match" description="Try a different search or clear the filters." />
      ) : null}
      {!loading && !error && items.length > 0 ? (
        <section className="card pg-hover-card overflow-x-auto p-0" aria-label="Registered users">
          <table className="w-full min-w-[720px] text-left text-sm">
            <thead>
              <tr className="border-b border-pg-border text-[11px] uppercase tracking-[0.14em] text-slate-500 dark:text-slate-400">
                <th className="px-4 py-3">User</th><th className="px-4 py-3">Role</th><th className="px-4 py-3">Status</th><th className="px-4 py-3">Joined</th><th className="px-4 py-3 text-right">Actions</th>
              </tr>
            </thead>
            <tbody>
              {items.map((user) => (
                <tr key={user.id} className="border-b border-pg-border last:border-0">
                  <td className="px-4 py-3">
                    <Link className="font-semibold text-cyan-700 hover:underline dark:text-cyan-300" to={`/admin/users/${user.id}`}>{user.username}</Link>
                    <span className="block text-xs text-slate-500 dark:text-slate-400">{user.email}</span>
                  </td>
                  <td className="px-4 py-3 capitalize">{user.role}</td>
                  <td className="px-4 py-3">
                    <span className={user.account_status === 'suspended' ? 'font-semibold text-rose-600 dark:text-rose-300' : 'font-semibold text-emerald-600 dark:text-emerald-300'}>
                      {user.account_status}
                    </span>
                  </td>
                  <td className="px-4 py-3">{formatDate(user.created_at)}</td>
                  <td className="px-4 py-3 text-right">
                    {user.account_status === 'suspended' ? (
                      <button type="button" className="btn-secondary" onClick={() => { setPending({ user, action: 'reactivate' }); setReason(''); setActionError(null) }}>Reactivate</button>
                    ) : (
                      <button type="button" className="btn-danger" onClick={() => { setPending({ user, action: 'suspend' }); setReason(''); setActionError(null) }}>Suspend</button>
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
          <span>Page {result.page} of {result.pages || 1} · {result.total} users</span>
          <span className="flex gap-2">
            <button type="button" className="btn-secondary" disabled={page <= 1 || loading} onClick={() => setPage((p) => Math.max(1, p - 1))}>Previous</button>
            <button type="button" className="btn-secondary" disabled={!result.pages || page >= result.pages || loading} onClick={() => setPage((p) => p + 1)}>Next</button>
          </span>
        </div>
      ) : null}
    </div>
  )
}
