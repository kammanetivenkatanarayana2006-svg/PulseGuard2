import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, NavLink } from 'react-router-dom'
import {
  Activity,
  CircleCheck,
  CirclePause,
  CircleX,
  Clock,
  Gauge,
  Radar,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
} from 'lucide-react'
import { calls } from '../api/endpoints'
import { getApiError, isCanceledError } from '../api/client'
import { EmptyState, ErrorState, LoadingState, Notice, Skeleton } from '../components/States'
import PageHeader from '../components/PageHeader'
import StatusBadge from '../components/StatusBadge'
import { Badge } from '../components/ui'
import { METRIC_LABELS, SeverityBadge } from '../components/AiopsSections'
import { useChartTheme } from '../components/chartTheme'
import { formatDateTime, formatMs, formatPercent } from './lib/format'
import { donutSegments, latencyChartPoints, tickIntervalForWidth } from './lib/dashboardChart'
import StatusDonut from './lib/StatusDonut'
import LatencyChartSvg from './lib/LatencyChartSvg'
import { LatencyTooltip } from './lib/LatencyTooltip'

export { LatencyTooltip }

const SEVERITIES = ['INFO', 'LOW', 'MEDIUM', 'HIGH', 'CRITICAL']

const DASH_TABS = [
  { to: '/dashboard', label: 'Overview', end: true },
  { to: '/monitors', label: 'APIs & Endpoints' },
  { to: '/incidents', label: 'Incidents' },
  { to: '/aiops', label: 'AIOps & Anomalies' },
  { to: '/notifications', label: 'Notifications' },
  { to: '/settings', label: 'Settings' },
]

/* Callback-ref width measurement: the chart mounts after data arrives,
   so the ref must re-attach the observer whenever the node appears. */
function useContainerWidth() {
  const [node, setNode] = useState(null)
  const [width, setWidth] = useState(0)
  useEffect(() => {
    if (!node || typeof ResizeObserver === 'undefined') return undefined
    const observer = new ResizeObserver((entries) => setWidth(Math.round(entries[0]?.contentRect?.width || 0)))
    observer.observe(node)
    setWidth(node.clientWidth || 0)
    return () => observer.disconnect()
  }, [node])
  return [setNode, width]
}

/* Animates only when the value genuinely changes AND motion is allowed.
   jsdom (no matchMedia) renders instantly, so tests see exact values. */
