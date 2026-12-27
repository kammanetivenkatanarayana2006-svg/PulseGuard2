import { useCallback, useEffect, useRef, useState } from 'react'
import { ShieldAlert, ShieldCheck, Trash2 } from 'lucide-react'
import { calls } from '../api/endpoints'
import { getApiError, isCanceledError } from '../api/client'
import { EmptyState, ErrorState, LoadingState, Notice } from './States'
import { Badge } from './ui'
import ConfirmDialog from './ConfirmDialog'
import { formatDateTime } from '../pages/lib/format'

/* AUD-006: single frontend mirror of the backend remediation contract
   (backend/remediation.py PolicyRequest + _policy_view). Every field the
   backend accepts is named here exactly once and is either editable in
   the form below or (for server-managed response fields) displayed
   read-only. The backend remains authoritative; these helpers only stop
   clearly invalid values reaching it and stop the UI silently inventing
   replacements for persisted values. Server-managed response fields are
   never sent back: monitor_id/exists/circuit/executions are derived or
   echoed context, consecutive_failures and updated_at are displayed
   read-only in the version line, and created_at is lifecycle metadata
   with no editing role. */
/* eslint-disable react-refresh/only-export-components */

// PolicyRequest.trigger_min_severity Literal values, in backend order.
export const POLICY_SEVERITIES = ['INFO', 'LOW', 'MEDIUM', 'HIGH', 'CRITICAL']

/* Map a backend policy view onto editable form state. `??` (never `||`)
   is deliberate: an explicit false or 0 returned by the backend is a real
   persisted value and must survive into the form untouched — the `||`
   form used previously replaced 0 with a default. The fallback on the
   right of each `??` mirrors the backend PolicyRequest default and is
   reached only when the field is missing or null in the response (the
   backend view itself supplies defaults for absent document fields), so
   it can never overwrite a persisted value. Maintenance times keep
   null as null: "no window set" is distinct from a missing property. */
export function policyFormFromPolicy(policy) {
  const p = policy || {}
  return {
    enabled: p.enabled ?? false,
    dry_run: p.dry_run ?? true,
    confirm_real: false,
    allowed_actions: p.allowed_actions ?? [],
    trigger_min_severity: p.trigger_min_severity ?? 'HIGH',
    trigger_required_consecutive_failures: p.trigger_required_consecutive_failures ?? 3,
    trigger_require_open_incident: p.trigger_require_open_incident ?? true,
    cooldown_seconds: p.cooldown_seconds ?? 600,
    max_attempts: p.max_attempts ?? 3,
    attempt_window_minutes: p.attempt_window_minutes ?? 60,
    execution_timeout_seconds: p.execution_timeout_seconds ?? 30,
    require_human_approval: p.require_human_approval ?? false,
    approval_timeout_minutes: p.approval_timeout_minutes ?? 60,
    maintenance_enabled: p.maintenance_enabled ?? false,
    maintenance_start: p.maintenance_start ?? null,
    maintenance_end: p.maintenance_end ?? null,
  }
}

/* Serialize the full-replacement PUT payload. The backend PUT replaces
   every policy field from the payload (there is no partial update), so
   each key is taken from the loaded form state — never a constant.
   Numeric form values arrive as strings from <input type=number> and are
   converted with Number(...); validation runs before this is called.
   maintenance times are sent as explicit null when unset so "cleared"
   round-trips instead of being dropped. */
export function buildPolicyPayload(form, expectedVersion) {
  return {
    enabled: form.enabled,
    dry_run: form.dry_run,
    confirm_real_execution: !form.dry_run ? form.confirm_real : false,
    allowed_actions: form.allowed_actions,
    trigger_min_severity: form.trigger_min_severity,
    trigger_required_consecutive_failures: Number(form.trigger_required_consecutive_failures),
    trigger_require_open_incident: form.trigger_require_open_incident,
    max_attempts: Number(form.max_attempts),
    attempt_window_minutes: Number(form.attempt_window_minutes),
    cooldown_seconds: Number(form.cooldown_seconds),
    execution_timeout_seconds: Number(form.execution_timeout_seconds),
    require_human_approval: form.require_human_approval,
    approval_timeout_minutes: Number(form.approval_timeout_minutes),
    maintenance_enabled: form.maintenance_enabled,
    maintenance_start: form.maintenance_start ?? null,
    maintenance_end: form.maintenance_end ?? null,
    expected_version: expectedVersion ?? 0,
  }
}

