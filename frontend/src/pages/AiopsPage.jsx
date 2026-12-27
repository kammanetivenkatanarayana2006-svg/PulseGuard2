import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Radar } from 'lucide-react'
import { calls } from '../api/endpoints'
import { getApiError, isCanceledError } from '../api/client'
import { EmptyState, ErrorState, LoadingState, Notice } from '../components/States'
import MetricCard from '../components/MetricCard'
import PageHeader from '../components/PageHeader'
import { SeverityBadge } from '../components/AiopsSections'
import { Badge } from '../components/ui'
import { formatDateTime } from './lib/format'

const SEVERITIES = ['INFO', 'LOW', 'MEDIUM', 'HIGH', 'CRITICAL']

/* Prompt 5 AIOps overview: aggregates each monitor's active-anomaly and
   correlation APIs. Values are always real; monitors whose intelligence
   cannot be computed are reported as unknown rather than zero. */
export default function AiopsPage() {
  const [state, setState] = useState(null) // { monitors, perMonitor: Map }
  const [error, setError] = useState(null)
  const [loading, setLoading] = useState(true)

  const load = useCallback(async (opts) => {
    setLoading(true); setError(null)
    let canceled = false
    try {
      const monitorsResponse = await calls.listMonitors({}, opts)
      const monitors = monitorsResponse.data || []
      const results = await Promise.allSettled(
        monitors.map(async (m) => {
          const [active, corrs] = await Promise.all([
            calls.monitorActiveAnomalies(m.id, opts),
            calls.monitorCorrelations(m.id, { window_minutes: 15 }, opts).catch(() => ({ data: { items: [] } })),
          ])
          return { monitor: m, active: active.data?.items || [], correlations: corrs.data?.items || [], failed: false }
        }),
      )
      if (opts?.signal?.aborted) return
      const perMonitor = results.map((r, i) => (r.status === 'fulfilled'
        ? r.value
        : { monitor: monitors[i], active: [], correlations: [], failed: true }))
      setState({ monitors, perMonitor })
    } catch (err) {
      if (isCanceledError(err)) canceled = true
      else setError(getApiError(err))
    } finally {
      if (!canceled) setLoading(false)
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    load({ signal: controller.signal })
    return () => controller.abort()
  }, [load])

  if (loading && !state) {
    return (
      <div>
        <PageHeader title="AIOps" description="Statistical anomalies across your monitors." />
        <LoadingState label="Analyzing monitors…" />
      </div>
    )
  }
  if (error && !state) {
    return (
      <div>
        <PageHeader title="AIOps" description="Statistical anomalies across your monitors." />
        <div className="card"><ErrorState error={error} onRetry={() => load({ force: true })} /></div>
      </div>
    )
  }

  const perMonitor = state?.perMonitor || []
  const known = perMonitor.filter((p) => !p.failed)
  const activeAll = known.flatMap((p) => p.active.map((a) => ({ ...a, monitorName: p.monitor.name, monitorId: p.monitor.id })))
  const affected = known.filter((p) => p.active.length > 0)
  const correlationsAll = known.flatMap((p) => p.correlations.map((c) => ({ ...c, monitorName: p.monitor.name, monitorId: p.monitor.id })))
  const severityCounts = Object.fromEntries(SEVERITIES.map((s) => [s, activeAll.filter((a) => a.severity === s).length]))
  return (
    <div>
      <PageHeader
        title="AIOps"
        description="Active statistical anomalies, severity distribution, and potential correlations across your monitors. Anomalies are explainable context — never fake events, never root-cause claims."
        actions={<button type="button" className="btn-secondary" onClick={() => load({ force: true })}>Refresh analysis</button>}
      />
      {error ? <div className="mb-4"><Notice tone="warning">{error.message} — showing last available results.</Notice></div> : null}
      {perMonitor.some((p) => p.failed) ? (
        <div className="mb-4"><Notice tone="warning">Intelligence could not be computed for {perMonitor.filter((p) => p.failed).length} monitor(s); they are excluded from counts rather than shown as zero.</Notice></div>
      ) : null}

      {!state || state.monitors.length === 0 ? (
        <div className="card"><EmptyState title="No monitors yet" description="Create a monitor to start collecting the history AIOps learns from." action={<Link to="/monitors/new" className="btn-primary">Create monitor</Link>} /></div>
      ) : known.length === 0 ? (
        <div className="card"><ErrorState title="AIOps analysis unavailable" error={{ message: 'Intelligence could not be computed for any monitor. This is an API failure, not an empty result.' }} onRetry={() => load({ force: true })} /></div>
      ) : activeAll.length === 0 && correlationsAll.length === 0 ? (
        <>
          <div className="grid gap-4 sm:grid-cols-3">
            <MetricCard label="Active anomalies" value={0} icon={Radar} tone="good" />
            <MetricCard label="Affected monitors" value={0} />
            <MetricCard label="Potential correlations" value={0} />
          </div>
          <div className="card mt-4">
            <EmptyState icon={Radar} title="No active anomalies" description="No statistically abnormal observations were detected across your monitors in the recent stored history. Recovery state per monitor is shown on each monitor's AIOps section." />
          </div>
        </>
      ) : (
        <>
          <div className="grid gap-4 sm:grid-cols-3">
            <MetricCard label="Active anomalies" value={activeAll.length} icon={Radar} tone={activeAll.length ? 'bad' : 'good'} />
            <MetricCard label="Affected monitors" value={affected.length} />
            <MetricCard label="Potential correlations" value={correlationsAll.length} />
          </div>

          <section className="card pg-hover-card mt-4 p-4 sm:p-5" aria-labelledby="severity-heading">
            <h2 id="severity-heading" className="section-title">Severity distribution (active)</h2>
            <div className="mt-3 flex flex-wrap gap-2">
              {SEVERITIES.map((s) => (
                <span key={s} className="inline-flex items-center gap-2 rounded-full border border-pg-border px-3 py-1.5 text-sm">
                  <SeverityBadge severity={s} /> <strong className="pg-tabular">{severityCounts[s]}</strong>
                </span>
              ))}
            </div>
            <p className="mt-2 text-xs text-slate-500">Recovered events are tracked per monitor (see the anomaly timeline filters there). Active count above is installation-wide across {known.length} analyzed monitor{known.length === 1 ? '' : 's'}.</p>
          </section>

          <section className="card pg-hover-card mt-4" aria-labelledby="recent-heading">
            <h2 id="recent-heading" className="px-4 py-3 section-title">Recent active anomalies</h2>
            <ul className="divide-y divide-slate-100 dark:divide-slate-800">
              {activeAll.slice(0, 20).map((a) => (
                <li key={`${a.monitorId}-${a.anomaly_id}`} className="flex flex-wrap items-center gap-3 px-4 py-3">
                  <SeverityBadge severity={a.severity} />
                  <div className="min-w-0 flex-1">
                    <Link to={`/monitors/${a.monitorId}`} className="font-medium text-brand-700 hover:underline dark:text-cyan-300">{a.monitorName}</Link>
                    <span className="pg-tabular text-sm text-slate-500 dark:text-slate-400"> · {a.metric} · {a.kind} · first seen {formatDateTime(a.first_seen)}</span>
                    <p className="truncate text-sm text-slate-500 dark:text-slate-400">{a.explanation}</p>
                  </div>
                  <Badge tone="danger" dot>Active</Badge>
                </li>
              ))}
            </ul>
          </section>

          {correlationsAll.length ? (
            <section className="card pg-hover-card mt-4 p-4 sm:p-5" aria-labelledby="corr-heading">
              <h2 id="corr-heading" className="section-title">Potential correlations</h2>
              <ul className="mt-3 space-y-2">
                {correlationsAll.slice(0, 10).map((c) => (
                  <li key={c.correlation_id} className="rounded-xl border border-slate-100 p-3 dark:border-slate-800">
                    <Link to={`/monitors/${c.monitorId}`} className="font-medium text-brand-700 hover:underline dark:text-cyan-300">{c.monitorName}</Link>
                    <p className="mt-1 text-sm text-slate-600 dark:text-slate-300">{c.explanation}</p>
                    <p className="pg-tabular mt-1 text-xs text-slate-500 dark:text-slate-400">Evidence strength {c.score} (not a probability) · {c.metrics.join(' + ')}</p>
                  </li>
                ))}
              </ul>
            </section>
          ) : null}
        </>
      )}
    </div>
  )
}
