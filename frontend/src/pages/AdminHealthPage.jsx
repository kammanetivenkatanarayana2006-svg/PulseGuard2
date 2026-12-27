import { useCallback, useEffect, useState } from 'react'
import PageHeader from '../components/PageHeader'
import { ErrorState, LoadingState } from '../components/States'
import { calls } from '../api/endpoints'
import { isCanceledError } from '../api/client'
import { formatDateTime } from './lib/format'

function tone(status) {
  if (status === 'healthy') return 'text-emerald-600 dark:text-emerald-300'
  if (status === 'unavailable') return 'text-rose-600 dark:text-rose-300'
  if (status === 'degraded') return 'text-amber-600 dark:text-amber-300'
  return 'text-slate-500 dark:text-slate-300'
}

function ComponentCard({ title, component }) {
  return (
    <section className="card pg-hover-card p-5" aria-label={title}>
      <p className="text-[11px] font-semibold uppercase tracking-[0.14em] text-slate-500 dark:text-slate-400">{title}</p>
      <p className={`mt-2 text-xl font-semibold capitalize ${tone(component?.status)}`}>{component?.status ?? 'unknown'}</p>
      <p className="mt-1 text-sm text-slate-500 dark:text-slate-400">{component?.detail ?? ''}</p>
    </section>
  )
}

export default function AdminHealthPage() {
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [reloadKey, setReloadKey] = useState(0)
  const load = useCallback(() => setReloadKey((k) => k + 1), [])

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError(null)
    calls.adminHealth({ signal: controller.signal })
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
        title="System health"
        description="Live status checks. Configuration values and secrets are never displayed."
        actions={<button type="button" className="btn-secondary" onClick={load} disabled={loading}>Re-check</button>}
      />
      {loading ? <LoadingState label="Checking services…" /> : null}
      {!loading && error ? <ErrorState error={error} onRetry={load} title="Health check failed" /> : null}
      {!loading && !error && data ? (
        <>
          <p className={`mb-6 text-lg font-semibold capitalize ${tone(data.status)}`} role="status">
            Overall: {data.status}
          </p>
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
            <ComponentCard title="Backend" component={data.backend} />
            <ComponentCard title="Database" component={data.database} />
            <ComponentCard title="Scheduler" component={data.scheduler} />
          </div>
          <section className="card pg-hover-card mt-6 p-5" aria-label="Deployment">
            <h2 className="text-base font-semibold text-slate-900 dark:text-white">Deployment</h2>
            <dl className="mt-2 text-sm">
              <div className="flex justify-between border-b border-pg-border py-2"><dt className="text-slate-500 dark:text-slate-400">Environment</dt><dd className="font-medium text-slate-800 dark:text-slate-100">{data.environment}</dd></div>
              <div className="flex justify-between border-b border-pg-border py-2"><dt className="text-slate-500 dark:text-slate-400">Application version</dt><dd className="font-medium text-slate-800 dark:text-slate-100">{data.app_version}</dd></div>
              <div className="flex justify-between py-2"><dt className="text-slate-500 dark:text-slate-400">Checked at</dt><dd className="font-medium text-slate-800 dark:text-slate-100">{formatDateTime(data.checked_at)}</dd></div>
            </dl>
          </section>
        </>
      ) : null}
    </div>
  )
}