/* AUD-007: the full known-deleted view to install the moment the backend
   confirms a DELETE. Editable policy fields revert to the backend
   defaults (via policyFormFromPolicy(null), the single AUD-006 mirror),
   server-managed circuit/lifecycle fields are cleared, and `exists` is
   false so the danger zone disappears and the editor can no longer be
   mistaken for the deleted policy. Identity/context fields that remain
   true after deletion (monitor_id, global_kill_switch_active) are
   preserved from the previous view — the DELETE response is never
   trusted for kill-switch state (see deletePolicy). */
export function knownDeletedPolicy(previous) {
  const { confirm_real: _confirmReal, ...defaults } = policyFormFromPolicy(null)
  return {
    ...(previous || {}),
    ...defaults,
    version: 0,
    exists: false,
    circuit_open: false,
    circuit_open_until: null,
    consecutive_failures: 0,
    created_at: null,
    updated_at: null,
  }
}

/* Client-side mirror of the backend PolicyRequest bounds, so clearly
   invalid values never reach the API. The backend remains authoritative.
   Bounds/enum/list constraints are copied from the backend Field(...)
   declarations; empty string, null, missing, and boolean values are
   rejected for numeric fields rather than coerced (Number('') === 0 and
   Number(null) === 0 must not masquerade as an explicit zero). */
export function validatePolicyForm(form) {
  const bound = (value, min, max, label) => {
    if (value === null || value === undefined || value === '' || typeof value === 'boolean'
      || (typeof value === 'string' && value.trim() === '')) {
      return `${label} must be a whole number between ${min} and ${max}.`
    }
    const number = Number(value)
    if (!Number.isInteger(number) || number < min || number > max) return `${label} must be a whole number between ${min} and ${max}.`
    return null
  }
  const hhmm = /^([01]\d|2[0-3]):[0-5]\d$/
  const actions = form.allowed_actions
  const actionsError = !Array.isArray(actions)
    ? 'Allowed actions must be a list.'
    : (actions.length > 3
      ? 'Allowed actions must contain at most 3 actions.'
      : (actions.some((a) => typeof a !== 'string' || a === '')
        ? 'Allowed actions must be non-empty action names.'
        : (new Set(actions).size !== actions.length ? 'Allowed actions must not contain duplicates.' : null)))
  return (
    bound(form.trigger_required_consecutive_failures, 1, 10, 'Required consecutive failures')
    || bound(form.cooldown_seconds, 60, 86400, 'Cooldown')
    || bound(form.max_attempts, 1, 10, 'Max attempts')
    || bound(form.attempt_window_minutes, 15, 1440, 'Attempt window')
    || bound(form.execution_timeout_seconds, 5, 300, 'Execution timeout')
    || bound(form.approval_timeout_minutes, 15, 1440, 'Approval timeout')
    || (!POLICY_SEVERITIES.includes(form.trigger_min_severity)
      ? `Minimum anomaly severity must be one of ${POLICY_SEVERITIES.join(', ')}.`
      : null)
    || actionsError
    || (form.maintenance_enabled
      ? (!hhmm.test(form.maintenance_start || '')
        ? 'Maintenance start must be HH:MM (UTC).'
        : (!hhmm.test(form.maintenance_end || '') ? 'Maintenance end must be HH:MM (UTC).' : null))
      : null)
    || (form.enabled && !form.dry_run && !form.confirm_real ? 'Real (non-dry-run) mode requires the confirmation checkbox.' : null)
  )
}
/* eslint-enable react-refresh/only-export-components */

const STATE_TONE = {
  PENDING: 'neutral', AWAITING_APPROVAL: 'warning', APPROVED: 'info', RUNNING: 'info',
  VERIFICATION_PENDING: 'warning', SUCCEEDED: 'success', VERIFIED: 'success',
  FAILED: 'danger', TIMED_OUT: 'danger', CANCELLED: 'neutral',
}

/* Prompt 6 remediation control plane UI. Honesty rules enforced here:
   dry-run is never labelled a successful remediation, real execution
   requires typing a confirmation, and the missing-adapter limitation
   is always visible. */
