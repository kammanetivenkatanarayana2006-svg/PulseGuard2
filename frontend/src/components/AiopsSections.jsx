import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Radar } from 'lucide-react'
import { calls } from '../api/endpoints'
import { getApiError, isCanceledError } from '../api/client'
import { EmptyState, ErrorState, LoadingState } from './States'
import { Badge } from './ui'
import { formatDateTime } from '../pages/lib/format'

const SEVERITY_TONE = { INFO: 'info', LOW: 'neutral', MEDIUM: 'warning', HIGH: 'danger', CRITICAL: 'danger' }
// eslint-disable-next-line react-refresh/only-export-components
export const METRIC_LABELS = {
  latency_ms: 'Latency', failure_rate: 'Failure rate', cpu_percent: 'CPU',
  ram_percent: 'Memory', disk_percent: 'Disk', net_connections: 'Network connections',
}

export function SeverityBadge({ severity }) {
  return <Badge tone={SEVERITY_TONE[severity] || 'neutral'} dot>{severity}</Badge>
}

function Section({ id, title, description, children, actions, className = '' }) {
  return (
    <section className={`card mt-4 p-4 sm:p-5 ${className}`.trim()} aria-labelledby={id}>
      <div className="mb-3 flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 id={id} className="section-title">{title}</h2>
          {description ? <p className="mt-1 max-w-3xl text-sm text-slate-500">{description}</p> : null}
        </div>
        {actions}
      </div>
      {children}
    </section>
  )
}

/* Monitor AIOps: baselines vs observed, anomaly list with severity/metric/
   status filters, and potential correlations. All computed server-side
   from real stored data; empty states are genuine. */
