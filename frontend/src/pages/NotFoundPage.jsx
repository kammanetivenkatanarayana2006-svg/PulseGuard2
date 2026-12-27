import { Link } from 'react-router-dom'
import { Compass } from 'lucide-react'

export default function NotFoundPage() {
  return (
    <div className="flex min-h-[60vh] flex-col items-center justify-center gap-3 px-4 text-center">
      <span className="rounded-full bg-cyan-500/10 p-3 text-cyan-600 ring-1 ring-inset ring-cyan-500/25 dark:text-cyan-300"><Compass className="h-6 w-6" aria-hidden="true" /></span>
      <p className="text-sm font-semibold uppercase tracking-wide text-brand-700 dark:text-cyan-300">404</p>
      <h1 className="text-2xl font-semibold text-slate-900 dark:text-white">Page not found</h1>
      <p className="max-w-md text-sm text-slate-500 dark:text-slate-400">The page may have moved, or you may not have access to the requested resource.</p>
      <Link to="/dashboard" className="btn-primary">Go to dashboard</Link>
    </div>
  )
}
