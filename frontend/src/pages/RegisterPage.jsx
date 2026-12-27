import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { Eye, EyeOff } from 'lucide-react'
import { useAuth } from '../auth/AuthContext'
import { getApiError } from '../api/client'
import { Notice } from '../components/States'
import AuthShell from '../components/AuthShell'
import { retryMessage, useRetryAfter } from './lib/retryAfter'

export default function RegisterPage() {
  const { register } = useAuth()
  const navigate = useNavigate()
  const [form, setForm] = useState({ username: '', email: '', password: '' })
  const [showPassword, setShowPassword] = useState(false)
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)
  const retrySeconds = useRetryAfter(error?.retryAfter, error)
  const rateLimited = (retrySeconds ?? 0) > 0

  const change = (event) => setForm((current) => ({ ...current, [event.target.name]: event.target.value }))

  const submit = async (event) => {
    event.preventDefault()
    if (busy) return
    setBusy(true)
    setError(null)
    try {
      await register(form)
      navigate('/login', { replace: true, state: { registered: true } })
    } catch (err) {
      setError(getApiError(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <AuthShell title="Create your account" subtitle="Start monitoring your APIs and websites.">
      <form className="space-y-4" onSubmit={submit}>
        {error ? <Notice tone="error">{error.message}{retryMessage(retrySeconds)}</Notice> : null}
        <div>
          <label className="label" htmlFor="username">
            Username
          </label>
          <input
            id="username"
            name="username"
            className="input"
            autoComplete="username"
            minLength={3}
            maxLength={50}
            pattern="[A-Za-z0-9_]+"
            value={form.username}
            onChange={change}
            required
          />
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">3–50 characters: letters, digits, underscore.</p>
        </div>
        <div>
          <label className="label" htmlFor="email">
            Email
          </label>
          <input
            id="email"
            name="email"
            type="email"
            className="input"
            autoComplete="email"
            value={form.email}
            onChange={change}
            required
          />
        </div>
        <div>
          <label className="label" htmlFor="password">
            Password
          </label>
          <div className="relative">
            <input
              id="password"
              name="password"
              type={showPassword ? 'text' : 'password'}
              className="input pr-11"
              autoComplete="new-password"
              minLength={8}
              value={form.password}
              onChange={change}
              required
            />
            <button
              type="button"
              className="btn-ghost absolute right-1 top-1/2 -translate-y-1/2 px-2 py-1.5"
              onClick={() => setShowPassword((v) => !v)}
              aria-label={showPassword ? 'Hide password' : 'Show password'}
              aria-pressed={showPassword}
            >
              {showPassword ? <EyeOff className="h-4 w-4" aria-hidden="true" /> : <Eye className="h-4 w-4" aria-hidden="true" />}
            </button>
          </div>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">At least 8 characters.</p>
        </div>
        <button type="submit" className="btn-auth w-full" disabled={busy || rateLimited}>
          {busy ? 'Creating account…' : rateLimited ? `Retry in ${retrySeconds}s` : 'Create account'}
        </button>
        <p className="pt-1 text-center text-sm text-slate-500 dark:text-slate-400">
          Already registered?{' '}
          <Link to="/login" className="font-medium text-brand-700 hover:underline dark:text-cyan-300">
            Sign in
          </Link>
        </p>
      </form>
    </AuthShell>
  )
}
