import { useCallback, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { Pause, Play, RefreshCw, Search, Trash2, Zap } from 'lucide-react'
import { calls } from '../api/endpoints'
import { getApiError, isCanceledError } from '../api/client'
import { EmptyState, ErrorState, Notice, Skeleton } from '../components/States'
import PageHeader from '../components/PageHeader'
import StatusBadge from '../components/StatusBadge'
import ConfirmDialog from '../components/ConfirmDialog'
import { formatDateTime, formatMs } from './lib/format'
import { retryMessage, useRetryAfter } from './lib/retryAfter'

export default function MonitorsPage() {
  const [monitors, setMonitors] = useState([])
  // phase: loading | ready | unavailable. `counts`/`confirmedIds` are only
  // populated by a successful incidents response; retained values after a
  // later failure are explicitly rendered as stale, never as fresh zero.
  const [incidentState, setIncidentState] = useState({ phase: 'loading', counts: {}, confirmedIds: [], everLoaded: false })
  const incidentRequestId = useRef(0)
  const monitorsRef = useRef([])
  const [filters, setFilters] = useState({ status: '' })
  const [search, setSearch] = useState('')
  const [debouncedSearch, setDebouncedSearch] = useState('')
  const requestId = useRef(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [notice, setNotice] = useState(null)
  const [busyId, setBusyId] = useState(null)
  const [pendingDelete, setPendingDelete] = useState(null)
  const retrySeconds = useRetryAfter(notice?.retryAfter, notice)
  const rateLimited = (retrySeconds ?? 0) > 0

  useEffect(() => {
    const timer = setTimeout(() => setDebouncedSearch(search.trim()), 400)
    return () => clearTimeout(timer)
  }, [search])

  const loadIncidentCounts = useCallback(async (opts) => {
    const currentIncidentRequest = ++incidentRequestId.current
    setIncidentState((previous) => ({ ...previous, phase: 'loading' }))
    try {
      const inc = await calls.listIncidents({ status: 'OPEN' }, opts)
      if (currentIncidentRequest !== incidentRequestId.current || opts?.signal?.aborted) return false
      const counts = {}
      for (const item of inc.data || []) counts[item.monitor_id] = (counts[item.monitor_id] || 0) + 1
      setIncidentState({
        phase: 'ready',
        counts,
        confirmedIds: monitorsRef.current.map((monitor) => monitor.id),
        everLoaded: true,
      })
      return true
    } catch (err) {
      if (currentIncidentRequest !== incidentRequestId.current || isCanceledError(err) || opts?.signal?.aborted) return false
      // Failure means unknown, never zero. Retain only previously confirmed
      // counts (rendered as stale); do not discard the monitor list.
      setIncidentState((previous) => ({ ...previous, phase: 'unavailable' }))
      return false
    }
  }, [])

  const load = useCallback(async (opts) => {
    const currentRequest = ++requestId.current
    setLoading(true)
    setError(null)
    try {
      const params = {}
      if (filters.status) params.status = filters.status
      if (debouncedSearch) params.q = debouncedSearch
      const response = await calls.listMonitors(params, opts)
      if (currentRequest !== requestId.current) return
      const nextMonitors = response.data || []
      monitorsRef.current = nextMonitors
      setMonitors(nextMonitors)
      const currentIds = new Set(nextMonitors.map((monitor) => monitor.id))
      setIncidentState((previous) => ({
        ...previous,
        counts: Object.fromEntries(Object.entries(previous.counts).filter(([id]) => currentIds.has(id))),
        confirmedIds: previous.confirmedIds.filter((id) => currentIds.has(id)),
      }))
      // Active incidents per monitor from the real incidents API. This is
      // independent of the monitor list: failure leaves counts unknown
      // (loading/unavailable/stale) rather than failing the list or showing 0.
      void loadIncidentCounts(opts)
    } catch (err) {
      if (!isCanceledError(err) && currentRequest === requestId.current) setError(getApiError(err))
    } finally {
      if (currentRequest === requestId.current) setLoading(false)
    }
  }, [debouncedSearch, filters.status, loadIncidentCounts])

  useEffect(() => {
    const controller = new AbortController()
    load({ signal: controller.signal })
    return () => {
      incidentRequestId.current += 1
      controller.abort()
    }
  }, [load])

  const runAction = async (monitor, action) => {
    setBusyId(monitor.id)
    setNotice(null)
    try {
      if (action === 'check') await calls.checkMonitorNow(monitor.id)
      if (action === 'pause') await calls.pauseMonitor(monitor.id)
      if (action === 'resume') await calls.resumeMonitor(monitor.id)
      await load()
    } catch (err) {
      const info = getApiError(err)
      if (info.status === 503) {
        await load({ force: true })
        setNotice({ tone: 'warning', text: `${info.message} The monitor state was refreshed.`, retryAfter: info.retryAfter })
      } else {
        setNotice({ tone: 'error', text: info.message, retryAfter: info.retryAfter })
      }
    } finally {
      setBusyId(null)
    }
  }

  const deleteMonitor = async () => {
    if (!pendingDelete) return
    setBusyId(pendingDelete.id)
    try {
      await calls.deleteMonitor(pendingDelete.id)
      setPendingDelete(null)
      await load()
    } catch (err) {
      const info = getApiError(err)
      setPendingDelete(null)
      if (info.status === 503) {
        await load({ force: true })
        setNotice({ tone: 'warning', text: `${info.message} The monitor list was refreshed.`, retryAfter: info.retryAfter })
      } else {
        setNotice({ tone: 'error', text: info.message, retryAfter: info.retryAfter })
      }
    } finally {
      setBusyId(null)
    }
  }

  const renderIncidentCount = (monitor) => {
    const confirmed = incidentState.confirmedIds.includes(monitor.id)
    const count = incidentState.counts[monitor.id] ?? 0
    const retry = incidentState.phase === 'unavailable' ? (
      <button
        type="button"
        className="ml-2 text-xs font-medium text-brand-700 hover:underline dark:text-brand-300"
        onClick={() => loadIncidentCounts({ force: true })}
        aria-label={`Retry loading active incidents for ${monitor.name}`}
      >
        Retry
      </button>
    ) : null
    if (incidentState.phase === 'ready' && confirmed) return <>{count}</>
    if (confirmed) {
      return (
        <>
          {count}
          <span className="text-xs text-slate-500 dark:text-slate-400"> (stale)</span>
          {retry}
        </>
      )
    }
    if (incidentState.phase === 'loading') {
      return (
        <span role="status" aria-label={`Loading active incidents for ${monitor.name}`}>
          <Skeleton className="h-4 w-8" />
          <span className="sr-only">Loading active incidents</span>
        </span>
      )
    }
    return (
      <>
        <span aria-label={`Active incidents unavailable for ${monitor.name}`}>Unavailable</span>
        {retry}
      </>
    )
  }

  return (
    <div>
      <PageHeader
        title="Monitors"
        description="Manage every endpoint you are monitoring."
        actions={
          <Link to="/monitors/new" className="btn-primary">
            Create monitor
          </Link>
        }
      />

      {notice ? (
        <div className="mb-4">
          <Notice tone={notice.tone}>{notice.text}{retryMessage(retrySeconds)}</Notice>
        </div>
      ) : null}

      <div className="card mb-4 flex flex-col gap-3 p-3 sm:flex-row sm:items-center">
        <div className="relative flex-1">
          <Search className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-400" aria-hidden="true" />
          <input
            className="input pl-9"
            placeholder="Search by name or URL"
            value={search}
            onChange={(event) => {
              requestId.current += 1
              setSearch(event.target.value)
            }}
            aria-label="Search monitors"
          />
        </div>
        <select
          className="input sm:w-44"
          value={filters.status}
          onChange={(event) => {
            requestId.current += 1
            setFilters((current) => ({ ...current, status: event.target.value }))
          }}
          aria-label="Filter by status"
        >
          <option value="">All statuses</option>
          <option value="UP">UP</option>
          <option value="DOWN">DOWN</option>
          <option value="PAUSED">PAUSED</option>
        </select>
        <button type="button" className="btn-secondary" onClick={() => load({ force: true })} disabled={rateLimited}>
          <RefreshCw className="h-4 w-4" aria-hidden="true" /> Refresh
        </button>
      </div>

      {loading ? (
        <div className="space-y-3">
          {Array.from({ length: 4 }).map((_, index) => (
            <Skeleton key={index} className="h-16" />
          ))}
        </div>
      ) : error ? (
        <div className="card">
          <ErrorState error={error} onRetry={() => load({ force: true })} />
        </div>
      ) : monitors.length === 0 ? (
        <div className="card">
          <EmptyState
            title={filters.status || search ? 'No monitors match these filters' : 'No monitors yet'}
            description={
              filters.status || search
                ? 'Try clearing the search or status filter.'
                : 'Create your first monitor to start receiving uptime and latency data.'
            }
            action={
              filters.status || search ? (
                <button type="button" className="btn-secondary" onClick={() => { requestId.current += 1; setFilters({ status: '' }); setSearch('') }}>
                  Clear filters
                </button>
              ) : (
                <Link to="/monitors/new" className="btn-primary">
                  Create monitor
                </Link>
              )
            }
          />
        </div>
      ) : (
        <div className="card pg-hover-card pg-hover-card--flat min-w-0 overflow-hidden">
          <div className="overflow-x-auto">
            <table className="table-base min-w-[720px]">
              <thead>
                <tr>
                  <th>Monitor</th>
                  <th>Status</th>
                  <th>Interval</th>
                  <th>Last checked</th>
                  <th>Latency</th>
                  <th>Active incidents</th>
                  <th className="text-right">Actions</th>
                </tr>
              </thead>
              <tbody>
                {monitors.map((monitor) => (
                  <tr key={monitor.id}>
                    <td>
                      <Link to={`/monitors/${monitor.id}`} className="font-medium text-slate-900 hover:text-brand-700 dark:text-slate-100 dark:hover:text-cyan-300">
                        {monitor.name}
                      </Link>
                      <p className="max-w-xs truncate text-xs text-slate-500 dark:text-slate-400">{monitor.url}</p>
                    </td>
                    <td>
                      <StatusBadge status={monitor.status} />
                    </td>
                    <td className="pg-tabular whitespace-nowrap text-sm">{monitor.interval_minutes} min</td>
                    <td className="pg-tabular whitespace-nowrap text-sm">{formatDateTime(monitor.last_checked_at)}</td>
                    <td className="pg-tabular whitespace-nowrap text-sm">{formatMs(monitor.last_latency_ms)}</td>
                    <td className="pg-tabular whitespace-nowrap text-sm">{renderIncidentCount(monitor)}</td>
                    <td>
                      <div className="flex flex-wrap justify-end gap-1.5">
                        <Link to={`/monitors/${monitor.id}/edit`} className="btn-secondary px-2 py-1.5 text-xs">
                          Edit
                        </Link>
                        <button
                          type="button"
                          className="btn-secondary px-2 py-1.5 text-xs"
                          onClick={() => runAction(monitor, 'check')}
                          disabled={busyId === monitor.id || monitor.status === 'PAUSED'}
                          title={monitor.status === 'PAUSED' ? 'Resume before checking' : 'Check now'}
                        >
                          <Zap className="h-3.5 w-3.5" aria-hidden="true" /> Check
                        </button>
                        {monitor.status === 'PAUSED' ? (
                          <button type="button" className="btn-secondary px-2 py-1.5 text-xs" onClick={() => runAction(monitor, 'resume')} disabled={busyId === monitor.id}>
                            <Play className="h-3.5 w-3.5" aria-hidden="true" /> Resume
                          </button>
                        ) : (
                          <button type="button" className="btn-secondary px-2 py-1.5 text-xs" onClick={() => runAction(monitor, 'pause')} disabled={busyId === monitor.id}>
                            <Pause className="h-3.5 w-3.5" aria-hidden="true" /> Pause
                          </button>
                        )}
                        <button type="button" className="btn-danger px-2 py-1.5 text-xs" onClick={() => setPendingDelete(monitor)} disabled={busyId === monitor.id}>
                          <Trash2 className="h-3.5 w-3.5" aria-hidden="true" /> Delete
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      <ConfirmDialog
        open={Boolean(pendingDelete)}
        title="Delete monitor?"
        description={
          pendingDelete
            ? `Deleting ${pendingDelete.name} also removes its ping logs, incidents, and notification history. This cannot be undone.`
            : ''
        }
        confirmLabel="Delete monitor"
        onConfirm={deleteMonitor}
        onCancel={() => setPendingDelete(null)}
        busy={Boolean(pendingDelete) && busyId === pendingDelete.id}
      />
    </div>
  )
}
