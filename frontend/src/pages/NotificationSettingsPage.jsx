import { useCallback, useEffect, useRef, useState } from 'react'
import { Save } from 'lucide-react'
import { calls } from '../api/endpoints'
import { getApiError, isCanceledError } from '../api/client'
import { ErrorState, LoadingState, Notice } from '../components/States'
import PageHeader from '../components/PageHeader'
import { buildNotificationSettingsPayload } from './lib/notificationPayload'
import { retryMessage, useRetryAfter } from './lib/retryAfter'

const emptyForm = {
  email_enabled: true,
  telegram_enabled: true,
  webhook_enabled: true,
  telegram_chat_id: '',
  telegram_bot_token: '',
  webhook_url: '',
}

// The backend retains an optional legacy per-user SMTP object for API
// compatibility. The settings UI never displays or retains those values:
// supported preferences and secret-free configured indicators are enough.
function supportedSettings(data) {
  if (!data || typeof data !== 'object') return null
  const supported = { ...data }
  delete supported.smtp
  return supported
}

export default function NotificationSettingsPage() {
  const [settings, setSettings] = useState(null)
  const [form, setForm] = useState(emptyForm)
  const [clears, setClears] = useState({
    telegram: false,
    telegramToken: false,
    webhook: false,
  })
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [notice, setNotice] = useState(null)
  const [busy, setBusy] = useState(false)
  const retrySeconds = useRetryAfter(notice?.retryAfter, notice)
  const rateLimited = (retrySeconds ?? 0) > 0
  const loadSequence = useRef(0)
  const settingsRef = useRef(null)

  const load = useCallback(async (opts) => {
    const sequence = ++loadSequence.current
    setLoading(true)
    if (settingsRef.current === null) setError(null)
    try {
      const response = await calls.getNotificationSettings(opts)
      if (sequence !== loadSequence.current || opts?.signal?.aborted) return false
      const data = supportedSettings(response.data)
      settingsRef.current = data
      setSettings(data)
      setForm((current) => ({
        ...current,
        email_enabled: data.email_enabled ?? true,
        telegram_enabled: data.telegram_enabled ?? true,
        webhook_enabled: data.webhook_enabled ?? true,
        telegram_chat_id: data.telegram?.chat_id !== undefined && data.telegram?.chat_id !== null ? String(data.telegram.chat_id) : '',
        // Secret inputs are write-only: the API never returns stored
        // credential values, so they are reset instead of echoed back.
        telegram_bot_token: '',
        webhook_url: '',
      }))
      return true
    } catch (err) {
      if (sequence !== loadSequence.current || isCanceledError(err) || opts?.signal?.aborted) return false
      // Preserve the last confirmed settings/form on a failed refresh;
      // only an initial load failure becomes the full-page error state.
      if (settingsRef.current === null) setError(getApiError(err))
      return false
    } finally {
      if (sequence === loadSequence.current && !opts?.signal?.aborted) setLoading(false)
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    load({ signal: controller.signal })
    return () => {
      // Invalidate any in-flight load (including a submit-triggered refresh)
      // so a late response cannot update an unmounted or superseded page.
      loadSequence.current += 1
      controller.abort()
    }
  }, [load])

  const change = (event) => {
    const { name, value, type, checked } = event.target
    setForm((current) => ({ ...current, [name]: type === 'checkbox' ? checked : value }))
  }

  const toggleClear = (name) => setClears((current) => ({ ...current, [name]: !current[name] }))

  const submit = async (event) => {
    event.preventDefault()
    if (busy) return
    setBusy(true)
    setNotice(null)
    try {
      const payload = buildNotificationSettingsPayload({ form, clears })
      const response = await calls.updateNotificationSettings(payload)
      const saved = supportedSettings(response.data)
      settingsRef.current = saved
      setSettings(saved)
      setClears({ telegram: false, telegramToken: false, webhook: false })
      // Clear secret fields immediately; a refresh must never resurrect them.
      setForm((current) => ({ ...current, telegram_bot_token: '', webhook_url: '' }))
      const refreshed = await load()
      setNotice(refreshed
        ? { tone: 'success', text: 'Notification settings saved.' }
        : { tone: 'warning', text: 'Notification settings saved, but refreshing the latest state failed. Showing the confirmed save; retry refresh before relying on displayed values.' })
    } catch (err) {
      const info = getApiError(err)
      if (info.status === 409) {
        const refreshed = await load({ force: true })
        setNotice(refreshed
          ? { tone: 'warning', text: `${info.message} The latest settings were reloaded.` }
          : { tone: 'warning', text: `${info.message} Reloading the latest settings failed; your current edits are preserved.` })
      } else {
        setNotice({ tone: 'error', text: info.message, retryAfter: info.retryAfter })
      }
    } finally {
      setBusy(false)
    }
  }

  if (loading) return <LoadingState label="Loading notification settings…" />
  if (error) return <div className="card"><ErrorState error={error} onRetry={() => load({ force: true })} /></div>

  return (
    <div>
      <PageHeader
        title="Notification settings"
        description="Configure account-level delivery. Alert email and optional destinations can also be set per monitor."
      />

      <form className="space-y-4" onSubmit={submit}>
        {notice ? <Notice tone={notice.tone}>{notice.text}{retryMessage(retrySeconds)}</Notice> : null}

        <section className="card pg-hover-card pg-hover-card--flat p-5">
          <h2 className="mb-4 text-base font-semibold text-slate-900 dark:text-white">Channel enablement</h2>
          <div className="grid gap-3 sm:grid-cols-3">
            {[
              ['email_enabled', 'Email'],
              ['telegram_enabled', 'Telegram'],
              ['webhook_enabled', 'Webhook'],
            ].map(([name, label]) => (
              <label key={name} className="flex items-center gap-2 rounded-lg border border-pg-border px-3 py-2 text-sm">
                <input type="checkbox" name={name} checked={form[name]} onChange={change} />
                {label} notifications
              </label>
            ))}
          </div>
          <p className="mt-3 text-xs text-slate-500 dark:text-slate-400">Disabling a channel affects future incident notifications only; pending notifications are not cancelled.</p>
        </section>

        <section className="card pg-hover-card pg-hover-card--flat p-5">
          <h2 className="text-base font-semibold text-slate-900 dark:text-white">Email</h2>
          <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">Incident email is delivered through the centralized system SMTP configuration (SYSTEM_SMTP_* environment variables on the server). Any previously saved per-user SMTP values are legacy compatibility data, are ignored, and do not affect incident email delivery.</p>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">System email configured: {settings?.system_email_configured === true ? 'yes' : settings?.system_email_configured === false ? 'no' : 'unknown'}</p>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">The Email channel enablement above controls eligibility; each monitor's alert_email is the recipient.</p>
        </section>

        <section className="card pg-hover-card pg-hover-card--flat p-5">
          <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-base font-semibold text-slate-900 dark:text-white">Telegram</h2>
              <p className="text-xs text-slate-500 dark:text-slate-400">Bot token configured: {settings?.telegram?.configured ? 'yes' : 'no'}</p>
            </div>
            <label className="flex items-center gap-2 text-sm text-rose-700 dark:text-rose-300"><input type="checkbox" checked={clears.telegram} onChange={() => toggleClear('telegram')} /> Clear Telegram configuration</label>
          </div>
          <div className="grid gap-4 md:grid-cols-2">
            <div><label className="label" htmlFor="telegram_bot_token">Bot token</label><input id="telegram_bot_token" name="telegram_bot_token" type="password" autoComplete="new-password" className="input" value={form.telegram_bot_token} onChange={change} disabled={clears.telegram || clears.telegramToken} placeholder="Leave blank to keep" /></div>
            <div><label className="label" htmlFor="telegram_chat_id">Chat ID</label><input id="telegram_chat_id" name="telegram_chat_id" className="input" value={form.telegram_chat_id} onChange={change} disabled={clears.telegram} /></div>
          </div>
          <label className="mt-3 flex items-center gap-2 text-sm text-rose-700 dark:text-rose-300"><input type="checkbox" checked={clears.telegramToken} onChange={() => toggleClear('telegramToken')} /> Clear stored bot token</label>
        </section>

        <section className="card pg-hover-card pg-hover-card--flat p-5">
          <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-base font-semibold text-slate-900 dark:text-white">Webhook</h2>
              <p className="text-xs text-slate-500 dark:text-slate-400">Webhook configured: {settings?.webhook?.configured ? 'yes' : 'no'}</p>
            </div>
            <label className="flex items-center gap-2 text-sm text-rose-700 dark:text-rose-300"><input type="checkbox" checked={clears.webhook} onChange={() => toggleClear('webhook')} /> Clear webhook configuration</label>
          </div>
          <label className="label" htmlFor="webhook_url">Webhook URL</label>
          <input id="webhook_url" name="webhook_url" type="password" autoComplete="new-password" className="input" value={form.webhook_url} onChange={change} disabled={clears.webhook} placeholder="Leave blank to keep" />
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">Must be a public HTTP(S) destination; private and loopback addresses are rejected.</p>
        </section>

        <div className="flex justify-end">
          <button type="submit" className="btn-primary" disabled={busy || rateLimited}>
            <Save className="h-4 w-4" aria-hidden="true" /> {busy ? 'Saving…' : rateLimited ? `Retry in ${retrySeconds}s` : 'Save settings'}
          </button>
        </div>
      </form>
    </div>
  )
}
