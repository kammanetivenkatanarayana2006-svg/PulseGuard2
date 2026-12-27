import { useCallback, useEffect, useRef, useState } from 'react'
import {
  Bar, CartesianGrid, ComposedChart, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from 'recharts'
import { Cpu, Radar, ShieldCheck, TriangleAlert } from 'lucide-react'
import { calls } from '../api/endpoints'
import { getApiError, isCanceledError } from '../api/client'
import { EmptyState, ErrorState, LoadingState, Notice } from './States'
import { Badge, Dialog } from './ui'
import ConfirmDialog from './ConfirmDialog'
import { formatDateTime, formatDuration, formatMs, formatPercent, formatTime } from '../pages/lib/format'
import { retryMessage, useRetryAfter } from '../pages/lib/retryAfter'
import { useChartTheme as useSharedChartTheme } from './chartTheme'

/* Local adapter over the shared Phase-2 chart palette (chartTheme.js):
   keeps this file's {grid,tick,card} shape while colours now come from
   the single token source. `series` exposes the palette accents. */
function useChartTheme() {
  const chart = useSharedChartTheme()
  return { grid: chart.grid, tick: chart.tick, card: chart.tooltipBg, series: chart.series }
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

function fmtMaybe(value, fmt) {
  return value === null || value === undefined ? '—' : fmt(value)
}

/* ---------------------------------------------------------- daily analytics */
export function DailyAnalyticsSection({ monitorId }) {
  const t = useChartTheme()
  const [days, setDays] = useState(30)
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [loading, setLoading] = useState(true)

  const load = useCallback(async (opts) => {
    setLoading(true); setError(null)
    try {
      const r = await calls.monitorDailyAnalytics(monitorId, { days }, opts)
      setData(r.data)
    } catch (err) { if (!isCanceledError(err)) setError(getApiError(err)) } finally { if (!opts?.signal?.aborted) setLoading(false) }
  }, [monitorId, days])

  useEffect(() => {
    const controller = new AbortController()
    load({ signal: controller.signal })
    return () => controller.abort()
  }, [load])

  const chart = (data?.items || []).map((d) => ({ ...d, label: d.date.slice(5) }))
  const hasData = data && data.days_with_data > 0

  return (
    <Section
      className="pg-hover-card pg-hover-card--flat"
      id="daily-analytics-heading" title="Daily uptime history"
      description="From daily aggregates. Missing days are shown as gaps — never as 100% uptime. Downtime is estimated from check spans."
      actions={(
        <div className="flex gap-1" role="group" aria-label="Daily analytics range">
          {[7, 30, 90].map((d) => (
            <button key={d} type="button" className={d === days ? 'btn-primary px-2.5 py-1.5 text-xs' : 'btn-secondary px-2.5 py-1.5 text-xs'} onClick={() => setDays(d)} aria-pressed={d === days}>{d}d</button>
          ))}
        </div>
      )}
    >
      {loading && !data ? <LoadingState label="Loading daily analytics…" /> : error ? <ErrorState error={error} onRetry={() => load({ force: true })} /> : !hasData ? (
        <EmptyState title="No daily aggregates yet" description="Daily records are written by the aggregation job after each UTC day completes. Check back tomorrow — history is never fabricated." />
      ) : (
        <>
          <dl className="mb-4 grid grid-cols-2 gap-3 text-sm sm:grid-cols-4">
            <div><dt className="text-xs font-semibold uppercase tracking-wide text-slate-500">Observed uptime</dt><dd className="mt-1 text-base font-semibold">{formatPercent(data.overall_uptime_percentage)}</dd></div>
            <div><dt className="text-xs font-semibold uppercase tracking-wide text-slate-500">Data completeness</dt><dd className="mt-1 text-base font-semibold">{Math.round(data.data_completeness_ratio * 100)}% <span className="text-xs font-normal text-slate-500">({data.days_with_data}/{data.days_total} days)</span></dd></div>
            <div><dt className="text-xs font-semibold uppercase tracking-wide text-slate-500">Failed checks</dt><dd className="mt-1 text-base font-semibold">{data.failed_checks} <span className="text-xs font-normal text-slate-500">of {data.total_checks}</span></dd></div>
            <div><dt className="text-xs font-semibold uppercase tracking-wide text-slate-500">Downtime (est.)</dt><dd className="mt-1 text-base font-semibold">{data.downtime_seconds_total == null ? '—' : formatDuration(data.downtime_seconds_total)} {data.downtime_is_estimated ? <Badge tone="warning">estimated</Badge> : null}</dd></div>
          </dl>
          <div className="h-64">
            <ResponsiveContainer width="100%" height="100%">
              <ComposedChart data={chart} margin={{ top: 8, right: 8, bottom: 0, left: -12 }}>
                <CartesianGrid strokeDasharray="3 3" stroke={t.grid} />
                <XAxis dataKey="label" tick={{ fontSize: 11, fill: t.tick }} interval="preserveStartEnd" />
                <YAxis yAxisId="uptime" domain={[0, 100]} tick={{ fontSize: 11, fill: t.tick }} unit="%" width={52} />
                <YAxis yAxisId="checks" orientation="right" tick={{ fontSize: 11, fill: t.tick }} width={44} />
                <Tooltip
                  contentStyle={{ backgroundColor: t.card, borderColor: t.grid, borderRadius: 12, fontSize: 12 }}
                  formatter={(value, name) => [value === null ? 'No data' : name === 'Uptime' ? `${Number(value).toFixed(1)}%` : value, name]}
                  labelFormatter={(label, payload) => payload?.[0]?.payload?.date || label}
                />
                <Bar yAxisId="checks" dataKey="failed_checks" name="Failed checks" fill={t.series[3]} opacity={0.55} radius={[4, 4, 0, 0]} />
                <Line yAxisId="uptime" type="monotone" dataKey="uptime_percentage" name="Uptime" stroke={t.series[1]} strokeWidth={2} dot={false} connectNulls={false} />
              </ComposedChart>
            </ResponsiveContainer>
          </div>
          <p className="mt-2 text-xs text-slate-500">Bars: failed checks per observed day (right axis). Line: daily uptime % (left axis). Gaps = no aggregate recorded that day.</p>
        </>
      )}
    </Section>
  )
}

/* ------------------------------------------------------------------- SLA */
export function SlaSection({ monitorId }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [loading, setLoading] = useState(true)
  const load = useCallback(async (opts) => {
    setLoading(true); setError(null)
    try { setData((await calls.monitorSla(monitorId, opts)).data) } catch (err) { if (!isCanceledError(err)) setError(getApiError(err)) } finally { if (!opts?.signal?.aborted) setLoading(false) }
  }, [monitorId])
  useEffect(() => {
    const controller = new AbortController()
    load({ signal: controller.signal })
    return () => controller.abort()
  }, [load])

  return (
    <Section className="pg-hover-card" id="sla-heading" title="SLA & SRE — current month (UTC)" description={(data && `${data.basis} ${data.sla_target_source ? `SLA target ${data.sla_target_percent}% is the ${data.sla_target_source}.` : ''}`) || 'Monthly SLA from daily aggregates. Missing days are never counted as uptime.'}>
      {loading && !data ? <LoadingState label="Loading SLA…" /> : error ? <ErrorState error={error} onRetry={() => load({ force: true })} /> : !data || data.status === 'insufficient_data' ? (
        <EmptyState icon={TriangleAlert} title="Insufficient data for SLA" description="No daily aggregates exist for this month yet, so observed uptime and error budget cannot be calculated honestly. They will appear once aggregation records days." />
      ) : (
        <dl className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {[
            ['Observed uptime', formatPercent(data.observed_uptime_percentage)],
            ['SLA target', `${data.sla_target_percent}%`],
            ['Error budget remaining', data.error_budget_remaining_seconds == null ? '—' : `${formatDuration(Math.max(0, data.error_budget_remaining_seconds))} (${data.error_budget_remaining_percent?.toFixed(1)}%)`],
            ['Error budget consumed (est. downtime)', data.error_budget_consumed_seconds == null ? '—' : formatDuration(data.error_budget_consumed_seconds)],
            ['Data completeness', `${Math.round(data.data_completeness_ratio * 100)}% (${data.days_with_data}/${data.days_in_period} days)`],
            ['Apdex (T = 500 ms default)', data.apdex?.score == null ? '—' : `${data.apdex.score.toFixed(3)} (${data.apdex.satisfied} satisfied / ${data.apdex.tolerating} tolerating / ${data.apdex.frustrated} frustrated)`],
            ['MTTR', data.mttr?.count ? `${formatDuration(data.mttr.mean_seconds)} across ${data.mttr.count} resolved incident${data.mttr.count === 1 ? '' : 's'}` : '— (no resolved incidents in period)'],
            ['Budget status', `${data.error_budget_status}${data.downtime_is_estimated ? ' · downtime estimated' : ''}`],
          ].map(([k, v]) => (
            <div key={k} className="rounded-xl border border-slate-100 p-3 dark:border-slate-800">
              <dt className="text-xs font-semibold uppercase tracking-wide text-slate-500">{k}</dt>
              <dd className="mt-1 text-sm font-medium text-slate-800 dark:text-slate-100">{v}</dd>
            </div>
          ))}
        </dl>
      )}
    </Section>
  )
}

/* ----------------------------------------------------------------- agent */
export function AgentSection({ monitorId, agentConfigured, onAgentKeyChanged }) {
  const t = useChartTheme()
  const [latest, setLatest] = useState(null)
  const [history, setHistory] = useState(null)
  const [error, setError] = useState(null)
  const [loading, setLoading] = useState(true)
  // Agent-key management (security-sensitive): the plaintext key lives
  // ONLY in this state while the one-time reveal dialog is open.
  const [configuredOverride, setConfiguredOverride] = useState(undefined)
  const [keyBusy, setKeyBusy] = useState(false)
  const [keyError, setKeyError] = useState(null)
  const [revealed, setRevealed] = useState(null)
  const [copyState, setCopyState] = useState(null)
  const [confirmAction, setConfirmAction] = useState(null) // rotate | revoke
  const keyRetrySeconds = useRetryAfter(keyError?.retryAfter, keyError)
  const keyRateLimited = (keyRetrySeconds ?? 0) > 0

  const load = useCallback(async (opts) => {
    setLoading(true); setError(null)
    try {
      const [l, h] = await Promise.all([calls.monitorAgentLatest(monitorId, opts), calls.monitorAgentMetrics(monitorId, { limit: 200 }, opts)])
      setLatest(l.data); setHistory(h.data)
    } catch (err) { if (!isCanceledError(err)) setError(getApiError(err)) } finally { if (!opts?.signal?.aborted) setLoading(false) }
  }, [monitorId])
  useEffect(() => {
    const controller = new AbortController()
    load({ signal: controller.signal })
    return () => controller.abort()
  }, [load])

  // An authoritative monitor refresh (or a different monitor) resets the
  // local override; plaintext keys are never kept across monitors.
  useEffect(() => { setConfiguredOverride(undefined) }, [agentConfigured])
  useEffect(() => { setRevealed(null); setCopyState(null); setKeyError(null) }, [monitorId])

  const configuredValue = configuredOverride !== undefined
    ? configuredOverride
    : typeof agentConfigured === 'boolean'
      ? agentConfigured
      : typeof latest?.agent_configured === 'boolean' ? latest.agent_configured : undefined

  const closeReveal = () => { setRevealed(null); setCopyState(null) }

  const createOrRotateKey = async () => {
    if (keyBusy) return
    setConfirmAction(null)
    setKeyBusy(true); setKeyError(null)
    try {
      const response = await calls.createAgentKey(monitorId)
      setConfiguredOverride(true)
      setRevealed(response.data)
      setCopyState(null)
      onAgentKeyChanged?.()
      load()
    } catch (err) {
      setKeyError(getApiError(err))
    } finally {
      setKeyBusy(false)
    }
  }

  const revokeKey = async () => {
    if (keyBusy) return
    setConfirmAction(null)
    setKeyBusy(true); setKeyError(null)
    try {
      await calls.revokeAgentKey(monitorId)
      setConfiguredOverride(false)
      onAgentKeyChanged?.()
      load()
    } catch (err) {
      setKeyError(getApiError(err))
    } finally {
      setKeyBusy(false)
    }
  }

  const copyKey = async () => {
    const value = revealed?.agent_key
    if (!value) return
    try {
      if (!navigator.clipboard?.writeText) { setCopyState('unavailable'); return }
      await navigator.clipboard.writeText(value)
      setCopyState('copied')
    } catch {
      setCopyState('error')
    }
  }

  const chart = [...(history?.items || [])].reverse().map((d) => ({
    ...d, label: formatTime(d.recorded_at),
  }))
  const sample = latest?.latest

  return (
    <Section className="pg-hover-card pg-hover-card--flat" id="agent-heading" title="Agent telemetry" description="Latest and recent (24h) samples ingested with this monitor's agent key. Telemetry is never fabricated.">
      <div className="mb-4 rounded-xl border border-pg-border-subtle p-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            {configuredValue === true ? <Badge tone="success" dot>Agent key configured</Badge>
              : configuredValue === false ? <Badge tone="neutral" dot>No agent key configured</Badge>
              : <Badge tone="warning" dot>Agent configuration unavailable</Badge>}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {configuredValue === true ? (
              <>
                <button type="button" className="btn-secondary px-2.5 py-1 text-xs" disabled={keyBusy || keyRateLimited} onClick={() => setConfirmAction('rotate')}>Rotate agent key</button>
                <button type="button" className="btn-danger px-2.5 py-1 text-xs" disabled={keyBusy || keyRateLimited} onClick={() => setConfirmAction('revoke')}>Revoke agent key</button>
              </>
            ) : configuredValue === false ? (
              <button type="button" className="btn-primary px-2.5 py-1 text-xs" disabled={keyBusy || keyRateLimited} onClick={createOrRotateKey}>Create agent key</button>
            ) : null}
            {keyBusy ? <span className="text-xs text-slate-500 dark:text-slate-400" role="status">Working…</span> : null}
          </div>
        </div>
        {keyError ? <div className="mt-2"><Notice tone="error">{keyError.message}{retryMessage(keyRetrySeconds)}</Notice></div> : null}
      </div>

      {loading && !latest ? <LoadingState label="Loading agent telemetry…" /> : error ? <ErrorState error={error} onRetry={() => load({ force: true })} /> : !latest || !latest.agent_configured ? (
        <EmptyState icon={Cpu} title="No agent configured" description={latest?.status === 'revoked' ? 'This monitor’s agent key was revoked, so ingestion is disabled. Create a new agent key above to resume collection.' : 'Create an agent key above and run the PulseGuard agent to start collecting CPU, memory, disk, and connection telemetry.'} />
      ) : latest.status === 'no_data' ? (
        <EmptyState icon={Cpu} title="Agent configured — no samples yet" description="No telemetry has been received. Check that the agent is running and pointing at this monitor." />
      ) : (
        <>
          <div className="mb-3 flex flex-wrap items-center gap-2 text-sm">
            <Badge tone={latest.status === 'ok' ? 'success' : 'warning'} dot>{latest.status === 'ok' ? 'Receiving telemetry' : 'Stale telemetry'}</Badge>
            <span className="text-slate-500">Latest sample {formatDateTime(sample?.recorded_at)}{latest.sample_age_seconds != null ? ` (${Math.round(latest.sample_age_seconds)}s ago)` : ''}</span>
          </div>
          <dl className="mb-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
            {[['CPU', sample?.cpu_percent, '%'], ['Memory', sample?.ram_percent, '%'], ['Disk', sample?.disk_percent, '%'], ['Network connections', sample?.net_connections, '']].map(([k, v, u]) => (
              <div key={k} className="pg-hover-tile rounded-xl border border-slate-100 p-3 dark:border-slate-800">
                <dt className="text-xs font-semibold uppercase tracking-wide text-slate-500">{k}</dt>
                <dd className="mt-1 text-base font-semibold">{fmtMaybe(v, (x) => `${typeof x === 'number' ? x.toFixed(1) : x}${u}`)}</dd>
              </div>
            ))}
          </dl>
          {chart.length === 0 ? <p className="text-sm text-slate-500">No samples in the last 24 hours.</p> : (
            <div className="h-56">
              <ResponsiveContainer width="100%" height="100%">
                <LineChart data={chart} margin={{ top: 8, right: 12, bottom: 0, left: -18 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke={t.grid} />
                  <XAxis dataKey="label" tick={{ fontSize: 11, fill: t.tick }} interval="preserveStartEnd" />
                  <YAxis domain={[0, 100]} tick={{ fontSize: 11, fill: t.tick }} unit="%" width={52} />
                  <Tooltip contentStyle={{ backgroundColor: t.card, borderColor: t.grid, borderRadius: 12, fontSize: 12 }} formatter={(v, n) => [v == null ? '—' : `${Number(v).toFixed(1)}%`, n]} />
                  <Line type="monotone" dataKey="cpu_percent" name="CPU" stroke={t.series[0]} strokeWidth={2} dot={false} connectNulls={false} />
                  <Line type="monotone" dataKey="ram_percent" name="Memory" stroke={t.series[4]} strokeWidth={2} dot={false} connectNulls={false} />
                  <Line type="monotone" dataKey="disk_percent" name="Disk" stroke={t.series[2]} strokeWidth={2} dot={false} connectNulls={false} />
                </LineChart>
              </ResponsiveContainer>
            </div>
          )}
        </>
      )}

      <Dialog open={Boolean(revealed)} title="Agent key created" onClose={closeReveal}>
        <p role="alert" className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-sm text-amber-700 dark:text-amber-300">
          This key is shown only once. Copy and securely store it now.
        </p>
        <code className="mt-3 block break-all rounded-lg border border-pg-border bg-pg-elevated px-3 py-2 font-mono text-xs text-slate-800 dark:text-slate-100">
          {revealed?.agent_key}
        </code>
        {revealed?.key_created_at ? <p className="pg-tabular mt-2 text-xs text-slate-500 dark:text-slate-400">Created {formatDateTime(revealed.key_created_at)}</p> : null}
        <div className="mt-4 flex flex-wrap items-center gap-2">
          <button type="button" className="btn-primary" onClick={copyKey}>Copy key</button>
          <button type="button" className="btn-secondary" onClick={closeReveal}>Done</button>
        </div>
        <p className="mt-2 text-xs text-slate-500 dark:text-slate-400" aria-live="polite">
          {copyState === 'copied' ? 'Copied to clipboard.' : copyState === 'error' ? 'Copy failed — select the key and copy it manually.' : copyState === 'unavailable' ? 'Clipboard unavailable — select the key and copy it manually.' : ''}
        </p>
      </Dialog>

      <ConfirmDialog
        open={confirmAction === 'rotate'}
        title="Rotate agent key?"
        description="The current key stops authenticating immediately and the agent must be updated with the new key. The new key is shown only once."
        confirmLabel="Rotate key"
        onConfirm={createOrRotateKey}
        onCancel={() => setConfirmAction(null)}
        busy={keyBusy}
        danger={false}
      />
      <ConfirmDialog
        open={confirmAction === 'revoke'}
        title="Revoke agent key?"
        description="The associated agent will no longer be able to authenticate or send telemetry to this monitor. This cannot be undone."
        confirmLabel="Revoke key"
        onConfirm={revokeKey}
        onCancel={() => setConfirmAction(null)}
        busy={keyBusy}
      />
    </Section>
  )
}

/* ------------------------------------------------------------ prediction */
const PREDICTION_METRICS = [
  ['latency_ms', 'Latency'],
  ['cpu_percent', 'CPU (agent)'],
  ['ram_percent', 'Memory (agent)'],
  ['disk_percent', 'Disk (agent)'],
]

export function PredictionSection({ monitorId }) {
  const [metric, setMetric] = useState('latency_ms')
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [loading, setLoading] = useState(true)

  const load = useCallback(async (opts) => {
    setLoading(true); setError(null); setData(null)
    try { setData((await calls.monitorPrediction(monitorId, { metric }, opts)).data) } catch (err) { if (!isCanceledError(err)) setError(getApiError(err)) } finally { if (!opts?.signal?.aborted) setLoading(false) }
  }, [monitorId, metric])
  useEffect(() => {
    const controller = new AbortController()
    load({ signal: controller.signal })
    return () => controller.abort()
  }, [load])

  const trendTone = !data ? 'neutral' : data.trend_direction === 'increasing' ? 'warning' : data.trend_direction === 'decreasing' ? 'info' : data.trend_direction === 'stable' ? 'success' : 'neutral'

  return (
    <Section
      className="pg-hover-card"
      id="prediction-heading" title="Predictive insights" description="Statistical trend analysis over the last 7 days (minimum 10 samples). Estimates are heuristic — not guaranteed failure predictions, and confidence is not a calibrated probability."
      actions={(
        <div className="flex flex-wrap gap-1" role="group" aria-label="Prediction metric">
          {PREDICTION_METRICS.map(([value, label]) => (
            <button key={value} type="button" aria-pressed={metric === value} className={metric === value ? 'btn-primary px-2.5 py-1.5 text-xs' : 'btn-secondary px-2.5 py-1.5 text-xs'} onClick={() => setMetric(value)}>{label}</button>
          ))}
        </div>
      )}
    >
      {loading ? <LoadingState label="Analyzing metric…" /> : error ? <ErrorState error={error} onRetry={() => load({ force: true })} /> : !data ? null : data.data_sufficiency === 'insufficient_data' ? (
        <EmptyState icon={Radar} title="Insufficient data" description={`Only ${data.sample_count} usable ${data.metric} sample${data.sample_count === 1 ? '' : 's'} in the analysis window; at least ${data.required_samples} are required. No prediction is made from insufficient data.`} />
      ) : (
        <>
          <div className="mb-3 flex flex-wrap items-center gap-2">
            <Badge tone={trendTone} dot>{data.trend_direction}</Badge>
            <Badge tone="info">{data.status}</Badge>
            <span className="text-sm text-slate-500">{data.sample_count} samples · z-score {data.z_score?.toFixed(2)}</span>
          </div>
          <dl className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {[
              ['Current value', fmtMaybe(data.current_value, (v) => `${v.toFixed(1)} ${data.threshold_unit}`)],
              ['Mean (± SD)', data.mean == null ? '—' : `${data.mean.toFixed(1)} ± ${data.standard_deviation?.toFixed(1)} ${data.threshold_unit}`],
              ['Velocity', data.velocity_per_minute == null ? '—' : `${data.velocity_per_minute > 0 ? '+' : ''}${data.velocity_per_minute.toFixed(3)} ${data.threshold_unit}/min`],
              ['Threshold', `${data.threshold} ${data.threshold_unit} (${data.threshold_source})`],
              ['Estimated time to threshold', data.eta_status === 'available' && data.estimated_minutes_to_threshold != null ? `~${Math.round(data.estimated_minutes_to_threshold)} min if current trend continues` : `Estimate unavailable — ${data.eta_reason}`],
              ['Confidence (heuristic)', `${Math.round(data.confidence * 100)}% — heuristic based on sample count and volatility, not a probability`],
            ].map(([k, v]) => (
              <div key={k} className="rounded-xl border border-slate-100 p-3 dark:border-slate-800">
                <dt className="text-xs font-semibold uppercase tracking-wide text-slate-500">{k}</dt>
                <dd className="mt-1 text-sm font-medium text-slate-800 dark:text-slate-100">{v}</dd>
              </div>
            ))}
          </dl>
          <ul className="mt-3 list-disc space-y-1 pl-5 text-sm text-slate-500">
            {(data.explanation || []).map((line) => <li key={line}>{line}</li>)}
          </ul>
          <p className="mt-2 text-xs text-slate-500">{data.disclaimer}</p>
        </>
      )}
    </Section>
  )
}

/* -------------------------------------------------------- security history */
function headerBadge(status) {
  if (status === 'present') return <Badge tone="success">Present</Badge>
  if (status === 'not_present') return <Badge tone="warning">Not present</Badge>
  if (status === 'not_applicable') return <Badge tone="neutral">Not applicable</Badge>
  return <Badge tone="neutral">Not captured</Badge>
}

export function SecurityHistorySection({ monitorId }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [loading, setLoading] = useState(true)
  // AUD-008: only the newest load may commit. A superseded request
  // (monitor switch, or a refresh issued while one is in flight) can
  // never overwrite newer data, and its loading flag is ignored.
  const loadSeq = useRef(0)
  const load = useCallback(async (opts) => {
    const seq = ++loadSeq.current
    setLoading(true); setError(null)
    try {
      // sort=desc: the backend applies the sort in the database query
      // before skip/limit, so limit=500 bounds the NEWEST 500 checks in
      // the 30-day window instead of the oldest 500.
      const response = await calls.monitorSecurityHistory(monitorId, { limit: 500, sort: 'desc' }, opts)
      if (seq !== loadSeq.current) return
      setData(response.data)
    } catch (err) {
      if (seq !== loadSeq.current) return
      if (!isCanceledError(err)) setError(getApiError(err))
    } finally {
      if (seq === loadSeq.current && !opts?.signal?.aborted) setLoading(false)
    }
  }, [monitorId])
  useEffect(() => {
    const controller = new AbortController()
    load({ signal: controller.signal })
    return () => controller.abort()
  }, [load])

  // Items arrive newest-first (backend sort=desc contract). slice()
  // copies, so the shared/cached response array is never mutated, and
  // equal timestamps keep the backend's deterministic (_id) order.
  const recent = (data?.items || []).slice(0, 10)

  return (
    <Section
      className="pg-hover-card pg-hover-card--flat"
      id="security-history-heading" title="Security audit history"
      description="Certificate and security-header state captured by checks over the last 30 days (retention limit). “Not captured” means the check did not record that field — it is not a failure. Audit results never affect uptime status."
      actions={(
        <button type="button" className="btn-secondary" onClick={() => load({ force: true })} disabled={loading}>
          Refresh
        </button>
      )}
    >
      {loading && !data ? <LoadingState label="Loading audit history…" /> : error && !data ? <ErrorState error={error} onRetry={() => load({ force: true })} /> : !data || data.items.length === 0 ? (
        <EmptyState icon={ShieldCheck} title="No audit history in range" description="No checks with recorded timestamps were found in the last 30 days." />
      ) : (
        <div className="overflow-x-auto">
          {error ? <div className="mb-3"><Notice tone="warning">Could not refresh audit history: {error.message} Showing the last loaded history.</Notice></div> : null}
          <table className="table-base">
            <thead><tr><th>Checked</th><th>Certificate</th><th>Grade</th><th>HSTS</th><th>CSP</th><th>X-Frame-Options</th></tr></thead>
            <tbody>
              {recent.map((item, index) => (
                <tr key={`${item.checked_at}-${index}`}>
                  <td className="whitespace-nowrap text-sm">{formatDateTime(item.checked_at)}</td>
                  <td className="text-sm">
                    {item.certificate_status === 'captured'
                      ? `${item.ssl_days_remaining != null ? `${Math.round(item.ssl_days_remaining)}d left` : ''}${item.certificate_expiry ? ` · expires ${formatDateTime(item.certificate_expiry)}` : ''}`
                      : headerBadge(item.certificate_status)}
                  </td>
                  <td className="text-sm">{item.security_grade || '—'}</td>
                  <td>{headerBadge(item.hsts_status)}</td>
                  <td>{headerBadge(item.csp_status)}</td>
                  <td>{headerBadge(item.x_frame_options_status)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="mt-2 text-xs text-slate-500">Showing the {recent.length} most recent of {data.total} captured checks (API order: {data.ordering}).</p>
        </div>
      )}
    </Section>
  )
}

/* ------------------------------------------------------------- visibility */
export function VisibilityToggle({ monitor, onChanged }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const toggle = async (event) => {
    const value = event.target.checked
    setBusy(true); setError(null)
    try {
      await calls.updateMonitor(monitor.id, { status_visible: value })
      onChanged()
    } catch (err) { setError(getApiError(err)) } finally { setBusy(false) }
  }
  return (
    <div className="mt-4 rounded-xl border border-slate-100 p-4 dark:border-slate-800">
      <label className="flex items-start gap-3">
        <input type="checkbox" className="mt-1 h-4 w-4" checked={monitor.status_visible === true} disabled={busy} onChange={toggle} aria-describedby="visibility-hint" />
        <span>
          <span className="text-sm font-semibold text-slate-800 dark:text-slate-100">Show on public status page</span>
          <span id="visibility-hint" className="block text-xs text-slate-500">
            Only visible when your account-level public status page is also enabled in User settings. Public pages never expose private configuration.
          </span>
        </span>
      </label>
      {error ? <div className="mt-2"><Notice tone="error">{error.message}</Notice></div> : null}
      <p className="mt-1 text-xs text-slate-400">Last latency shown for reference: {formatMs(monitor.last_latency_ms)}</p>
    </div>
  )
}
