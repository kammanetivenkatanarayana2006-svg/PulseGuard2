import { useState } from 'react'
import { Link } from 'react-router-dom'
import { ArrowRight, Eye, EyeOff, Lock, Mail } from 'lucide-react'
import { calls } from '../api/endpoints'
import { getApiError } from '../api/client'
import { Notice } from '../components/States'
import AuthShell from '../components/AuthShell'
import { retryMessage, useRetryAfter } from './lib/retryAfter'

/* Shared forgot/reset password experience for normal users and
   administrators (same backend flow and routes). Step 1 requests a
   code by email (generic response either way); step 2 verifies the
   code and sets a new password. No session is created on success —
   the user returns to Login with the new password. */
export default function ForgotPasswordPage() {
  const [step, setStep] = useState('request')
  const [email, setEmail] = useState('')
  const [code, setCode] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)
  const retrySeconds = useRetryAfter(error?.retryAfter, error)
  const rateLimited = (retrySeconds ?? 0) > 0

  const submitRequest = async (event) => {
    event.preventDefault()
    if (busy) return
    setBusy(true)
    setError(null)
    try {
      await calls.forgotPassword({ email: email.trim() })
      setStep('reset')
    } catch (err) {
      setError(getApiError(err))
    } finally {
      setBusy(false)
    }
  }

  const submitReset = async (event) => {
    event.preventDefault()
    if (busy) return
    if (newPassword !== confirmPassword) {
      setError({ message: 'Passwords do not match.', retryAfter: null })
      return
    }
    setBusy(true)
    setError(null)
    try {
      await calls.resetPassword({
        email: email.trim(),
        code: code.trim(),
        new_password: newPassword,
      })
      setNewPassword('')
      setConfirmPassword('')
      setCode('')
      setStep('done')
    } catch (err) {
      setError(getApiError(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <AuthShell
      title="Forgot password"
      subtitle="Enter your registered email and we will send a reset code if an account exists."
    >
      {step === 'done' ? (
        <div className="space-y-4">
          <Notice tone="success">
            Password updated. All previous sessions were signed out. Sign in with your new password.
          </Notice>
          <p className="pt-1 text-center text-sm pg-auth-muted">
            <Link to="/login" className="pg-auth-link">Back to user login</Link>
            {' · '}
            <Link to="/admin/login" className="pg-auth-link">Admin Login</Link>
          </p>
        </div>
      ) : step === 'request' ? (
        <form className="space-y-4" onSubmit={submitRequest}>
          {error ? <Notice tone="error">{error.message}{retryMessage(retrySeconds)}</Notice> : null}
          <div>
            <label className="pg-auth-label" htmlFor="reset-email">Registered email</label>
            <div className="pg-auth-input-wrap">
              <Mail className="pg-auth-input-icon" aria-hidden="true" />
              <input
                id="reset-email"
                type="email"
                className="pg-auth-input"
                autoComplete="email"
                placeholder="you@company.com"
                value={email}
                onChange={(event) => setEmail(event.target.value)}
                required
              />
            </div>
          </div>
          <button type="submit" className="btn-auth group w-full" disabled={busy || rateLimited}>
            {busy ? 'Sending…' : rateLimited ? `Retry in ${retrySeconds}s` : (
              <>
                <span>Send reset code</span>
                <ArrowRight className="pg-auth-arrow h-4 w-4" aria-hidden="true" />
              </>
            )}
          </button>
          <p className="pt-1 text-center text-sm pg-auth-muted">
            <Link to="/login" className="pg-auth-link">Back to user login</Link>
            {' · '}
            <Link to="/admin/login" className="pg-auth-link">Admin Login</Link>
          </p>
        </form>
      ) : (
        <form className="space-y-4" onSubmit={submitReset}>
          <Notice tone="info">
            If an account exists for {email}, a reset code was sent. Enter it below with a new password. The code expires in 15 minutes.
          </Notice>
          {error ? <Notice tone="error">{error.message}{retryMessage(retrySeconds)}</Notice> : null}
          <div>
            <label className="pg-auth-label" htmlFor="reset-code">Reset code</label>
            <div className="pg-auth-input-wrap">
              <Mail className="pg-auth-input-icon" aria-hidden="true" />
              <input
                id="reset-code"
                className="pg-auth-input"
                inputMode="numeric"
                autoComplete="one-time-code"
                pattern="[0-9]{6}"
                maxLength={6}
                placeholder="123456"
                value={code}
                onChange={(event) => setCode(event.target.value.replace(/[^0-9]/g, ''))}
                required
              />
            </div>
          </div>
          <div>
            <label className="pg-auth-label" htmlFor="reset-new-password">New password</label>
            <div className="pg-auth-input-wrap">
              <Lock className="pg-auth-input-icon" aria-hidden="true" />
              <input
                id="reset-new-password"
                type={showPassword ? 'text' : 'password'}
                className="pg-auth-input pg-auth-input-password"
                autoComplete="new-password"
                minLength={8}
                placeholder="At least 8 characters"
                value={newPassword}
                onChange={(event) => setNewPassword(event.target.value)}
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
          <div>
            <label className="pg-auth-label" htmlFor="reset-confirm-password">Confirm new password</label>
            <div className="pg-auth-input-wrap">
              <Lock className="pg-auth-input-icon" aria-hidden="true" />
              <input
                id="reset-confirm-password"
                type={showPassword ? 'text' : 'password'}
                className="pg-auth-input pg-auth-input-password"
                autoComplete="new-password"
                minLength={8}
                placeholder="Repeat the new password"
                value={confirmPassword}
                onChange={(event) => setConfirmPassword(event.target.value)}
                required
              />
            </div>
          </div>
          <button type="submit" className="btn-auth group w-full" disabled={busy || rateLimited}>
            {busy ? 'Updating…' : rateLimited ? `Retry in ${retrySeconds}s` : (
              <>
                <span>Reset password</span>
                <ArrowRight className="pg-auth-arrow h-4 w-4" aria-hidden="true" />
              </>
            )}
          </button>
          <p className="pt-1 text-center text-sm pg-auth-muted">
            <button type="button" className="pg-auth-link" onClick={() => { setStep('request'); setError(null) }}>
              Use a different email
            </button>
          </p>
        </form>
      )}
    </AuthShell>
  )
}
