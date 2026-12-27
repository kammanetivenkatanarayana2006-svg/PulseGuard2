import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { ArrowLeft, Pause, Play, RefreshCw, Zap } from 'lucide-react'
import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { calls } from '../api/endpoints'
import { getApiError, isCanceledError } from '../api/client'
import { EmptyState, ErrorState, LoadingState, Notice } from '../components/States'
import MetricCard from '../components/MetricCard'
import PageHeader from '../components/PageHeader'
import StatusBadge from '../components/StatusBadge'
import {
  formatDateTime,
  formatDuration,
  formatMs,
  formatPercent,
  formatTime,
  toIsoOrUndefined,
} from './lib/format'
import { retryMessage, useRetryAfter } from './lib/retryAfter'
import { useChartTheme } from '../components/chartTheme'
import {
  AgentSection, DailyAnalyticsSection, PredictionSection, SecurityHistorySection, SlaSection, VisibilityToggle,
} from '../components/MonitorIntelligence'
import { MonitorAiopsSection } from '../components/AiopsSections'
import RemediationSection from '../components/RemediationSection'

const PAGE_SIZE = 20

/* Audit values: null = not captured (never render as a pass),
   true/false = header was present/absent on the last check. */
function auditBoolLabel(value) {
  if (value === true) return { text: 'Present', tone: 'text-emerald-700 dark:text-emerald-300' }
  if (value === false) return { text: 'Not present', tone: 'text-amber-700 dark:text-amber-300' }
  return { text: 'Not captured', tone: 'text-slate-500' }
}