export default function RemediationSection({ monitorId, monitorName }) {
  const [catalog, setCatalog] = useState(null)
  const [policy, setPolicy] = useState(null)
  const [executions, setExecutions] = useState(null)
  const [error, setError] = useState(null) // mutation errors
  const [loadErrors, setLoadErrors] = useState({}) // per-resource load failures
  const [notice, setNotice] = useState(null)
  const [busy, setBusy] = useState(false)
  const [loading, setLoading] = useState(true)
  const [confirmDelete, setConfirmDelete] = useState(false)
  // AUD-007: true between a backend-confirmed DELETE and the next
  // successful policy GET for the same monitor. While set, the deleted
  // policy's editor is replaced by a known-deleted panel with a retry
  // action, so stale values can never be submitted as an update.
  const [deletedPendingRefresh, setDeletedPendingRefresh] = useState(false)
  const loadRequestId = useRef(0)
  // AUD-007: identity/mount guards for asynchronous continuations. The
  // monitor route reuses this component across monitor switches, so a
  // delete started for monitor A must not touch monitor B's state (or
  // run after unmount) when it settles late.
  const monitorIdRef = useRef(monitorId)
  monitorIdRef.current = monitorId
  const mountedRef = useRef(true)
  useEffect(() => {
    mountedRef.current = true
    return () => { mountedRef.current = false }
  }, [])
  // Initial state comes from the same backend-default mirror used when a
  // loaded policy omits a field; the form is not rendered until the
  // authoritative policy GET has succeeded, so these values never
  // overwrite persisted ones (see policyFormFromPolicy).
  const [form, setForm] = useState(() => policyFormFromPolicy(null))

  // Returns true only when the authoritative policy GET succeeded. A
  // superseded load (older request id) can never overwrite newer state.
  const load = useCallback(async (opts) => {
    const current = ++loadRequestId.current
    setLoading(true)
    // Independent fetches: one failing resource must not discard the
    // others or leave execution history stuck in a loading state.
    const [cat, pol, execs] = await Promise.allSettled([
      calls.remediationCatalog(opts),
      calls.getRemediationPolicy(monitorId, opts),
      calls.listRemediationExecutions(monitorId, { limit: 20 }, opts),
    ])
    if (current !== loadRequestId.current) return false
    const nextErrors = {}
    if (cat.status === 'fulfilled') setCatalog(cat.value.data)
    else if (!isCanceledError(cat.reason)) nextErrors.catalog = getApiError(cat.reason)
    if (execs.status === 'fulfilled') setExecutions(execs.value.data)
    else if (!isCanceledError(execs.reason)) nextErrors.executions = getApiError(execs.reason)
    if (pol.status === 'fulfilled') {
      // Authoritative state is known again (clears the AUD-007
      // known-deleted pending-refresh panel after a delete).
      setDeletedPendingRefresh(false)
      setPolicy(pol.value.data)
      // Replace the whole form from the authoritative response so every
      // supported field (including trigger_require_open_incident,
      // attempt_window_minutes, approval_timeout_minutes, and the
      // maintenance window) reflects what the backend actually stored.
      setForm(policyFormFromPolicy(pol.value.data))
    } else if (!isCanceledError(pol.reason)) {
      nextErrors.policy = getApiError(pol.reason)
    }
    setLoadErrors(nextErrors)
    setLoading(false)
    return pol.status === 'fulfilled'
  }, [monitorId])

  useEffect(() => {
    const controller = new AbortController()
    // A monitor switch (component reused across routes) must not inherit
    // the previous monitor's open confirmation or pending-delete panel.
    setConfirmDelete(false)
    setDeletedPendingRefresh(false)
    load({ signal: controller.signal })
    return () => controller.abort()
  }, [load])

  const change = (e) => {
    const { name, value, type, checked } = e.target
    // An emptied optional time input means "unset" (null), distinct from
    // a missing property or an explicit HH:MM string.
    const nextValue = type === 'checkbox'
      ? checked
      : ((name === 'maintenance_start' || name === 'maintenance_end') && value === '' ? null : value)
    setForm((f) => ({ ...f, [name]: nextValue }))
  }

  const toggleAction = (id) => setForm((f) => ({
    ...f,
    allowed_actions: f.allowed_actions.includes(id)
      ? f.allowed_actions.filter((a) => a !== id)
      : [...f.allowed_actions, id],
  }))

  const save = async (event) => {
    event.preventDefault()
    if (busy) return
    setError(null); setNotice(null)
    const invalid = validatePolicyForm(form)
    if (invalid) { setError({ message: invalid }); return }
    setBusy(true)
    try {
      const payload = buildPolicyPayload(form, policy?.version ?? 0)
      const saved = await calls.updateRemediationPolicy(monitorId, payload)
      setPolicy(saved.data)
      setNotice({ tone: 'success', text: `Policy saved (version ${saved.data.version}).` })
      await load()
    } catch (err) { setError(getApiError(err)) } finally { setBusy(false) }
  }

  const disableNow = async () => {
    if (busy) return
    setBusy(true); setError(null); setNotice(null)
    try {
      const r = await calls.disableRemediationPolicy(monitorId)
      setPolicy(r.data)
      setForm((f) => ({ ...f, enabled: false }))
      // Re-read authoritative state; the policy record is retained.
      const refreshed = await load()
      setNotice(refreshed
        ? { tone: 'warning', text: 'Remediation disabled immediately. The policy is kept but will not act. No new executions will start.' }
        : { tone: 'warning', text: 'Remediation was disabled, but refreshing the policy state failed. Retry the refresh before further changes.' })
    } catch (err) { setError(getApiError(err)) } finally { setBusy(false) }
  }

  // Permanently deletes the policy document (verified: execution history is
  // a separate collection and is not deleted). The DELETE response is a
  // default policy view that does not carry kill-switch state, so it is
  // never trusted for that; kill-switch state comes from the catalog/GET.
  const deletePolicy = async () => {
    if (busy) return
    const targetMonitorId = monitorId
    setBusy(true); setError(null); setNotice(null)
    try {
      await calls.deleteRemediationPolicy(targetMonitorId)
      if (mountedRef.current) setConfirmDelete(false)
      // The user switched monitors (or unmounted) while the DELETE was
      // in flight: the deletion itself succeeded on the backend, but
      // this continuation must not clear, close, or overwrite
      // the newer selection's editor. Leave it entirely alone.
      if (!mountedRef.current || monitorIdRef.current !== targetMonitorId) return
      // Confirmed deletion: replace the editor state with the full
      // known-deleted view BEFORE refreshing (AUD-007). Only
      // enabled/version were cleared previously, so a failed refresh
      // left the stale policy editable with its danger zone visible.
      setPolicy((previous) => knownDeletedPolicy(previous))
      setForm(policyFormFromPolicy(null))
      setDeletedPendingRefresh(true)
      const refreshed = await load({ force: true })
      if (!mountedRef.current || monitorIdRef.current !== targetMonitorId) return
      setNotice(refreshed
        ? { tone: 'success', text: 'Remediation policy deleted.' }
        : { tone: 'warning', text: 'Policy deleted, but refreshing the policy state failed. Showing the known-deleted state; retry the refresh before making further changes.' })
    } catch (err) {
      // Delete failed: preserve the policy and editor exactly as they
      // were (no optimistic removal), surface the real error, and
      // allow a retry. Errors belonging to a previous monitor are
      // never shown on the newly selected one.
      if (mountedRef.current) {
        setConfirmDelete(false)
        if (monitorIdRef.current === targetMonitorId) setError(getApiError(err))
      }
    } finally {
      if (mountedRef.current) setBusy(false)
    }
  }

  // Recovery path after a confirmed delete whose refresh failed (and
  // for the generic refresh-failed banner): refetch authoritative
  // state. A successful GET clears the known-deleted panel via load();
  // a failed one leaves it in place — never a fabricated success.
  const retryRefresh = async () => {
    if (busy) return
    setBusy(true); setError(null)
    try {
      const refreshed = await load({ force: true })
      if (refreshed && mountedRef.current) {
        setNotice({ tone: 'info', text: 'Policy state refreshed.' })
      }
    } finally {
      if (mountedRef.current) setBusy(false)
    }
  }

  const evaluate = async () => {
    if (busy) return
    setBusy(true); setError(null); setNotice(null)
    try {
      const r = await calls.evaluateRemediation(monitorId)
      setNotice({ tone: r.data.executed ? 'info' : 'warning', text: r.data.executed ? 'Evaluation produced an execution — see history below.' : `No execution: ${r.data.reason || 'no trigger evidence'}.` })
      await load()
    } catch (err) { setError(getApiError(err)) } finally { setBusy(false) }
  }

  const decide = async (id, action) => {
    if (busy) return
    setBusy(true); setError(null); setNotice(null)
    try {
      const r = action === 'approve' ? await calls.approveRemediation(id) : await calls.rejectRemediation(id)
      setNotice({ tone: 'info', text: `Execution ${r.data.id?.slice(-6)} → ${r.data.state}${r.data.dry_run ? ' (dry-run — nothing was really executed)' : ''}.` })
      await load()
    } catch (err) { setError(getApiError(err)) } finally { setBusy(false) }
  }

  const killSwitch = catalog?.global_kill_switch_active || policy?.global_kill_switch_active
  const items = executions?.items || []
  const actions = catalog?.actions || []

  return (
    <section className="card pg-hover-card pg-hover-card--flat mt-4 p-4 sm:p-5" aria-labelledby="remediation-heading">
      <div className="mb-1 flex flex-wrap items-center gap-2">
        <h2 id="remediation-heading" className="section-title">Auto-healing (remediation)</h2>
        {policy ? <Badge tone={policy.enabled ? (policy.dry_run ? 'warning' : 'danger') : 'neutral'}>{policy.enabled ? (policy.dry_run ? 'Enabled — dry-run' : 'Enabled — REAL mode') : 'Disabled by default'}</Badge> : null}
        {policy?.circuit_open ? <Badge tone="danger">Circuit breaker open</Badge> : null}
      </div>
      <p className="text-sm text-slate-500">
        Opt-in only, dry-run by default. {catalog?.real_execution_available
          ? <>A Docker restart adapter is configured server-side for deployment-authorized containers only; approval, cooldown, fencing, and verification still apply.</>
          : <>No real remediation adapter is configured in this deployment, so real-mode attempts fail honestly instead of pretending to heal infrastructure.</>} Dry-run never counts as a successful remediation.
      </p>

      {killSwitch ? (
        <div className="mt-4"><Notice tone="error"><ShieldAlert className="mr-1 inline h-4 w-4" aria-hidden="true" /> Global remediation kill switch is ACTIVE — all executions are blocked server-side.</Notice></div>
      ) : null}
      {error ? <div className="mt-3"><Notice tone="error">{error.message}</Notice></div> : null}
      {notice ? <div className="mt-3"><Notice tone={notice.tone}>{notice.text}</Notice></div> : null}
      {loadErrors.catalog ? <div className="mt-3"><Notice tone="warning">Remediation catalog unavailable: {loadErrors.catalog.message} Action availability may be incomplete.</Notice></div> : null}
      {loadErrors.executions ? <div className="mt-3"><Notice tone="warning">Execution history unavailable: {loadErrors.executions.message}</Notice></div> : null}
      {loadErrors.policy && policy && !(deletedPendingRefresh && policy.exists === false) ? (
        <div className="mt-3">
          <Notice tone="warning">
            Could not refresh policy state: {loadErrors.policy.message}{' '}
            {policy.exists === false ? 'Showing the known-deleted state.' : 'Showing the last known state.'}{' '}
            <button type="button" className="btn-secondary ml-2 px-2 py-1 text-xs" onClick={retryRefresh} disabled={busy}>Retry refresh</button>
          </Notice>
        </div>
      ) : null}

      {!policy && !loadErrors.policy ? <LoadingState label="Loading remediation policy…" /> : !policy ? (
        <div className="mt-4"><ErrorState title="Policy unavailable" error={loadErrors.policy} onRetry={() => load({ force: true })} /></div>
      ) : deletedPendingRefresh && policy.exists === false ? (
        /* AUD-007: deletion is confirmed but the follow-up GET failed.
           Render ONLY the known-deleted state — no editor, no danger
           zone, no Save — until a refresh succeeds, so the deleted
           policy's stale values can never be submitted. Valid
           execution history below is untouched. */
        <div className="mt-4 rounded-xl border border-slate-100 p-3 dark:border-slate-800">
          <p className="text-sm text-slate-500 dark:text-slate-400">
            This monitor’s remediation policy was deleted. The refreshed state could not be loaded, so the
            deleted policy’s editor is closed rather than left editable with stale values. Recorded execution
            history below is kept.
          </p>
          <button type="button" className="btn-secondary mt-3" onClick={retryRefresh} disabled={busy}>Retry refresh</button>
        </div>
      ) : (
        <form className="mt-4 space-y-4" onSubmit={save}>
          {loading ? <p className="text-xs text-slate-500 dark:text-slate-400" role="status">Refreshing policy state…</p> : null}
          {policy.exists === false ? <Notice tone="info">No remediation policy is configured for this monitor yet. Saving the form below creates one.</Notice> : null}
          <div className="grid gap-4 md:grid-cols-2">
            <label className="flex items-start gap-3 rounded-xl border border-slate-100 p-3 dark:border-slate-800">
              <input type="checkbox" name="enabled" className="mt-1 h-4 w-4" checked={form.enabled} onChange={change} />
              <span><span className="text-sm font-semibold">Enable auto-healing policy</span>
                <span className="block text-xs text-slate-500">Off by default. Enabling only evaluates triggers — approval is still required where configured.</span></span>
            </label>
            <label className="flex items-start gap-3 rounded-xl border border-slate-100 p-3 dark:border-slate-800">
              <input type="checkbox" name="dry_run" className="mt-1 h-4 w-4" checked={form.dry_run} onChange={change} disabled={!form.enabled} />
              <span><span className="text-sm font-semibold">Dry-run mode (recommended)</span>
                <span className="block text-xs text-slate-500">Simulates execution without touching infrastructure. Uncheck only with the confirmation below — and note no real adapter exists yet, so real attempts will fail as “adapter not configured”.</span></span>
            </label>
          </div>

          {!form.dry_run ? (
            <label className="block rounded-xl border border-rose-200 bg-rose-50 p-3 dark:border-rose-500/30 dark:bg-rose-500/10">
              <span className="text-sm font-semibold text-rose-700 dark:text-rose-300">Real execution confirmation required</span>
              <span className="mt-1 block text-xs text-rose-600 dark:text-rose-300">I understand dry-run is off. No trusted adapter is configured, so real executions will fail safely rather than run.</span>
              <input type="checkbox" name="confirm_real" className="mr-2 mt-2 h-4 w-4" checked={form.confirm_real} onChange={change} disabled={!form.enabled} />
              <span className="text-sm">I confirm real (non-dry-run) mode</span>
            </label>
          ) : null}

          <fieldset>
            <legend className="label">Allowed actions (from the signed catalog — no custom commands are ever accepted)</legend>
            <div className="space-y-2">
              {actions.map((a) => (
                <label key={a.id} className="flex items-start gap-3 rounded-xl border border-slate-100 p-3 dark:border-slate-800">
                  <input type="checkbox" className="mt-1 h-4 w-4" checked={form.allowed_actions.includes(a.id)} disabled={!form.enabled} onChange={() => toggleAction(a.id)} aria-label={`Allow action ${a.id}`} />
                  <span>
                    <span className="font-mono text-sm font-semibold">{a.id}</span>{' '}
                    <Badge tone={a.risk_level === 'HIGH' ? 'danger' : 'warning'}>{a.risk_level}</Badge>{' '}
                    <Badge tone="neutral">adapter: {a.adapter_status}</Badge>
                    {a.requires_human_approval ? <Badge tone="info">approval always required</Badge> : null}
                    <span className="block text-xs text-slate-500">{a.description}</span>
                    {a.adapter_status === 'configured' ? <span className="block text-xs font-medium text-emerald-600 dark:text-emerald-300">Docker adapter configured server-side — target containers are deployment-authorized only.</span> : a.unavailable_reason ? <span className="block text-xs text-slate-500">Unavailable: {a.unavailable_reason.replaceAll('_', ' ')} (deployment configuration required)</span> : null}
                  </span>
                </label>
              ))}
              {actions.length === 0 ? <p className="text-sm text-slate-500">Catalog unavailable.</p> : null}
            </div>
          </fieldset>

          <div className="grid gap-4 md:grid-cols-3">
            <div>
              <label className="label" htmlFor="rem-min-severity">Minimum anomaly severity</label>
              <select id="rem-min-severity" name="trigger_min_severity" className="input" value={form.trigger_min_severity} onChange={change} disabled={!form.enabled}>
                {POLICY_SEVERITIES.map((s) => <option key={s} value={s}>{s}</option>)}
              </select>
              <p className="hint">Prediction alone never triggers execution.</p>
            </div>
            <div>
              <label className="label" htmlFor="rem-failures">Required consecutive failures</label>
              <input id="rem-failures" name="trigger_required_consecutive_failures" type="number" min="1" max="10" className="input" value={form.trigger_required_consecutive_failures} onChange={change} disabled={!form.enabled} />
            </div>
            <div>
              <label className="label" htmlFor="rem-cooldown">Cooldown (seconds)</label>
              <input id="rem-cooldown" name="cooldown_seconds" type="number" min="60" max="86400" className="input" value={form.cooldown_seconds} onChange={change} disabled={!form.enabled} />
            </div>
            <div>
              <label className="label" htmlFor="rem-attempts">Max attempts / window</label>
              <input id="rem-attempts" name="max_attempts" type="number" min="1" max="10" className="input" value={form.max_attempts} onChange={change} disabled={!form.enabled} />
            </div>
            <div>
              <label className="label" htmlFor="rem-attempt-window">Attempt window (minutes)</label>
              <input id="rem-attempt-window" name="attempt_window_minutes" type="number" min="15" max="1440" className="input" value={form.attempt_window_minutes} onChange={change} disabled={!form.enabled} />
            </div>
            <div>
              <label className="label" htmlFor="rem-timeout">Execution timeout (s)</label>
              <input id="rem-timeout" name="execution_timeout_seconds" type="number" min="5" max="300" className="input" value={form.execution_timeout_seconds} onChange={change} disabled={!form.enabled} />
            </div>
            <div>
              <label className="label" htmlFor="rem-approval-timeout">Approval timeout (minutes)</label>
              <input id="rem-approval-timeout" name="approval_timeout_minutes" type="number" min="15" max="1440" className="input" value={form.approval_timeout_minutes} onChange={change} disabled={!form.enabled} />
            </div>
            <label className="flex items-end gap-2 pb-2">
              <input type="checkbox" name="trigger_require_open_incident" className="h-4 w-4" checked={form.trigger_require_open_incident} onChange={change} disabled={!form.enabled} />
              <span className="text-sm font-medium">Require an open incident to trigger</span>
            </label>
            <label className="flex items-end gap-2 pb-2">
              <input type="checkbox" name="require_human_approval" className="h-4 w-4" checked={form.require_human_approval} onChange={change} disabled={!form.enabled} />
              <span className="text-sm font-medium">Require human approval for every execution</span>
            </label>
          </div>

          <div className="rounded-xl border border-slate-100 p-3 dark:border-slate-800">
            <label className="flex items-center gap-2">
              <input type="checkbox" name="maintenance_enabled" className="h-4 w-4" checked={form.maintenance_enabled} onChange={change} disabled={!form.enabled} />
              <span className="text-sm font-semibold">Maintenance window (UTC)</span>
            </label>
            <p className="hint">When enabled, executions are blocked during the daily HH:MM–HH:MM UTC window.</p>
            <div className="mt-2 grid gap-3 sm:grid-cols-2">
              <div>
                <label className="label" htmlFor="rem-maintenance-start">Maintenance start</label>
                <input id="rem-maintenance-start" name="maintenance_start" type="time" className="input" value={form.maintenance_start ?? ''} onChange={change} disabled={!form.enabled || !form.maintenance_enabled} />
              </div>
              <div>
                <label className="label" htmlFor="rem-maintenance-end">Maintenance end</label>
                <input id="rem-maintenance-end" name="maintenance_end" type="time" className="input" value={form.maintenance_end ?? ''} onChange={change} disabled={!form.enabled || !form.maintenance_enabled} />
              </div>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button type="submit" className="btn-primary" disabled={busy || (!form.dry_run && form.enabled && !form.confirm_real)}>Save policy</button>
            {policy?.enabled ? <button type="button" className="btn-danger" onClick={disableNow} disabled={busy}>Disable immediately</button> : null}
            <button type="button" className="btn-secondary" onClick={evaluate} disabled={busy || !policy?.enabled || killSwitch}>Evaluate trigger now</button>
            <span className="pg-tabular text-xs text-slate-500 dark:text-slate-400">Policy version {policy?.version ?? 0}{policy?.circuit_open_until ? ` · circuit open until ${formatDateTime(policy.circuit_open_until)}` : ''}{policy?.consecutive_failures > 0 ? ` · consecutive failures ${policy.consecutive_failures}` : ''}{policy?.updated_at ? ` · updated ${formatDateTime(policy.updated_at)}` : ''}</span>
          </div>
        </form>
      )}

      {policy && policy.exists !== false ? (
        <div className="mt-6 rounded-xl border border-rose-200 p-4 dark:border-rose-900/60" aria-labelledby="remediation-danger-heading">
          <h3 id="remediation-danger-heading" className="flex items-center gap-2 text-sm font-semibold text-rose-700 dark:text-rose-300">
            <Trash2 className="h-4 w-4" aria-hidden="true" /> Danger zone
          </h3>
          <p className="mt-1 text-xs leading-relaxed text-slate-500 dark:text-slate-400">
            Deleting permanently removes this monitor’s remediation policy configuration. It is different from
            <strong> Disable immediately</strong>, which keeps the policy but stops it from acting. Recorded execution history is kept.
          </p>
          <button type="button" className="btn-danger mt-3" onClick={() => setConfirmDelete(true)} disabled={busy}>
            Delete policy
          </button>
        </div>
      ) : null}

      <ConfirmDialog
        open={confirmDelete}
        title="Delete remediation policy?"
        description={`This permanently deletes the remediation policy for ${monitorName ? `“${monitorName}”` : `monitor ${monitorId}`}. It is different from temporarily disabling it: disabling keeps the configuration. Existing execution history is kept. This cannot be undone.`}
        confirmLabel="Delete policy"
        onConfirm={deletePolicy}
        onCancel={() => setConfirmDelete(false)}
        busy={busy}
      />

      <h3 className="mb-2 mt-6 text-sm font-semibold text-slate-800 dark:text-slate-100">Execution history</h3>
      {!executions ? <LoadingState label="Loading executions…" /> : items.length === 0 ? (
        <EmptyState icon={ShieldCheck} title="No remediation executions yet" description="Executions appear here when a trigger fires (or you evaluate one). Dry-runs are labelled as dry-runs, never as successful healing." />
      ) : (
        <div className="overflow-x-auto">
          <table className="table-base">
            <thead><tr><th>Created</th><th>Action</th><th>State</th><th>Execution result</th><th>Service recovery</th><th>Detail</th><th /></tr></thead>
            <tbody>
              {items.map((ex) => (
                <tr key={ex.id}>
                  <td className="whitespace-nowrap text-sm">{formatDateTime(ex.created_at)}</td>
                  <td className="font-mono text-sm">{ex.action}{ex.dry_run ? <Badge tone="warning" className="ml-2">dry-run</Badge> : null}</td>
                  <td><Badge tone={STATE_TONE[ex.state] || 'neutral'} dot>{ex.state}</Badge></td>
                  <td className="text-sm">{ex.execution_result || '—'}{ex.failure_category ? <span className="block text-xs text-rose-600 dark:text-rose-300">{ex.failure_category}</span> : null}</td>
                  <td className="text-sm">{ex.recovery_result || '—'}{ex.service_recovered === true ? ' (verified)' : ''}</td>
                  <td className="max-w-64 text-xs text-slate-500">{ex.adapter_summary || ex.verification_summary || ex.evidence_summary || '—'}</td>
                  <td>
                    {ex.state === 'AWAITING_APPROVAL' ? (
                      <span className="flex gap-1">
                        <button type="button" className="btn-primary px-2 py-1 text-xs" disabled={busy} onClick={() => decide(ex.id, 'approve')}>Approve</button>
                        <button type="button" className="btn-secondary px-2 py-1 text-xs" disabled={busy} onClick={() => decide(ex.id, 'reject')}>Reject</button>
                      </span>
                    ) : null}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}
