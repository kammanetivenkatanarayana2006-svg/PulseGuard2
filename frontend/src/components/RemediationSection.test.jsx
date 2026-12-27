import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'

const catalog = vi.fn(); const getPolicy = vi.fn(); const listExecs = vi.fn()
const approve = vi.fn(); const reject = vi.fn(); const evaluate = vi.fn()
const updatePolicy = vi.fn(); const disablePolicy = vi.fn(); const deletePolicy = vi.fn()
vi.mock('../api/endpoints', () => ({
  endpoints: {},
  calls: {
    remediationCatalog: (...a) => catalog(...a),
    getRemediationPolicy: (...a) => getPolicy(...a),
    listRemediationExecutions: (...a) => listExecs(...a),
    approveRemediation: (...a) => approve(...a),
    rejectRemediation: (...a) => reject(...a),
    evaluateRemediation: (...a) => evaluate(...a),
    updateRemediationPolicy: (...a) => updatePolicy(...a),
    disableRemediationPolicy: (...a) => disablePolicy(...a),
    deleteRemediationPolicy: (...a) => deletePolicy(...a),
  },
}))

import RemediationSection from './RemediationSection'
import { ThemeProvider } from '../theme/ThemeContext'

function wrap(ui) {
  return render(<MemoryRouter><ThemeProvider>{ui}</ThemeProvider></MemoryRouter>)
}

// Mirrors backend _policy_view(default_policy_doc(...)) defaults.
const basePolicy = {
  enabled: false, dry_run: true, allowed_actions: [], version: 0, exists: false,
  trigger_min_severity: 'HIGH', trigger_required_consecutive_failures: 3,
  trigger_require_open_incident: true,
  cooldown_seconds: 600, max_attempts: 3, attempt_window_minutes: 60,
  execution_timeout_seconds: 30, require_human_approval: false,
  approval_timeout_minutes: 60,
  maintenance_enabled: false, maintenance_start: null, maintenance_end: null,
  circuit_open: false, circuit_open_until: null, consecutive_failures: 0,
  global_kill_switch_active: false, created_at: null, updated_at: null,
}

function mockDefaults(policy = basePolicy, execs = []) {
  catalog.mockResolvedValue({ data: { real_execution_available: false, global_kill_switch_active: false, actions: [
    { id: 'purge_cache', risk_level: 'MEDIUM', adapter_status: 'not_configured', requires_human_approval: false, description: 'Purge cache via a future trusted adapter.' },
    { id: 'restart_service', risk_level: 'HIGH', adapter_status: 'not_configured', requires_human_approval: true, description: 'Restart a named service via a future trusted adapter.' },
  ] } })
  getPolicy.mockResolvedValue({ data: policy })
  listExecs.mockResolvedValue({ data: { items: execs, total: execs.length } })
}