function AuditField({ label, value, display }) {
  const state = auditBoolLabel(value)
  return (
    <div className="rounded-xl border border-slate-100 p-3 dark:border-slate-800">
      <dt className="text-xs font-semibold uppercase tracking-wide text-slate-500">{label}</dt>
      <dd className={`mt-1 text-sm font-medium ${display ? 'text-slate-800 dark:text-slate-100' : state.tone}`}>{display || state.text}</dd>
    </div>
  )
}
export default function MonitorDetailPage() {
  const chart = useChartTheme()
  const { id } = useParams()
  const [monitor, setMonitor] = useState(null)
  const [analytics, setAnalytics] = useState(null)
  const [latency, setLatency] = useState([])
  const [checks, setChecks] = useState(null)
  const [incidents, setIncidents] = useState([])
  const [window, setWindow] = useState('24h')
  const [offset, setOffset] = useState(0)
  const [rangeDraft, setRangeDraft] = useState({ from: '', to: '' })
  const [appliedRange, setAppliedRange] = useState({ from: '', to: '' })
  const [loading, setLoading] = useState(true)
  const [checksLoading, setChecksLoading] = useState(true)
  const [error, setError] = useState(null)
  const [sectionError, setSectionError] = useState(null)
  const [checksError, setChecksError] = useState(null)
  const [notice, setNotice] = useState(null)
  const [busy, setBusy] = useState(false)
  const retrySeconds = useRetryAfter(notice?.retryAfter, notice)
  const rateLimited = (retrySeconds ?? 0) > 0
  const coreRequestId = useRef(0)
  const checksRequestId = useRef(0)

  const loadMonitor = useCallback(async (opts) => {
    const response = await calls.getMonitor(id, opts)
    setMonitor(response.data)
    return response.data
  }, [id])

  const loadData = useCallback(async (opts) => {
    const currentRequest = ++coreRequestId.current
    setLoading(true)
    setError(null)
    setSectionError(null)
    try {
      await loadMonitor(opts)
    } catch (err) {
      if (isCanceledError(err)) return
      if (currentRequest === coreRequestId.current) {
        setError(getApiError(err))
        setLoading(false)
      }
      return
    }

    const params = { window }
    const results = await Promise.allSettled([
      calls.monitorAnalytics(id, params, opts),
      calls.monitorLatency(id, { ...params, limit: 1000 }, opts),
      calls.listIncidents({ monitor_id: id }, opts),
    ])
    if (currentRequest !== coreRequestId.current) return
    if (results[0].status === 'fulfilled') setAnalytics(results[0].value.data)
    if (results[1].status === 'fulfilled') setLatency(results[1].value.data.samples || [])
    if (results[2].status === 'fulfilled') setIncidents(results[2].value.data)
    const rejected = results.find(
      (result) => result.status === 'rejected' && !isCanceledError(result.reason),
    )
    if (rejected) setSectionError(getApiError(rejected.reason))
    setLoading(false)
  }, [id, loadMonitor, window])

  const loadChecks = useCallback(async (opts) => {
    const currentRequest = ++checksRequestId.current
    setChecksLoading(true)
    setChecksError(null)
    const checkParams = { limit: PAGE_SIZE, offset }
    const from = toIsoOrUndefined(appliedRange.from)
    const to = toIsoOrUndefined(appliedRange.to)
    if (from) checkParams.from = from
    if (to) checkParams.to = to
    try {
      const response = await calls.monitorChecks(id, checkParams, opts)
      if (currentRequest === checksRequestId.current) setChecks(response.data)
    } catch (err) {
      if (!isCanceledError(err) && currentRequest === checksRequestId.current) setChecksError(getApiError(err))
    } finally {
      if (currentRequest === checksRequestId.current) setChecksLoading(false)
    }
  }, [appliedRange, id, offset])

  useEffect(() => {
    const controller = new AbortController()
    loadData({ signal: controller.signal })
    return () => controller.abort()
  }, [loadData])

  useEffect(() => {
    const controller = new AbortController()
    loadChecks({ signal: controller.signal })
    return () => controller.abort()
  }, [loadChecks])

  const runAction = async (action) => {
    setBusy(true)
    setNotice(null)
    try {
      if (action === 'check') await calls.checkMonitorNow(id)
      if (action === 'pause') await calls.pauseMonitor(id)
      if (action === 'resume') await calls.resumeMonitor(id)
      await Promise.all([loadData(), loadChecks()])
    } catch (err) {
      const info = getApiError(err)
      if (info.status === 503) {
        await loadMonitor({ force: true }).catch(() => {})
        setNotice({ tone: 'warning', text: `${info.message} The monitor state was refreshed; the change may already be saved.`, retryAfter: info.retryAfter })
      } else if (info.status === 409) {
        await loadMonitor({ force: true }).catch(() => {})
        setNotice({ tone: 'warning', text: `${info.message} The monitor state was refreshed.`, retryAfter: info.retryAfter })
      } else {
        setNotice({ tone: 'error', text: info.message, retryAfter: info.retryAfter })
      }
    } finally {
      setBusy(false)
    }
  }

  // Full-page states only before the first successful load. On
  // refresh/reload (window change, pause/check, visibility toggle) the
  // already-rendered page — including intelligence and remediation
  // child sections with their local form state — must stay mounted;
  // replacing it with a spinner would destroy that state and flash a
  // blank screen. A failed background refresh surfaces as a banner.
  if (loading && !monitor) return <LoadingState label="Loading monitor data…" />
  if (error && !monitor) {
    return (
      <div className="card">
        <ErrorState error={error} onRetry={() => loadData({ force: true })} />
      </div>
    )
  }

  const chartData = latency.map((sample) => ({
    ...sample,
    label: formatTime(sample.checked_at),
  }))
  const totalPages = checks ? Math.ceil(checks.total / PAGE_SIZE) : 0
  const currentPage = Math.floor(offset / PAGE_SIZE) + 1

  return (
    <div>
      <PageHeader
        title={monitor.name}
        description={monitor.url}
        actions={
          <>
            <Link to="/monitors" className="btn-secondary">
              <ArrowLeft className="h-4 w-4" aria-hidden="true" /> Back
            </Link>
            <Link to={`/monitors/${id}/edit`} className="btn-secondary">Edit</Link>
            <button
              type="button"
              className="btn-secondary"
              onClick={() => runAction(monitor.status === 'PAUSED' ? 'resume' : 'pause')}
              disabled={busy || rateLimited}
            >
              {monitor.status === 'PAUSED' ? <Play className="h-4 w-4" aria-hidden="true" /> : <Pause className="h-4 w-4" aria-hidden="true" />}
              {monitor.status === 'PAUSED' ? 'Resume' : 'Pause'}
            </button>
            <button
              type="button"
              className="btn-primary"
              onClick={() => runAction('check')}
              disabled={busy || rateLimited || monitor.status === 'PAUSED'}
            >
              <Zap className="h-4 w-4" aria-hidden="true" /> Check now
            </button>
          </>
        }
      />

      {notice ? <div className="mb-4"><Notice tone={notice.tone}>{notice.text}{retryMessage(retrySeconds)}</Notice></div> : null}
      {error && monitor ? <div className="mb-4"><Notice tone="error">Could not refresh monitor data: {error.message} Showing the last loaded data.</Notice></div> : null}
      {loading && monitor ? <p className="mb-4 text-sm text-slate-500" role="status">Refreshing…</p> : null}

      <div className="mb-4 flex flex-wrap items-center gap-3 text-sm text-slate-600 dark:text-slate-300">
        <StatusBadge status={monitor.status} />
        <span className="pg-tabular">Last checked: {formatDateTime(monitor.last_checked_at)}</span>
        <span className="pg-tabular">Last status: {monitor.last_status_code ?? '—'}</span>
        <span className="pg-tabular">Last latency: {formatMs(monitor.last_latency_ms)}</span>
        <span className="pg-tabular">Interval: {monitor.interval_minutes} min</span>
        <span className="pg-tabular">Timeout: {monitor.timeout_seconds}s</span>
        <span>Alert email: {monitor.alert_email}</span>
      </div>

      <div className="mb-4 flex flex-wrap items-center gap-2">
        <span className="text-sm font-medium text-slate-600 dark:text-slate-300">Window</span>
        {['24h', '7d'].map((value) => (
          <button
            key={value}
            type="button"
            className={value === window ? 'btn-primary' : 'btn-secondary'}
            onClick={() => setWindow(value)}
          >
            {value === '24h' ? '24 hours' : '7 days'}
          </button>
        ))}
      </div>

      {sectionError ? <div className="mb-4"><Notice tone="warning">{sectionError.message}</Notice></div> : null}

      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <MetricCard label="Uptime" value={formatPercent(analytics?.uptime_percentage)} hint="Selected window" />
        <MetricCard label="Average latency" value={formatMs(analytics?.average_latency_ms)} hint="Selected window" />
        <MetricCard label="Total checks" value={analytics?.total_checks ?? '—'} />
        <MetricCard label="Failed checks" value={analytics?.failed_checks ?? '—'} tone="bad" />
      </div>

      <section className="card pg-hover-card pg-hover-card--flat mt-4 p-4" aria-labelledby="latency-detail-heading">
        <h2 id="latency-detail-heading" className="mb-3 text-base font-semibold text-slate-900 dark:text-white">Latency samples</h2>
        {chartData.length === 0 ? (
          <EmptyState title="No latency samples" description="Checks that received no response do not have a latency value." />
        ) : (
          <div className="h-64">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={chartData} margin={{ top: 8, right: 16, left: -8, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke={chart.grid} />
                <XAxis dataKey="label" tick={{ fontSize: 11, fill: chart.tick }} interval="preserveStartEnd" />
                <YAxis tick={{ fontSize: 11, fill: chart.tick }} width={60} unit=" ms" />
                <Tooltip
                  contentStyle={{ backgroundColor: chart.tooltipBg, border: `1px solid ${chart.tooltipBorder}`, borderRadius: 12, color: chart.tooltipText }}
                  itemStyle={{ color: chart.tooltipText }}
                  labelStyle={{ color: chart.tooltipText }}
                  formatter={(value) => `${Number(value).toFixed(1)} ms`}
                />
                <Line type="monotone" dataKey="latency_ms" stroke={chart.series[0]} strokeWidth={2} dot={false} />
              </LineChart>
            </ResponsiveContainer>
          </div>
        )}
      </section>

      <section className="card pg-hover-card pg-hover-card--flat mt-4" aria-labelledby="checks-heading">
        <div className="flex flex-col gap-3 px-4 py-3 sm:flex-row sm:items-end sm:justify-between">
          <h2 id="checks-heading" className="text-base font-semibold text-slate-900 dark:text-white">Check history</h2>
          <div className="flex flex-wrap items-end gap-2">
            <div>
              <label className="label" htmlFor="check-from">From</label>
              <input id="check-from" type="datetime-local" className="input" value={rangeDraft.from} onChange={(event) => setRangeDraft((current) => ({ ...current, from: event.target.value }))} />
            </div>
            <div>
              <label className="label" htmlFor="check-to">To</label>
              <input id="check-to" type="datetime-local" className="input" value={rangeDraft.to} onChange={(event) => setRangeDraft((current) => ({ ...current, to: event.target.value }))} />
            </div>
            <button type="button" className="btn-primary" onClick={() => { setOffset(0); setAppliedRange(rangeDraft) }}>Apply</button>
            <button type="button" className="btn-secondary" onClick={() => { setRangeDraft({ from: '', to: '' }); setAppliedRange({ from: '', to: '' }); setOffset(0) }}>Clear</button>
            <button type="button" className="btn-secondary" onClick={() => Promise.all([loadData({ force: true }), loadChecks({ force: true })])}><RefreshCw className="h-4 w-4" aria-hidden="true" /> Refresh</button>
          </div>
        </div>
        {checksLoading && !checks ? (
          <LoadingState label="Loading check history…" />
        ) : checksError ? (
          <ErrorState error={checksError} onRetry={() => loadChecks({ force: true })} />
        ) : !checks || checks.items.length === 0 ? (
          <EmptyState title="No checks in this range" description="Checks are retained for 30 days." />
        ) : (
          <>
            <div className="overflow-x-auto">
              <table className="table-base min-w-[560px]">
                <thead>
                  <tr><th>Checked at</th><th>Status code</th><th>Latency</th><th>Result</th><th>Error code</th></tr>
                </thead>
                <tbody>
                  {checks.items.map((check) => (
                    <tr key={check.id}>
                      <td className="pg-tabular whitespace-nowrap">{formatDateTime(check.checked_at)}</td>
                      <td className="pg-tabular">{check.status_code ?? '—'}</td>
                      <td className="pg-tabular">{formatMs(check.latency_ms)}</td>
                      <td>{check.is_failure ? <span className="font-medium text-rose-600 dark:text-rose-400">Failed</span> : <span className="text-emerald-700 dark:text-emerald-300">Not failed</span>}</td>
                      <td className="font-mono text-xs">{check.error_code ?? '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="pg-tabular flex items-center justify-between px-4 py-3 text-sm text-slate-600 dark:text-slate-300">
              <span>Page {currentPage} of {Math.max(totalPages, 1)} · {checks.total} checks</span>
              <div className="flex gap-2">
                <button type="button" className="btn-secondary" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}>Previous</button>
                <button type="button" className="btn-secondary" disabled={!checks.has_more} onClick={() => setOffset(offset + PAGE_SIZE)}>Next</button>
              </div>
            </div>
          </>
        )}
      </section>

      <VisibilityToggle monitor={monitor} onChanged={() => loadMonitor().catch(() => {})} />

      <DailyAnalyticsSection monitorId={id} />
      <SlaSection monitorId={id} />
      <AgentSection monitorId={id} agentConfigured={monitor.agent_configured} onAgentKeyChanged={() => loadMonitor().catch(() => {})} />
      <PredictionSection monitorId={id} />
      <MonitorAiopsSection monitorId={id} />
      <RemediationSection monitorId={id} monitorName={monitor.name} />
      <SecurityHistorySection monitorId={id} />

      <section className="card pg-hover-card mt-4 p-5" aria-labelledby="audit-heading">
        <h2 id="audit-heading" className="section-title">SSL &amp; security audit — latest check</h2>
        <p className="mt-1 text-sm text-slate-500">
          From the most recent applied check on this monitor. “Not captured” means no audit data was recorded
          (for example a non-HTTPS URL, or no completed check yet) — it is not a failed or passing result.
        </p>
        <dl className="mt-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          <AuditField label="Certificate expiry" display={monitor.certificate_expiry ? formatDateTime(monitor.certificate_expiry) : null} />
          <AuditField
            label="SSL days remaining"
            display={monitor.ssl_days_remaining != null && Number.isFinite(monitor.ssl_days_remaining) ? `${Math.round(monitor.ssl_days_remaining)} days` : null}
          />
          <AuditField label="Security grade" display={monitor.security_grade || null} />
          <AuditField label="HSTS" value={monitor.hsts_present} />
          <AuditField label="Content-Security-Policy" value={monitor.csp_present} />
          <AuditField label="X-Frame-Options" value={monitor.x_frame_options_present} />
        </dl>
        {monitor.ssl_days_remaining != null && monitor.ssl_days_remaining < 30 ? (
          <p className="mt-3 text-sm font-medium text-amber-700 dark:text-amber-300" role="status">
            Certificate expires soon: {Math.round(monitor.ssl_days_remaining)} days remaining.
          </p>
        ) : null}
      </section>

      <section className="card pg-hover-card mt-4 p-5" aria-labelledby="assertion-heading">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 id="assertion-heading" className="section-title">Assertion configuration</h2>
            <p className="mt-1 text-sm text-slate-500">Applied to the response body on checks that return an expected status code.</p>
          </div>
          <Link to={`/monitors/${id}/edit`} className="btn-secondary px-2.5 py-1.5 text-xs">Edit assertion</Link>
        </div>
        {monitor.assertion_type === 'keyword' ? (
          <dl className="mt-4 grid gap-3 sm:grid-cols-2">
            <div><dt className="text-xs font-semibold uppercase tracking-wide text-slate-500">Type</dt><dd className="mt-1 text-sm">Keyword in response body</dd></div>
            <div><dt className="text-xs font-semibold uppercase tracking-wide text-slate-500">Expected keyword</dt><dd className="mt-1 font-mono text-sm">{monitor.expected_keyword}</dd></div>
          </dl>
        ) : monitor.assertion_type === 'json' ? (
          <dl className="mt-4 grid gap-3 sm:grid-cols-2">
            <div><dt className="text-xs font-semibold uppercase tracking-wide text-slate-500">JSON path</dt><dd className="mt-1 font-mono text-sm">{monitor.expected_json_path}</dd></div>
            <div><dt className="text-xs font-semibold uppercase tracking-wide text-slate-500">Expected value</dt><dd className="mt-1 font-mono text-sm">{monitor.expected_json_value}</dd></div>
          </dl>
        ) : (
          <p className="mt-3 text-sm text-slate-500">No assertion configured — status code alone decides pass/fail.</p>
        )}
        <p className="mt-4 rounded-lg bg-slate-50 p-3 text-xs text-slate-500 dark:bg-obsidian-800">
          Agent telemetry for this monitor is shown in the “Agent telemetry” section above when an agent is configured.
        </p>
      </section>

      <section className="card pg-hover-card mt-4" aria-labelledby="related-incidents-heading">
        <h2 id="related-incidents-heading" className="px-4 py-3 text-base font-semibold text-slate-900 dark:text-white">Related incidents</h2>
        {incidents.length === 0 ? (
          <EmptyState title="No incidents for this monitor" />
        ) : (
          <ul className="divide-y divide-pg-border-subtle">
            {incidents.map((incident) => (
              <li key={incident.id} className="flex flex-wrap items-center justify-between gap-2 px-4 py-3">
                <div>
                  <Link to={`/incidents/${incident.id}`} className="text-sm font-medium text-slate-800 hover:text-brand-700 dark:text-slate-100 dark:hover:text-cyan-300">Incident {incident.id.slice(-6)}</Link>
                  <p className="pg-tabular text-xs text-slate-500 dark:text-slate-400">Started {formatDateTime(incident.start_time)} · Downtime {formatDuration(incident.downtime_seconds)}</p>
                </div>
                <StatusBadge status={incident.status} />
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  )
}