function AnimatedNumber({ value, format }) {
  const [display, setDisplay] = useState(value)
  const previous = useRef(value)
  useEffect(() => {
    const from = previous.current
    previous.current = value
    if (from === value || typeof value !== 'number') { setDisplay(value); return undefined }
    const motionOk = typeof window !== 'undefined' && typeof window.matchMedia === 'function' && !window.matchMedia('(prefers-reduced-motion: reduce)').matches && typeof requestAnimationFrame === 'function'
    if (!motionOk) { setDisplay(value); return undefined }
    const start = performance.now()
    const duration = 600
    let raf = 0
    const tick = (now) => {
      const k = Math.min(1, (now - start) / duration)
      setDisplay(from + (value - from) * (1 - Math.pow(1 - k, 3)))
      if (k < 1) raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [value])
  return <>{format ? format(display) : display}</>
}

/* Tiny honest sparkline: null buckets split the line into separate runs,
   so missing hours stay gaps instead of being bridged. */
function Sparkline({ values, stroke }) {
  const numbers = values.filter((v) => typeof v === 'number')
  if (numbers.length < 2) return <div className="mt-3 h-8" aria-hidden="true" />
  const min = Math.min(...numbers)
  const max = Math.max(...numbers)
  const span = max - min || 1
  const runs = []
  let current = []
  values.forEach((v, index) => {
    if (typeof v === 'number') current.push([index, v])
    else if (current.length) { runs.push(current); current = [] }
  })
  if (current.length) runs.push(current)
  const x = (index) => (index / Math.max(1, values.length - 1)) * 100
  const y = (v) => 26 - ((v - min) / span) * 22
  return (
    <svg viewBox="0 0 100 30" preserveAspectRatio="none" className="mt-3 h-8 w-full" aria-hidden="true">
      {runs.map((run, i) => (
        <polyline
          key={i}
          points={run.map(([index, v]) => `${x(index)},${y(v)}`).join(' ')}
          fill="none"
          stroke={stroke}
          strokeWidth="1.6"
          strokeLinecap="round"
          strokeLinejoin="round"
          vectorEffect="non-scaling-stroke"
        />
      ))}
    </svg>
  )
}

/* Compact uptime ring: exact API percentage only, animated once on mount
   (the global reduced-motion rule collapses the transition). */
function UptimeRing({ value }) {
  const [mounted, setMounted] = useState(false)
  useEffect(() => {
    const raf = requestAnimationFrame(() => setMounted(true))
    return () => cancelAnimationFrame(raf)
  }, [])
  const pct = Math.max(0, Math.min(100, value))
  const radius = 16
  const circumference = 2 * Math.PI * radius
  const tone = pct >= 99 ? 'stroke-emerald-400' : pct >= 90 ? 'stroke-amber-400' : 'stroke-rose-400'
  return (
    <svg viewBox="0 0 40 40" className="h-11 w-11 -rotate-90" role="img" aria-label={`24-hour uptime ${pct}%`}>
      <circle cx="20" cy="20" r={radius} fill="none" strokeWidth="3.5" className="stroke-slate-200 dark:stroke-slate-800" />
      <circle
        cx="20" cy="20" r={radius} fill="none" strokeWidth="3.5" strokeLinecap="round"
        className={`${tone} transition-[stroke-dashoffset] duration-700 ease-out`}
        strokeDasharray={circumference}
        strokeDashoffset={mounted ? circumference - (pct / 100) * circumference : circumference}
      />
    </svg>
  )
}

const KPI_ACCENTS = {
  emerald: 'border-emerald-500/25 shadow-[0_0_40px_-24px_rgba(16,185,129,0.6)]',
  blue: 'border-blue-500/25 shadow-[0_0_40px_-24px_rgba(59,130,246,0.6)]',
  violet: 'border-violet-500/25 shadow-[0_0_40px_-24px_rgba(139,92,246,0.6)]',
  rose: 'border-rose-500/25 shadow-[0_0_40px_-24px_rgba(244,63,94,0.6)]',
  cyan: 'border-cyan-500/25 shadow-[0_0_40px_-24px_rgba(34,211,238,0.6)]',
}
const KPI_ICON = { emerald: 'text-emerald-500 dark:text-emerald-400', blue: 'text-blue-500 dark:text-blue-400', violet: 'text-violet-500 dark:text-violet-400', rose: 'text-rose-500 dark:text-rose-400', cyan: 'text-cyan-500 dark:text-cyan-300' }

function KpiCard({ label, value, hint, icon: Icon, accent = 'cyan', children, ring }) {
  return (
    <div className={`card pg-hover-card pg-rise relative overflow-hidden border p-4 ${KPI_ACCENTS[accent] || KPI_ACCENTS.cyan}`}>
      <div className="flex items-start justify-between gap-2">
        <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-slate-500 dark:text-slate-400">{label}</p>
        {typeof ring === 'number' ? (
          <UptimeRing value={ring} />
        ) : (
          <span className={`rounded-lg bg-slate-100 p-1.5 dark:bg-slate-800 ${KPI_ICON[accent] || KPI_ICON.cyan}`}><Icon className="h-4 w-4" aria-hidden="true" /></span>
        )}
      </div>
      <p className="pg-tabular mt-2 text-3xl font-semibold text-slate-900 dark:text-white">{value}</p>
      {children}
      {hint ? <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">{hint}</p> : null}
    </div>
  )
}

function RibbonItem({ label, value, hint, dotClass }) {
  return (
    <span className="inline-flex items-baseline gap-2">
      <span className={`h-2 w-2 shrink-0 translate-y-[-1px] rounded-full ${dotClass}`} aria-hidden="true" />
      <span className="text-xs font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400">{label}</span>
      <span className="pg-tabular text-sm font-bold text-slate-900 dark:text-white">{value}</span>
      {hint ? <span className="text-xs text-slate-400">{hint}</span> : null}
    </span>
  )
}

const STAGE_TONE = {
  done: 'bg-emerald-500 text-white ring-emerald-500/30',
  waiting: 'bg-amber-400 text-slate-900 ring-amber-400/40',
  active: 'bg-cyan-400 text-slate-900 ring-cyan-400/40',
  failed: 'bg-rose-500 text-white ring-rose-500/30',
  pending: 'bg-slate-300 text-slate-700 ring-slate-400/20 dark:bg-slate-700 dark:text-slate-300',
}

function lifecycleStages(state) {
  const past = ['APPROVED', 'RUNNING', 'VERIFICATION_PENDING', 'SUCCEEDED', 'VERIFIED'].includes(state)
  const failed = ['FAILED', 'TIMED_OUT', 'CANCELLED'].includes(state)
  return [
    { key: 'detected', label: 'Detected', tone: 'done' },
    { key: 'approval', label: 'Approval', tone: state === 'AWAITING_APPROVAL' ? 'waiting' : past ? 'done' : failed ? 'failed' : 'pending' },
    { key: 'execution', label: 'Execution', tone: ['RUNNING', 'VERIFICATION_PENDING'].includes(state) ? 'active' : ['SUCCEEDED', 'VERIFIED'].includes(state) ? 'done' : failed ? 'failed' : 'pending' },
    { key: 'verification', label: 'Verification', tone: state === 'VERIFIED' ? 'done' : state === 'SUCCEEDED' ? 'active' : state === 'VERIFICATION_PENDING' ? 'active' : failed ? 'failed' : 'pending' },
  ]
}

/* Predictive AIOps panel: aggregates active anomalies + baselines per
   monitor (same allSettled pattern as AiopsPage). Failed monitors are
   excluded from counts with an explicit notice — never shown as zero —
   and "no anomalies" is only claimed when a ready baseline exists. */
function AnomalyPanel({ monitors, monitorsKey, onSummary, refreshNonce = 0 }) {
  const [perMonitor, setPerMonitor] = useState(null)
  const [error, setError] = useState(null)
  const [loading, setLoading] = useState(true)
  const monitorsRef = useRef(monitors)
  monitorsRef.current = monitors

  const load = useCallback(async (opts) => {
    const list = monitorsRef.current || []
    setLoading(true)
    setError(null)
    if (list.length === 0) {
      setPerMonitor([])
      setLoading(false)
      return
    }
    let canceled = false
    try {
      const results = await Promise.allSettled(
        list.map(async (m) => {
          const [active, base] = await Promise.all([
            calls.monitorActiveAnomalies(m.id, opts),
            calls.monitorBaselines(m.id, { window: '7d' }, opts),
          ])
          return { monitor: m, active: active.data?.items || [], baselines: base.data?.baselines || [], failed: false }
        }),
      )
      if (opts?.signal?.aborted) return
      setPerMonitor(results.map((r, i) => (r.status === 'fulfilled' ? r.value : { monitor: list[i], active: [], baselines: [], failed: true })))
    } catch (err) {
      if (isCanceledError(err)) canceled = true
      else setError(getApiError(err))
    } finally {
      if (!canceled && !opts?.signal?.aborted) setLoading(false)
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    // After an explicit dashboard refresh the panel data is force-refetched
    // instead of being served from the short-TTL cache.
    load({ signal: controller.signal, force: refreshNonce > 0 })
    return () => controller.abort()
  }, [monitorsKey, refreshNonce, load])

  const known = (perMonitor || []).filter((p) => !p.failed)
  const failedCount = (perMonitor || []).filter((p) => p.failed).length
  const activeAll = known.flatMap((p) => p.active.map((a) => ({ ...a, monitorName: p.monitor.name, monitorId: p.monitor.id })))
  const baselineRows = known.flatMap((p) => p.baselines)
  const anyReadyBaseline = baselineRows.some((b) => b.status === 'ready')
  const allInsufficient = baselineRows.length > 0 && baselineRows.every((b) => b.status === 'insufficient_data')
  const severityCounts = Object.fromEntries(SEVERITIES.map((s) => [s, activeAll.filter((a) => a.severity === s).length]))
  const now = Date.now()
  const windowStart = now - 24 * 3600 * 1000
  const markers = activeAll
    .map((a) => ({ ...a, time: new Date(a.first_seen).getTime() }))
    .filter((a) => Number.isFinite(a.time) && a.time >= windowStart && a.time <= now)
  const markerTone = { CRITICAL: 'bg-rose-500', HIGH: 'bg-orange-500', MEDIUM: 'bg-amber-400', LOW: 'bg-sky-400', INFO: 'bg-slate-400' }

  // Report a truthful summary upward for the KPI card (no fabricated 0).
  useEffect(() => {
    if (!onSummary || !perMonitor) return
    if (perMonitor.length === 0) onSummary({ state: 'empty' })
    else if (known.length === 0) onSummary({ state: 'failed', failed: failedCount })
    else if (activeAll.length > 0) onSummary({ state: 'ok', count: activeAll.length })
    else if (allInsufficient) onSummary({ state: 'insufficient' })
    else if (anyReadyBaseline) onSummary({ state: 'ok', count: 0 })
    else onSummary({ state: 'notready' })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [perMonitor, onSummary])

  return (
    <section className="card pg-hover-card border-violet-500/20 p-4 shadow-[0_0_40px_-26px_rgba(139,92,246,0.6)] sm:p-5" aria-labelledby="dash-aiops-heading">
      <div className="flex items-start justify-between gap-3">
        <div>
          <h2 id="dash-aiops-heading" className="section-title flex items-center gap-2">
            <Radar className="h-4 w-4 text-violet-500 dark:text-violet-400" aria-hidden="true" /> Predictive AIOps
          </h2>
          <p className="mt-0.5 text-sm text-slate-500 dark:text-slate-400">Active statistical anomalies across your monitors.</p>
        </div>
        <Link to="/aiops" className="shrink-0 text-sm font-medium text-brand-700 hover:underline dark:text-cyan-300">Open AIOps</Link>
      </div>

      <div className="mt-4">
        {loading && !perMonitor ? (
          <LoadingState label="Analyzing anomalies…" />
        ) : error ? (
          <ErrorState title="Anomaly analysis unavailable" error={error} onRetry={() => load({ force: true })} />
        ) : !perMonitor || perMonitor.length === 0 ? (
          <EmptyState icon={Radar} title="No monitors to analyse" description="Create a monitor to start collecting the history AIOps learns from." />
        ) : known.length === 0 ? (
          <ErrorState title="Anomaly analysis unavailable" error={{ message: `Intelligence could not be computed for ${failedCount} monitor(s).` }} onRetry={() => load({ force: true })} />
        ) : activeAll.length > 0 ? (
          <>
            {failedCount ? <div className="mb-3"><Notice tone="warning">Intelligence could not be computed for {failedCount} monitor(s); excluded from counts rather than shown as zero.</Notice></div> : null}
            <p className="text-sm text-slate-600 dark:text-slate-300">
              <span className="pg-tabular font-bold text-slate-900 dark:text-white">{activeAll.length}</span> active anomal{activeAll.length === 1 ? 'y' : 'ies'}
              {' '}across <span className="pg-tabular font-bold text-slate-900 dark:text-white">{new Set(activeAll.map((a) => a.monitorId)).size}</span> monitor(s)
            </p>
            <div className="mt-3 flex flex-wrap gap-1.5">
              {SEVERITIES.map((s) => (
                <span key={s} className="inline-flex items-center gap-1.5 rounded-full border border-pg-border px-2 py-1 text-xs">
                  <SeverityBadge severity={s} /> <strong className="pg-tabular">{severityCounts[s]}</strong>
                </span>
              ))}
            </div>
            <div className="mt-4">
              <div className="relative h-6 overflow-hidden rounded-full border border-pg-border-subtle bg-pg-elevated/40" aria-hidden="true">
                {markers.map((a) => (
                  <span
                    key={a.anomaly_id}
                    title={`${a.severity} · ${formatDateTime(a.first_seen)}`}
                    className={`absolute top-1/2 h-2.5 w-2.5 -translate-y-1/2 rounded-full ${markerTone[a.severity] || 'bg-slate-400'}`}
                    style={{ left: `calc(${((a.time - windowStart) / (now - windowStart)) * 100}% - 5px)` }}
                  />
                ))}
              </div>
              <p className="mt-1 text-[10px] text-slate-500 dark:text-slate-400">Markers: anomaly first-seen within the last 24h ({markers.length} of {activeAll.length})</p>
            </div>
            <ul className="mt-3 divide-y divide-pg-border-subtle">
              {activeAll.slice(0, 5).map((a) => (
                <li key={`${a.monitorId}-${a.anomaly_id}`} className="flex flex-wrap items-center gap-2 py-2.5">
                  <SeverityBadge severity={a.severity} />
                  <div className="min-w-0 flex-1">
                    <Link to={`/monitors/${a.monitorId}`} className="font-medium text-brand-700 hover:underline dark:text-cyan-300">{a.monitorName}</Link>
                    <span className="text-sm text-slate-500 dark:text-slate-400"> · {METRIC_LABELS[a.metric] || a.metric} · {a.kind} · first seen {formatDateTime(a.first_seen)}</span>
                    {a.explanation ? <p className="truncate text-sm text-slate-500 dark:text-slate-400">{a.explanation}</p> : null}
                  </div>
                  <Badge tone="danger" dot>Active</Badge>
                </li>
              ))}
            </ul>
            <p className="mt-1 text-xs text-slate-400">Anomalies are context only — they do not change incidents or notifications. Full timelines live on each monitor.</p>
          </>
        ) : allInsufficient ? (
          <>
            {failedCount ? <div className="mb-3"><Notice tone="warning">Intelligence could not be computed for {failedCount} monitor(s); excluded rather than shown as zero.</Notice></div> : null}
            <EmptyState icon={Radar} title="Insufficient baseline data" description="Not enough stored history yet to learn baselines (at least 10 samples per metric), so anomalies cannot be detected honestly. This is not the same as “no anomalies”." />
          </>
        ) : anyReadyBaseline ? (
          <>
            {failedCount ? <div className="mb-3"><Notice tone="warning">Intelligence could not be computed for {failedCount} monitor(s); excluded rather than shown as zero.</Notice></div> : null}
            <EmptyState icon={Radar} title="No active anomalies" description="No statistically abnormal observations were detected in the recent stored history. Recovery state per monitor is shown on its AIOps section." />
          </>
        ) : (
          <>
            {failedCount ? <div className="mb-3"><Notice tone="warning">Intelligence could not be computed for {failedCount} monitor(s); excluded rather than shown as zero.</Notice></div> : null}
            <EmptyState icon={Radar} title="Baseline not ready" description="Baselines are not ready yet, so anomaly detection is not available for these monitors. History accumulates as checks and agent samples arrive." />
          </>
        )}
      </div>
    </section>
  )
}

/* Remediation safety panel: kill-switch + adapter truth from the signed
   catalog (loaded by the page), pending approvals collected read-only
   from each monitor's execution history. Approvals themselves stay on
   the monitor page, where the existing safeguards live. */
function RemediationPanel({ monitors, monitorsKey, catalog, catalogFailed, catalogError, onRetryCatalog, refreshNonce = 0 }) {
  const [state, setState] = useState(null) // { pending, latest, failedCount, execKnown }
  const [loading, setLoading] = useState(true)
  const monitorsRef = useRef(monitors)
  monitorsRef.current = monitors

  const load = useCallback(async (opts) => {
    const list = monitorsRef.current || []
    setLoading(true)
    let canceled = false
    try {
      const results = await Promise.allSettled(list.map((m) => calls.listRemediationExecutions(m.id, { limit: 20 }, opts)))
      if (opts?.signal?.aborted) return
      const executions = []
      let failedCount = 0
      results.forEach((r, i) => {
        if (r.status === 'fulfilled') {
          for (const ex of r.value.data?.items || []) executions.push({ ...ex, monitorName: list[i].name, monitorId: list[i].id })
        } else {
          failedCount += 1
        }
      })
      const pending = executions.filter((ex) => ex.state === 'AWAITING_APPROVAL')
      const latest = executions.slice().sort((a, b) => String(b.created_at).localeCompare(String(a.created_at)))[0] || null
      setState({ pending, latest, failedCount, execKnown: list.length - failedCount })
    } catch (err) {
      if (isCanceledError(err)) canceled = true
    } finally {
      if (!canceled && !opts?.signal?.aborted) setLoading(false)
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    load({ signal: controller.signal, force: refreshNonce > 0 })
    return () => controller.abort()
  }, [monitorsKey, refreshNonce, load])

  const killSwitchActive = catalog?.global_kill_switch_active === true
  const restartAction = catalog?.actions?.find((a) => a.id === 'restart_service')
  const focus = state?.pending?.[0] || state?.latest || null
  const stages = focus ? lifecycleStages(focus.state) : null

  return (
    <section className="card pg-hover-card border-amber-500/20 p-4 shadow-[0_0_40px_-26px_rgba(245,158,11,0.5)] sm:p-5" aria-labelledby="dash-remediation-heading">
      <div className="flex items-start justify-between gap-3">
        <div>
          <h2 id="dash-remediation-heading" className="section-title flex items-center gap-2">
            <ShieldCheck className="h-4 w-4 text-amber-500 dark:text-amber-400" aria-hidden="true" /> Secure auto-healing
          </h2>
          <p className="mt-0.5 text-sm text-slate-500 dark:text-slate-400">Guarded Docker restart — approvals stay on the monitor page.</p>
        </div>
        {catalog ? (
          killSwitchActive ? (
            <Badge tone="danger" dot className="whitespace-nowrap"><ShieldAlert className="h-3.5 w-3.5" aria-hidden="true" /> Kill switch ACTIVE</Badge>
          ) : (
            <Badge tone="success" dot>Kill switch off</Badge>
          )
        ) : null}
      </div>

      <div className="mt-4 space-y-3">
        {loading && !state ? (
          <LoadingState label="Loading remediation safety…" />
        ) : (
          <>
            {catalogFailed ? (
              <Notice tone="error">Remediation catalog unavailable{catalogError?.message ? ` — ${catalogError.message}` : ''}. Kill-switch state is unknown, not assumed off.</Notice>
            ) : (
              <dl className="space-y-2 text-sm">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <dt className="text-slate-500 dark:text-slate-400">Supported action</dt>
                  <dd className="font-mono text-xs font-semibold text-slate-800 dark:text-slate-100">restart_service</dd>
                </div>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <dt className="text-slate-500 dark:text-slate-400">Docker restart adapter</dt>
                  <dd>
                    {catalog ? (
                      <Badge tone={catalog.real_execution_available ? 'success' : 'neutral'} dot>
                        {catalog.real_execution_available ? 'Configured server-side' : 'Not configured'}
                      </Badge>
                    ) : <span className="text-slate-400">—</span>}
                  </dd>
                </div>
                {catalog?.note ? <p className="text-xs leading-relaxed text-slate-400">{catalog.note}</p> : null}
                {restartAction && restartAction.unavailable_reason ? (
                  <p className="text-xs text-slate-400">restart_service unavailable: {String(restartAction.unavailable_reason).replaceAll('_', ' ')} (deployment configuration required)</p>
                ) : null}
              </dl>
            )}

            {stages ? (
              <div className="rounded-xl border border-pg-border-subtle p-3" aria-label="Latest remediation execution lifecycle">
                <div className="flex items-center justify-between gap-2">
                  <ol className="flex flex-1 items-center">
                    {stages.map((stage, index) => (
                      <li key={stage.key} className="flex flex-1 items-center last:flex-none">
                        <span className="flex flex-col items-center gap-1">
                          <span className={`flex h-6 w-6 items-center justify-center rounded-full text-[10px] font-bold ring-4 ${STAGE_TONE[stage.tone]}`} aria-hidden="true">{index + 1}</span>
                          <span className="text-[10px] font-medium text-slate-500 dark:text-slate-400">{stage.label}</span>
                        </span>
                        {index < stages.length - 1 ? <span className={`mx-1 mb-4 h-px flex-1 ${stages[index + 1].tone === 'pending' ? 'bg-slate-300 dark:bg-slate-700' : 'bg-emerald-500/50'}`} aria-hidden="true" /> : null}
                      </li>
                    ))}
                  </ol>
                </div>
                <p className="pg-tabular mt-2 text-xs text-slate-500 dark:text-slate-400">
                  Latest: <span className="font-semibold text-slate-700 dark:text-slate-200">{focus.state}</span>{' '}
                  · {focus.dry_run ? 'simulated only (no real action executed)' : 'real-mode execution'}
                  {focus.service_recovered === true ? ' · service recovery verified' : focus.recovery_result ? ` · recovery: ${focus.recovery_result}` : ''}
                </p>
              </div>
            ) : null}

            <div className="border-t border-pg-border-subtle pt-3">
              <h3 className="text-sm font-semibold text-slate-800 dark:text-slate-100">Awaiting approval</h3>
              {state && monitorsRef.current?.length > 0 && state.execKnown === 0 ? (
                <div className="mt-2"><Notice tone="error">Execution history unavailable — pending approvals cannot be determined right now.</Notice></div>
              ) : state?.pending?.length ? (
                <>
                  {state.failedCount ? <div className="mt-2"><Notice tone="warning">Execution history could not be loaded for {state.failedCount} monitor(s); they are excluded rather than assumed clear.</Notice></div> : null}
                  <ul className="mt-2 divide-y divide-pg-border-subtle">
                    {state.pending.slice(0, 5).map((ex) => (
                      <li key={ex.id} className="flex flex-wrap items-center gap-2 py-2.5">
                        <div className="min-w-0 flex-1">
                          <Link to={`/monitors/${ex.monitorId}`} className="font-medium text-brand-700 hover:underline dark:text-cyan-300">{ex.monitorName}</Link>
                          <span className="pg-tabular font-mono text-xs text-slate-500 dark:text-slate-400"> · {ex.action} · {formatDateTime(ex.created_at)}</span>
                        </div>
                        {ex.dry_run ? <Badge tone="info">Dry-run</Badge> : <Badge tone="warning">Real execution</Badge>}
                        <Badge tone="warning" dot>Awaiting approval</Badge>
                        <Link to={`/monitors/${ex.monitorId}`} className="btn-secondary px-2.5 py-1 text-xs">Review on monitor</Link>
                      </li>
                    ))}
                  </ul>
                </>
              ) : (
                <div className="mt-2 flex items-center gap-2 rounded-xl border border-pg-border-subtle px-3 py-2.5 text-sm text-slate-500 dark:text-slate-400">
                  <ShieldCheck className="h-4 w-4 shrink-0 text-emerald-500" aria-hidden="true" />
                  No executions awaiting approval.
                </div>
              )}
              {state?.pending?.length > 5 ? <p className="mt-1 text-xs text-slate-400">Showing {Math.min(5, state.pending.length)} of {state.pending.length} pending — open a monitor to review the rest.</p> : null}
            </div>
            <div className="flex flex-wrap gap-2">
              <button type="button" className="btn-ghost px-2.5 py-1 text-xs" disabled={loading} onClick={() => { load({ force: true }); onRetryCatalog?.() }}>
                {loading ? 'Refreshing…' : 'Refresh safety data'}
              </button>
              {catalogFailed ? <button type="button" className="btn-ghost px-2.5 py-1 text-xs" onClick={onRetryCatalog}>Retry catalog</button> : null}
            </div>
          </>
        )}
      </div>
    </section>
  )
}

export default function DashboardPage() {
  const chart = useChartTheme()
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const [notice, setNotice] = useState(null)
  const [panelNonce, setPanelNonce] = useState(0)
  const [catalog, setCatalog] = useState(null)
  const [catalogError, setCatalogError] = useState(null)
  const [anomalySummary, setAnomalySummary] = useState({ state: 'loading' })
  const [visibleSeries, setVisibleSeries] = useState({ average: true, p95: true })
  const requestId = useRef(0)
  const [chartNode, chartWidth] = useContainerWidth()

  // Resolves true on success, false on failure/cancel. A response from a
  // superseded request can never overwrite newer data (requestId guard).
  const load = useCallback(async (opts) => {
    const current = ++requestId.current
    setLoading(true)
    setError(null)
    try {
      const response = await calls.dashboard(opts)
      if (current !== requestId.current) return false
      setData(response.data)
      return true
    } catch (err) {
      if (isCanceledError(err)) return false
      if (current === requestId.current) setError(getApiError(err))
      return false
    } finally {
      if (current === requestId.current) setLoading(false)
    }
  }, [])

  const loadCatalog = useCallback(async (opts) => {
    setCatalogError(null)
    try {
      setCatalog((await calls.remediationCatalog(opts)).data)
      return true
    } catch (err) {
      if (!isCanceledError(err)) setCatalogError(getApiError(err))
      return false
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    load({ signal: controller.signal })
    loadCatalog({ signal: controller.signal })
    return () => controller.abort()
  }, [load, loadCatalog])

  // Real force-refresh through the existing cache layer: no cache-busting
  // query params, no timers. Duplicate requests are prevented by state.
  const refresh = async () => {
    if (refreshing || loading) return
    setRefreshing(true)
    setNotice(null)
    const [dashboardOk, catalogOk] = await Promise.all([load({ force: true }), loadCatalog({ force: true })])
    if (dashboardOk && catalogOk) {
      setNotice({ tone: 'success', text: 'Dashboard refreshed with the latest data.' })
      setPanelNonce((value) => value + 1)
    } else if (dashboardOk) {
      setNotice({ tone: 'warning', text: 'Dashboard refreshed, but the remediation catalog could not be refreshed. Safety data may be stale.' })
    }
    // A dashboard failure is surfaced by the error banner below; the
    // previous data stays on screen.
    setRefreshing(false)
  }

  const handleSummary = useCallback((summary) => setAnomalySummary(summary), [])

  // Skeleton only on first load: a Refresh keeps the previous data (and
  // mounted panels) on screen instead of unmounting the whole page.
  if (loading && !data) {
    return (
      <div>
        <PageHeader title="Dashboard" />
        <Skeleton className="mb-4 h-12 w-full" />
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
          {Array.from({ length: 4 }).map((_, index) => (
            <Skeleton key={index} className="h-32" />
          ))}
        </div>
        <Skeleton className="mt-4 h-72" />
      </div>
    )
  }
  // A failed refresh keeps the last loaded dashboard visible with an
  // explicit error banner instead of replacing it with an error page.
  if (error && !data) {
    return (
      <div>
        <PageHeader title="Dashboard" />
        <div className="card">
          <ErrorState error={error} onRetry={() => load({ force: true })} />
        </div>
      </div>
    )
  }

  const chartData = latencyChartPoints(data?.latency_chart)
  const hasChartData = chartData.some((bucket) => bucket.avg_latency_ms !== null || bucket.p95_latency_ms !== null)
  const avgValues = chartData.map((b) => b.avg_latency_ms).filter((v) => typeof v === 'number')
  const p95Values = chartData.map((b) => b.p95_latency_ms).filter((v) => typeof v === 'number')
  const chartAvg = avgValues.length ? avgValues.reduce((a, b) => a + b, 0) / avgValues.length : null
  const chartP95Peak = p95Values.length ? Math.max(...p95Values) : null
  const chartLatest = [...chartData].reverse().find((b) => typeof b.avg_latency_ms === 'number') || null
  const donut = donutSegments({
    operational: data?.operational_monitors,
    down: data?.down_monitors,
    paused: data?.paused_monitors,
  })
  const openRecentCount = (data.recent_incidents || []).filter((i) => i.status === 'OPEN').length
  const monitors = data.monitors || []
  // Panels refetch only when the monitor set itself changes — a plain
  // dashboard Refresh returns fresh counts without re-running (or
  // unmounting) the panel analyses.
  const monitorsKey = monitors.map((m) => m.id).join(',')
  const operational = monitors.filter((m) => m.status === 'UP').length

  const anomalyKpi = {
    loading: { value: '…', hint: 'Analyzing monitors' },
    failed: { value: 'Unavailable', hint: 'Analysis failed for every monitor' },
    insufficient: { value: 'Baseline pending', hint: 'Insufficient history for detection' },
    notready: { value: 'Baseline pending', hint: 'Baselines not ready yet' },
    empty: { value: '0', hint: 'Nothing to analyse yet' },
    ok: { value: String(anomalySummary.count ?? 0), hint: anomalySummary.count ? 'Inspect the AIOps panel' : 'Baseline ready · nothing detected' },
  }[anomalySummary.state] || { value: '…', hint: 'Analyzing monitors' }

  return (
    <div>
      <PageHeader
        title="Dashboard"
        description="Mission control for your monitors, uptime, latency, and incidents."
        actions={
          <>
            <button type="button" className="btn-secondary" onClick={refresh} disabled={refreshing || loading} aria-busy={refreshing}>
              <RefreshCw className={`h-4 w-4 ${refreshing ? 'animate-spin' : ''}`} aria-hidden="true" /> {refreshing ? 'Refreshing…' : 'Refresh'}
            </button>
            <Link to="/monitors/new" className="btn-accent">
              Create monitor
            </Link>
          </>
        }
      />

      <nav className="-mx-1 mb-4 flex gap-1 overflow-x-auto px-1 pb-1" aria-label="Dashboard sections">
        {DASH_TABS.map(({ to, label, end }) => (
          <NavLink
            key={to}
            to={to}
            end={end}
            className={({ isActive }) =>
              `shrink-0 whitespace-nowrap rounded-lg px-3 py-1.5 text-sm font-medium transition ${
                isActive
                  ? 'bg-cyan-500/10 text-cyan-700 ring-1 ring-inset ring-cyan-400/25 dark:text-cyan-200'
                  : 'text-slate-500 hover:bg-white/5 hover:text-slate-800 dark:text-slate-400 dark:hover:text-slate-100'
              }`
            }
          >
            {label}
          </NavLink>
        ))}
      </nav>

      {notice ? <div className="mb-4"><Notice tone={notice.tone}>{notice.text}</Notice></div> : null}
      {error && data ? <div className="mb-4"><Notice tone="warning">Could not refresh dashboard data: {error.message} Showing the last loaded data.</Notice></div> : null}

      <section className="card pg-hover-card mb-4 flex flex-wrap items-center gap-x-6 gap-y-2 px-4 py-3" aria-label="System status summary">
        <RibbonItem label="Total monitors" value={data.total_monitors} dotClass="bg-cyan-400" />
        <RibbonItem label="Operational" value={data.operational_monitors} dotClass="bg-emerald-500" />
        <RibbonItem label="Down" value={data.down_monitors} dotClass="bg-rose-500" />
        <RibbonItem label="Paused" value={data.paused_monitors} dotClass="bg-slate-400" />
        <RibbonItem label="Active incidents" value={openRecentCount} hint="among the 10 most recent" dotClass="bg-amber-500" />
        <span className="ml-auto hidden text-xs text-slate-400 md:inline">Monitor health only — platform status is not implied by this summary.</span>
      </section>

      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <KpiCard
          label="Global service availability"
          accent="emerald"
          icon={Activity}
          ring={data.overall_uptime_percentage == null ? undefined : data.overall_uptime_percentage}
          value={data.overall_uptime_percentage == null ? '—' : <AnimatedNumber value={data.overall_uptime_percentage} format={formatPercent} />}
          hint="24h · failed vs non-failed checks"
        >
          {monitors.length ? (
            <div className="mt-3 flex flex-wrap gap-1" role="img" aria-label={`${operational} of ${monitors.length} monitors operational`}>
              {monitors.slice(0, 18).map((m) => (
                <span
                  key={m.id}
                  title={`${m.name}: ${m.status}`}
                  className={`h-2.5 w-2.5 rounded-[3px] ${m.status === 'UP' ? 'bg-emerald-500/80' : m.status === 'DOWN' ? 'bg-rose-500/80' : 'bg-slate-500/60'}`}
                />
              ))}
            </div>
          ) : null}
        </KpiCard>

        <KpiCard
          label="Global latency"
          accent="blue"
          icon={Gauge}
          value={data.average_response_latency_ms == null ? '—' : <AnimatedNumber value={data.average_response_latency_ms} format={(n) => `${n.toFixed(1)} ms`} />}
          hint="Average of the 100 most recent measured checks"
        >
          <Sparkline values={(data.latency_chart || []).map((b) => b.avg_latency_ms)} stroke={chart.series[0]} />
        </KpiCard>

        <KpiCard
          label="Predictive anomalies"
          accent="violet"
          icon={Radar}
          value={anomalyKpi.value}
          hint={anomalyKpi.hint}
        />

        <KpiCard
          label="Active incidents"
          accent="rose"
          icon={CircleX}
          value={<AnimatedNumber value={openRecentCount} format={(n) => Math.round(n)} />}
          hint="Open incidents among the 10 most recent"
        />
      </div>

      <section className="card pg-hover-card pg-hover-card--flat mt-4 overflow-hidden p-4 sm:p-5" aria-labelledby="latency-heading">
        <div className="mb-4 flex flex-wrap items-start justify-between gap-4">
          <div>
            <p className="eyebrow">Performance telemetry</p>
            <h2 id="latency-heading" className="mt-1 text-base font-semibold text-slate-900 dark:text-white">
              24-Hour Latency Distribution
            </h2>
            <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">Hourly average and P95 from measured checks. Gaps mean no measured checks. Missing hours are never shown as zero.</p>
          </div>
          <div className="flex flex-wrap items-center gap-3 sm:gap-5">
            <div className="text-right">
              <p className="text-[10px] font-semibold uppercase tracking-[0.14em] text-slate-400">Avg (24h)</p>
              <p className="pg-tabular text-sm font-semibold text-cyan-600 dark:text-cyan-300">{formatMs(chartAvg)}</p>
            </div>
            <div className="text-right">
              <p className="text-[10px] font-semibold uppercase tracking-[0.14em] text-slate-400">P95 peak</p>
              <p className="pg-tabular text-sm font-semibold text-amber-500 dark:text-amber-300">{formatMs(chartP95Peak)}</p>
            </div>
            <div className="text-right">
              <p className="text-[10px] font-semibold uppercase tracking-[0.14em] text-slate-400">Latest avg</p>
              <p className="pg-tabular text-sm font-semibold text-slate-700 dark:text-slate-200">{chartLatest ? formatMs(chartLatest.avg_latency_ms) : '?'}</p>
            </div>
            <div className="flex items-center gap-2 text-xs font-medium text-slate-600 dark:text-slate-300" role="group" aria-label="Toggle latency series">
              {[
                { key: 'average', label: 'Average', color: chart.series[4], dash: false },
                { key: 'p95', label: 'P95', color: chart.series[2], dash: true },
              ].map(({ key, label, color, dash }) => {
                const active = visibleSeries[key]
                return (
                  <button
                    key={key}
                    type="button"
                    aria-pressed={active}
                    onClick={() => setVisibleSeries((current) => ({ ...current, [key]: !current[key] }))}
                    className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 transition ${
                      active ? 'border-pg-border text-slate-700 dark:text-slate-200' : 'border-transparent text-slate-400 opacity-60'
                    }`}
                  >
                    <span
                      className={`h-0.5 w-5 rounded ${dash ? 'border-t-2 border-dashed' : ''}`}
                      style={dash ? { borderColor: color } : { backgroundColor: color }}
                      aria-hidden="true"
                    />
                    <span className={active ? '' : 'line-through'}>{label}</span>
                  </button>
                )
              })}
            </div>
          </div>
        </div>
        {hasChartData ? (
          <div ref={chartNode} className="h-72 sm:h-80" aria-labelledby="latency-heading">
            <LatencyChartSvg
              data={chartData}
              visibleSeries={visibleSeries}
              theme={chart}
              colors={{ average: chart.series[4], p95: chart.series[2] }}
              width={chartWidth}
              height={288}
              interval={tickIntervalForWidth(chartWidth)}
            />
            {!visibleSeries.average && !visibleSeries.p95 ? (
              <p className="mt-1 text-center text-xs text-slate-500 dark:text-slate-400" role="status">Both series are hidden. Use the legend above to show them again.</p>
            ) : null}
          </div>
        ) : (
          <EmptyState
            title="No latency samples yet"
            description="Latency will appear here after your monitors complete checks that receive a response."
          />
        )}
      </section>

      <div className="mt-4 grid gap-4 xl:grid-cols-12">
        <div className="min-w-0 space-y-4 xl:col-span-8">
          <section className="card pg-hover-card pg-hover-card--flat min-w-0" aria-labelledby="monitors-heading">
            <div className="flex items-center justify-between gap-3 border-b border-pg-border-subtle px-4 py-3 sm:px-5">
              <div>
                <h2 id="monitors-heading" className="text-base font-semibold text-slate-900 dark:text-white">
                  Core API &amp; infrastructure endpoints
                </h2>
                <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">Live monitor health, latest checks, and measured latency.</p>
              </div>
              <Link to="/monitors" className="shrink-0 text-sm font-medium text-brand-700 hover:underline dark:text-cyan-300">
                View all
              </Link>
            </div>
            {monitors.length === 0 ? (
              <EmptyState
                title="No monitors yet"
                description="Create a monitor to start tracking uptime and latency."
                action={
                  <Link to="/monitors/new" className="btn-primary">
                    Create monitor
                  </Link>
                }
              />
            ) : (
              <>
              <p className="px-4 pb-2 pt-2 text-[11px] text-slate-400 sm:hidden">Scroll horizontally to see all columns.</p>
              <div className="overflow-x-auto" role="region" aria-label="Core endpoints table" tabIndex={0}>
                <table className="table-base min-w-[560px]">
                  <thead>
                    <tr>
                      <th>Monitor</th>
                      <th>Status</th>
                      <th>Last checked</th>
                      <th>Latency</th>
                    </tr>
                  </thead>
                  <tbody>
                    {monitors.map((monitor) => (
                      <tr
                        key={monitor.id}
                        className={`border-l-2 ${
                          monitor.status === 'UP' ? 'border-l-emerald-500/70' : monitor.status === 'DOWN' ? 'border-l-rose-500/70' : 'border-l-slate-500/60'
                        }`}
                      >
                        <td>
                          <Link to={`/monitors/${monitor.id}`} className="font-medium text-slate-900 hover:text-brand-700 dark:text-slate-100 dark:hover:text-cyan-300">
                            {monitor.name}
                          </Link>
                          <p className="max-w-xs truncate text-xs text-slate-500 dark:text-slate-400">{monitor.url}</p>
                        </td>
                        <td>
                          <StatusBadge status={monitor.status} />
                        </td>
                        <td className="pg-tabular whitespace-nowrap text-sm">{formatDateTime(monitor.last_checked_at)}</td>
                        <td className="pg-tabular whitespace-nowrap text-sm">{formatMs(monitor.last_latency_ms)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              </>
            )}
          </section>

          <div className="grid gap-4 lg:grid-cols-2">
            <section className="card pg-status-card flex h-full min-w-0 flex-col p-4 sm:p-5" aria-labelledby="distribution-heading">
              <h2 id="distribution-heading" className="section-title">Monitor status distribution</h2>
              <p className="mt-1 text-sm text-slate-500 dark:text-slate-400">Counts from your current monitors.</p>
              {data.total_monitors > 0 && donut.total > 0 ? (
                <StatusDonut entries={donut.entries} total={data.total_monitors} denominator={donut.total} />
              ) : data.total_monitors > 0 ? (
                <div className="mt-3"><Notice tone="warning">Monitor status counts are unavailable right now, so no distribution is shown.</Notice></div>
              ) : (
                <EmptyState title="No monitors to chart yet" description="Status distribution appears once you create a monitor." />
              )}
              {donut.total > 0 && donut.total !== data.total_monitors ? (
                <p className="mt-3 text-xs text-amber-600 dark:text-amber-400">Status counts ({donut.total}) do not reconcile with the reported monitor total ({data.total_monitors}).</p>
              ) : null}
            </section>

            <section className="card pg-hover-card min-w-0" aria-labelledby="incidents-heading">
              <div className="flex items-center justify-between gap-3 border-b border-pg-border-subtle px-4 py-3">
                <div>
                  <h2 id="incidents-heading" className="text-base font-semibold text-slate-900 dark:text-white">
                    Recent incidents
                  </h2>
                  <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">Latest monitor incidents and current state.</p>
                </div>
                <Link to="/incidents" className="shrink-0 text-sm font-medium text-brand-700 hover:underline dark:text-cyan-300">
                  View all
                </Link>
              </div>
              {data.recent_incidents.length === 0 ? (
                <EmptyState title="No incidents recorded" description="Incidents appear after consecutive failed checks cross your threshold." />
              ) : (
                <ul className="divide-y divide-pg-border-subtle">
                  {data.recent_incidents.map((incident) => (
                    <li key={incident.id} className="flex items-center justify-between gap-3 px-4 py-3">
                      <div className="min-w-0">
                        <Link to={`/incidents/${incident.id}`} className="font-medium text-slate-800 hover:text-brand-700 dark:text-slate-100 dark:hover:text-cyan-300">
                          Incident {incident.id.slice(-6)}
                        </Link>
                        <p className="pg-tabular text-xs text-slate-500 dark:text-slate-400">Started {formatDateTime(incident.start_time)}</p>
                      </div>
                      <StatusBadge status={incident.status} />
                    </li>
                  ))}
                </ul>
              )}
            </section>
          </div>
        </div>

        <div className="min-w-0 space-y-4 xl:col-span-4">
          <AnomalyPanel monitors={monitors} monitorsKey={monitorsKey} onSummary={handleSummary} refreshNonce={panelNonce} />
          <RemediationPanel
            monitors={monitors}
            monitorsKey={monitorsKey}
            catalog={catalog}
            catalogFailed={Boolean(catalogError)}
            catalogError={catalogError}
            onRetryCatalog={() => loadCatalog({ force: true })}
            refreshNonce={panelNonce}
          />
        </div>
      </div>
    </div>
  )
}
