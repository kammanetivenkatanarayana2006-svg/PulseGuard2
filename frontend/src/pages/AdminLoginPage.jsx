import { useState } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { ArrowRight, Eye, EyeOff, Lock, Shield, User } from 'lucide-react'
import { useAuth } from '../auth/AuthContext'
import { getApiError } from '../api/client'
import { Notice } from '../components/States'
import AuthShell from '../components/AuthShell'
import { retryMessage, useRetryAfter } from './lib/retryAfter'

/* Dedicated administrator sign-in. Uses the exact same backend
   authentication and session storage as normal login; the role check
   that follows uses the authoritative user record returned by the
   backend (/api/me), never a client-supplied or token-claim role. */
export default function AdminLoginPage() {
  const { loginAdmin } = useAuth()
  const navigate = useNavigate()
  const location = useLocation()
  const [identifier, setIdentifier] = useState('')
  const [password, setPassword] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [error, setError] = useState(null)
  const [denied, setDenied] = useState(false)
  const [busy, setBusy] = useState(false)
  const retrySeconds = useRetryAfter(error?.retryAfter, error)
  const rateLimited = (retrySeconds ?? 0) > 0

  const submit = async (event) => {
    event.preventDefault()
    if (busy) return
    setBusy(true)
    setError(null)
    setDenied(false)
    try {
      // loginAdmin verifies the stored role server-side (/api/me)
      // before any session exists; non-admins reject with
      // code "admin_required" and no session is created.
      await loginAdmin({ identifier, password })
      navigate('/admin', { replace: true })
    } catch (err) {
      if (err?.code === 'admin_required') {
        setDenied(true)
      } else {
        setError(getApiError(err))
      }
    } finally {
      setBusy(false)
    }
  }

  return (
    <AuthShell
      title="Administrator Login"
      subtitle="Platform administrators only. Your account must already hold the admin role."
    >
      <form className="space-y-4" onSubmit={submit}>
        {location.state?.adminRegistered ? (
          <Notice tone="success">Administrator account created. Sign in with your new credentials.</Notice>
        ) : null}
        {denied ? (
          <Notice tone="error">Access denied: this account does not have administrator privileges.</Notice>
        ) : error ? (
          <Notice tone="error">{error.message}{retryMessage(retrySeconds)}</Notice>
        ) : null}
        <div>
          <label className="pg-auth-label" htmlFor="admin-identifier">Username or email</label>
          <div className="pg-auth-input-wrap">
            <User className="pg-auth-input-icon" aria-hidden="true" />
            <input
              id="admin-identifier"
              className="pg-auth-input"
              autoComplete="username"
              placeholder="admin@company.com"
              value={identifier}
              onChange={(event) => setIdentifier(event.target.value)}
              required
            />
          </div>
        </div>
        <div>
          <label className="pg-auth-label" htmlFor="admin-password">Password</label>
          <div className="pg-auth-input-wrap">
            <Lock className="pg-auth-input-icon" aria-hidden="true" />
            <input
              id="admin-password"
              type={showPassword ? 'text' : 'password'}
              className="pg-auth-input pg-auth-input-password"
              autoComplete="current-password"
              placeholder="Enter your password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              required
            />
            <button
              type="button"
              className="pg-auth-eye"
              onClick={() => setShowPassword((v) => !v)}
              aria-label={showPassword ? 'Hide password' : 'Show password'}
              aria-pressed={showPassword}
            >
              {showPassword ? <EyeOff className="h-4 w-4" aria-hidden="true" /> : <Eye className="h-4 w-4" aria-hidden="true" />}
            </button>
          </div>
        </div>
        <button
          type="submit"
          className="btn-auth group w-full"
          disabled={busy || rateLimited}
          aria-label={busy || rateLimited ? undefined : 'Admin Login'}
        >
          {busy ? (
            <>
              <span className="h-4 w-4 animate-spin rounded-full border-2 border-white/40 border-t-white" aria-hidden="true" />
              Signing in…
            </>
          ) : rateLimited ? `Retry in ${retrySeconds}s` : (
            <>
              <Shield className="h-4 w-4" aria-hidden="true" />
              <span>Admin Login</span>
              <ArrowRight className="pg-auth-arrow h-4 w-4" aria-hidden="true" />
            </>
          )}
        </button>
        <p className="pt-1 text-center text-sm pg-auth-muted">
          Invited administrator?{' '}
          <Link to="/admin/register" className="pg-auth-link">Admin Register</Link>
        </p>
        <p className="text-center text-sm pg-auth-muted">
          Forgot your password?{' '}
          <Link to="/forgot-password" className="pg-auth-link">Forgot Password</Link>
        </p>
        <p className="text-center text-sm pg-auth-muted">
          <Link to="/login" className="pg-auth-link">Back to user login</Link>
        </p>
      </form>
    </AuthShell>
  )
}
