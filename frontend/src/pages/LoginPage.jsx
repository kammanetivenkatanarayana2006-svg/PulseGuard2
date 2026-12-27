import { useState } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { ArrowRight, Eye, EyeOff, Lock, User } from 'lucide-react'
import { useAuth } from '../auth/AuthContext'
import { getApiError } from '../api/client'
import { Notice } from '../components/States'
import AuthShell from '../components/AuthShell'
import { retryMessage, useRetryAfter } from './lib/retryAfter'

export default function LoginPage() {
  const { login } = useAuth()
  const navigate = useNavigate()
  const location = useLocation()
  const [identifier, setIdentifier] = useState('')
  const [password, setPassword] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)
  const retrySeconds = useRetryAfter(error?.retryAfter, error)
  const rateLimited = (retrySeconds ?? 0) > 0

  const submit = async (event) => {
    event.preventDefault()
    if (busy) return
    setBusy(true)
    setError(null)
    try {
      await login({ identifier, password })
      navigate(location.state?.from || '/dashboard', { replace: true })
    } catch (err) {
      setError(getApiError(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <AuthShell
      activeTab="password"
      title="Welcome Back, Operator"
      subtitle="Authenticate to access the PulseGuard mission control console."
    >
      <form className="space-y-4" onSubmit={submit}>
        {location.state?.accountDeleted ? (
          <Notice tone="info">Your account has been deleted.</Notice>
        ) : location.state?.emailChanged ? (
          <Notice tone="success">Email updated. Sign in with your new email address.</Notice>
        ) : location.state?.passwordChanged ? (
          <Notice tone="success">Password changed. Sign in with your new password.</Notice>
        ) : location.state?.registered ? (
          <Notice tone="success">Account created. Sign in with your new credentials.</Notice>
        ) : null}
        {error ? <Notice tone="error">{error.message}{retryMessage(retrySeconds)}</Notice> : null}
        <div>
          <label className="pg-auth-label" htmlFor="identifier">
            Username or email
          </label>
          <div className="pg-auth-input-wrap">
            <User className="pg-auth-input-icon" aria-hidden="true" />
            <input
              id="identifier"
              className="pg-auth-input"
              autoComplete="username"
              placeholder="operator@company.com"
              value={identifier}
              onChange={(event) => setIdentifier(event.target.value)}
              required
            />
          </div>
        </div>
        <div>
          <label className="pg-auth-label" htmlFor="password">
            Password
          </label>
          <div className="pg-auth-input-wrap">
            <Lock className="pg-auth-input-icon" aria-hidden="true" />
            <input
              id="password"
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
          aria-label={busy || rateLimited ? undefined : 'Sign in'}
        >
          {busy ? (
            <>
              <span className="h-4 w-4 animate-spin rounded-full border-2 border-white/40 border-t-white" aria-hidden="true" />
              Signing in…
            </>
          ) : rateLimited ? `Retry in ${retrySeconds}s` : (
            <>
              <span>Sign in to Dashboard</span>
              <ArrowRight className="pg-auth-arrow h-4 w-4" aria-hidden="true" />
            </>
          )}
        </button>
        <p className="pt-1 text-center text-sm pg-auth-muted">
          New operator?{' '}
          <Link to="/register" className="pg-auth-link">
            Register account
          </Link>
        </p>
        <p className="text-center text-sm pg-auth-muted">
          Forgot your password?{' '}
          <Link to="/forgot-password" className="pg-auth-link">
            Forgot Password
          </Link>
        </p>
        <div className="border-t border-white/10 pt-3 text-center dark:border-white/10">
          <p className="text-sm pg-auth-muted">
            Platform administrator?{' '}
            <Link to="/admin/login" className="pg-auth-link">
              Admin Login
            </Link>
          </p>
          <p className="mt-1 text-sm pg-auth-muted">
            Invited as a new administrator?{' '}
            <Link to="/admin/register" className="pg-auth-link">
              Admin Register
            </Link>{' '}
            <span className="text-xs">(invitation only)</span>
          </p>
        </div>
      </form>
    </AuthShell>
  )
}
