import { Link } from 'react-router-dom'
import { ShieldX } from 'lucide-react'
import { useAuth } from './AuthContext'

export default function RoleRoute({ role, children }) {
  const { user } = useAuth()
  if (user?.role !== role) {
    return (
      <div className="card flex flex-col items-center gap-3 px-6 py-14 text-center">
        <span className="rounded-full bg-rose-50 p-3 text-rose-600 ring-1 ring-inset ring-rose-200 dark:bg-rose-500/10 dark:text-rose-300 dark:ring-rose-500/30">
          <ShieldX className="h-6 w-6" aria-hidden="true" />
        </span>
        <h2 className="text-base font-semibold text-slate-900 dark:text-white">Insufficient permission</h2>
        <p className="max-w-md text-sm text-slate-500 dark:text-slate-400">
          This area requires the <code className="font-mono">{role}</code> role.
        </p>
        <Link to="/dashboard" className="btn-secondary">Return to dashboard</Link>
      </div>
    )
  }
  return children
}
