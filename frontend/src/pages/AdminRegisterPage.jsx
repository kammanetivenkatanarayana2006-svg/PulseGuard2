import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { Eye, EyeOff, Shield } from 'lucide-react'
import { calls } from '../api/endpoints'
import { getApiError } from '../api/client'
import { Notice } from '../components/States'
import AuthShell from '../components/AuthShell'
import { retryMessage, useRetryAfter } from './lib/retryAfter'

/* Invitation-only administrator registration. The browser can never
   choose a role: the backend creates an administrator only when a
   valid, unexpired, single-use invitation bound to the submitted
   email is presented. */
export default function AdminRegisterPage() {
  const navigate = useNavigate()
  const [form, setForm] = useState({ username: '', email: '', password: '', invitation_token: '' })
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
      await calls.registerAdmin({
        username: form.username,
        email: form.email.trim(),
        password: form.password,
        invitation_token: form.invitation_token.trim(),
      })
      navigate('/admin/login', { replace: true, state: { adminRegistered: true } })
    } catch (err) {
      setError(getApiError(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <AuthShell
      title="Admin Register"
      subtitle="Invitation-only. Paste the single-use invitation token issued for your email address by a platform administrator."
    >
      <form className="space-y-4" onSubmit={submit}>
        {error ? <Notice tone="error">{error.message}{retryMessage(retrySeconds)}</Notice> : null}
        <div>
          <label className="label" htmlFor="admin-username">Username</label>
          <input
            id="admin-username"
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
          <label className="label" htmlFor="admin-email">Email (must match the invitation)</label>
          <input
            id="admin-email"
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
          <label className="label" htmlFor="admin-password">Password</label>
          <div className="relative">
            <input
              id="admin-password"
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
        <div>
          <label className="label" htmlFor="invitation-token">Invitation token</label>
          <input
            id="invitation-token"
            name="invitation_token"
            className="input font-mono text-xs"
            autoComplete="off"
            placeholder="Paste the invitation token shown once by an administrator"
            value={form.invitation_token}
            onChange={change}
            required
          />
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            Single-use and bound to the email above. Expired or revoked invitations are rejected.
          </p>
        </div>
        <button type="submit" className="btn-auth w-full" disabled={busy || rateLimited}>
          {busy ? 'Creating administrator…' : rateLimited ? `Retry in ${retrySeconds}s` : (
            <>
              <Shield className="mr-2 inline h-4 w-4" aria-hidden="true" /> Admin Register
            </>
          )}
        </button>
        <p className="pt-1 text-center text-sm text-slate-500 dark:text-slate-400">
          Already an administrator?{' '}
          <Link to="/admin/login" className="font-medium text-brand-700 hover:underline dark:text-cyan-300">
            Admin Login
          </Link>
        </p>
        <p className="text-center text-sm text-slate-500 dark:text-slate-400">
          <Link to="/login" className="font-medium text-brand-700 hover:underline dark:text-cyan-300">
            Back to user login
          </Link>
        </p>
      </form>
    </AuthShell>
  )
}
