import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { RefreshCw } from 'lucide-react'
import { calls } from '../api/endpoints'
import { getApiError, isCanceledError } from '../api/client'
import { EmptyState, ErrorState, Skeleton } from '../components/States'
import PageHeader from '../components/PageHeader'
import StatusBadge from '../components/StatusBadge'
import { formatDateTime, formatDuration } from './lib/format'

export default function IncidentsPage() {
  const [incidents, setIncidents] = useState([])
  const [monitors, setMonitors] = useState([])
  const [filters, setFilters] = useState({ status: '', monitor_id: '' })
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)

  const load = useCallback(async (opts) => {
    setLoading(true)
    setError(null)
    let canceled = false
    try {
      const params = {}
      if (filters.status) params.status = filters.status
      if (filters.monitor_id) params.monitor_id = filters.monitor_id
      // listMonitors({}) is filter-independent: the shared cache serves
      // it across filter changes/navigation within its TTL.
      const [incidentResponse, monitorResponse] = await Promise.all([
        calls.listIncidents(params, opts),
        calls.listMonitors({}, opts),
      ])
      setIncidents(incidentResponse.data)
      setMonitors(monitorResponse.data)
    } catch (err) {
      if (isCanceledError(err)) canceled = true
      else setError(getApiError(err))
    } finally {
      if (!canceled) setLoading(false)
    }
  }, [filters])

  useEffect(() => {
    const controller = new AbortController()
    load({ signal: controller.signal })
    return () => controller.abort()
  }, [load])

  const monitorName = (id) => monitors.find((monitor) => monitor.id === id)?.name || id

  return (
    <div>
      <PageHeader title="Incidents" description="Review downtime and recovery across your monitors." />

      <div className="card mb-4 flex flex-col gap-3 p-3 sm:flex-row sm:items-center">
        <select className="input sm:w-48" value={filters.status} onChange={(event) => setFilters((current) => ({ ...current, status: event.target.value }))} aria-label="Filter incident status">
          <option value="">All statuses</option>
          <option value="OPEN">Open</option>
          <option value="RESOLVED">Resolved</option>
        </select>
        <select className="input sm:w-64" value={filters.monitor_id} onChange={(event) => setFilters((current) => ({ ...current, monitor_id: event.target.value }))} aria-label="Filter by monitor">
          <option value="">All monitors</option>
          {monitors.map((monitor) => (
            <option key={monitor.id} value={monitor.id}>{monitor.name}</option>
          ))}
        </select>
        <button type="button" className="btn-secondary sm:ml-auto" onClick={() => load({ force: true })}>
          <RefreshCw className="h-4 w-4" aria-hidden="true" /> Refresh
        </button>
      </div>

      {loading ? (
        <div className="space-y-3">{Array.from({ length: 4 }).map((_, index) => <Skeleton key={index} className="h-16" />)}</div>
      ) : error ? (
        <div className="card"><ErrorState error={error} onRetry={() => load({ force: true })} /></div>
      ) : incidents.length === 0 ? (
        <div className="card">
          <EmptyState
            title={filters.status || filters.monitor_id ? 'No incidents match these filters' : 'No incidents recorded'}
            description={filters.status || filters.monitor_id ? 'Try clearing the filters.' : 'Incidents appear after consecutive failed checks cross a monitor threshold.'}
          />
        </div>
      ) : (
        <div className="card pg-hover-card pg-hover-card--flat min-w-0 overflow-hidden">
          <div className="overflow-x-auto">
            <table className="table-base min-w-[640px]">
              <thead><tr><th>Incident</th><th>Monitor</th><th>Status</th><th>Started</th><th>Ended</th><th>Downtime</th></tr></thead>
              <tbody>
                {incidents.map((incident) => (
                  <tr key={incident.id}>
                    <td><Link to={`/incidents/${incident.id}`} className="font-medium text-slate-900 hover:text-brand-700 dark:text-slate-100 dark:hover:text-cyan-300">Incident {incident.id.slice(-6)}</Link></td>
                    <td className="max-w-xs truncate text-sm">{monitorName(incident.monitor_id)}</td>
                    <td><StatusBadge status={incident.status} /></td>
                    <td className="pg-tabular whitespace-nowrap text-sm">{formatDateTime(incident.start_time)}</td>
                    <td className="pg-tabular whitespace-nowrap text-sm">{incident.end_time ? formatDateTime(incident.end_time) : 'Ongoing'}</td>
                    <td className="pg-tabular whitespace-nowrap text-sm">{incident.downtime_seconds !== null ? formatDuration(incident.downtime_seconds) : 'Ongoing'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
      <p className="mt-3 text-xs text-slate-500 dark:text-slate-400">The backend returns the complete caller-scoped incident list; pagination is not implemented.</p>
    </div>
  )
}
