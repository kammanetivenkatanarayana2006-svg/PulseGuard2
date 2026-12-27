import { useCallback, useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { ArrowLeft, ExternalLink } from 'lucide-react'
import { calls } from '../api/endpoints'
import { getApiError, isCanceledError } from '../api/client'
import { ErrorState, LoadingState } from '../components/States'
import PageHeader from '../components/PageHeader'
import StatusBadge from '../components/StatusBadge'
import { formatDateTime, formatDuration } from './lib/format'
import { IncidentIntelligenceSection } from '../components/AiopsSections'

export default function IncidentDetailPage() {
  const { id } = useParams()
  const [incident, setIncident] = useState(null)
  const [monitor, setMonitor] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)

  const load = useCallback(async (opts) => {
    setLoading(true)
    setError(null)
    let canceled = false
    try {
      const response = await calls.getIncident(id, opts)
      setIncident(response.data)
      if (response.data.monitor_id) {
        const monitorResponse = await calls.getMonitor(response.data.monitor_id, opts).catch(() => null)
        setMonitor(monitorResponse?.data || null)
      }
    } catch (err) {
      if (isCanceledError(err)) canceled = true
      else setError(getApiError(err))
    } finally {
      if (!canceled) setLoading(false)
    }
  }, [id])

  useEffect(() => {
    const controller = new AbortController()
    load({ signal: controller.signal })
    return () => controller.abort()
  }, [load])

  if (loading) return <LoadingState label="Loading incident…" />
  if (error) {
    return <div className="card"><ErrorState error={error} onRetry={() => load({ force: true })} /></div>
  }

  const resolved = incident.status === 'RESOLVED'
  return (
    <div>
      <PageHeader
        title={`Incident ${incident.id.slice(-6)}`}
        description="Downtime and recovery timeline for one monitor incident."
        actions={<Link to="/incidents" className="btn-secondary"><ArrowLeft className="h-4 w-4" aria-hidden="true" /> Back</Link>}
      />

      <div className="grid gap-4 lg:grid-cols-3">
        <section className="card pg-hover-card p-5 lg:col-span-2">
          <div className="mb-4 flex items-center gap-3">
            <StatusBadge status={incident.status} />
            {monitor ? (
              <Link to={`/monitors/${monitor.id}`} className="inline-flex items-center gap-1 text-sm font-medium text-brand-700 hover:underline dark:text-cyan-300">
                {monitor.name} <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
              </Link>
            ) : (
              <span className="text-sm text-slate-500 dark:text-slate-400">Monitor unavailable</span>
            )}
          </div>
          <dl className="grid gap-4 sm:grid-cols-2">
            <div><dt className="text-xs font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400">Started</dt><dd className="pg-tabular mt-1 text-sm text-slate-800 dark:text-slate-100">{formatDateTime(incident.start_time)}</dd></div>
            <div><dt className="text-xs font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400">Ended</dt><dd className="pg-tabular mt-1 text-sm text-slate-800 dark:text-slate-100">{incident.end_time ? formatDateTime(incident.end_time) : 'Ongoing'}</dd></div>
            <div><dt className="text-xs font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400">Downtime</dt><dd className="pg-tabular mt-1 text-sm text-slate-800 dark:text-slate-100">{resolved ? formatDuration(incident.downtime_seconds) : 'Ongoing'}</dd></div>
            <div><dt className="text-xs font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400">Resolved at</dt><dd className="pg-tabular mt-1 text-sm text-slate-800 dark:text-slate-100">{formatDateTime(incident.resolved_at)}</dd></div>
          </dl>
        </section>

        <section className="card pg-hover-card p-5">
          <h2 className="text-base font-semibold text-slate-900 dark:text-white">Timeline</h2>
          <ol className="mt-4 space-y-4 text-sm">
            <li className="flex gap-3"><span className="mt-1 h-2.5 w-2.5 shrink-0 rounded-full bg-rose-500" aria-hidden="true" /><div><p className="font-medium text-slate-800 dark:text-slate-100">Failure streak began</p><p className="pg-tabular text-xs text-slate-500 dark:text-slate-400">{formatDateTime(incident.start_time)}</p></div></li>
            <li className="flex gap-3"><span className="mt-1 h-2.5 w-2.5 shrink-0 rounded-full bg-amber-500" aria-hidden="true" /><div><p className="font-medium text-slate-800 dark:text-slate-100">Incident confirmed</p><p className="text-xs text-slate-500 dark:text-slate-400">After the consecutive-failure threshold</p></div></li>
            <li className="flex gap-3"><span className={`mt-1 h-2.5 w-2.5 shrink-0 rounded-full ${resolved ? 'bg-emerald-500' : 'bg-slate-300 dark:bg-slate-600'}`} aria-hidden="true" /><div><p className="font-medium text-slate-800 dark:text-slate-100">Recovery</p><p className="pg-tabular text-xs text-slate-500 dark:text-slate-400">{resolved ? formatDateTime(incident.end_time) : 'Waiting for a non-failed check'}</p></div></li>
          </ol>
        </section>
      </div>

      <IncidentIntelligenceSection incidentId={incident.id} />

      <p className="mt-4 text-xs text-slate-500 dark:text-slate-400">
        Notification delivery history is available on the Notification history page.
      </p>
    </div>
  )
}
