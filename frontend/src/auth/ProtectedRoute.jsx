import { Navigate, useLocation } from 'react-router-dom'
import { AlertCircle, RefreshCw } from 'lucide-react'
import { useAuth } from './AuthContext'
import { LoadingState } from '../components/States'

/* Accurate session-error presentation: a rate-limited or unavailable API
   is NOT an invalid session, so it must not be labelled as one (the token
   stays valid and retrying later works). */
// eslint-disable-next-line react-refresh/only-export-components
export function sessionErrorPresentation(authError) {
  const status = authError?.status
  const retryAfter = authError?.retryAfter
  if (status === 429) {
    return {
      title: 'Too many requests',
      description: `The API rate limit was reached${retryAfter ? `; try again in about ${retryAfter}s` : ''}. Your session is still valid.`,
      showSignInAgain: false,
    }
  }
  if (status === 503) {
    return { title: 'Service temporarily unavailable', description: authError?.message || 'The server is temporarily unavailable. Try again shortly.', showSignInAgain: false }
  }
  if (status === 0) {
    return { title: 'Cannot reach PulseGuard', description: authError?.message || 'The API is unreachable. Check your connection.', showSignInAgain: false }
  }
  return { title: 'We could not verify your session', description: authError?.message || 'The current user could not be loaded.', showSignInAgain: true }
}

export default function ProtectedRoute({ children }) {
  const { token, user, loading, authError, retryAuth, clearSession } = useAuth()
  const location = useLocation()

  if (loading) {
    return <LoadingState label="Loading your session…" />
  }
  if (!token) {
    return <Navigate to="/login" replace state={{ from: location.pathname }} />
  }
  if (authError || !user) {
    const presentation = sessionErrorPresentation(authError)
    return (
      <div className="flex min-h-screen items-center justify-center px-4">
        <div className="card w-full max-w-lg p-6 text-center">
          <span className="mx-auto mb-3 inline-flex rounded-full bg-amber-50 p-3 text-amber-600 dark:bg-amber-500/10 dark:text-amber-300">
            <AlertCircle className="h-6 w-6" aria-hidden="true" />
          </span>
          <h1 className="text-lg font-semibold text-slate-900 dark:text-white">{presentation.title}</h1>
          <p className="mt-2 text-sm text-slate-500">{presentation.description}</p>
          <div className="mt-5 flex justify-center gap-2">
            <button
              type="button"
              className="btn-primary"
              onClick={() => retryAuth().catch(() => {})}
            >
              <RefreshCw className="h-4 w-4" aria-hidden="true" /> Retry
            </button>
            {presentation.showSignInAgain ? (
              <button type="button" className="btn-secondary" onClick={clearSession}>
                Sign in again
              </button>
            ) : null}
          </div>
        </div>
      </div>
    )
  }
  return children
}
