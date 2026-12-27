import { useCallback, useEffect, useState } from 'react'
import PageHeader from '../components/PageHeader'
import { EmptyState, ErrorState, LoadingState } from '../components/States'
import { calls } from '../api/endpoints'
import { isCanceledError } from '../api/client'
import { formatDateTime } from './lib/format'

const PAGE_SIZE = 20

export default function AdminAuditLogsPage() {
  const [page, setPage] = useState(1)
  const [result, setResult] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [reloadKey, setReloadKey] = useState(0)
  const load = useCallback(() => setReloadKey((k) => k + 1), [])

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError(null)
    calls.adminAuditLogs({ page, page_size: PAGE_SIZE }, { signal: controller.signal })
      .then((response) => setResult(response.data))
      .catch((err) => {
        if (!isCanceledError(err)) setError(err)
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [page, reloadKey])

  const items = result?.items || []

  return (
    <div>
      <PageHeader title="Audit logs" description="Administrative actions, newest first. Records are read-only and never contain credentials." />
      {loading ? <LoadingState label="Loading audit logs…" /> : null}
      {!loading && error ? <ErrorState error={error} onRetry={load} title="Audit logs could not be loaded" /> : null}
      {!loading && !error && items.length === 0 ? (
        <EmptyState title="No audit events yet" description="Bootstrap, suspension, reactivation, and role-change events will appear here." />
      ) : null}
      {!loading && !error && items.length > 0 ? (
        <section className="card pg-hover-card overflow-x-auto p-0" aria-label="Audit events">
          <table className="w-full min-w-[760px] text-left text-sm">
            <thead>
              <tr className="border-b border-pg-border text-[11px] uppercase tracking-[0.14em] text-slate-500 dark:text-slate-400">
                <th className="px-4 py-3">Time</th><th className="px-4 py-3">Event</th><th className="px-4 py-3">Actor</th><th className="px-4 py-3">Target</th><th className="px-4 py-3">Reason</th>
              </tr>
            </thead>
            <tbody>
              {items.map((item) => (
                <tr key={item.id} className="border-b border-pg-border last:border-0">
                  <td className="whitespace-nowrap px-4 py-3">{formatDateTime(item.created_at)}</td>
                  <td className="px-4 py-3 font-medium">{item.event_type}</td>
                  <td className="px-4 py-3 font-mono text-xs">{item.actor_id ?? '—'}</td>
                  <td className="px-4 py-3 font-mono text-xs">{item.target_user_id ?? '—'}</td>
                  <td className="px-4 py-3">{item.reason || '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      ) : null}
      {result ? (
        <div className="mt-4 flex items-center justify-between text-sm text-slate-500 dark:text-slate-400">
          <span>Page {result.page} of {result.pages || 1} · {result.total} events</span>
          <span className="flex gap-2">
            <button type="button" className="btn-secondary" disabled={page <= 1 || loading} onClick={() => setPage((p) => Math.max(1, p - 1))}>Previous</button>
            <button type="button" className="btn-secondary" disabled={!result.pages || page >= result.pages || loading} onClick={() => setPage((p) => p + 1)}>Next</button>
          </span>
        </div>
      ) : null}
    </div>
  )
}
