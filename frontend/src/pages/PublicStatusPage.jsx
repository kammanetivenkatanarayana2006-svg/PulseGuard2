import { useCallback, useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { Activity, AlertTriangle, CheckCircle2, MinusCircle, RefreshCw } from 'lucide-react'
import { calls } from '../api/endpoints'
import { getApiError, isCanceledError } from '../api/client'
import { EmptyState, ErrorState, LoadingState } from '../components/States'
import StatusBadge from '../components/StatusBadge'
import { formatDateTime, formatDuration, formatPercent } from './lib/format'
import { retryMessage, useRetryAfter } from './lib/retryAfter'

/* Reusable daily-uptime bars. Renders ONLY when the API actually
   returns per-day aggregates (e.g. daily_uptime / uptime_history);
   never fabricates history. Missing days are labelled unavailable. */
export function UptimeBars({ days }) {
  if (!Array.isArray(days) || days.length === 0) {
    return <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">Historical uptime bars are not available from the API for this period yet.</p>
  }
  return (
    <div className="mt-2">
      <div className="flex gap-1" role="img" aria-label={`Daily uptime for ${days.length} days`}>
        {days.map((day, i) => {
          const v = typeof day.uptime_percentage === 'number' ? day.uptime_percentage : null
          const color = v === null ? 'bg-slate-300 dark:bg-slate-600' : v >= 99 ? 'bg-emerald-500' : v >= 90 ? 'bg-amber-500' : 'bg-rose-500'
          return (
            <span key={day.date || i} title={`${day.date || ''}: ${v === null ? 'No data' : `${v.toFixed(1)}%`}`} className={`h-8 flex-1 rounded-sm ${color} ${v === null ? 'opacity-50' : ''}`} />
          )
        })}
      </div>
      <p className="mt-1 text-xs text-slate-500">Each bar is one day from API aggregates; grey = no data recorded.</p>
    </div>
  )
}

export default function PublicStatusPage() {
  const { username } = useParams()
  const [windowValue, setWindowValue] = useState('24h')
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const retrySeconds = useRetryAfter(error?.retryAfter, error)
  const rateLimited = (retrySeconds ?? 0) > 0

  const load = useCallback(async (opts) => {
    setLoading(true)
    setError(null)
    try {
      const response = await calls.publicStatus(username, { window: windowValue }, opts)
      setData(response.data)
    } catch (err) {
      if (!isCanceledError(err)) setError(getApiError(err))
    } finally {
      if (!opts?.signal?.aborted) setLoading(false)
    }
  }, [username, windowValue])

  useEffect(() => {
    const controller = new AbortController()
    load({ signal: controller.signal })
    return () => controller.abort()
  }, [load])

  const monitors = data?.monitors || []
  const downCount = monitors.filter((monitor) => monitor.status === 'DOWN').length
  const overall = downCount
    ? { label: 'Some systems are experiencing issues', tone: 'down', icon: AlertTriangle }
    : monitors.length
      ? { label: 'All systems operational', tone: 'up', icon: CheckCircle2 }
      : { label: 'No public monitors are currently shared', tone: 'empty', icon: MinusCircle }
  const OverallIcon = overall.icon

  return (
    <div className="min-h-screen bg-slate-50 dark:bg-obsidian-950">
      <header className="border-b border-pg-border bg-white/90 backdrop-blur dark:bg-obsidian-900/85">
        <div className="mx-auto flex max-w-5xl items-center justify-between px-4 py-4">
          <Link to="/" className="flex items-center gap-2.5">
            <span className="rounded-xl bg-gradient-to-br from-cyan-400 to-blue-600 p-2 text-white shadow-[0_0_18px_rgba(34,211,238,0.35)]"><Activity className="h-5 w-5" aria-hidden="true" /></span>
            <div>
              <p className="font-bold tracking-tight text-slate-900 dark:text-white">PulseGuard</p>
              <p className="text-[10px] font-medium uppercase tracking-[0.14em] text-slate-400">Monitor · Detect · Recover</p>
            </div>
          </Link>
          <div className="flex items-center gap-1 rounded-xl border border-pg-border p-1">
            {['24h', '7d'].map((value) => (
              <button key={value} type="button" className={value === windowValue ? 'btn-primary px-2.5 py-1.5 text-xs' : 'btn-secondary border-0 px-2.5 py-1.5 text-xs'} onClick={() => setWindowValue(value)}>
                {value}
              </button>
            ))}
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-5xl px-4 py-8 sm:py-10">
        <div className="mb-6">
          <p className="text-xs font-semibold uppercase tracking-[0.16em] text-brand-700 dark:text-cyan-300">Public status</p>
          <h1 className="mt-2 text-3xl font-bold tracking-tight text-slate-900 dark:text-white">{username}</h1>
          <p className="mt-1 text-sm text-slate-500 dark:text-slate-400">Live availability for monitors this account has explicitly shared.</p>
        </div>

        {loading ? (
          <LoadingState label="Loading public status…" />
        ) : error ? (
          <div className="card"><ErrorState error={{ ...error, message: `${error.message}${retryMessage(retrySeconds)}` }} onRetry={() => load({ force: true })} title={error.status === 404 ? 'Status page not found' : 'Unable to load status'} /></div>
        ) : (
          <>
            <section
              className={`mb-5 overflow-hidden rounded-3xl border p-6 shadow-card sm:p-8 ${
                overall.tone === 'down'
                  ? 'border-rose-200 bg-gradient-to-br from-rose-50 to-white dark:from-rose-950/30 dark:to-slate-900'
                  : overall.tone === 'up'
                    ? 'border-emerald-200 bg-gradient-to-br from-emerald-50 to-white dark:from-emerald-950/30 dark:to-slate-900'
                    : 'border-slate-200 bg-gradient-to-br from-slate-100 to-white dark:from-slate-800 dark:to-slate-900'
              }`}
              aria-live="polite"
            >
              <div className="flex flex-wrap items-center gap-4">
                <span className={`rounded-2xl p-3 ${overall.tone === 'down' ? 'bg-rose-100 text-rose-700 dark:bg-rose-500/15 dark:text-rose-300' : overall.tone === 'up' ? 'bg-emerald-100 text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300' : 'bg-slate-200 text-slate-600 dark:bg-slate-800 dark:text-slate-300'}`}>
                  <OverallIcon className="h-7 w-7" aria-hidden="true" />
                </span>
                <div>
                  <h2 className="text-xl font-bold text-slate-900 dark:text-white">{overall.label}</h2>
                  <p className="mt-0.5 text-sm text-slate-500">
                    {monitors.length ? `${monitors.length} public service${monitors.length === 1 ? '' : 's'} · last ${windowValue}` : 'The owner has not shared any monitors publicly.'}
                  </p>
                </div>
              </div>
            </section>

            {monitors.length === 0 ? (
              <div className="card">
                <EmptyState title="Quiet on the public front" description="No monitors are currently shared. Private configuration is never disclosed." />
              </div>
            ) : (
              <div className="space-y-3">
                {monitors.map((monitor) => {
                  const uptime = typeof monitor.uptime_percentage === 'number' ? Math.max(0, Math.min(100, monitor.uptime_percentage)) : null
                  return (
                    <article key={monitor.id} className="card p-5 transition hover:-translate-y-px hover:shadow-lg">
                      <div className="flex flex-wrap items-start justify-between gap-3">
                        <div>
                          <h2 className="text-base font-semibold text-slate-900 dark:text-white">{monitor.name}</h2>
                          <p className="break-all text-sm text-slate-500">{monitor.url}</p>
                        </div>
                        <StatusBadge status={monitor.status} />
                      </div>

                      <div className="mt-4">
                        <div className="mb-1.5 flex items-center justify-between text-xs">
                          <span className="font-semibold uppercase tracking-wide text-slate-500">Uptime · {windowValue}</span>
                          <span className="pg-tabular font-semibold text-slate-700 dark:text-slate-200">{formatPercent(monitor.uptime_percentage)}</span>
                        </div>
                        <div className="h-2 overflow-hidden rounded-full bg-slate-100 dark:bg-slate-800" role="img" aria-label={`Uptime ${formatPercent(monitor.uptime_percentage)}`}>
                          <div className={`h-full rounded-full ${uptime === null ? 'bg-slate-300' : uptime >= 99 ? 'bg-emerald-500' : uptime >= 90 ? 'bg-amber-500' : 'bg-rose-500'}`} style={{ width: `${uptime ?? 0}%` }} />
                        </div>
                      </div>

                      <div className="mt-4 grid gap-3 sm:grid-cols-2">
                        <div className="rounded-xl border border-slate-100 p-3 dark:border-slate-800">
                          <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">Active incidents</p>
                          {monitor.active_incidents.length === 0 ? (
                            <p className="mt-1 text-sm text-slate-600 dark:text-slate-300">None</p>
                          ) : (
                            monitor.active_incidents.map((incident) => (
                              <p key={incident.id} className="pg-tabular mt-1 text-sm font-medium text-rose-700 dark:text-rose-300">Started {formatDateTime(incident.start_time)}</p>
                            ))
                          )}
                        </div>
                        <div className="rounded-xl border border-slate-100 p-3 dark:border-slate-800">
                          <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">Latest recovery</p>
                          <p className="pg-tabular mt-1 text-sm text-slate-600 dark:text-slate-300">
                            {monitor.latest_recovery
                              ? `${formatDuration(monitor.latest_recovery.downtime_seconds)} · ${formatDateTime(monitor.latest_recovery.end_time)}`
                              : 'No recovery recorded'}
                          </p>
                        </div>
                        {monitor.last_checked_at ? (
                          <div className="rounded-xl border border-slate-100 p-3 dark:border-slate-800">
                            <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">Last checked</p>
                            <p className="pg-tabular mt-1 text-sm text-slate-600 dark:text-slate-300">{formatDateTime(monitor.last_checked_at)}</p>
                          </div>
                        ) : null}
                      </div>
                      <UptimeBars days={monitor.daily_uptime || monitor.uptime_history} />
                    </article>
                  )
                })}
              </div>
            )}
          </>
        )}

        <div className="mt-6 flex justify-center">
          <button type="button" className="btn-secondary" onClick={() => load({ force: true })} disabled={rateLimited}><RefreshCw className="h-4 w-4" aria-hidden="true" /> Refresh</button>
        </div>
      </main>
    </div>
  )
}
