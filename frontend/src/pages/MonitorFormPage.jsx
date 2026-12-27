import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { ArrowLeft, Trash2 } from 'lucide-react'
import { calls } from '../api/endpoints'
import { getApiError, isCanceledError } from '../api/client'
import { ErrorState, LoadingState, Notice } from '../components/States'
import PageHeader from '../components/PageHeader'
import ConfirmDialog from '../components/ConfirmDialog'

const emptyForm = {
  name: '',
  url: '',
  alert_email: '',
  interval_minutes: '5',
  timeout_seconds: '5',
  success_status_codes: '',
  failure_status_codes: '',
  consecutive_failure_threshold: '3',
  telegram_bot_token: '',
  telegram_chat_id: '',
  webhook_url: '',
  assertion_type: '',
  expected_keyword: '',
  expected_json_path: '',
  expected_json_value: '',
}

const JSON_PATH_RE = /^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)*$/

/* Build assertion payload honoring backend null semantics:
   - create: omit when none; send type + its fields when set.
   - edit + none selected + existing assertion: send all four fields as
     explicit null (the backend's merged-config validation accepts that;
     {"assertion_type": null} alone only clears when it is the sole field
     in the whole request, which a full-form save never is).
   - edit + switching type: explicitly null the irrelevant fields so the
     merged config validates. */
// eslint-disable-next-line react-refresh/only-export-components
export function buildAssertionPayload({ assertionType, keyword, jsonPath, jsonValue, editing, existingType }) {
  const type = assertionType || ''
  if (!editing) {
    if (!type) return {}
    if (type === 'keyword') return { assertion_type: 'keyword', expected_keyword: keyword }
    return { assertion_type: 'json', expected_json_path: jsonPath, expected_json_value: jsonValue }
  }
  if (!type) {
    if (existingType) return { assertion_type: null, expected_keyword: null, expected_json_path: null, expected_json_value: null }
    return {}
  }
  if (type === 'keyword') {
    return { assertion_type: 'keyword', expected_keyword: keyword, expected_json_path: null, expected_json_value: null }
  }
  return { assertion_type: 'json', expected_json_path: jsonPath, expected_json_value: jsonValue, expected_keyword: null }
}

// eslint-disable-next-line react-refresh/only-export-components
export function validateAssertion({ assertionType, keyword, jsonPath, jsonValue }) {
  if (!assertionType) return null
  if (assertionType === 'keyword') {
    if (!keyword) return 'Enter the keyword expected in the response body.'
    if (keyword.length > 500) return 'Keyword must be at most 500 characters.'
    return null
  }
  if (!jsonPath) return 'Enter a JSON path such as status or data.ok.'
  if (jsonPath.length > 200 || !JSON_PATH_RE.test(jsonPath)) return 'JSON path must be dot-separated segments of letters, digits, or underscores (for example data.items.0.id).'
  if (jsonValue === '' || jsonValue == null) return 'Enter the expected JSON value.'
  if (String(jsonValue).length > 500) return 'Expected JSON value must be at most 500 characters.'
  return null
}

function parseCodes(value, label) {
  if (!value.trim()) return undefined
  const parts = value.split(',').map((part) => part.trim()).filter(Boolean)
  const numbers = parts.map((part) => Number(part))
  if (numbers.some((number) => !Number.isInteger(number) || number < 100 || number > 599)) {
    throw new Error(`${label} must be integers between 100 and 599.`)
  }
  if (new Set(numbers).size !== numbers.length) {
    throw new Error(`${label} must not contain duplicates.`)
  }
  return numbers
}

