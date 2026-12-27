import { AlertCircle, Inbox, Loader2, RefreshCw } from 'lucide-react'
import { getApiError } from '../api/client'

export function LoadingState({ label = 'Loading…' }) {
  return (
    <div className="flex min-h-40 flex-col items-center justify-center gap-3 text-slate-500 dark:text-slate-400">
      <Loader2 className="h-6 w-6 animate-spin text-pg-accent-2" aria-hidden="true" />
      <p className="text-sm">{label}</p>
    </div>
  )
}

export function Skeleton({ className = '' }) {
  return <div className={`animate-pulse rounded-lg bg-slate-200/80 dark:bg-slate-800 ${className}`} aria-hidden="true" />
}

export function EmptyState({ title, description, action, icon: Icon = Inbox }) {
  return (
    <div className="flex flex-col items-center justify-center gap-3 px-6 py-14 text-center">
      <span className="rounded-full bg-slate-100 p-3 text-slate-500 ring-1 ring-inset ring-slate-200 dark:bg-slate-800 dark:text-slate-400 dark:ring-slate-700">
        <Icon className="h-6 w-6" aria-hidden="true" />
      </span>
      <h3 className="text-base font-semibold text-slate-800 dark:text-slate-100">{title}</h3>
      {description ? <p className="max-w-md text-sm text-slate-500 dark:text-slate-400">{description}</p> : null}
      {action}
    </div>
  )
}

export function ErrorState({ error, onRetry, title = 'Something went wrong' }) {
  // Already-normalized errors carry status; raw axios errors carry a
  // response; synthetic { message } errors keep their own message
  // instead of being overwritten by the generic network text.
  const info =
    error?.status !== undefined
      ? error
      : error?.response || error?.code
        ? getApiError(error)
        : { message: error?.message || 'Something went wrong.', code: error?.code || null }
  return (
    <div className="flex flex-col items-center justify-center gap-3 px-6 py-12 text-center">
      <span className="rounded-full bg-rose-50 p-3 text-rose-600 ring-1 ring-inset ring-rose-200 dark:bg-rose-500/10 dark:text-rose-300 dark:ring-rose-500/30">
        <AlertCircle className="h-6 w-6" aria-hidden="true" />
      </span>
      <h3 className="text-base font-semibold text-slate-800 dark:text-slate-100">{title}</h3>
      <p className="max-w-lg text-sm text-slate-500 dark:text-slate-400">{info.message}</p>
      {info.code ? <p className="pg-tabular font-mono text-xs text-slate-400 dark:text-slate-500">{info.code}</p> : null}
      {onRetry ? (
        <button type="button" className="btn-secondary" onClick={onRetry}>
          <RefreshCw className="h-4 w-4" aria-hidden="true" /> Retry
        </button>
      ) : null}
    </div>
  )
}

export function Notice({ tone = 'info', children }) {
  const tones = {
    info: 'border-brand-200 bg-brand-50 text-brand-800 dark:border-brand-500/30 dark:bg-brand-500/10 dark:text-brand-200',
    success: 'border-emerald-200 bg-emerald-50 text-emerald-800 dark:border-emerald-500/30 dark:bg-emerald-500/10 dark:text-emerald-300',
    warning: 'border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-300',
    error: 'border-rose-200 bg-rose-50 text-rose-800 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-300',
  }
  return (
    <div className={`rounded-lg border px-3 py-2 text-sm ${tones[tone] || tones.info}`} role="status">
      {children}
    </div>
  )
}