export function MonitorAiopsSection({ monitorId }) {
  const [baselines, setBaselines] = useState(null)
  const [anomalies, setAnomalies] = useState(null)
  const [correlations, setCorrelations] = useState(null)
  const [error, setError] = useState(null)
  const [filters, setFilters] = useState({ severity: '', status: '', metric: '' })
  const [anomLoading, setAnomLoading] = useState(true)

  const loadStatic = useCallback(async (opts) => {
    setError(null)
    // Independent sections: one failure must not discard the other's
    // data (Promise.all left permanent spinners under the banner).
    const [b, c] = await Promise.allSettled([
      calls.monitorBaselines(monitorId, { window: '7d' }, opts),
      calls.monitorCorrelations(monitorId, { window_minutes: 15 }, opts),
    ])
    if (b.status === 'fulfilled') setBaselines(b.value.data)
    if (c.status === 'fulfilled') setCorrelations(c.value.data)
    const failed = [b, c].find(
      (result) => result.status === 'rejected' && !isCanceledError(result.reason),
    )
    if (failed) setError(getApiError(failed.reason))
  }, [monitorId])

  const loadAnomalies = useCallback(async (opts) => {
    setAnomLoading(true)
    try {
      const params = { limit: 100 }
      if (filters.severity) params.severity = filters.severity
      if (filters.status) params.status = filters.status
      if (filters.metric) params.metric = filters.metric
      const r = await calls.monitorAnomalies(monitorId, params, opts)
      setAnomalies(r.data)
    } catch (err) { if (!isCanceledError(err)) setError(getApiError(err)) } finally { if (!opts?.signal?.aborted) setAnomLoading(false) }
  }, [monitorId, filters])

  useEffect(() => {
    const controller = new AbortController()
    loadStatic({ signal: controller.signal })
    return () => controller.abort()
  }, [loadStatic])
  useEffect(() => {
    const controller = new AbortController()
    loadAnomalies({ signal: controller.signal })
    return () => controller.abort()
  }, [loadAnomalies])

  const baselineRows = baselines?.baselines || []
  const items = anomalies?.items || []
  const corrs = correlations?.items || []
  const filtersActive = Boolean(filters.severity || filters.status || filters.metric)
  // With fewer than 10 samples per metric the detector cannot evaluate
  // anything, so "no anomalies" must not be presented as normal behaviour.
  const noTrustedBaseline = baselines !== null
    && (baselineRows.length === 0 || baselineRows.every((b) => b.status === 'insufficient_data'))

  return (
    <Section
      className="pg-hover-card pg-hover-card--flat"
      id="aiops-heading" title="AIOps intelligence"
      description="Adaptive baselines learned from stored checks and agent telemetry, statistical anomaly detection, and potential (never confirmed) correlations. Anomalies are context only — they do not change incident or notification behaviour."
    >
      {error ? <div className="mb-4"><ErrorState error={error} onRetry={() => { loadStatic({ force: true }); loadAnomalies({ force: true }) }} /></div> : null}

      <h3 className="mb-2 text-sm font-semibold text-slate-800 dark:text-slate-100">Baselines vs latest observed (7 days)</h3>
      {!baselines ? (
        error ? <p className="text-sm text-slate-500">Baselines unavailable — use Retry above.</p> : <LoadingState label="Loading baselines…" />
      ) : baselineRows.length === 0 ? (
        <p className="text-sm text-slate-500">No baselines available yet.</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="table-base">
            <thead><tr><th>Metric</th><th>Baseline (median)</th><th>Latest observed</th><th>Samples</th><th>Status</th></tr></thead>
            <tbody>
              {baselineRows.map((b) => (
                <tr key={b.metric}>
                  <td className="font-medium">{METRIC_LABELS[b.metric] || b.metric}</td>
                  <td className="text-sm">{b.median == null ? '—' : `${b.median}${b.metric === 'latency_ms' ? ' ms' : b.metric === 'failure_rate' ? '%' : ''}`}</td>
                  <td className="text-sm">{b.latest_value == null ? '—' : `${b.latest_value}${b.metric === 'latency_ms' ? ' ms' : b.metric === 'failure_rate' ? '%' : ''}`}{b.latest_at ? <span className="block text-xs text-slate-500">{formatDateTime(b.latest_at)}</span> : null}</td>
                  <td className="text-sm">{b.sample_count}</td>
                  <td>
                    <Badge tone={b.status === 'ready' ? 'success' : b.status === 'insufficient_data' ? 'neutral' : 'warning'}>{String(b.status || 'unknown').replace('_', ' ')}</Badge>
                    {b.status !== 'ready' && b.explanation ? <span className="mt-1 block max-w-xs text-xs text-slate-500">{b.explanation}</span> : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <div className="mb-3 mt-6 flex flex-wrap items-center gap-2">
        <h3 className="mr-2 text-sm font-semibold text-slate-800 dark:text-slate-100">Anomaly timeline</h3>
        <select className="input w-40" value={filters.severity} onChange={(e) => setFilters((f) => ({ ...f, severity: e.target.value }))} aria-label="Filter anomalies by severity">
          <option value="">All severities</option>{['INFO', 'LOW', 'MEDIUM', 'HIGH', 'CRITICAL'].map((s) => <option key={s} value={s}>{s}</option>)}
        </select>
        <select className="input w-40" value={filters.status} onChange={(e) => setFilters((f) => ({ ...f, status: e.target.value }))} aria-label="Filter anomalies by status">
          <option value="">Active + recovered</option><option value="ACTIVE">Active</option><option value="RECOVERED">Recovered</option>
        </select>
        <select className="input w-48" value={filters.metric} onChange={(e) => setFilters((f) => ({ ...f, metric: e.target.value }))} aria-label="Filter anomalies by metric">
          <option value="">All metrics</option>{Object.entries(METRIC_LABELS).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
      </div>

      {anomLoading && !anomalies ? <LoadingState label="Detecting anomalies…" /> : !anomalies ? (
        error ? <p className="text-sm text-slate-500">Anomalies unavailable — use Retry above.</p> : null
      ) : items.length === 0 ? (
        !filtersActive && noTrustedBaseline ? (
          <EmptyState
            icon={Radar}
            title="Not enough history to detect anomalies"
            description="Anomaly detection compares each observation with a preceding baseline of at least 10 samples per metric. With less stored history no anomaly conclusion can be drawn yet — this is not a claim that the monitor's behavior is normal."
          />
        ) : (
          <EmptyState icon={Radar} title="No anomalies detected" description="No statistically abnormal observations were found in the recent stored history for the selected filters. That is a genuine result — nothing is fabricated." />
        )
      ) : (
        <ul className="space-y-3" aria-busy={anomLoading}>
          {items.map((a) => (
            <li key={a.anomaly_id} className="pg-hover-tile rounded-xl border border-slate-100 p-3 dark:border-slate-800">
              <div className="flex flex-wrap items-center gap-2">
                <SeverityBadge severity={a.severity} />
                <Badge tone={a.status === 'ACTIVE' ? 'danger' : 'success'}>{a.status}</Badge>
                <span className="text-sm font-semibold text-slate-800 dark:text-slate-100">{METRIC_LABELS[a.metric] || a.metric}</span>
                <span className="text-xs text-slate-500">{a.kind} · first seen {formatDateTime(a.first_seen)}{a.recovered_at ? ` · recovered ${formatDateTime(a.recovered_at)}` : ''}</span>
              </div>
              <p className="mt-1.5 text-sm text-slate-600 dark:text-slate-300">{a.explanation}</p>
              <p className="mt-1 text-xs text-slate-500">
                Observed peak {a.observed_value} vs baseline {a.baseline_value} (deviation {a.deviation}) · robust z {a.robust_z} · {a.observation_count} observation{a.observation_count === 1 ? '' : 's'}
                {a.related_anomaly_ids?.length ? <> · related: {a.related_anomaly_ids.map((id) => <code key={id} className="mr-1 rounded bg-slate-100 px-1 dark:bg-slate-800">{id.slice(0, 12)}…</code>)}</> : null}
              </p>
            </li>
          ))}
        </ul>
      )}
      {anomalies && anomalies.total > items.length ? (
        <p className="mt-2 text-xs text-slate-500">Showing {items.length} of {anomalies.total} anomalies for the selected filters (newest first, page limit 100). Use the filters to narrow the list.</p>
      ) : null}

      <h3 className="mb-2 mt-6 text-sm font-semibold text-slate-800 dark:text-slate-100">Potential correlations</h3>
      {!correlations ? (
        error ? <p className="text-sm text-slate-500">Correlations unavailable — use Retry above.</p> : <LoadingState label="Checking correlations…" />
      ) : corrs.length === 0 ? (
        <p className="text-sm text-slate-500">No potential correlations detected between anomalies on this monitor.</p>
      ) : (
        <ul className="space-y-2">
          {corrs.map((c) => (
            <li key={c.correlation_id} className="pg-hover-tile rounded-xl border border-slate-100 p-3 dark:border-slate-800">
              <p className="text-sm text-slate-700 dark:text-slate-200">{c.explanation}</p>
              <p className="mt-1 text-xs text-slate-500">Evidence strength {c.score} (heuristic score, not a probability) · {(Array.isArray(c.metrics) ? c.metrics : []).join(' + ')} · within {c.window_minutes} min window</p>
              <ul className="mt-1 list-disc pl-5 text-xs text-slate-500">{(Array.isArray(c.evidence) ? c.evidence : []).map((line) => <li key={line}>{line}</li>)}</ul>
            </li>
          ))}
        </ul>
      )}
      {correlations?.note ? <p className="mt-2 text-xs text-slate-500">{correlations.note}</p> : null}
    </Section>
  )
}

/* Incident intelligence: read-only context over the existing incident. */
export function IncidentIntelligenceSection({ incidentId }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [loading, setLoading] = useState(true)

  const load = useCallback(async (opts) => {
    setLoading(true); setError(null)
    try { setData((await calls.incidentIntelligence(incidentId, opts)).data) } catch (err) { if (!isCanceledError(err)) setError(getApiError(err)) } finally { if (!opts?.signal?.aborted) setLoading(false) }
  }, [incidentId])
  useEffect(() => {
    const controller = new AbortController()
    load({ signal: controller.signal })
    return () => controller.abort()
  }, [load])

  return (
    <Section className="pg-hover-card" id="incident-intelligence-heading" title="Incident intelligence" description="Statistical anomaly context around this incident, computed independently of the incident lifecycle. Absence of anomalies does not change the incident, and no root cause is claimed.">
      {loading ? <LoadingState label="Loading incident intelligence…" /> : error ? <ErrorState error={error} onRetry={() => load({ force: true })} /> : !data || data.related_anomaly_count === 0 ? (
        <EmptyState icon={Radar} title="No related anomalies" description="No statistical anomalies overlapped this incident in the available stored history." />
      ) : (
        <>
          <div className="mb-3 flex flex-wrap items-center gap-2 text-sm">
            <span>{data.related_anomaly_count} related anomal{data.related_anomaly_count === 1 ? 'y' : 'ies'}</span>
            {data.highest_severity ? <SeverityBadge severity={data.highest_severity} /> : null}
            {data.correlations?.length ? <Badge tone="info">{data.correlations.length} potential correlation{data.correlations.length === 1 ? '' : 's'}</Badge> : null}
          </div>
          <ul className="space-y-3">
            {data.related_anomalies.map((a) => (
              <li key={a.anomaly_id} className="rounded-xl border border-slate-100 p-3 dark:border-slate-800">
                <div className="flex flex-wrap items-center gap-2">
                  <SeverityBadge severity={a.severity} />
                  <Badge tone={a.status === 'ACTIVE' ? 'danger' : 'success'}>{a.status}</Badge>
                  <span className="text-sm font-semibold">{METRIC_LABELS[a.metric] || a.metric}</span>
                  <span className="text-xs text-slate-500">first seen {formatDateTime(a.first_seen)}{a.recovered_at ? ` · recovered ${formatDateTime(a.recovered_at)}` : ''}</span>
                </div>
                <p className="mt-1.5 text-sm text-slate-600 dark:text-slate-300">{a.explanation}</p>
              </li>
            ))}
          </ul>
          {data.correlations?.map((c) => (
            <p key={c.correlation_id} className="mt-3 rounded-xl bg-slate-50 p-3 text-sm text-slate-600 dark:bg-obsidian-800 dark:text-slate-300">{c.explanation} <span className="text-xs text-slate-500">(evidence strength {c.score}, not a probability)</span></p>
          ))}
          {data.timeline?.length ? (
            <div className="mt-4">
              <h3 className="mb-2 text-sm font-semibold">Detection timeline</h3>
              <ol className="space-y-2 text-sm text-slate-600 dark:text-slate-300">
                {data.timeline.map((t, i) => (
                  <li key={i} className="flex gap-3"><span className="mt-1.5 h-2 w-2 shrink-0 rounded-full bg-brand-500" aria-hidden="true" /><span><span className="font-medium text-slate-800 dark:text-slate-100">{formatDateTime(t.at)}</span> — {t.event}</span></li>
                ))}
              </ol>
            </div>
          ) : null}
          <p className="mt-3 text-xs text-slate-500">{data.explanation}</p>
          {data.monitor_id ? <p className="mt-1 text-xs"><Link to={`/monitors/${data.monitor_id}`} className="text-brand-700 hover:underline">Open monitor intelligence</Link></p> : null}
        </>
      )}
    </Section>
  )
}