describe('RemediationSection', () => {
  const user = userEvent.setup()
  beforeEach(() => vi.resetAllMocks())

  it('shows disabled-by-default and no-adapter honesty', async () => {
    mockDefaults()
    wrap(<RemediationSection monitorId="m1" />)
    expect(await screen.findByText(/Disabled by default/i)).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: /Auto-healing \(remediation\)/i }).closest('section')).toHaveClass('card', 'pg-hover-card', 'pg-hover-card--flat')
    expect(screen.getByText(/No real remediation adapter is configured/i)).toBeInTheDocument()
    expect(screen.getAllByText(/not_configured/).length).toBeGreaterThan(0)
    expect(screen.getByText(/Dry-run never counts/i)).toBeInTheDocument()
  })

  it('genuine empty execution history', async () => {
    mockDefaults()
    wrap(<RemediationSection monitorId="m1" />)
    expect(await screen.findByText(/No remediation executions yet/i)).toBeInTheDocument()
  })

  it('approval controls call the API and dry-run is not labelled healed', async () => {
    const pending = {
      id: '507f1f77bcf86cd799439011', action: 'restart_service', state: 'AWAITING_APPROVAL',
      dry_run: true, execution_result: null, recovery_result: 'unknown', service_recovered: null,
      created_at: new Date().toISOString(), adapter_summary: null,
    }
    mockDefaults({ ...basePolicy, enabled: true, version: 2 }, [pending])
    approve.mockResolvedValue({ data: { ...pending, state: 'SUCCEEDED', execution_result: 'succeeded_dry_run', recovery_result: 'not_applicable_dry_run' } })
    wrap(<RemediationSection monitorId="m1" />)
    expect(await screen.findByRole('button', { name: 'Approve' })).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Approve' }))
    await waitFor(() => expect(approve).toHaveBeenCalledWith(pending.id))
    expect(await screen.findByText(/dry-run — nothing was really executed/i)).toBeInTheDocument()
  })

  it('kill switch banner blocks evaluation', async () => {
    mockDefaults({ ...basePolicy, enabled: true, global_kill_switch_active: true })
    catalog.mockResolvedValue({ data: { real_execution_available: false, global_kill_switch_active: true, actions: [] } })
    wrap(<RemediationSection monitorId="m1" />)
    expect(await screen.findByText(/kill switch is ACTIVE/i)).toBeInTheDocument()
  })

  describe('policy lifecycle', () => {
    const existing = { ...basePolicy, exists: true, enabled: true, version: 2 }

    it('shows Delete separately from Disable for an existing policy (and not for none)', async () => {
      mockDefaults(existing)
      wrap(<RemediationSection monitorId="m1" monitorName="API Gateway" />)
      expect(await screen.findByRole('button', { name: 'Delete policy' })).toBeInTheDocument()
      expect(screen.getByRole('button', { name: 'Disable immediately' })).toBeInTheDocument()
      expect(screen.getByRole('heading', { name: /Danger zone/i })).toBeInTheDocument()
    })

    it('hides Delete when no policy exists', async () => {
      mockDefaults()
      wrap(<RemediationSection monitorId="m1" />)
      await screen.findByText(/Disabled by default/i)
      expect(screen.queryByRole('button', { name: 'Delete policy' })).toBeNull()
    })

    it('confirmation names the policy, and Cancel or Escape never calls DELETE', async () => {
      mockDefaults(existing)
      wrap(<RemediationSection monitorId="m1" monitorName="API Gateway" />)
      await user.click(await screen.findByRole('button', { name: 'Delete policy' }))
      const dialog = await screen.findByRole('alertdialog')
      expect(dialog).toHaveTextContent('Delete remediation policy?')
      expect(dialog).toHaveTextContent('“API Gateway”')
      expect(dialog).toHaveTextContent(/different from temporarily disabling/i)
      expect(dialog).toHaveTextContent(/execution history is kept/i)
      await user.click(within(dialog).getByRole('button', { name: 'Cancel' }))
      await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
      await user.click(screen.getByRole('button', { name: 'Delete policy' }))
      await screen.findByRole('alertdialog')
      await user.keyboard('{Escape}')
      await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
      expect(deletePolicy).not.toHaveBeenCalled()
    })

    it('confirmed Delete calls the helper once with the policy id and refreshes', async () => {
      mockDefaults(existing)
      deletePolicy.mockResolvedValue({ data: { ...basePolicy, exists: true } })
      wrap(<RemediationSection monitorId="m1" />)
      await user.click(await screen.findByRole('button', { name: 'Delete policy' }))
      const dialog = await screen.findByRole('alertdialog')
      await user.click(within(dialog).getByRole('button', { name: 'Delete policy' }))
      await waitFor(() => expect(deletePolicy).toHaveBeenCalledTimes(1))
      expect(deletePolicy).toHaveBeenCalledWith('m1')
      expect(await screen.findByText('Remediation policy deleted.')).toBeInTheDocument()
      expect(getPolicy.mock.calls.length).toBeGreaterThanOrEqual(2)
    })

    it('prevents duplicate DELETE submissions', async () => {
      mockDefaults(existing)
      let resolveDelete
      deletePolicy.mockImplementation(() => new Promise((resolve) => { resolveDelete = resolve }))
      wrap(<RemediationSection monitorId="m1" />)
      await user.click(await screen.findByRole('button', { name: 'Delete policy' }))
      const dialog = await screen.findByRole('alertdialog')
      const confirm = within(dialog).getByRole('button', { name: 'Delete policy' })
      await user.click(confirm)
      await waitFor(() => expect(confirm).toBeDisabled())
      await user.click(confirm)
      expect(deletePolicy).toHaveBeenCalledTimes(1)
      resolveDelete({ data: { ...basePolicy } })
      await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
    })

    it('failed DELETE keeps the policy and reports the error, never success', async () => {
      mockDefaults(existing)
      deletePolicy.mockRejectedValue({ response: { status: 503, data: { error: { code: 'database_unavailable', message: 'Database is unavailable.' } }, headers: {} } })
      wrap(<RemediationSection monitorId="m1" />)
      await user.click(await screen.findByRole('button', { name: 'Delete policy' }))
      const dialog = await screen.findByRole('alertdialog')
      await user.click(within(dialog).getByRole('button', { name: 'Delete policy' }))
      expect(await screen.findByText(/Database is unavailable/)).toBeInTheDocument()
      expect(screen.queryByText('Remediation policy deleted.')).toBeNull()
      expect(screen.getByRole('button', { name: 'Delete policy' })).toBeInTheDocument()
    })

    it('refresh failure after a successful DELETE is not reported as deletion failure', async () => {
      mockDefaults(existing)
      deletePolicy.mockResolvedValue({ data: { ...basePolicy } })
      getPolicy.mockResolvedValueOnce({ data: existing })
        .mockRejectedValueOnce({ response: { status: 503, data: { error: { code: 'database_unavailable', message: 'Database is unavailable.' } }, headers: {} } })
      wrap(<RemediationSection monitorId="m1" />)
      await user.click(await screen.findByRole('button', { name: 'Delete policy' }))
      const dialog = await screen.findByRole('alertdialog')
      await user.click(within(dialog).getByRole('button', { name: 'Delete policy' }))
      expect(await screen.findByText(/Policy deleted, but refreshing the policy state failed/i)).toBeInTheDocument()
      expect(screen.queryByText('Remediation policy deleted.')).toBeNull()
      // AUD-007: no stale editable editor or danger zone remains.
      expect(screen.queryByRole('button', { name: 'Save policy' })).toBeNull()
      expect(screen.queryByRole('button', { name: 'Delete policy' })).toBeNull()
      expect(screen.queryByRole('heading', { name: /Danger zone/i })).toBeNull()
    })

    it('Disable keeps the policy, calls only the disable helper and refreshes', async () => {
      mockDefaults(existing)
      disablePolicy.mockResolvedValue({ data: { ...existing, enabled: false } })
      getPolicy.mockResolvedValueOnce({ data: existing }).mockResolvedValueOnce({ data: { ...existing, enabled: false } })
      wrap(<RemediationSection monitorId="m1" />)
      await user.click(await screen.findByRole('button', { name: 'Disable immediately' }))
      await waitFor(() => expect(disablePolicy).toHaveBeenCalledTimes(1))
      expect(disablePolicy).toHaveBeenCalledWith('m1')
      expect(deletePolicy).not.toHaveBeenCalled()
      expect(await screen.findByText(/disabled immediately/i)).toBeInTheDocument()
      expect(screen.getByRole('button', { name: 'Save policy' })).toBeInTheDocument()
    })

    it('blocks an emptied numeric field before the API call', async () => {
      mockDefaults(existing)
      wrap(<RemediationSection monitorId="m1" />)
      const cooldown = await screen.findByLabelText('Cooldown (seconds)')
      await user.clear(cooldown) // empty passes native validation but is not a valid number
      await user.click(screen.getByRole('button', { name: 'Save policy' }))
      expect(updatePolicy).not.toHaveBeenCalled()
      expect(await screen.findByText(/Cooldown must be a whole number between 60 and 86400/)).toBeInTheDocument()
    })

    it('validatePolicyForm mirrors the backend bounds', async () => {
      const { validatePolicyForm } = await import('./RemediationSection')
      const valid = {
        enabled: false, dry_run: true, confirm_real: false,
        allowed_actions: [], trigger_min_severity: 'HIGH',
        trigger_required_consecutive_failures: '3', cooldown_seconds: '600',
        max_attempts: '3', attempt_window_minutes: '60',
        execution_timeout_seconds: '30', approval_timeout_minutes: '60',
        maintenance_enabled: false, maintenance_start: null, maintenance_end: null,
      }
      expect(validatePolicyForm(valid)).toBeNull()
      expect(validatePolicyForm({ ...valid, cooldown_seconds: '10' })).toMatch(/Cooldown/)
      expect(validatePolicyForm({ ...valid, cooldown_seconds: '86401' })).toMatch(/Cooldown/)
      expect(validatePolicyForm({ ...valid, max_attempts: '0' })).toMatch(/Max attempts/)
      expect(validatePolicyForm({ ...valid, execution_timeout_seconds: '301' })).toMatch(/Execution timeout/)
      expect(validatePolicyForm({ ...valid, trigger_required_consecutive_failures: '11' })).toMatch(/consecutive failures/)
      // Real mode still requires the explicit confirmation checkbox.
      expect(validatePolicyForm({ ...valid, enabled: true, dry_run: false, confirm_real: false })).toMatch(/confirmation checkbox/)
    })

    it('a failed update preserves the edited form values', async () => {
      mockDefaults(existing)
      updatePolicy.mockRejectedValue({ response: { status: 503, data: { error: { code: 'database_unavailable', message: 'Database is unavailable.' } }, headers: {} } })
      wrap(<RemediationSection monitorId="m1" />)
      const cooldown = await screen.findByLabelText('Cooldown (seconds)')
      await user.clear(cooldown)
      await user.type(cooldown, '999')
      await user.click(screen.getByRole('button', { name: 'Save policy' }))
      await waitFor(() => expect(updatePolicy).toHaveBeenCalledTimes(1))
      expect(cooldown).toHaveValue(999)
      expect(await screen.findByText(/Database is unavailable/)).toBeInTheDocument()
    })

    it('a successful update refreshes authoritative state with the version guard', async () => {
      mockDefaults(existing)
      const saved = { ...existing, version: 3, cooldown_seconds: 120 }
      updatePolicy.mockResolvedValue({ data: saved })
      getPolicy.mockResolvedValueOnce({ data: existing }).mockResolvedValueOnce({ data: saved })
      wrap(<RemediationSection monitorId="m1" />)
      const cooldown = await screen.findByLabelText('Cooldown (seconds)')
      await user.clear(cooldown)
      await user.type(cooldown, '120')
      await user.click(screen.getByRole('button', { name: 'Save policy' }))
      await waitFor(() => expect(updatePolicy).toHaveBeenCalledTimes(1))
      expect(updatePolicy.mock.calls[0][1]).toMatchObject({ expected_version: 2, cooldown_seconds: 120 })
      expect(await screen.findByText(/Policy saved \(version 3\)/)).toBeInTheDocument()
      expect(await screen.findByLabelText('Cooldown (seconds)')).toHaveValue(120)
    })

    it('disable then delete keep distinct helpers and consistent state', async () => {
      mockDefaults(existing)
      disablePolicy.mockResolvedValue({ data: { ...existing, enabled: false } })
      deletePolicy.mockResolvedValue({ data: { ...basePolicy, exists: true } })
      getPolicy
        .mockResolvedValueOnce({ data: existing })
        .mockResolvedValueOnce({ data: { ...existing, enabled: false } })
        .mockResolvedValueOnce({ data: { ...basePolicy, exists: true } })
      wrap(<RemediationSection monitorId="m1" />)
      await user.click(await screen.findByRole('button', { name: 'Disable immediately' }))
      await waitFor(() => expect(disablePolicy).toHaveBeenCalledTimes(1))
      await user.click(await screen.findByRole('button', { name: 'Delete policy' }))
      const dialog = await screen.findByRole('alertdialog')
      await user.click(within(dialog).getByRole('button', { name: 'Delete policy' }))
      await waitFor(() => expect(deletePolicy).toHaveBeenCalledTimes(1))
      expect(disablePolicy).toHaveBeenCalledTimes(1)
      expect(await screen.findByText('Remediation policy deleted.')).toBeInTheDocument()
    })
  })

  describe('AUD-006 complete policy contract', () => {
    const nonDefault = {
      ...basePolicy, exists: true, enabled: true, version: 2,
      allowed_actions: ['purge_cache'], trigger_min_severity: 'CRITICAL',
      trigger_required_consecutive_failures: 1, trigger_require_open_incident: false,
      cooldown_seconds: 60, max_attempts: 10, attempt_window_minutes: 120,
      execution_timeout_seconds: 5, require_human_approval: true,
      approval_timeout_minutes: 30,
      maintenance_enabled: true, maintenance_start: '02:30', maintenance_end: '03:15',
      circuit_open: true, circuit_open_until: '2026-12-25T00:00:00Z', consecutive_failures: 3,
    }
    const savedPayload = (overrides = {}) => ({
      enabled: true, dry_run: true, confirm_real_execution: false,
      allowed_actions: ['purge_cache'], trigger_min_severity: 'CRITICAL',
      trigger_required_consecutive_failures: 1, trigger_require_open_incident: false,
      cooldown_seconds: 60, max_attempts: 10, attempt_window_minutes: 120,
      execution_timeout_seconds: 5, require_human_approval: true,
      approval_timeout_minutes: 30,
      maintenance_enabled: true, maintenance_start: '02:30', maintenance_end: '03:15',
      expected_version: 2, ...overrides,
    })

    it('loads every supported backend policy field into the edit form', async () => {
      mockDefaults(nonDefault)
      wrap(<RemediationSection monitorId="m1" />)
      expect(await screen.findByLabelText('Attempt window (minutes)')).toHaveValue(120)
      expect(screen.getByLabelText('Approval timeout (minutes)')).toHaveValue(30)
      expect(screen.getByLabelText('Require an open incident to trigger')).not.toBeChecked()
      expect(screen.getByLabelText('Require human approval for every execution')).toBeChecked()
      expect(screen.getByLabelText('Maintenance window (UTC)')).toBeChecked()
      expect(screen.getByLabelText('Maintenance start')).toHaveValue('02:30')
      expect(screen.getByLabelText('Maintenance end')).toHaveValue('03:15')
      expect(screen.getByLabelText('Minimum anomaly severity')).toHaveValue('CRITICAL')
      expect(screen.getByLabelText('Allow action purge_cache')).toBeChecked()
      expect(screen.getByLabelText('Required consecutive failures')).toHaveValue(1)
      expect(screen.getByLabelText('Max attempts / window')).toHaveValue(10)
      expect(screen.getByLabelText('Execution timeout (s)')).toHaveValue(5)
      expect(screen.getByText(/Policy version 2/)).toBeInTheDocument()
      expect(screen.getByText(/Circuit breaker open/)).toBeInTheDocument()
    })

    it('editing one field preserves all non-default fields without hardcoded overwrites', async () => {
      mockDefaults(nonDefault)
      const updated = { ...nonDefault, version: 3, cooldown_seconds: 120 }
      updatePolicy.mockResolvedValue({ data: updated })
      getPolicy.mockResolvedValueOnce({ data: nonDefault }).mockResolvedValueOnce({ data: updated })
      wrap(<RemediationSection monitorId="m1" />)
      const cooldown = await screen.findByLabelText('Cooldown (seconds)')
      await user.clear(cooldown)
      await user.type(cooldown, '120')
      await user.click(screen.getByRole('button', { name: 'Save policy' }))
      await waitFor(() => expect(updatePolicy).toHaveBeenCalledTimes(1))
      expect(updatePolicy.mock.calls[0][1]).toEqual(savedPayload({ cooldown_seconds: 120 }))
      expect(await screen.findByText('Policy saved (version 3).')).toBeInTheDocument()
      expect(await screen.findByLabelText('Attempt window (minutes)')).toHaveValue(120)
      expect(screen.getByLabelText('Approval timeout (minutes)')).toHaveValue(30)
      expect(screen.getByLabelText('Maintenance start')).toHaveValue('02:30')
    })

    it('preserves explicit false, boundary zero-adjacent values, and null optional fields', async () => {
      const boundary = {
        ...basePolicy, exists: true, enabled: false, version: 1,
        trigger_required_consecutive_failures: 1, trigger_require_open_incident: false,
        cooldown_seconds: 60, max_attempts: 1, attempt_window_minutes: 15,
        execution_timeout_seconds: 5, require_human_approval: false,
        approval_timeout_minutes: 15,
        maintenance_enabled: false, maintenance_start: null, maintenance_end: '01:00',
      }
      mockDefaults(boundary)
      updatePolicy.mockResolvedValue({ data: { ...boundary, version: 2 } })
      getPolicy.mockResolvedValueOnce({ data: boundary }).mockResolvedValueOnce({ data: { ...boundary, version: 2 } })
      wrap(<RemediationSection monitorId="m1" />)
      expect(await screen.findByLabelText('Maintenance start')).toHaveValue('')
      expect(screen.getByLabelText('Maintenance end')).toHaveValue('01:00')
      await user.click(screen.getByRole('button', { name: 'Save policy' }))
      await waitFor(() => expect(updatePolicy).toHaveBeenCalledTimes(1))
      expect(updatePolicy.mock.calls[0][1]).toEqual({
        enabled: false, dry_run: true, confirm_real_execution: false,
        allowed_actions: [], trigger_min_severity: 'HIGH',
        trigger_required_consecutive_failures: 1, trigger_require_open_incident: false,
        cooldown_seconds: 60, max_attempts: 1, attempt_window_minutes: 15,
        execution_timeout_seconds: 5, require_human_approval: false,
        approval_timeout_minutes: 15, maintenance_enabled: false,
        maintenance_start: null, maintenance_end: '01:00', expected_version: 1,
      })
    })

    it('clearing an optional maintenance time sends null and validation blocks incomplete windows', async () => {
      mockDefaults(nonDefault)
      updatePolicy.mockResolvedValue({ data: { ...nonDefault, version: 3 } })
      getPolicy.mockResolvedValueOnce({ data: nonDefault }).mockResolvedValueOnce({ data: { ...nonDefault, version: 3 } })
      wrap(<RemediationSection monitorId="m1" />)
      const start = await screen.findByLabelText('Maintenance start')
      fireEvent.change(start, { target: { value: '' } })
      expect(start).toHaveValue('')
      await user.click(screen.getByRole('button', { name: 'Save policy' }))
      expect(updatePolicy).not.toHaveBeenCalled()
      expect(await screen.findByText(/Maintenance start must be HH:MM \(UTC\)/)).toBeInTheDocument()

      fireEvent.change(start, { target: { value: '04:00' } })
      await user.click(screen.getByRole('button', { name: 'Save policy' }))
      await waitFor(() => expect(updatePolicy).toHaveBeenCalledTimes(1))
      expect(updatePolicy.mock.calls[0][1]).toMatchObject({ maintenance_start: '04:00', maintenance_end: '03:15' })
    })

    it('validatePolicyForm enforces all backend bounds and HH:MM maintenance format', async () => {
      const { validatePolicyForm } = await import('./RemediationSection')
      const valid = {
        enabled: false, dry_run: true, confirm_real: false,
        allowed_actions: [], trigger_min_severity: 'HIGH',
        trigger_required_consecutive_failures: '1', cooldown_seconds: '60',
        max_attempts: '1', attempt_window_minutes: '15',
        execution_timeout_seconds: '5', approval_timeout_minutes: '15',
        maintenance_enabled: false, maintenance_start: null, maintenance_end: null,
      }
      expect(validatePolicyForm(valid)).toBeNull()
      expect(validatePolicyForm({ ...valid, attempt_window_minutes: '14' })).toMatch(/Attempt window/)
      expect(validatePolicyForm({ ...valid, attempt_window_minutes: '1441' })).toMatch(/Attempt window/)
      expect(validatePolicyForm({ ...valid, approval_timeout_minutes: '14' })).toMatch(/Approval timeout/)
      expect(validatePolicyForm({ ...valid, approval_timeout_minutes: '1441' })).toMatch(/Approval timeout/)
      expect(validatePolicyForm({
        ...valid, attempt_window_minutes: '1440', approval_timeout_minutes: '1440',
        cooldown_seconds: '86400', max_attempts: '10', execution_timeout_seconds: '300',
        trigger_required_consecutive_failures: '10',
      })).toBeNull()
      expect(validatePolicyForm({ ...valid, maintenance_enabled: true, maintenance_start: null, maintenance_end: '23:59' })).toMatch(/Maintenance start/)
      expect(validatePolicyForm({ ...valid, maintenance_enabled: true, maintenance_start: '25:00', maintenance_end: '23:59' })).toMatch(/Maintenance start/)
      expect(validatePolicyForm({ ...valid, maintenance_enabled: true, maintenance_start: '00:00', maintenance_end: '12:60' })).toMatch(/Maintenance end/)
      expect(validatePolicyForm({ ...valid, maintenance_enabled: true, maintenance_start: '00:00', maintenance_end: '23:59' })).toBeNull()
    })

    it('create payload from default policy includes every backend request field', async () => {
      mockDefaults(basePolicy)
      const created = { ...basePolicy, exists: true, enabled: true, version: 1 }
      updatePolicy.mockResolvedValue({ data: created })
      getPolicy.mockResolvedValueOnce({ data: basePolicy }).mockResolvedValueOnce({ data: created })
      wrap(<RemediationSection monitorId="m1" />)
      await user.click(await screen.findByRole('checkbox', { name: /Enable auto-healing policy/ }))
      await user.click(screen.getByLabelText('Allow action purge_cache'))
      await user.selectOptions(screen.getByLabelText('Minimum anomaly severity'), 'LOW')
      const windowInput = screen.getByLabelText('Attempt window (minutes)')
      await user.clear(windowInput)
      await user.type(windowInput, '90')
      const approvalInput = screen.getByLabelText('Approval timeout (minutes)')
      await user.clear(approvalInput)
      await user.type(approvalInput, '45')
      await user.click(screen.getByLabelText('Require an open incident to trigger'))
      await user.click(screen.getByLabelText('Maintenance window (UTC)'))
      fireEvent.change(screen.getByLabelText('Maintenance start'), { target: { value: '01:00' } })
      fireEvent.change(screen.getByLabelText('Maintenance end'), { target: { value: '02:00' } })
      await user.click(screen.getByRole('button', { name: 'Save policy' }))
      await waitFor(() => expect(updatePolicy).toHaveBeenCalledTimes(1))
      expect(updatePolicy.mock.calls[0][1]).toEqual({
        enabled: true, dry_run: true, confirm_real_execution: false,
        allowed_actions: ['purge_cache'], trigger_min_severity: 'LOW',
        trigger_required_consecutive_failures: 3, trigger_require_open_incident: false,
        cooldown_seconds: 600, max_attempts: 3, attempt_window_minutes: 90,
        execution_timeout_seconds: 30, require_human_approval: false,
        approval_timeout_minutes: 45,
        maintenance_enabled: true, maintenance_start: '01:00', maintenance_end: '02:00',
        expected_version: 0,
      })
    })

    it('real-mode confirmation is serialized as confirm_real_execution without overwriting other fields', async () => {
      mockDefaults(nonDefault)
      const created = { ...nonDefault, version: 3, dry_run: false }
      updatePolicy.mockResolvedValue({ data: created })
      getPolicy.mockResolvedValueOnce({ data: nonDefault }).mockResolvedValueOnce({ data: created })
      wrap(<RemediationSection monitorId="m1" />)
      await user.click(await screen.findByRole('checkbox', { name: /Dry-run mode \(recommended\)/ }))
      await user.click(screen.getByRole('checkbox', { name: /I confirm real \(non-dry-run\) mode/ }))
      await user.click(screen.getByRole('button', { name: 'Save policy' }))
      await waitFor(() => expect(updatePolicy).toHaveBeenCalledTimes(1))
      expect(updatePolicy.mock.calls[0][1]).toEqual(savedPayload({
        dry_run: false, confirm_real_execution: true,
      }))
    })

    it('failed save preserves all edited field values and shows the error', async () => {
      mockDefaults(nonDefault)
      updatePolicy.mockRejectedValue({ response: { status: 503, data: { error: { code: 'database_unavailable', message: 'Database is unavailable.' } }, headers: {} } })
      wrap(<RemediationSection monitorId="m1" />)
      const windowInput = await screen.findByLabelText('Attempt window (minutes)')
      await user.clear(windowInput)
      await user.type(windowInput, '90')
      await user.click(screen.getByRole('button', { name: 'Save policy' }))
      await waitFor(() => expect(updatePolicy).toHaveBeenCalledTimes(1))
      expect(screen.getByLabelText('Attempt window (minutes)')).toHaveValue(90)
      expect(screen.getByLabelText('Approval timeout (minutes)')).toHaveValue(30)
      expect(await screen.findByText(/Database is unavailable/)).toBeInTheDocument()
      expect(getPolicy).toHaveBeenCalledTimes(1)
      expect(screen.queryByText(/Policy saved/)).toBeNull()
    })

    it('successful save refreshes authoritative state from the server response', async () => {
      mockDefaults(nonDefault)
      const serverSaved = { ...nonDefault, version: 4, attempt_window_minutes: 90, approval_timeout_minutes: 45 }
      updatePolicy.mockResolvedValue({ data: serverSaved })
      getPolicy.mockResolvedValueOnce({ data: nonDefault }).mockResolvedValueOnce({ data: serverSaved })
      wrap(<RemediationSection monitorId="m1" />)
      const windowInput = await screen.findByLabelText('Attempt window (minutes)')
      await user.clear(windowInput)
      await user.type(windowInput, '90')
      await user.click(screen.getByRole('button', { name: 'Save policy' }))
      expect(await screen.findByText('Policy saved (version 4).')).toBeInTheDocument()
      expect(await screen.findByLabelText('Attempt window (minutes)')).toHaveValue(90)
      expect(screen.getByLabelText('Approval timeout (minutes)')).toHaveValue(45)
    })

    it('policy GET failure shows an error without fabricating a default policy form', async () => {
      mockDefaults()
      getPolicy.mockRejectedValue({ response: { status: 503, data: { error: { code: 'database_unavailable', message: 'Database is unavailable.' } }, headers: {} } })
      wrap(<RemediationSection monitorId="m1" />)
      expect(await screen.findByText('Policy unavailable')).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'Save policy' })).toBeNull()
      expect(screen.queryByLabelText('Attempt window (minutes)')).toBeNull()
    })

    it('AUD-006 regression: non-default attempt_window/approval/trigger values round-trip (audit scenario)', async () => {
      // Audit AUD-006 scenario: stored 120 / 30 / trigger_require=false
      // must come back unchanged on an unrelated edit — never 60/60/true.
      const stored = {
        ...nonDefault, attempt_window_minutes: 120, approval_timeout_minutes: 30,
        trigger_require_open_incident: false, version: 7,
      }
      mockDefaults(stored)
      updatePolicy.mockResolvedValue({ data: { ...stored, version: 8 } })
      getPolicy.mockResolvedValueOnce({ data: stored }).mockResolvedValueOnce({ data: { ...stored, version: 8 } })
      wrap(<RemediationSection monitorId="m1" />)
      await screen.findByLabelText('Attempt window (minutes)')
      await user.click(screen.getByRole('button', { name: 'Save policy' }))
      await waitFor(() => expect(updatePolicy).toHaveBeenCalledTimes(1))
      expect(updatePolicy.mock.calls[0][1]).toMatchObject({
        attempt_window_minutes: 120, approval_timeout_minutes: 30,
        trigger_require_open_incident: false, expected_version: 7,
      })
    })

    it('explicit zero values from the backend are shown as zero, not replaced by defaults', async () => {
      const { policyFormFromPolicy, validatePolicyForm } = await import('./RemediationSection')
      const form = policyFormFromPolicy({ ...basePolicy, cooldown_seconds: 0, max_attempts: 0 })
      expect(form.cooldown_seconds).toBe(0)
      expect(form.max_attempts).toBe(0)
      // 0 is outside every backend bound, so saving is honestly blocked.
      expect(validatePolicyForm(form)).toMatch(/whole number/)
      mockDefaults({ ...basePolicy, exists: true, enabled: true, version: 1, cooldown_seconds: 0 })
      wrap(<RemediationSection monitorId="m1" />)
      expect(await screen.findByLabelText('Cooldown (seconds)')).toHaveValue(0)
      await user.click(screen.getByRole('button', { name: 'Save policy' }))
      // Native min=60 constraint and/or validatePolicyForm block the
      // submit; either way no payload carrying a fabricated default is sent.
      expect(updatePolicy).not.toHaveBeenCalled()
      expect(screen.getByLabelText('Cooldown (seconds)')).toHaveValue(0)
    })

    it('missing optional fields fall back to backend defaults; null maintenance stays null', async () => {
      const { policyFormFromPolicy } = await import('./RemediationSection')
      const sparse = { enabled: true, version: 3, exists: true }
      const form = policyFormFromPolicy(sparse)
      expect(form).toMatchObject({
        dry_run: true, allowed_actions: [], trigger_min_severity: 'HIGH',
        trigger_required_consecutive_failures: 3, trigger_require_open_incident: true,
        cooldown_seconds: 600, max_attempts: 3, attempt_window_minutes: 60,
        execution_timeout_seconds: 30, require_human_approval: false,
        approval_timeout_minutes: 60, maintenance_enabled: false,
        maintenance_start: null, maintenance_end: null,
      })
      mockDefaults(sparse)
      // Inputs may disable when a sparse field is undefined; form still renders.
      wrap(<RemediationSection monitorId="m1" />)
      expect(await screen.findByLabelText('Attempt window (minutes)')).toHaveValue(60)
      expect(screen.getByLabelText('Approval timeout (minutes)')).toHaveValue(60)
      expect(screen.getByLabelText('Maintenance start')).toHaveValue('')
    })

    it('every severity enum value validates and round-trips through the payload builder', async () => {
      const { buildPolicyPayload, policyFormFromPolicy, validatePolicyForm, POLICY_SEVERITIES } = await import('./RemediationSection')
      expect(POLICY_SEVERITIES).toEqual(['INFO', 'LOW', 'MEDIUM', 'HIGH', 'CRITICAL'])
      const base = policyFormFromPolicy(nonDefault)
      for (const severity of POLICY_SEVERITIES) {
        const form = { ...base, trigger_min_severity: severity }
        expect(validatePolicyForm(form)).toBeNull()
        expect(buildPolicyPayload(form, 2).trigger_min_severity).toBe(severity)
      }
      expect(validatePolicyForm({ ...base, trigger_min_severity: 'SEVERE' })).toMatch(/severity must be one of/)
      expect(validatePolicyForm({ ...base, trigger_min_severity: '' })).toMatch(/severity must be one of/)
      expect(validatePolicyForm({ ...base, trigger_min_severity: undefined })).toMatch(/severity must be one of/)
      expect(validatePolicyForm({ ...base, trigger_min_severity: 'high' })).toMatch(/severity must be one of/)
    })

    it('validation rejects duplicate/oversized/non-list actions and non-integer or empty numerics', async () => {
      const { policyFormFromPolicy, validatePolicyForm } = await import('./RemediationSection')
      const base = policyFormFromPolicy(nonDefault)
      expect(validatePolicyForm({ ...base, allowed_actions: ['purge_cache', 'purge_cache'] })).toMatch(/duplicates/)
      expect(validatePolicyForm({ ...base, allowed_actions: ['a', 'b', 'c', 'd'] })).toMatch(/at most 3/)
      expect(validatePolicyForm({ ...base, allowed_actions: 'purge_cache' })).toMatch(/must be a list/)
      expect(validatePolicyForm({ ...base, allowed_actions: [''] })).toMatch(/non-empty/)
      expect(validatePolicyForm({ ...base, cooldown_seconds: '3.5' })).toMatch(/Cooldown/)
      expect(validatePolicyForm({ ...base, attempt_window_minutes: '' })).toMatch(/Attempt window/)
      expect(validatePolicyForm({ ...base, approval_timeout_minutes: null })).toMatch(/Approval timeout/)
      expect(validatePolicyForm({ ...base, max_attempts: undefined })).toMatch(/Max attempts/)
      expect(validatePolicyForm({ ...base, execution_timeout_seconds: '  ' })).toMatch(/Execution timeout/)
    })

    it('buildPolicyPayload emits exactly the backend PolicyRequest keys and preserves false/zero/null/empty-list semantics', async () => {
      const { buildPolicyPayload } = await import('./RemediationSection')
      const payload = buildPolicyPayload({
        enabled: false, dry_run: true, confirm_real: false,
        allowed_actions: [], trigger_min_severity: 'INFO',
        trigger_required_consecutive_failures: 0, trigger_require_open_incident: false,
        cooldown_seconds: '600', max_attempts: 3, attempt_window_minutes: '15',
        execution_timeout_seconds: 5, require_human_approval: false,
        approval_timeout_minutes: 15, maintenance_enabled: false,
        maintenance_start: null, maintenance_end: undefined,
      }, 0)
      expect(Object.keys(payload).sort()).toEqual([
        'allowed_actions', 'approval_timeout_minutes', 'attempt_window_minutes',
        'confirm_real_execution', 'cooldown_seconds', 'dry_run', 'enabled',
        'execution_timeout_seconds', 'expected_version', 'maintenance_end',
        'maintenance_enabled', 'maintenance_start', 'max_attempts',
        'require_human_approval', 'trigger_min_severity',
        'trigger_require_open_incident', 'trigger_required_consecutive_failures',
      ].sort())
      expect(payload.enabled).toBe(false)
      expect(payload.trigger_require_open_incident).toBe(false)
      expect(payload.trigger_required_consecutive_failures).toBe(0)
      expect(payload.allowed_actions).toEqual([])
      expect(payload.maintenance_start).toBeNull()
      expect(payload.maintenance_end).toBeNull()
      expect(payload.confirm_real_execution).toBe(false)
      expect(payload.expected_version).toBe(0)
    })

    it('policyFormFromPolicy preserves explicit false, 0, empty string, and null distinctly', async () => {
      const { policyFormFromPolicy } = await import('./RemediationSection')
      const form = policyFormFromPolicy({
        enabled: false, dry_run: false, allowed_actions: [],
        trigger_min_severity: '', trigger_required_consecutive_failures: 0,
        trigger_require_open_incident: false, cooldown_seconds: 0,
        max_attempts: 0, attempt_window_minutes: 0, execution_timeout_seconds: 0,
        require_human_approval: false, approval_timeout_minutes: 0,
        maintenance_enabled: false, maintenance_start: null, maintenance_end: '02:00',
      })
      expect(form.dry_run).toBe(false)
      expect(form.trigger_min_severity).toBe('')
      expect(form.trigger_required_consecutive_failures).toBe(0)
      expect(form.attempt_window_minutes).toBe(0)
      expect(form.approval_timeout_minutes).toBe(0)
      expect(form.maintenance_start).toBeNull()
      expect(form.maintenance_end).toBe('02:00')
      expect(policyFormFromPolicy(null).attempt_window_minutes).toBe(60)
      expect(policyFormFromPolicy(undefined).trigger_require_open_incident).toBe(true)
    })

    it('enabled/dry-run checkboxes and read-only circuit fields reflect the loaded policy', async () => {
      mockDefaults({ ...nonDefault, enabled: true, dry_run: false, consecutive_failures: 2, updated_at: '2026-12-24T10:00:00Z' })
      wrap(<RemediationSection monitorId="m1" />)
      expect(await screen.findByRole('checkbox', { name: /Enable auto-healing policy/ })).toBeChecked()
      expect(screen.getByRole('checkbox', { name: /Dry-run mode \(recommended\)/ })).not.toBeChecked()
      expect(screen.getByText(/consecutive failures 2/)).toBeInTheDocument()
      expect(screen.getByText(/updated/)).toBeInTheDocument()
      expect(screen.getByText(/Circuit breaker open/)).toBeInTheDocument()
    })

    it('unknown future allowed_action ids loaded from the backend are preserved on save', async () => {
      const stored = { ...nonDefault, allowed_actions: ['future_action_x'], version: 5 }
      mockDefaults(stored)
      updatePolicy.mockResolvedValue({ data: { ...stored, version: 6 } })
      getPolicy.mockResolvedValueOnce({ data: stored }).mockResolvedValueOnce({ data: { ...stored, version: 6 } })
      wrap(<RemediationSection monitorId="m1" />)
      await screen.findByLabelText('Attempt window (minutes)')
      await user.click(screen.getByRole('button', { name: 'Save policy' }))
      await waitFor(() => expect(updatePolicy).toHaveBeenCalledTimes(1))
      expect(updatePolicy.mock.calls[0][1].allowed_actions).toEqual(['future_action_x'])
    })
  })

  describe('AUD-007 delete lifecycle', () => {
    const api503 = { response: { status: 503, data: { error: { code: 'database_unavailable', message: 'Database is unavailable.' } }, headers: {} } }
    const stored = {
      ...basePolicy, exists: true, enabled: true, version: 2, monitor_id: 'm1',
      allowed_actions: ['purge_cache'], trigger_min_severity: 'CRITICAL',
      trigger_require_open_incident: false, cooldown_seconds: 60, max_attempts: 10,
      attempt_window_minutes: 120, execution_timeout_seconds: 5,
      require_human_approval: true, approval_timeout_minutes: 30,
    }
    const deletedView = { ...basePolicy, exists: false, monitor_id: 'm1' }
    const deferred = () => {
      let resolve; let reject
      const promise = new Promise((res, rej) => { resolve = res; reject = rej })
      return { promise, resolve, reject }
    }
    async function confirmDelete() {
      await user.click(await screen.findByRole('button', { name: 'Delete policy' }))
      const dialog = await screen.findByRole('alertdialog')
      await user.click(within(dialog).getByRole('button', { name: 'Delete policy' }))
    }

    it('successful deletion + successful refresh: editor closes to the known-deleted (create) state with defaults', async () => {
      mockDefaults(stored)
      deletePolicy.mockResolvedValue({ data: deletedView })
      getPolicy.mockResolvedValueOnce({ data: stored }).mockResolvedValueOnce({ data: deletedView })
      wrap(<RemediationSection monitorId="m1" />)
      expect(await screen.findByLabelText('Attempt window (minutes)')).toHaveValue(120)
      await confirmDelete()
      expect(await screen.findByText('Remediation policy deleted.')).toBeInTheDocument()
      expect(deletePolicy).toHaveBeenCalledTimes(1)
      expect(deletePolicy).toHaveBeenCalledWith('m1')
      // Deleted policy is gone from the visible editor: no danger zone,
      // form shows backend defaults for a fresh policy, not stale values.
      expect(screen.queryByRole('heading', { name: /Danger zone/i })).toBeNull()
      expect(screen.queryByRole('button', { name: 'Delete policy' })).toBeNull()
      expect(await screen.findByText(/No remediation policy is configured/i)).toBeInTheDocument()
      expect(screen.getByLabelText('Attempt window (minutes)')).toHaveValue(60)
      expect(screen.getByLabelText('Approval timeout (minutes)')).toHaveValue(60)
      expect(screen.getByLabelText('Require an open incident to trigger')).toBeChecked()
      // Pending state reset: the (create) Save button is usable again.
      expect(screen.getByRole('button', { name: 'Save policy' })).toBeEnabled()
    })

    it('successful deletion + refresh failure: no stale editable editor, honest notice, retry recovers', async () => {
      mockDefaults(stored)
      deletePolicy.mockResolvedValue({ data: deletedView })
      getPolicy
        .mockResolvedValueOnce({ data: stored })
        .mockRejectedValueOnce(api503)
        .mockRejectedValueOnce(api503)
        .mockResolvedValueOnce({ data: deletedView })
      wrap(<RemediationSection monitorId="m1" />)
      expect(await screen.findByLabelText('Attempt window (minutes)')).toHaveValue(120)
      await confirmDelete()
      // Refresh failure is communicated, deletion is NOT reported failed.
      expect(await screen.findByText(/Policy deleted, but refreshing the policy state failed/i)).toBeInTheDocument()
      expect(screen.queryByText('Remediation policy deleted.')).toBeNull()
      expect(screen.queryByText(/Policy saved/)).toBeNull()
      // The stale editor is gone: nothing can be submitted for the
      // deleted policy, and its danger zone is closed.
      expect(screen.queryByRole('button', { name: 'Save policy' })).toBeNull()
      expect(screen.queryByLabelText('Attempt window (minutes)')).toBeNull()
      expect(screen.queryByRole('button', { name: 'Delete policy' })).toBeNull()
      expect(screen.queryByRole('heading', { name: /Danger zone/i })).toBeNull()
      expect(screen.getByText(/editor is closed rather than left editable/i)).toBeInTheDocument()
      // Valid, unrelated data (execution history) is preserved.
      expect(screen.getByText(/No remediation executions yet/i)).toBeInTheDocument()
      // Pending state reset; a retry is offered and a failing retry
      // still leaves the known-deleted panel in place.
      const retry = screen.getByRole('button', { name: 'Retry refresh' })
      expect(retry).toBeEnabled()
      await user.click(retry)
      expect(await screen.findAllByRole('button', { name: 'Retry refresh' })).toHaveLength(1)
      expect(screen.queryByRole('button', { name: 'Save policy' })).toBeNull()
      expect(updatePolicy).not.toHaveBeenCalled()
      // A successful retry restores authoritative (known-deleted) state.
      await user.click(screen.getByRole('button', { name: 'Retry refresh' }))
      expect(await screen.findByText('Policy state refreshed.')).toBeInTheDocument()
      expect(await screen.findByLabelText('Attempt window (minutes)')).toHaveValue(60)
      expect(screen.getByRole('button', { name: 'Save policy' })).toBeInTheDocument()
      expect(updatePolicy).not.toHaveBeenCalled()
      expect(deletePolicy).toHaveBeenCalledTimes(1)
    })

    it('delete API failure preserves the editor and values, shows the error, and allows a retry', async () => {
      mockDefaults(stored)
      deletePolicy.mockRejectedValueOnce(api503).mockResolvedValueOnce({ data: deletedView })
      getPolicy.mockResolvedValueOnce({ data: stored }).mockResolvedValueOnce({ data: deletedView })
      wrap(<RemediationSection monitorId="m1" />)
      expect(await screen.findByLabelText('Attempt window (minutes)')).toHaveValue(120)
      await confirmDelete()
      expect(await screen.findByText(/Database is unavailable/)).toBeInTheDocument()
      expect(screen.queryByText(/Remediation policy deleted/)).toBeNull()
      // Editor preserved intact (AUD-006 values included), dialog closed.
      expect(screen.queryByRole('alertdialog')).toBeNull()
      expect(screen.getByLabelText('Attempt window (minutes)')).toHaveValue(120)
      expect(screen.getByLabelText('Approval timeout (minutes)')).toHaveValue(30)
      expect(screen.getByLabelText('Require an open incident to trigger')).not.toBeChecked()
      expect(screen.getByRole('heading', { name: /Danger zone/i })).toBeInTheDocument()
      // Pending state reset: Delete can be retried, and succeeds.
      const again = screen.getByRole('button', { name: 'Delete policy' })
      expect(again).toBeEnabled()
      await confirmDelete()
      expect(deletePolicy).toHaveBeenCalledTimes(2)
      expect(await screen.findByText('Remediation policy deleted.')).toBeInTheDocument()
      expect(screen.queryByRole('heading', { name: /Danger zone/i })).toBeNull()
    })

    it('switching monitors while a delete is pending does not close or overwrite the new selection', async () => {
      const storedB = { ...stored, monitor_id: 'm2', version: 9, attempt_window_minutes: 45, approval_timeout_minutes: 90 }
      mockDefaults(stored)
      getPolicy.mockImplementation(async (id) => ({ data: id === 'm2' ? storedB : stored }))
      const pending = deferred()
      deletePolicy.mockImplementation(() => pending.promise)
      const view = wrap(<RemediationSection monitorId="m1" />)
      expect(await screen.findByLabelText('Attempt window (minutes)')).toHaveValue(120)
      await user.click(screen.getByRole('button', { name: 'Delete policy' }))
      const dialog = await screen.findByRole('alertdialog')
      await user.click(within(dialog).getByRole('button', { name: 'Delete policy' }))
      expect(deletePolicy).toHaveBeenCalledWith('m1')
      // Switch selection before the DELETE settles; m2 loads normally.
      view.rerender(
        <MemoryRouter><ThemeProvider><RemediationSection monitorId="m2" /></ThemeProvider></MemoryRouter>,
      )
      expect(await screen.findByLabelText('Attempt window (minutes)')).toHaveValue(45)
      expect(screen.queryByRole('alertdialog')).toBeNull()
      // The m1 deletion now succeeds late: it must not touch m2.
      await act(async () => { pending.resolve({ data: deletedView }) })
      await waitFor(() => expect(screen.getByRole('button', { name: 'Save policy' })).toBeEnabled())
      expect(screen.getByLabelText('Attempt window (minutes)')).toHaveValue(45)
      expect(screen.getByLabelText('Approval timeout (minutes)')).toHaveValue(90)
      expect(screen.getByText(/Policy version 9/)).toBeInTheDocument()
      expect(screen.getByRole('heading', { name: /Danger zone/i })).toBeInTheDocument()
      expect(screen.queryByText(/Remediation policy deleted/)).toBeNull()
      expect(deletePolicy).toHaveBeenCalledTimes(1)
    })

    it('a stale policy load for a previous monitor cannot overwrite the newer selection', async () => {
      const storedB = { ...stored, monitor_id: 'm2', version: 9, attempt_window_minutes: 45 }
      mockDefaults(stored)
      const pendingA = deferred()
      getPolicy.mockImplementation((id) => (id === 'm2' ? Promise.resolve({ data: storedB }) : pendingA.promise))
      const view = wrap(<RemediationSection monitorId="m1" />)
      view.rerender(
        <MemoryRouter><ThemeProvider><RemediationSection monitorId="m2" /></ThemeProvider></MemoryRouter>,
      )
      expect(await screen.findByLabelText('Attempt window (minutes)')).toHaveValue(45)
      await act(async () => { pendingA.resolve({ data: stored }) })
      await waitFor(() => expect(screen.getByLabelText('Attempt window (minutes)')).toHaveValue(45))
      expect(screen.getByText(/Policy version 9/)).toBeInTheDocument()
      expect(screen.queryByText(/Policy version 2/)).toBeNull()
    })

    it('unmounting while a delete is pending causes no state updates or errors', async () => {
      mockDefaults(stored)
      const pending = deferred()
      deletePolicy.mockImplementation(() => pending.promise)
      const view = wrap(<RemediationSection monitorId="m1" />)
      expect(await screen.findByLabelText('Attempt window (minutes)')).toHaveValue(120)
      await confirmDelete()
      view.unmount()
      await act(async () => { pending.resolve({ data: deletedView }) })
      expect(deletePolicy).toHaveBeenCalledTimes(1)
      expect(screen.queryByRole('button', { name: 'Save policy' })).toBeNull()
    })

    it('knownDeletedPolicy clears editor fields to backend defaults while preserving context', async () => {
      const { knownDeletedPolicy, policyFormFromPolicy } = await import('./RemediationSection')
      const previous = {
        ...stored, circuit_open: true, circuit_open_until: '2026-12-25T00:00:00Z',
        consecutive_failures: 3, global_kill_switch_active: true, updated_at: '2026-12-24T10:00:00Z',
      }
      const known = knownDeletedPolicy(previous)
      expect(known).toMatchObject({
        monitor_id: 'm1', global_kill_switch_active: true,
        exists: false, version: 0, enabled: false, dry_run: true,
        circuit_open: false, circuit_open_until: null, consecutive_failures: 0,
        created_at: null, updated_at: null,
      })
      const defaults = policyFormFromPolicy(null)
      for (const key of Object.keys(defaults).filter((k) => k !== 'confirm_real')) {
        expect(known[key]).toEqual(defaults[key])
      }
      expect(knownDeletedPolicy(null)).toMatchObject({ exists: false, version: 0, attempt_window_minutes: 60 })
      expect(knownDeletedPolicy(undefined).trigger_require_open_incident).toBe(true)
    })
  })
})
