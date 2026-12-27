import { useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { Bell, Eye, EyeOff, KeyRound, LogOut, Mail, ShieldCheck, Trash2, UserRound } from 'lucide-react'
import { useAuth } from '../auth/AuthContext'
import { calls } from '../api/endpoints'
import { TOKEN_KEY, getApiError } from '../api/client'
import PageHeader from '../components/PageHeader'
import OtpInput from '../components/OtpInput'
import { Notice } from '../components/States'
import { formatDateTime } from './lib/format'
import { retryMessage, useRetryAfter } from './lib/retryAfter'

const DELETE_PHRASE = 'DELETE'

function PasswordField({ id, label, value, onChange, autoComplete = 'current-password', hint }) {
  const [visible, setVisible] = useState(false)
  return (
    <div>
      <label className="label" htmlFor={id}>{label}</label>
      <div className="relative">
        <input
          id={id}
          type={visible ? 'text' : 'password'}
          className="input w-full pr-11"
          autoComplete={autoComplete}
          value={value}
          onChange={(event) => onChange(event.target.value)}
        />
        <button
          type="button"
          className="absolute inset-y-0 right-2 inline-flex items-center text-slate-500 hover:text-slate-700 dark:hover:text-slate-300"
          onClick={() => setVisible((v) => !v)}
          aria-label={visible ? `Hide ${label}` : `Show ${label}`}
          aria-pressed={visible}
        >
          {visible ? <EyeOff className="h-4 w-4" aria-hidden="true" /> : <Eye className="h-4 w-4" aria-hidden="true" />}
        </button>
      </div>
      {hint ? <p className="hint">{hint}</p> : null}
    </div>
  )
}

function emailErrorMessage(info) {
  if (info.code === 'email_unavailable') {
    return "We couldn't send the verification email right now. The server mailer may not be configured — please try again later."
  }
  if (info.code === 'invalid_code') {
    return 'That code is invalid or expired. Check the code, or request a new one.'
  }
  return info.message
}

export default function UserSettingsPage() {
  const { user, logout, refreshUser, clearSession, setUser } = useAuth()
  const navigate = useNavigate()

  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)

  // Profile (username) editing
  const [usernameDraft, setUsernameDraft] = useState(() => user?.username || '')
  const [profileBusy, setProfileBusy] = useState(false)
  const [profileError, setProfileError] = useState(null)
  const [profileNotice, setProfileNotice] = useState(null)
  const profileRetrySeconds = useRetryAfter(profileError?.retryAfter, profileError)

  const [loggingOut, setLoggingOut] = useState(false)
  // Synchronous guard against duplicate revoke/navigation in the same tick.
  const logoutInFlight = useRef(false)

  // Verified email change
  const [emailStep, setEmailStep] = useState('idle') // idle | code
  const [newEmail, setNewEmail] = useState('')
  const [emailPassword, setEmailPassword] = useState('')
  const [emailCode, setEmailCode] = useState('')
  const [emailBusy, setEmailBusy] = useState(false)
  const [emailError, setEmailError] = useState(null)
  const [emailNotice, setEmailNotice] = useState(null)
  const emailRetrySeconds = useRetryAfter(emailError?.retryAfter, emailError)

  // Password change
  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [passwordBusy, setPasswordBusy] = useState(false)
  const [passwordError, setPasswordError] = useState(null)
  const passwordRetrySeconds = useRetryAfter(passwordError?.retryAfter, passwordError)

  // Account deletion (danger zone)
  const [deletePassword, setDeletePassword] = useState('')
  const [deleteConfirmation, setDeleteConfirmation] = useState('')
  const [deleteBusy, setDeleteBusy] = useState(false)
  const [deleteError, setDeleteError] = useState(null)
  const deleteRetrySeconds = useRetryAfter(deleteError?.retryAfter, deleteError)

  const handleLogout = () => {
    if (logoutInFlight.current) return
    logoutInFlight.current = true
    setLoggingOut(true)
    // logout() clears local auth synchronously and then revokes the
    // captured token in the background. Navigation to the public landing
    // page must not wait for (or depend on) the server request.
    try {
      Promise.resolve(logout()).catch(() => {})
    } catch {
      // Local clearing is owned by AuthContext; navigation still proceeds.
    }
    navigate('/', { replace: true })
  }

  const toggleStatusPage = async (event) => {
    const value = event.target.checked
    setBusy(true); setError(null)
    try {
      await calls.updateStatusPage({ status_page_public: value })
      await refreshUser()
    } catch (err) {
      setError(getApiError(err))
    } finally {
      setBusy(false)
    }
  }

  const endSessionAndGoToLogin = (state) => {
    // Password change / verified email change bump the server-side
    // token version: every session (including this one) is invalid.
    // Clear local auth + cached account data, then reauthenticate.
    clearSession()
    navigate('/login', { replace: true, state })
  }

  const saveProfile = async (event) => {
    event.preventDefault()
    if (profileBusy) return
    const username = usernameDraft.trim()
    if (!/^[A-Za-z0-9_]{3,50}$/.test(username)) {
      setProfileError({ message: 'Username must be 3–50 characters: letters, digits, underscore.' })
      return
    }
    setProfileBusy(true); setProfileError(null); setProfileNotice(null)
    const tokenAtSave = sessionStorage.getItem(TOKEN_KEY)
    try {
      const response = await calls.updateProfile({ username })
      // If the session changed while saving (logout / account switch),
      // this response belongs to the previous identity: never write it
      // into the current session's user state.
      if (sessionStorage.getItem(TOKEN_KEY) !== tokenAtSave) return
      // Apply the authoritative response directly: refreshUser() would
      // toggle AuthContext loading and unmount this page (losing the
      // success notice) behind ProtectedRoute's spinner.
      if (response?.data?.username) setUser(response.data)
      else await refreshUser()
      setUsernameDraft(username)
      setProfileNotice('Profile updated.')
    } catch (err) {
      setProfileError(getApiError(err))
    } finally {
      setProfileBusy(false)
    }
  }

  const startEmailChange = async (event) => {
    event.preventDefault()
    if (emailBusy || emailStep === 'code') return
    setEmailBusy(true); setEmailError(null); setEmailNotice(null)
    try {
      await calls.startEmailChange({ new_email: newEmail.trim(), password: emailPassword })
      setEmailPassword('')
      setEmailCode('')
      setEmailStep('code')
      setEmailNotice('If that address is available, a six-digit code is on its way. It expires in 5 minutes. Your current email stays in place until you verify.')
    } catch (err) {
      const info = getApiError(err)
      setEmailError({ ...info, message: emailErrorMessage(info) })
      setEmailPassword('')
    } finally {
      setEmailBusy(false)
    }
  }

  const verifyEmailChange = async (event) => {
    event.preventDefault()
    if (emailBusy) return
    if (!/^\d{6}$/.test(emailCode)) {
      setEmailError({ message: 'Enter the six-digit code from your email.' })
      return
    }
    setEmailBusy(true); setEmailError(null); setEmailNotice(null)
    try {
      await calls.verifyEmailChange({ code: emailCode })
      endSessionAndGoToLogin({ emailChanged: true })
    } catch (err) {
      const info = getApiError(err)
      setEmailError({ ...info, message: emailErrorMessage(info) })
    } finally {
      setEmailBusy(false)
    }
  }

  const submitPasswordChange = async (event) => {
    event.preventDefault()
    if (passwordBusy) return
    if (newPassword.length < 8) {
      setPasswordError({ message: 'New password must be at least 8 characters.' })
      return
    }
    if (newPassword !== confirmPassword) {
      setPasswordError({ message: 'New password and confirmation do not match.' })
      setNewPassword(''); setConfirmPassword('')
      return
    }
    if (newPassword === currentPassword) {
      setPasswordError({ message: 'New password must differ from your current password.' })
      setNewPassword(''); setConfirmPassword('')
      return
    }
    setPasswordBusy(true); setPasswordError(null)
    try {
      await calls.changePassword({ current_password: currentPassword, new_password: newPassword })
      setCurrentPassword(''); setNewPassword(''); setConfirmPassword('')
      endSessionAndGoToLogin({ passwordChanged: true })
    } catch (err) {
      const info = getApiError(err)
      if (info.code === 'password_changed_concurrently') {
        // Another request won: this session's token version is stale.
        endSessionAndGoToLogin({ passwordChanged: true })
        return
      }
      setPasswordError(info)
      setCurrentPassword(''); setNewPassword(''); setConfirmPassword('')
    } finally {
      setPasswordBusy(false)
    }
  }

  const canDelete =
    deletePassword.length > 0 &&
    deleteConfirmation === DELETE_PHRASE &&
    !deleteBusy &&
    !(deleteRetrySeconds > 0)

  const submitDelete = async (event) => {
    event.preventDefault()
    if (!canDelete) return
    setDeleteBusy(true); setDeleteError(null)
    try {
      await calls.deleteAccount({ password: deletePassword, confirmation: deleteConfirmation })
      setDeletePassword(''); setDeleteConfirmation('')
      endSessionAndGoToLogin({ accountDeleted: true })
    } catch (err) {
      const info = getApiError(err)
      if (info.code === 'account_changed') {
        // Credentials changed in another session; the current token is stale.
        endSessionAndGoToLogin({ accountChanged: true })
        return
      }
      setDeleteError(info)
      setDeletePassword('')
    } finally {
      setDeleteBusy(false)
    }
  }

  return (
    <div>
      <PageHeader title="User settings" description="Your PulseGuard profile and account navigation." />
      <div className="grid gap-4 lg:grid-cols-2">
        <section className="card pg-hover-card pg-hover-card--flat p-5">
          <div className="flex items-center gap-3">
            <span className="rounded-full bg-brand-50 p-3 text-brand-700 dark:bg-brand-500/10 dark:text-brand-200"><UserRound className="h-5 w-5" aria-hidden="true" /></span>
            <div>
              <h2 className="text-base font-semibold text-slate-900 dark:text-white">{user?.username || 'Account'}</h2>
              <p className="text-sm text-slate-500 dark:text-slate-400">{user?.email}</p>
            </div>
          </div>
          <dl className="mt-5 grid gap-3 text-sm">
            <div className="flex justify-between gap-3 border-t border-pg-border-subtle pt-3"><dt className="text-slate-500 dark:text-slate-400">Role</dt><dd className="font-medium text-slate-800 dark:text-slate-100">{user?.role || 'user'}</dd></div>
          </dl>
          {error ? <div className="mt-3"><Notice tone="error">{error.message}</Notice></div> : null}
          <label className="mt-4 flex items-start gap-3 rounded-xl border border-slate-100 p-3 dark:border-slate-800">
            <input
              type="checkbox"
              className="mt-1 h-4 w-4"
              checked={user?.status_page_public === true}
              disabled={busy || !user}
              onChange={toggleStatusPage}
              aria-describedby="status-page-hint"
            />
            <span>
              <span className="text-sm font-semibold text-slate-800 dark:text-slate-100">Public status page {user?.status_page_public ? 'enabled' : 'disabled'}</span>
              <span id="status-page-hint" className="block text-xs text-slate-500">
                When enabled, monitors you mark “Show on public status page” appear at{' '}
                <span className="font-mono">/status/{user?.username || '…'}</span>. Private monitors and configuration are never exposed.
                {user?.status_page_public && user?.username ? <> Public link: <Link to={`/status/${user.username}`} className="font-medium text-brand-700 hover:underline">/status/{user.username}</Link></> : null}
              </span>
            </span>
          </label>
          <p className="mt-3 text-xs text-slate-500">Account since {user?.created_at ? formatDateTime(user.created_at) : '—'} (when provided by the API).</p>
        </section>

        <section className="card pg-hover-card p-5">
          <h2 className="text-base font-semibold text-slate-900 dark:text-white">Account actions</h2>
          <div className="mt-4 space-y-2">
            <Link to="/notifications" className="btn-secondary w-full justify-start"><Bell className="h-4 w-4" aria-hidden="true" /> Notification history</Link>
            <Link to="/settings/notifications" className="btn-secondary w-full justify-start"><Bell className="h-4 w-4" aria-hidden="true" /> Notification settings</Link>
            <div className="flex items-start gap-2 rounded-lg bg-slate-50 p-3 text-xs text-slate-500"><ShieldCheck className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" /> Manage your profile username, login email, and password below. Deleting your account is irreversible and lives in the danger zone at the bottom of this page.</div>
            <button type="button" className="btn-danger w-full justify-start" onClick={handleLogout} disabled={loggingOut}><LogOut className="h-4 w-4" aria-hidden="true" /> {loggingOut ? 'Logging out…' : 'Log out'}</button>
          </div>
        </section>
      </div>

      <section className="card pg-hover-card pg-hover-card--flat mt-4 p-5" aria-labelledby="profile-heading">
        <h2 id="profile-heading" className="section-title">Profile details</h2>
        <p className="mt-1 text-sm text-slate-500">Update the username shown across PulseGuard. Your email is a verified login identity and can only be changed through the verification flow below.</p>
        {profileNotice ? <div className="mt-3"><Notice tone="success">{profileNotice}</Notice></div> : null}
        {profileError ? <div className="mt-3"><Notice tone="error">{profileError.message}{retryMessage(profileRetrySeconds)}</Notice></div> : null}
        <form className="mt-4 space-y-4" onSubmit={saveProfile}>
          <div>
            <label className="label" htmlFor="profile-username">Username</label>
            <input
              id="profile-username"
              className="input"
              autoComplete="username"
              value={usernameDraft}
              onChange={(event) => setUsernameDraft(event.target.value)}
              disabled={profileBusy}
              required
            />
            <p className="hint">3–50 characters: letters, digits, underscore.</p>
          </div>
          <button
            type="submit"
            className="btn-primary"
            disabled={profileBusy || (profileRetrySeconds > 0) || usernameDraft.trim() === (user?.username || '')}
          >
            {profileBusy ? 'Saving…' : 'Save profile'}
          </button>
        </form>

        <div className="mt-6 border-t border-pg-border-subtle pt-5">
          <h3 className="flex items-center gap-2 text-sm font-semibold text-slate-800 dark:text-slate-100"><Mail className="h-4 w-4" aria-hidden="true" /> Login email</h3>
          <p className="mt-1 text-sm text-slate-500">Current: <span className="font-medium text-slate-700 dark:text-slate-200">{user?.email}</span>. Changing it sends a verification code to the new address; nothing changes until you verify. After a successful change you will need to sign in again with the new email.</p>
          {emailNotice ? <div className="mt-3"><Notice tone="success">{emailNotice}</Notice></div> : null}
          {emailError ? <div className="mt-3"><Notice tone="error">{emailError.message}{retryMessage(emailRetrySeconds)}</Notice></div> : null}
          {emailStep === 'idle' ? (
            <form className="mt-4 space-y-4" onSubmit={startEmailChange}>
              <div>
                <label className="label" htmlFor="new-email">New email address</label>
                <input
                  id="new-email"
                  type="email"
                  className="input"
                  autoComplete="email"
                  value={newEmail}
                  onChange={(event) => setNewEmail(event.target.value)}
                  disabled={emailBusy}
                  required
                />
              </div>
              <PasswordField
                id="email-change-password"
                label="Your current password"
                value={emailPassword}
                onChange={setEmailPassword}
                autoComplete="current-password"
                hint="Required to confirm this identity change."
              />
              <button type="submit" className="btn-secondary" disabled={emailBusy || !emailPassword || (emailRetrySeconds > 0)}>
                {emailBusy ? 'Sending code…' : 'Send verification code'}
              </button>
            </form>
          ) : (
            <form className="mt-4 space-y-4" onSubmit={verifyEmailChange}>
              <p className="text-sm text-slate-600 dark:text-slate-300">Enter the six-digit code sent to <span className="font-semibold">{newEmail.trim()}</span>.</p>
              <OtpInput value={emailCode} onChange={setEmailCode} disabled={emailBusy} />
              <div className="flex flex-wrap items-center gap-3">
                <button type="submit" className="btn-primary" disabled={emailBusy || emailCode.length !== 6}>
                  {emailBusy ? 'Verifying…' : 'Verify and change email'}
                </button>
                <button
                  type="button"
                  className="btn-secondary"
                  disabled={emailBusy}
                  onClick={() => { setEmailStep('idle'); setEmailCode(''); setEmailError(null); setEmailNotice(null) }}
                >
                  Cancel
                </button>
              </div>
            </form>
          )}
        </div>
      </section>

      <section className="card pg-hover-card pg-hover-card--flat mt-4 p-5" aria-labelledby="password-heading">
        <h2 id="password-heading" className="flex items-center gap-2 section-title"><KeyRound className="h-4 w-4" aria-hidden="true" /> Password security</h2>
        <p className="mt-1 text-sm text-slate-500">Changing your password signs you out everywhere. You will need to sign in again with the new password.</p>
        {passwordError ? <div className="mt-3"><Notice tone="error">{passwordError.message}{retryMessage(passwordRetrySeconds)}</Notice></div> : null}
        <form className="mt-4 grid gap-4 sm:grid-cols-2" onSubmit={submitPasswordChange}>
          <div className="sm:col-span-2">
            <PasswordField
              id="current-password"
              label="Current password"
              value={currentPassword}
              onChange={setCurrentPassword}
              autoComplete="current-password"
            />
          </div>
          <PasswordField
            id="new-password"
            label="New password"
            value={newPassword}
            onChange={setNewPassword}
            autoComplete="new-password"
            hint="At least 8 characters."
          />
          <PasswordField
            id="confirm-password"
            label="Confirm new password"
            value={confirmPassword}
            onChange={setConfirmPassword}
            autoComplete="new-password"
          />
          <div className="sm:col-span-2">
            <button
              type="submit"
              className="btn-primary"
              disabled={passwordBusy || (passwordRetrySeconds > 0) || !currentPassword || !newPassword || !confirmPassword}
            >
              {passwordBusy ? 'Changing password…' : 'Change password'}
            </button>
          </div>
        </form>
      </section>

      <section className="card pg-hover-card pg-hover-card--flat mt-4 border-rose-200 p-5 dark:border-rose-900" aria-labelledby="danger-heading">
        <h2 id="danger-heading" className="flex items-center gap-2 text-base font-semibold text-rose-700 dark:text-rose-300"><Trash2 className="h-4 w-4" aria-hidden="true" /> Danger zone — delete account</h2>
        <p className="mt-2 text-sm text-slate-600 dark:text-slate-300">
          Deleting your account is <strong>permanent and irreversible</strong>. Your monitors, check history, incidents,
          notifications, agent registrations, and remediation settings will be removed, monitoring will stop, and
          agent keys will stop working. Signed remediation history is kept in anonymized form without your identity.
          If remediation is currently active, deletion will be refused until it finishes.
        </p>
        {deleteError ? <div className="mt-3"><Notice tone="error">{deleteError.message}{retryMessage(deleteRetrySeconds)}</Notice></div> : null}
        <form className="mt-4 grid gap-4 sm:grid-cols-2" onSubmit={submitDelete}>
          <PasswordField
            id="delete-password"
            label="Enter your password"
            value={deletePassword}
            onChange={setDeletePassword}
            autoComplete="current-password"
          />
          <div>
            <label className="label" htmlFor="delete-confirmation">Type DELETE to confirm</label>
            <input
              id="delete-confirmation"
              className="input"
              autoComplete="off"
              value={deleteConfirmation}
              onChange={(event) => setDeleteConfirmation(event.target.value)}
              placeholder={DELETE_PHRASE}
              aria-describedby="delete-confirmation-hint"
            />
            <p id="delete-confirmation-hint" className="hint">You must type the word DELETE exactly.</p>
          </div>
          <div className="sm:col-span-2">
            <button type="submit" className="btn-danger" disabled={!canDelete}>
              <Trash2 className="mr-2 h-4 w-4" aria-hidden="true" />
              {deleteBusy ? 'Deleting account…' : 'Delete my account permanently'}
            </button>
          </div>
        </form>
      </section>
    </div>
  )
}
