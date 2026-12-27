import { lazy, Suspense, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  Activity, ArrowRight, BarChart3, Bell, Globe2, KeyRound, Radar, ShieldCheck,
  Siren, Sparkles, Timer, Workflow, Zap,
} from 'lucide-react'
import { useAuth } from '../auth/AuthContext'
import { useTheme } from '../theme/ThemeContext'
import { Moon, Sun } from 'lucide-react'
import { Badge } from '../components/ui'

const Globe = lazy(() => import('../components/Globe'))

const FILTERS = [
  { key: 'all', label: 'All Capabilities' },
  { key: 'monitoring', label: 'Monitoring & Telemetry' },
  { key: 'aiops', label: 'AIOps & Alerting' },
  { key: 'sre', label: 'Auto-Healing & SRE' },
]

const features = [
  {
    icon: Activity, category: 'monitoring', tile: 'bg-emerald-500/15 text-emerald-500 ring-emerald-400/25',
    title: 'API Uptime Monitoring',
    text: 'Scheduled HTTP checks with configurable intervals, timeouts, status-code policy, and response assertions.',
  },
  {
    icon: Timer, category: 'monitoring', tile: 'bg-cyan-500/15 text-cyan-500 ring-cyan-400/25',
    title: 'Latency Tracking',
    text: 'Per-check response-time history, windowed analytics, and hourly latency charts from real measured checks.',
  },
  {
    icon: Radar, category: 'aiops', tile: 'bg-violet-500/15 text-violet-500 ring-violet-400/25',
    title: 'Predictive Anomaly Detection', badge: 'Now Available in UI',
    text: 'Adaptive baselines, robust z-scores, and trend-based estimates from your stored checks and agent telemetry — in Monitor Intelligence today.',
  },
  {
    icon: Globe2, category: 'monitoring', tile: 'bg-teal-500/15 text-teal-500 ring-teal-400/25',
    title: 'Infrastructure Agent Monitoring',
    text: 'Agents authenticate with per-monitor keys and ingest CPU, memory, disk, and network telemetry.',
  },
  {
    icon: ShieldCheck, category: 'monitoring', tile: 'bg-blue-500/15 text-blue-500 ring-blue-400/25',
    title: 'SSL & Security Auditing',
    text: 'Certificate expiry and days remaining, security grade, and HSTS / CSP / X-Frame-Options presence captured on checks.',
  },
  {
    icon: Siren, category: 'sre', tile: 'bg-amber-500/15 text-amber-500 ring-amber-400/25',
    title: 'Incident Management',
    text: 'Incidents open after consecutive failures cross your threshold, and resolve on recovery with downtime and MTTR tracking.',
  },
  {
    icon: Bell, category: 'aiops', tile: 'bg-rose-500/15 text-rose-500 ring-rose-400/25',
    title: 'Intelligent Alerting',
    text: 'Email, Telegram, and webhook notifications per monitor and account-wide, with delivery history.',
  },
  {
    icon: BarChart3, category: 'sre', tile: 'bg-sky-500/15 text-sky-500 ring-sky-400/25',
    title: 'SRE & SLA Analytics',
    text: 'Monthly SLA, error budget, and apdex from daily aggregates — missing days are shown as gaps, never as 100% uptime.',
  },
]

const steps = [
  {
    tag: '01 / Add monitor', stepTone: 'text-emerald-600 dark:text-emerald-300 ring-emerald-500/30 bg-emerald-500/10',
    icon: Activity, title: 'Add your monitor',
    text: 'Point PulseGuard at an HTTPS endpoint, choose an interval, and optionally assert on the response content.',
  },
  {
    tag: '02 / Detect', stepTone: 'text-cyan-600 dark:text-cyan-300 ring-cyan-500/30 bg-cyan-500/10',
    icon: Radar, title: 'Detect anomalies & failures',
    text: 'Thresholds, assertions, and statistical AIOps turn failed checks into incidents — no silent outages.',
  },
  {
    tag: '03 / Investigate', stepTone: 'text-amber-600 dark:text-amber-300 ring-amber-500/30 bg-amber-500/10',
    icon: Workflow, title: 'Investigate incidents',
    text: 'Review check history, latency, and the security audit for the exact monitor and moment.',
  },
  {
    tag: '04 / Remediate', stepTone: 'text-violet-600 dark:text-violet-300 ring-violet-500/30 bg-violet-500/10',
    icon: Zap, title: 'Track & remediate safely',
    text: 'Follow SLA and error budget — and, only if you opt in, guarded Docker restart policies with approval gates, dry-run by default, and a server-side kill switch.',
  },
]