export default function MonitorFormPage() {
  const { id } = useParams()
  const navigate = useNavigate()
  const editing = Boolean(id)
  const [form, setForm] = useState(emptyForm)
  const [monitor, setMonitor] = useState(null)
  const [loading, setLoading] = useState(editing)
  const [loadError, setLoadError] = useState(null)
  const [error, setError] = useState(null)
  const [notice, setNotice] = useState(null)
  const [busy, setBusy] = useState(false)
  const [clearTelegram, setClearTelegram] = useState(false)
  const [clearWebhook, setClearWebhook] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const loadRequestId = useRef(0)

  const load = useCallback(async (opts) => {
    if (!editing) return
    const requestId = ++loadRequestId.current
    setLoading(true)
    setLoadError(null)
    try {
      const response = await calls.getMonitor(id, opts)
      if (requestId !== loadRequestId.current) return
      const data = response.data
      setMonitor(data)
      setForm({
        name: data.name,
        url: data.url,
        alert_email: data.alert_email,
        interval_minutes: String(data.interval_minutes),
        timeout_seconds: String(data.timeout_seconds),
        success_status_codes: data.success_status_codes.join(','),
        failure_status_codes: data.failure_status_codes.join(','),
        consecutive_failure_threshold: String(data.consecutive_failure_threshold),
        telegram_bot_token: '',
        telegram_chat_id: '',
        webhook_url: '',
        assertion_type: data.assertion_type || '',
        expected_keyword: data.expected_keyword || '',
        expected_json_path: data.expected_json_path || '',
        expected_json_value: data.expected_json_value ?? '',
      })
      setClearTelegram(false)
      setClearWebhook(false)
    } catch (err) {
      if (!isCanceledError(err) && requestId === loadRequestId.current) setLoadError(getApiError(err))
    } finally {
      if (requestId === loadRequestId.current) setLoading(false)
    }
  }, [editing, id])

  // No "already loaded" ref guard: StrictMode remounts re-run this effect,
  // and the shared GET dedupe makes the remount join the in-flight request
  // instead of firing a second one (the old guard would have left the
  // aborted first load unresolved after a remount).
  useEffect(() => {
    if (!editing) return undefined
    const controller = new AbortController()
    load({ signal: controller.signal })
    return () => controller.abort()
  }, [editing, id, load])

  const change = (event) => setForm((current) => ({ ...current, [event.target.name]: event.target.value }))

  const submit = async (event) => {
    event.preventDefault()
    if (busy) return
    setError(null)
    setNotice(null)
    let payload
    try {
      payload = {
        name: form.name,
        url: form.url,
        alert_email: form.alert_email,
        interval_minutes: Number(form.interval_minutes),
        timeout_seconds: Number(form.timeout_seconds),
        consecutive_failure_threshold: Number(form.consecutive_failure_threshold),
      }
      const successCodes = parseCodes(form.success_status_codes, 'Success status codes')
      const failureCodes = parseCodes(form.failure_status_codes, 'Failure status codes')
      if (successCodes) payload.success_status_codes = successCodes
      if (failureCodes) payload.failure_status_codes = failureCodes

      if (clearTelegram) payload.telegram = null
      else if (form.telegram_bot_token || form.telegram_chat_id) {
        payload.telegram = {}
        if (form.telegram_bot_token) payload.telegram.bot_token = form.telegram_bot_token
        if (form.telegram_chat_id) payload.telegram.chat_id = form.telegram_chat_id
      }

      if (clearWebhook) payload.webhook_url = null
      else if (form.webhook_url) payload.webhook_url = form.webhook_url

      const assertionError = validateAssertion({
        assertionType: form.assertion_type,
        keyword: form.expected_keyword,
        jsonPath: form.expected_json_path,
        jsonValue: form.expected_json_value,
      })
      if (assertionError) throw new Error(assertionError)
      Object.assign(payload, buildAssertionPayload({
        assertionType: form.assertion_type,
        keyword: form.expected_keyword,
        jsonPath: form.expected_json_path,
        jsonValue: form.expected_json_value,
        editing,
        existingType: monitor?.assertion_type || null,
      }))
    } catch (err) {
      setError({ message: err.message })
      return
    }

    setBusy(true)
    try {
      if (editing) {
        await calls.updateMonitor(id, payload)
        navigate(`/monitors/${id}`, { replace: true })
      } else {
        const response = await calls.createMonitor(payload)
        navigate(`/monitors/${response.data.id}`, { replace: true })
      }
    } catch (err) {
      const info = getApiError(err)
      if (info.status === 503 && editing) {
        await load({ force: true })
        setNotice({
          tone: 'warning',
          text: `${info.message} The monitor was reloaded; verify its current state before retrying.`,
        })
      } else if (info.status === 503 && !editing) {
        setNotice({
          tone: 'warning',
          text: `${info.message} The monitor may already have been created. Check the Monitors list before submitting again.`,
        })
      } else {
        setError(info)
      }
    } finally {
      setBusy(false)
    }
  }

  const deleteMonitor = async () => {
    if (!id) return
    setBusy(true)
    try {
      await calls.deleteMonitor(id)
      navigate('/monitors', { replace: true })
    } catch (err) {
      const info = getApiError(err)
      setConfirmDelete(false)
      if (info.status === 503) {
        await load({ force: true })
        setNotice({ tone: 'warning', text: `${info.message} The monitor was reloaded.` })
      } else {
        setError(info)
      }
    } finally {
      setBusy(false)
    }
  }

  if (loading) return <LoadingState label="Loading monitor…" />
  if (loadError) {
    return (
      <div className="card">
        <ErrorState error={loadError} onRetry={() => load({ force: true })} />
      </div>
    )
  }

  return (
    <div>
      <PageHeader
        title={editing ? 'Edit monitor' : 'Create monitor'}
        description={editing ? 'Update configuration. Secret fields stay blank unless you replace them.' : 'Configure a new endpoint to monitor.'}
        actions={
          <Link to={editing ? `/monitors/${id}` : '/monitors'} className="btn-secondary">
            <ArrowLeft className="h-4 w-4" aria-hidden="true" /> Back
          </Link>
        }
      />

      <form className="space-y-4" onSubmit={submit}>
        {error ? <Notice tone="error">{error.message}</Notice> : null}
        {notice ? <Notice tone={notice.tone}>{notice.text}</Notice> : null}

        <section className="card p-5">
          <h2 className="mb-4 text-base font-semibold text-slate-900 dark:text-white">Basics</h2>
          <div className="grid gap-4 md:grid-cols-2">
            <div>
              <label className="label" htmlFor="name">Monitor name</label>
              <input id="name" name="name" className="input" maxLength={100} value={form.name} onChange={change} required />
            </div>
            <div>
              <label className="label" htmlFor="alert_email">Alert email</label>
              <input id="alert_email" name="alert_email" type="email" className="input" value={form.alert_email} onChange={change} required />
            </div>
            <div className="md:col-span-2">
              <label className="label" htmlFor="url">URL</label>
              <input id="url" name="url" type="url" className="input" maxLength={2048} value={form.url} onChange={change} required />
              <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">Must be a public HTTP or HTTPS destination.</p>
            </div>
          </div>
        </section>

        <section className="card p-5">
          <h2 className="mb-4 text-base font-semibold text-slate-900 dark:text-white">Schedule &amp; status policy</h2>
          <div className="grid gap-4 md:grid-cols-3">
            <div>
              <label className="label" htmlFor="interval_minutes">Check interval</label>
              <select id="interval_minutes" name="interval_minutes" className="input" value={form.interval_minutes} onChange={change}>
                <option value="1">Every minute</option>
                <option value="5">Every 5 minutes</option>
                <option value="15">Every 15 minutes</option>
              </select>
            </div>
            <div>
              <label className="label" htmlFor="timeout_seconds">Timeout (seconds)</label>
              <input id="timeout_seconds" name="timeout_seconds" type="number" min="1" max="30" className="input" value={form.timeout_seconds} onChange={change} />
            </div>
            <div>
              <label className="label" htmlFor="consecutive_failure_threshold">Failure threshold</label>
              <input id="consecutive_failure_threshold" name="consecutive_failure_threshold" type="number" min="1" max="10" className="input" value={form.consecutive_failure_threshold} onChange={change} />
            </div>
            <div>
              <label className="label" htmlFor="success_status_codes">Success status codes</label>
              <input id="success_status_codes" name="success_status_codes" className="input" placeholder="200,201,204" value={form.success_status_codes} onChange={change} />
              <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">Comma-separated. Leave blank for the backend default (200–299).</p>
            </div>
            <div>
              <label className="label" htmlFor="failure_status_codes">Failure status codes</label>
              <input id="failure_status_codes" name="failure_status_codes" className="input" placeholder="500,502,503" value={form.failure_status_codes} onChange={change} />
              <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">Comma-separated. Leave blank for the backend default.</p>
            </div>
          </div>
        </section>

        <section className="card p-5">
          <h2 className="mb-1 text-base font-semibold text-slate-900 dark:text-white">Response assertion (optional)</h2>
          <p className="mb-4 text-sm text-slate-500 dark:text-slate-400">
            Beyond the status code, require something in the body. A failed assertion counts as a failed check.
            {editing && monitor?.assertion_type ? ' Selecting “No assertion” below explicitly clears the saved assertion.' : ''}
          </p>
          <div className="grid gap-4 md:grid-cols-2">
            <div>
              <label className="label" htmlFor="assertion_type">Assertion type</label>
              <select id="assertion_type" name="assertion_type" className="input" value={form.assertion_type} onChange={change}>
                <option value="">No assertion</option>
                <option value="keyword">Keyword in response body</option>
                <option value="json">JSON path equals value</option>
              </select>
            </div>
            {form.assertion_type === 'keyword' ? (
              <div>
                <label className="label" htmlFor="expected_keyword">Expected keyword</label>
                <input id="expected_keyword" name="expected_keyword" className="input" maxLength={500} value={form.expected_keyword} onChange={change} required placeholder="e.g. healthy" />
                <p className="hint">Must appear verbatim in the response body (1–500 characters).</p>
              </div>
            ) : null}
            {form.assertion_type === 'json' ? (
              <>
                <div>
                  <label className="label" htmlFor="expected_json_path">JSON path</label>
                  <input id="expected_json_path" name="expected_json_path" className="input" maxLength={200} value={form.expected_json_path} onChange={change} required placeholder="data.status" />
                  <p className="hint">Dot-separated segments; numeric segments index arrays (e.g. items.0.id).</p>
                </div>
                <div>
                  <label className="label" htmlFor="expected_json_value">Expected JSON value</label>
                  <input id="expected_json_value" name="expected_json_value" className="input" maxLength={500} value={form.expected_json_value} onChange={change} required placeholder="ok, true, 200…" />
                  <p className="hint">Compared as text: exact string, true/false, null, or numeric equality.</p>
                </div>
              </>
            ) : null}
          </div>
        </section>

        <section className="card p-5">
          <h2 className="mb-4 text-base font-semibold text-slate-900 dark:text-white">Notifications</h2>
          {editing ? (
            <div className="mb-4 flex flex-wrap gap-2 text-xs text-slate-600 dark:text-slate-300">
              <span className={`rounded-full px-2 py-1 ring-1 ring-inset ${monitor?.telegram_configured ? 'bg-emerald-50 text-emerald-700 ring-emerald-200 dark:bg-emerald-500/10 dark:text-emerald-300 dark:ring-emerald-500/30' : 'bg-slate-100 ring-slate-200 dark:bg-slate-800 dark:text-slate-400 dark:ring-slate-700'}`}>
                Telegram {monitor?.telegram_configured ? 'configured' : 'not configured'}
              </span>
              <span className={`rounded-full px-2 py-1 ring-1 ring-inset ${monitor?.webhook_configured ? 'bg-emerald-50 text-emerald-700 ring-emerald-200 dark:bg-emerald-500/10 dark:text-emerald-300 dark:ring-emerald-500/30' : 'bg-slate-100 ring-slate-200 dark:bg-slate-800 dark:text-slate-400 dark:ring-slate-700'}`}>
                Webhook {monitor?.webhook_configured ? 'configured' : 'not configured'}
              </span>
            </div>
          ) : null}
          <div className="grid gap-4 md:grid-cols-2">
            <div>
              <label className="label" htmlFor="telegram_bot_token">Telegram bot token</label>
              <input id="telegram_bot_token" name="telegram_bot_token" type="password" autoComplete="off" className="input" value={form.telegram_bot_token} onChange={change} placeholder={editing ? 'Leave blank to keep' : ''} />
            </div>
            <div>
              <label className="label" htmlFor="telegram_chat_id">Telegram chat ID</label>
              <input id="telegram_chat_id" name="telegram_chat_id" className="input" value={form.telegram_chat_id} onChange={change} placeholder={editing ? 'Leave blank to keep' : ''} />
            </div>
            <div className="md:col-span-2">
              <label className="label" htmlFor="webhook_url">Webhook URL</label>
              <input id="webhook_url" name="webhook_url" type="password" autoComplete="new-password" className="input" value={form.webhook_url} onChange={change} placeholder={editing ? 'Leave blank to keep' : ''} />
            </div>
          </div>
          {editing ? (
            <div className="mt-4 flex flex-wrap gap-4 text-sm">
              <label className="flex items-center gap-2">
                <input type="checkbox" checked={clearTelegram} onChange={(event) => setClearTelegram(event.target.checked)} />
                Clear Telegram configuration
              </label>
              <label className="flex items-center gap-2">
                <input type="checkbox" checked={clearWebhook} onChange={(event) => setClearWebhook(event.target.checked)} />
                Clear webhook configuration
              </label>
            </div>
          ) : null}
        </section>

        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            {editing ? (
              <button type="button" className="btn-danger" onClick={() => setConfirmDelete(true)} disabled={busy}>
                <Trash2 className="h-4 w-4" aria-hidden="true" /> Delete monitor
              </button>
            ) : null}
          </div>
          <div className="flex gap-2">
            <Link to={editing ? `/monitors/${id}` : '/monitors'} className="btn-secondary">Cancel</Link>
            <button type="submit" className="btn-primary" disabled={busy}>
              {busy ? 'Saving…' : editing ? 'Save changes' : 'Create monitor'}
            </button>
          </div>
        </div>
      </form>

      <ConfirmDialog
        open={confirmDelete}
        title="Delete monitor?"
        description="This removes the monitor, its ping logs, incidents, and notification history. It cannot be undone."
        confirmLabel="Delete monitor"
        busy={busy}
        onConfirm={deleteMonitor}
        onCancel={() => setConfirmDelete(false)}
      />
    </div>
  )
}
