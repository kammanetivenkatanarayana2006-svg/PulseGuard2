import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Activity, Database, HeartPulse, Shield, TriangleAlert, Users } from 'lucide-react'
import PageHeader from '../components/PageHeader'
import { ErrorState, LoadingState } from '../components/States'
import { calls } from '../api/endpoints'
import { isCanceledError } from '../api/client'
import { formatDateTime } from './lib/format'

const CARDS = [
  ['Total registered users', 'total_users'],
  ['Active users', 'active_users'],
  ['Suspended users', 'suspended_users'],
  ['Administrators', 'total_admins'],
  ['Total monitors', 'total_monitors'],
  ['Active monitors', 'active_monitors'],
  ['Open incidents', 'open_incidents'],
  ['Resolved incidents', 'resolved_incidents'],
  ['Registrations (7d)', 'recent_registrations_7d'],
]

function healthTone(status) {
  if (status === 'healthy') return 'border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
  if (status === 'unavailable') return 'border-rose-500/40 bg-rose-500/10 text-rose-700 dark:text-rose-300'
  return 'border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300'
}

export default function AdminDashboardPage() {
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [reloadKey, setReloadKey] = useState(0)

  const load = useCallback(() => setReloadKey((k) => k + 1), [])

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError(null)
    calls.adminDashboard({ signal: controller.signal })
      .then((response) => setData(response.data))
      .catch((err) => {
        if (!isCanceledError(err)) setError(err)
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [reloadKey])

  return (
    <div>
      <PageHeader
        title="Admin dashboard"
        description="Platform-wide metrics from the live database. No placeholder values are shown."
        actions={<Link className="btn-secondary" to="/admin/health"><HeartPulse className="h-4 w-4" aria-hidden="true" /> System health</Link>}
      />
      {loading ? <LoadingState label="Loading admin metrics…" /> : null}
      {!loading && error ? <ErrorState error={error} onRetry={load} title="Admin metrics unavailable" /> : null}
      {!loading && !error && data ? (
        <>
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
            {CARDS.map(([label, key]) => (
              <div key={key} className="card pg-hover-card p-5">
                <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-slate-500 dark:text-slate-400">{label}</p>
                <p className="mt-2 text-3xl font-semibold tabular-nums text-slate-900 dark:text-white">{data[key]}</p>
              </div>
            ))}
          </div>
          <section className="card pg-hover-card mt-6 p-5" aria-label="Service health summary">
            <h2 className="flex items-center gap-2 text-base font-semibold text-slate-900 dark:text-white">
              <Shield className="h-5 w-5 text-cyan-600 dark:text-cyan-300" aria-hidden="true" /> Service health
            </h2>
            <div className="mt-4 flex flex-wrap gap-2">
              <span className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-semibold ${healthTone(data.backend_health)}`}>
                <Activity className="h-3.5 w-3.5" aria-hidden="true" /> Backend: {data.backend_health}
              </span>
              <span className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-semibold ${healthTone(data.database_health)}`}>
                <Database className="h-3.5 w-3.5" aria-hidden="true" /> Database: {data.database_health}
              </span>
              <span className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-semibold ${healthTone(data.scheduler_health)}`}>
                <TriangleAlert className="h-3.5 w-3.5" aria-hidden="true" /> Scheduler: {data.scheduler_health}
              </span>
            </div>
            <div className="mt-4 flex flex-wrap gap-2">
              <Link className="btn-secondary" to="/admin/users"><Users className="h-4 w-4" aria-hidden="true" /> Manage users</Link>
              <Link className="btn-secondary" to="/admin/audit-logs">View audit logs</Link>
            </div>
            <p className="mt-3 text-xs text-slate-500 dark:text-slate-400">Counts are queried from the database when this page loads ({formatDateTime(new Date())}).</p>
          </section>
        </>
      ) : null}
    </div>
  )
}