const previewRows = [
  { name: 'Primary API Gateway', detail: 'api.example.com/health' },
  { name: 'Checkout Service', detail: 'api.example.com/checkout' },
  { name: 'Docs & Status Site', detail: 'docs.example.com' },
]

export default function LandingPage() {
  const { token } = useAuth()
  const { theme, toggleTheme } = useTheme()
  const dark = theme === 'dark'
  const [filter, setFilter] = useState('all')
  const visibleFeatures = filter === 'all' ? features : features.filter((f) => f.category === filter)

  return (
    <div className="min-h-screen overflow-x-clip">
      <header className="sticky top-0 z-40 border-b border-pg-border bg-pg-bg-secondary/80 backdrop-blur dark:bg-obsidian-950/75">
        <div className="mx-auto flex max-w-7xl items-center justify-between px-4 py-3 sm:px-6">
          <Link to="/" className="flex min-w-0 items-center gap-2.5" aria-label="PulseGuard home">
            <span className="shrink-0 rounded-xl bg-gradient-to-br from-cyan-400 to-blue-600 p-2 text-white shadow-[0_0_18px_rgba(34,211,238,0.35)]"><Activity className="h-5 w-5" aria-hidden="true" /></span>
            <span className="min-w-0">
              <span className="flex items-center gap-2">
                <span className="truncate text-base font-bold tracking-tight text-slate-900 dark:text-white">PulseGuard</span>
                <span className="pg-tabular hidden rounded-full border border-pg-border px-1.5 py-px font-mono text-[10px] font-medium text-pg-muted sm:inline-flex">v0.1.0</span>
              </span>
              <span className="block text-[10px] font-medium uppercase tracking-[0.14em] text-slate-400">Monitor · Detect · Alert · Recover</span>
            </span>
          </Link>
          <nav className="flex shrink-0 items-center gap-2" aria-label="Public">
            <button type="button" className="btn-secondary px-2.5" onClick={toggleTheme} aria-label={`Switch to ${dark ? 'light' : 'dark'} theme`}>
              {dark ? <Sun className="h-4 w-4" aria-hidden="true" /> : <Moon className="h-4 w-4" aria-hidden="true" />}
            </button>
            {token ? (
              <Link to="/dashboard" className="btn-primary">Go to dashboard</Link>
            ) : (
              <>
                <Link to="/login" className="btn-secondary hidden sm:inline-flex">Sign in</Link>
                <Link to="/register" className="btn-primary">Start Monitoring</Link>
              </>
            )}
          </nav>
        </div>
      </header>

      <main>
        {/* PDF p1 — hero + illustrative dashboard preview */}
        <section className="relative mx-auto max-w-7xl px-4 pb-16 pt-14 sm:px-6 sm:pt-20" aria-labelledby="hero-heading">
          <div className="pointer-events-none absolute -left-24 top-0 -z-0 h-72 w-72 rounded-full bg-cyan-500/10 blur-3xl" aria-hidden="true" />
          <div className="pointer-events-none absolute -right-16 top-24 -z-0 h-72 w-72 rounded-full bg-blue-600/10 blur-3xl" aria-hidden="true" />
          <div className="relative grid items-center gap-10 lg:grid-cols-2">
            <div>
              <p className="inline-flex items-center gap-1.5 rounded-full border border-cyan-500/25 bg-cyan-500/10 px-3 py-1 text-[11px] font-semibold uppercase tracking-[0.14em] text-cyan-700 dark:text-cyan-300">
                <Sparkles className="h-3.5 w-3.5" aria-hidden="true" /> Intelligent observability &amp; auto-healing
              </p>
              <h1 id="hero-heading" className="mt-5 text-4xl font-bold leading-[1.05] tracking-tight text-slate-900 dark:text-white sm:text-5xl">
                Know{' '}
                <span className="bg-gradient-to-r from-emerald-600 via-cyan-600 to-blue-600 bg-clip-text text-transparent dark:from-teal-300 dark:via-cyan-300 dark:to-blue-400">Before</span>
                <br />
                Your{' '}
                <span className="bg-gradient-to-r from-cyan-600 to-blue-600 bg-clip-text text-transparent dark:from-cyan-300 dark:to-blue-400">Users Do.</span>
              </h1>
              <p className="mt-5 max-w-xl text-lg text-slate-600 dark:text-slate-300">
                Monitor API uptime, detect micro-anomalies, and — where you opt in — auto-recover infrastructure with guarded Docker remediation. Lightweight, secure, and self-hosted.
              </p>
              <div className="mt-8 flex flex-wrap gap-3">
                <Link to={token ? '/dashboard' : '/register'} className="btn-primary px-5 py-3 text-base">
                  Start Monitoring <ArrowRight className="h-4 w-4" aria-hidden="true" />
                </Link>
                <Link to={token ? '/dashboard' : '/login'} className="btn-secondary px-5 py-3 text-base">
                  {token ? 'Explore Dashboard' : 'Sign in'}
                </Link>
              </div>
              <p className="mt-4 flex items-center gap-2 text-sm text-slate-500 dark:text-slate-400">
                <KeyRound className="h-4 w-4 shrink-0" aria-hidden="true" />
                Password or email OTP login. No credit card required to create an account.
              </p>
            </div>

            <div className="card-elevated relative p-5 shadow-glow" aria-label="PulseGuard dashboard preview">
              <div className="mb-4 flex items-center justify-between gap-3">
                <p className="text-sm font-semibold text-slate-800 dark:text-slate-100">Operations overview</p>
                <span className="inline-flex shrink-0 items-center gap-1.5 rounded-full bg-cyan-500/10 px-2.5 py-1 text-xs font-semibold text-cyan-700 ring-1 ring-inset ring-cyan-500/25 dark:text-cyan-300">Preview</span>
              </div>
              <div className="grid grid-cols-3 gap-3" aria-hidden="true">
                {[['Uptime (24h)', '24h window'], ['Avg latency', 'Measured checks'], ['Incidents', 'Threshold-based']].map(([k, v]) => (
                  <div key={k} className="rounded-xl border border-pg-border-subtle bg-pg-elevated/60 p-3">
                    <p className="text-[11px] font-semibold uppercase tracking-wide text-slate-500 dark:text-slate-400">{k}</p>
                    <div className="mt-2 h-5 w-14 max-w-full rounded-md bg-slate-200/80 dark:bg-slate-700/60" />
                    <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">{v}</p>
                  </div>
                ))}
              </div>
              <div className="mt-4 flex items-end gap-1.5" aria-hidden="true">
                {[38, 52, 44, 66, 58, 74, 62, 84, 70, 92, 78, 88].map((h, i) => (
                  <span key={i} className="flex-1 rounded-t-md bg-gradient-to-t from-emerald-500/60 to-cyan-400/70" style={{ height: `${h * 0.7}px` }} />
                ))}
              </div>
              <div className="mt-4 space-y-2" aria-hidden="true">
                {previewRows.map(({ name, detail }) => (
                  <div key={name} className="flex items-center justify-between gap-3 rounded-lg border border-pg-border-subtle bg-pg-elevated/60 px-3 py-2">
                    <span className="flex min-w-0 items-center gap-2">
                      <span className="h-2 w-2 shrink-0 rounded-full bg-emerald-500" />
                      <span className="min-w-0">
                        <span className="block truncate text-sm font-medium text-slate-700 dark:text-slate-200">{name}</span>
                        <span className="block truncate font-mono text-[11px] text-slate-400">{detail}</span>
                      </span>
                    </span>
                    <span className="flex shrink-0 items-center gap-2">
                      <span className="hidden items-end gap-0.5 sm:flex" aria-hidden="true">
                        {[5, 8, 6, 9, 7, 10, 8].map((h, i) => (
                          <span key={i} className="w-1 rounded-sm bg-emerald-500/80" style={{ height: `${h}px` }} />
                        ))}
                      </span>
                      <span className="text-xs font-semibold text-emerald-600 dark:text-emerald-400">Operational</span>
                    </span>
                  </div>
                ))}
              </div>
              <p className="mt-3 text-xs text-slate-500 dark:text-slate-400">Preview only — your dashboard shows your real monitors, AIOps, and measured data.</p>
            </div>
          </div>
        </section>

        {/* PDF p2 — illustrative global network */}
        <section className="relative overflow-hidden border-y border-pg-border bg-white/60 py-16 dark:bg-obsidian-900/60" aria-labelledby="globe-heading">
          <div className="pointer-events-none absolute right-0 top-1/3 h-80 w-80 rounded-full bg-cyan-500/10 blur-3xl" aria-hidden="true" />
          <div className="relative mx-auto grid max-w-7xl items-center gap-10 px-4 sm:px-6 lg:grid-cols-2">
            <div>
              <p className="eyebrow">Global observability network</p>
              <h2 id="globe-heading" className="mt-3 text-3xl font-bold tracking-tight text-slate-900 dark:text-white sm:text-4xl">
                One pulse, checked{' '}
                <span className="bg-gradient-to-r from-cyan-600 to-blue-600 bg-clip-text text-transparent dark:from-cyan-300 dark:to-blue-400">worldwide.</span>
              </h2>
              <p className="mt-4 max-w-lg text-slate-600 dark:text-slate-300">
                PulseGuard’s illustrative network spans the Americas, Europe, and Asia-Pacific. Rotating markers show planned monitoring regions at their real coordinates — an illustration, not live probe telemetry.
              </p>
              <Link to={token ? '/dashboard' : '/register'} className="btn-primary mt-6">
                Create your first monitor <ArrowRight className="h-4 w-4" aria-hidden="true" />
              </Link>
            </div>
            <div className="relative">
              <div className="pointer-events-none absolute inset-0 -z-0 scale-90 rounded-full bg-cyan-500/15 blur-3xl" aria-hidden="true" />
              <Suspense fallback={<div className="flex min-h-72 items-center justify-center text-sm text-slate-500" role="status">Loading globe visualization…</div>}>
                <Globe className="relative mx-auto w-full max-w-[560px]" />
              </Suspense>
            </div>
          </div>
        </section>

        {/* PDF p3 — capabilities with real category filtering */}
        <section className="mx-auto max-w-7xl px-4 py-16 sm:px-6" aria-labelledby="features-heading">
          <p className="eyebrow text-center">Platform capabilities &amp; engine features</p>
          <h2 id="features-heading" className="mt-3 text-center text-3xl font-bold tracking-tight text-slate-900 dark:text-white sm:text-4xl">Everything you need to stay sharp</h2>
          <p className="mx-auto mt-3 max-w-2xl text-center text-slate-600 dark:text-slate-300">Production-grade observability and guarded remediation, built from measured data. Every capability below is implemented today.</p>
          <div className="mt-8 flex flex-wrap justify-center gap-2" role="group" aria-label="Filter capabilities by category">
            {FILTERS.map(({ key, label }) => (
              <button
                key={key}
                type="button"
                aria-pressed={filter === key}
                onClick={() => setFilter(key)}
                className={filter === key ? 'btn-primary px-3.5 py-1.5 text-xs' : 'btn-secondary px-3.5 py-1.5 text-xs'}
              >
                {label}
              </button>
            ))}
          </div>
          <div className="mt-10 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            {visibleFeatures.map(({ icon: Icon, title, text, tile, badge }) => (
              <article key={title} className="card group p-5 transition duration-200 hover:-translate-y-0.5 hover:border-cyan-400/40 hover:shadow-glow">
                <span className={`inline-flex rounded-xl p-2.5 ring-1 ring-inset ${tile}`}><Icon className="h-5 w-5" aria-hidden="true" /></span>
                <h3 className="mt-4 text-base font-semibold text-slate-900 dark:text-white">{title}</h3>
                <p className="mt-1.5 text-sm text-slate-600 dark:text-slate-400">{text}</p>
                <Badge tone="success" dot className="mt-4">{badge || 'Available'}</Badge>
              </article>
            ))}
          </div>
        </section>

        {/* PDF p4 — how it works, CTA, footer */}
        <section className="border-y border-pg-border bg-white/60 py-16 dark:bg-obsidian-900/60" aria-labelledby="how-heading">
          <div className="mx-auto max-w-7xl px-4 sm:px-6">
            <p className="eyebrow text-center">How it works</p>
            <h2 id="how-heading" className="mt-3 text-center text-3xl font-bold tracking-tight text-slate-900 dark:text-white sm:text-4xl">From endpoint to insight in minutes</h2>
            <p className="mx-auto mt-3 max-w-2xl text-center text-slate-600 dark:text-slate-300">Four streamlined steps to API observability — with remediation that stays opt-in, dry-run by default, and behind a kill switch.</p>
            <ol className="relative mt-10 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
              {steps.map(({ icon: Icon, title, text, tag, stepTone }, i) => (
                <li key={title} className="card group relative p-5 transition duration-200 hover:-translate-y-0.5 hover:border-cyan-400/40">
                  <div className="flex items-start justify-between gap-2">
                    <span className={`pg-tabular inline-flex rounded-full px-2.5 py-1 text-[11px] font-bold uppercase tracking-wide ring-1 ring-inset ${stepTone}`}>{tag}</span>
                    <span className="inline-flex rounded-full bg-slate-100 p-2 text-slate-500 ring-1 ring-inset ring-slate-200 dark:bg-slate-800 dark:text-slate-300 dark:ring-slate-700"><Icon className="h-4 w-4" aria-hidden="true" /></span>
                  </div>
                  <h3 className="mt-4 font-semibold text-slate-900 dark:text-white">{title}</h3>
                  <p className="mt-1.5 text-sm text-slate-600 dark:text-slate-400">{text}</p>
                  {i < steps.length - 1 ? (
                    <span className="pointer-events-none absolute -right-3 top-1/2 z-10 hidden -translate-y-1/2 text-cyan-500 lg:block" aria-hidden="true">
                      <Activity className="h-4 w-4" />
                    </span>
                  ) : null}
                </li>
              ))}
            </ol>
          </div>
        </section>

        <section className="mx-auto max-w-7xl px-4 py-16 sm:px-6" aria-labelledby="cta-heading">
          <div className="card-elevated relative overflow-hidden p-8 text-center shadow-glow sm:p-12">
            <div className="pointer-events-none absolute inset-0 bg-gradient-to-br from-cyan-500/15 via-transparent to-violet-600/15" aria-hidden="true" />
            <div className="relative">
              <p className="inline-flex items-center gap-1.5 rounded-full border border-pg-border px-3 py-1 text-[11px] font-semibold uppercase tracking-[0.14em] text-pg-muted">
                <Sparkles className="h-3.5 w-3.5" aria-hidden="true" /> Start monitoring today
              </p>
              <h2 id="cta-heading" className="mt-4 text-3xl font-bold tracking-tight text-slate-900 dark:text-white">Start monitoring in minutes.</h2>
              <p className="mx-auto mt-3 max-w-xl text-slate-600 dark:text-slate-300">
                Create your account, add your first endpoint, and get alerted before your users notice an issue. Lightweight, secure, and self-hosted with Docker.
              </p>
              <div className="mt-7 flex flex-wrap justify-center gap-3">
                <Link to={token ? '/dashboard' : '/register'} className="btn-primary px-5 py-3 text-base">
                  {token ? 'Go to dashboard' : 'Create free account'} <ArrowRight className="h-4 w-4" aria-hidden="true" />
                </Link>
                <Link to={token ? '/dashboard' : '/login'} className="btn-secondary px-5 py-3 text-base">
                  {token ? 'Explore Dashboard' : 'Sign in'}
                </Link>
              </div>
              <p className="mt-4 flex items-center justify-center gap-2 text-xs text-slate-500 dark:text-slate-400">
                <KeyRound className="h-3.5 w-3.5" aria-hidden="true" />
                Password or email OTP sign-in · No credit card required
              </p>
            </div>
          </div>
        </section>
      </main>

      <footer className="border-t border-pg-border py-10">
        <div className="mx-auto flex max-w-7xl flex-col gap-6 px-4 sm:px-6 md:flex-row md:items-start md:justify-between">
          <div>
            <p className="flex items-center gap-2 font-bold text-slate-900 dark:text-white"><span className="rounded-lg bg-gradient-to-br from-cyan-500 to-blue-600 p-1.5 text-white"><Activity className="h-4 w-4" aria-hidden="true" /></span> PulseGuard</p>
            <p className="mt-2 text-sm text-slate-500">Monitor. Detect. Alert. Recover.</p>
            <p className="mt-1 text-xs text-slate-400">© {new Date().getFullYear()} PulseGuard. All rights reserved.</p>
          </div>
          <nav className="grid grid-cols-2 gap-x-12 gap-y-2 text-sm" aria-label="Footer">
            <Link to="/login" className="text-slate-600 hover:text-brand-700 dark:text-slate-300">Sign in</Link>
            <Link to="/register" className="text-slate-600 hover:text-brand-700 dark:text-slate-300">Create account</Link>
            <Link to="/login/otp" className="text-slate-600 hover:text-brand-700 dark:text-slate-300">Email OTP sign-in</Link>
            <Link to="/dashboard" className="text-slate-600 hover:text-brand-700 dark:text-slate-300">Dashboard</Link>
          </nav>
          <p className="max-w-xs text-xs leading-relaxed text-slate-500">Public status pages live at <span className="font-mono">/status/&lt;username&gt;</span> for accounts that choose to share monitors.</p>
        </div>
      </footer>
    </div>
  )
}
