import { useEffect, useRef, useState } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { ArrowLeft, MailCheck } from 'lucide-react'
import { useAuth } from '../auth/AuthContext'
import { getApiError } from '../api/client'
import OtpInput from '../components/OtpInput'
import { Notice } from '../components/States'
import AuthShell from '../components/AuthShell'
import { retryMessage, useRetryAfter } from './lib/retryAfter'

const RESEND_SECONDS = 30

export default function OtpLoginPage() {
  const { sendOtp, loginWithOtp } = useAuth()
  const navigate = useNavigate()
  const location = useLocation()
  const [step, setStep] = useState('email') // email | code
  const [email, setEmail] = useState('')
  const [code, setCode] = useState('')
  const [error, setError] = useState(null)
  const [info, setInfo] = useState(null)
  const [busy, setBusy] = useState(false)
  const [invalid, setInvalid] = useState(false)
  const [cooldown, setCooldown] = useState(0)
  const timerRef = useRef(null)
  const retrySeconds = useRetryAfter(error?.retryAfter, error)
  const rateLimited = (retrySeconds ?? 0) > 0

  useEffect(() => () => { if (timerRef.current) clearInterval(timerRef.current) }, [])

  const startCooldown = () => {
    setCooldown(RESEND_SECONDS)
    if (timerRef.current) clearInterval(timerRef.current)
    timerRef.current = setInterval(() => {
      setCooldown((c) => {
        if (c <= 1) { clearInterval(timerRef.current); return 0 }
        return c - 1
      })
    }, 1000)
  }

  const requestCode = async (event) => {
    event?.preventDefault()
    if (busy || cooldown > 0) return
    setBusy(true); setError(null); setInfo(null); setInvalid(false)
    try {
      await sendOtp(email.trim())
      setStep('code'); setCode('')
      setInfo('If an account exists for that email, a six-digit code is on its way. It expires in 5 minutes.')
      startCooldown()
    } catch (err) {
      const infoErr = getApiError(err)
      // 503 email_unavailable means the server could not deliver mail
      // (no SMTP configured and no development mailer enabled). Say so
      // plainly and offer the password path instead of a bare failure.
      setError(
        infoErr.code === 'email_unavailable'
          ? { ...infoErr, message: "We couldn't send the verification email right now. The server mailer may not be configured — please try again later, or sign in with your password." }
          : infoErr,
      )
    } finally { setBusy(false) }
  }

  const verify = async (event) => {
    event?.preventDefault()
    if (busy) return
    if (!/^\d{6}$/.test(code)) {
      setInvalid(true)
      setError({ message: 'Enter the six-digit code from your email.' })
      return
    }
    setBusy(true); setError(null); setInvalid(false)
    try {
      await loginWithOtp({ email: email.trim(), code })
      navigate(location.state?.from || '/dashboard', { replace: true })
    } catch (err) {
      const infoErr = getApiError(err)
      setInvalid(true)
      // Generic backend message for all OTP failures; never echo the code.
      setError({ ...infoErr, message: infoErr.code === 'invalid_otp' ? 'That code is invalid or expired. Check the code, or request a new one.' : infoErr.message })
    } finally { setBusy(false) }
  }

  return (
    <AuthShell
      activeTab="otp"
      title="Sign in with email code"
      subtitle="For existing accounts. We’ll email a six-digit code — no password needed."
    >
      {step === 'email' ? (
        <form className="space-y-4" onSubmit={requestCode}>
          {error ? <Notice tone="error">{error.message}{retryMessage(retrySeconds)}</Notice> : null}
          <div>
            <label className="label" htmlFor="otp-email">Email</label>
            <input id="otp-email" type="email" className="input" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} required disabled={busy} />
            <p className="hint">Use the email on your PulseGuard account.</p>
          </div>
          <button type="submit" className="btn-auth w-full" disabled={busy || rateLimited}>
            {busy ? 'Sending code…' : rateLimited ? `Retry in ${retrySeconds}s` : 'Send verification code'}
          </button>
          <p className="pt-1 text-center text-sm text-slate-500 dark:text-slate-400">
            Prefer a password? <Link to="/login" className="font-medium text-brand-700 hover:underline dark:text-cyan-300">Sign in with password</Link>
          </p>
        </form>
      ) : (
        <form className="space-y-4" onSubmit={verify}>
          {info ? <Notice tone="success">{info}</Notice> : null}
          {error ? <Notice tone="error">{error.message}{retryMessage(retrySeconds)}</Notice> : null}
          <div className="text-center">
            <MailCheck className="mx-auto h-6 w-6 text-cyan-600 dark:text-cyan-300" aria-hidden="true" />
            <p className="mt-2 text-sm text-slate-600 dark:text-slate-300">Enter the six-digit code sent to <span className="font-semibold">{email.trim()}</span></p>
          </div>
          <OtpInput value={code} onChange={(v) => { setCode(v); setInvalid(false) }} disabled={busy} invalid={invalid} />
          <button type="submit" className="btn-auth w-full" disabled={busy || code.length !== 6}>
            {busy ? 'Verifying…' : 'Verify and sign in'}
          </button>
          <div className="flex items-center justify-between text-sm">
            <button type="button" className="inline-flex items-center gap-1 font-medium text-brand-700 hover:underline dark:text-cyan-300" onClick={() => { setStep('email'); setCode(''); setError(null) }}>
              <ArrowLeft className="h-4 w-4" aria-hidden="true" /> Change email
            </button>
            <button type="button" className="pg-tabular font-medium text-brand-700 hover:underline disabled:text-slate-400 disabled:no-underline dark:text-cyan-300" disabled={cooldown > 0 || busy} onClick={requestCode} aria-live="polite">
              {cooldown > 0 ? `Resend in ${cooldown}s` : 'Resend code'}
            </button>
          </div>
        </form>
      )}
    </AuthShell>
  )
}
