import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { RefreshCw } from 'lucide-react'
import { calls } from '../api/endpoints'
import { getApiError, isCanceledError } from '../api/client'
import { EmptyState, ErrorState, Notice, Skeleton } from '../components/States'
import PageHeader from '../components/PageHeader'
import StatusBadge from '../components/StatusBadge'
import { formatDateTime } from './lib/format'
import { Badge } from '../components/ui'

const PAGE_SIZE = 20

/* Prompt 4 Phase 5: read-only notification history over the existing
   GET /api/notifications contract. No retry actions — the backend has
   no safe authorized retry endpoint, and delivery semantics (fenced
   leases, at-most-once, eligibility snapshots) are untouched. */
export default function NotificationsPage() {
  const [data, setData] = useState(null)
  const [monitors, setMonitors] = useState([])
  const [filters, setFilters] = useState({ status: '', channel: '', event: '' })
  const [offset, setOffset] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)

  const load = useCallback(async (opts) => {
    setLoading(true)
    setError(null)
    let canceled = false
    try {
      const params = { limit: PAGE_SIZE, offset }
      if (filters.status) params.status = filters.status
      if (filters.channel) params.channel = filters.channel
      if (filters.event) params.event = filters.event
      // Monitor names are filter/pagination-independent: served from the
      // shared cache within its TTL instead of refetching per page turn.
      const [response, monitorResponse] = await Promise.all([
        calls.notifications(params, opts),
        calls.listMonitors({}, opts).catch(() => null),
      ])
      setData(response.data)
      if (monitorResponse) setMonitors(monitorResponse.data || [])
    } catch (err) {
      if (isCanceledError(err)) canceled = true
      else setError(getApiError(err))
    } finally {
      if (!canceled) setLoading(false)
    }
  }, [filters, offset])

  useEffect(() => {
    const controller = new AbortController()
    load({ signal: controller.signal })
    return () => controller.abort()
  }, [load])

  const monitorName = useCallback((id) => monitors.find((m) => m.id === id)?.name || null, [monitors])
  const applyFilter = (patch) => { setOffset(0); setFilters((c) => ({ ...c, ...patch })) }

  return (
    <div>
      <PageHeader
        title="Notification history"
        description="Delivery attempts for downtime and recovery alerts across email, Telegram, and webhooks. Webhook recipients are redacted by the API."
        actions={<button type="button" className="btn-secondary" onClick={() => load({ force: true })}><RefreshCw className="h-4 w-4" aria-hidden="true" /> Refresh</button>}
      />

      <div className="card mb-4 flex flex-col gap-3 p-3 sm:flex-row sm:items-center">
        <select className="input sm:w-44" value={filters.status} onChange={(e) => applyFilter({ status: e.target.value })} aria-label="Filter by delivery status">
          <option value="">All statuses</option><option value="pending">Pending</option><option value="sent">Sent</option><option value="failed">Failed</option>
        </select>
        <select className="input sm:w-44" value={filters.channel} onChange={(e) => applyFilter({ channel: e.target.value })} aria-label="Filter by channel">
          <option value="">All channels</option><option value="email">Email</option><option value="telegram">Telegram</option><option value="webhook">Webhook</option>
        </select>
        <select className="input sm:w-44" value={filters.event} onChange={(e) => applyFilter({ event: e.target.value })} aria-label="Filter by event">
          <option value="">All events</option><option value="downtime">Downtime</option><option value="recovery">Recovery</option>
        </select>
      </div>

      {loading && !data ? (
        <div className="space-y-3" aria-busy="true">{Array.from({ length: 4 }).map((_, i) => <Skeleton key={i} className="h-16" />)}</div>
      ) : error ? (
        <div className="card"><ErrorState error={error} onRetry={() => load({ force: true })} /></div>
      ) : !data || data.items.length === 0 ? (
        <div className="card">
          <EmptyState
            title={filters.status || filters.channel || filters.event ? 'No notifications match these filters' : 'No notifications yet'}
            description={filters.status || filters.channel || filters.event ? 'Try clearing a filter.' : 'Notifications appear after incidents trigger alerts on your monitors.'}
          />
        </div>
      ) : (
        <div className="card pg-hover-card pg-hover-card--flat min-w-0 overflow-hidden" aria-busy={loading}>
          <div className="overflow-x-auto">
            <table className="table-base min-w-[760px]">
              <thead><tr><th>Event</th><th>Monitor</th><th>Channel</th><th>Recipient</th><th>Status</th><th>Created</th><th>Outcome</th></tr></thead>
              <tbody>
                {data.items.map((n) => {
                  const name = n.monitor_id ? monitorName(n.monitor_id) : null
                  return (
                    <tr key={n.id}>
                      <td><Badge tone={n.event === 'downtime' ? 'danger' : 'success'}>{n.event}</Badge></td>
                      <td className="max-w-44 truncate">
                        {n.monitor_id ? <Link to={`/monitors/${n.monitor_id}`} className="font-medium text-brand-700 hover:underline dark:text-cyan-300">{name || n.payload?.monitor_name || `Monitor ${n.monitor_id.slice(-6)}`}</Link> : '—'}
                      </td>
                      <td className="capitalize text-sm">{n.channel}</td>
                      <td className="text-sm text-slate-500 dark:text-slate-400">{n.recipient || '—'}</td>
                      <td><StatusBadge status={(n.status || '').toUpperCase()} /></td>
                      <td className="pg-tabular whitespace-nowrap text-sm">{formatDateTime(n.created_at)}</td>
                      <td className="max-w-56 text-sm text-slate-500 dark:text-slate-400">
                        {n.sent_at ? `Sent ${formatDateTime(n.sent_at)}` : n.error === 'delivery_outcome_unknown' ? (
                          <span className="flex flex-col items-start gap-1">
                            <Badge tone="warning">Outcome unknown</Badge>
                            <span className="text-xs text-amber-700 dark:text-amber-300">May or may not have been delivered — never counted as sent.</span>
                          </span>
                        ) : n.error ? <span className="text-rose-600 dark:text-rose-300" title={n.error}>{n.error}</span> : '—'}
                        {n.incident_id ? <> · <Link to={`/incidents/${n.incident_id}`} className="text-brand-700 hover:underline dark:text-cyan-300">Incident {String(n.incident_id).slice(-6)}</Link></> : null}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
          <div className="flex items-center justify-between px-4 py-3 text-sm text-slate-600 dark:text-slate-300">
            <span>{data.total} notification{data.total === 1 ? '' : 's'}{loading ? ' · refreshing…' : ''}</span>
            <div className="flex gap-2">
              <button type="button" className="btn-secondary" disabled={offset === 0 || loading} onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}>Previous</button>
              <button type="button" className="btn-secondary" disabled={!data.has_more || loading} onClick={() => setOffset(offset + PAGE_SIZE)}>Next</button>
            </div>
          </div>
        </div>
      )}
      {error && data ? <div className="mt-3"><Notice tone="error">{error.message}</Notice></div> : null}
    </div>
  )
}
