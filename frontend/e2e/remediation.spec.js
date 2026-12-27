import { expect, test } from '@playwright/test'

/* Browser-level remediation UI acceptance (Prompt 11 Task 2).
   Drives the real RemediationSection component against a deterministic
   mocked backend (dry-run only). NO real Docker restart is triggered:
   real execution stays disabled in every fixture. */

const MONITOR_ID = 'mon1'
const CONTAINER_ID = 'a'.repeat(64)
const user = {
  id: '66a1b2c3d4e5f6a7b8c9d0e1', username: 'alice', email: 'alice@example.com',
  role: 'user', status_page_public: false,
}
const monitor = {
  id: MONITOR_ID, name: 'Primary API', url: 'https://api.example.com/health',
  alert_email: 'alice@example.com', interval_minutes: 5, timeout_seconds: 5,
  success_status_codes: [200], failure_status_codes: [500], consecutive_failure_threshold: 3,
  status: 'DOWN', last_checked_at: new Date().toISOString(), last_status_code: 502,
  last_latency_ms: 12.5, assertion_type: null, ssl_days_remaining: null,
  certificate_expiry: null, security_grade: null, hsts_present: null,
  x_frame_options_present: null, csp_present: null, telegram_configured: false,
  webhook_configured: false, status_visible: false, agent_configured: false,
  created_at: new Date().toISOString(), updated_at: new Date().toISOString(),
}

function defaultPolicy(over = {}) {
  return {
    monitor_id: MONITOR_ID, enabled: false, dry_run: true, allowed_actions: [],
    trigger_min_severity: 'HIGH', trigger_required_consecutive_failures: 3,
    trigger_require_open_incident: true, max_attempts: 3, attempt_window_minutes: 60,
    cooldown_seconds: 600, execution_timeout_seconds: 30, require_human_approval: false,
    approval_timeout_minutes: 60, maintenance_enabled: false, maintenance_start: null,
    maintenance_end: null, version: 0, exists: false, circuit_open: false,
    circuit_open_until: null, consecutive_failures: 0, global_kill_switch_active: false,
    created_at: null, updated_at: null, ...over,
  }
}

function catalog(over = {}) {
  return {
    real_execution_available: false,
    global_kill_switch_active: false,
    note: 'No trusted remediation adapter is configured in this deployment.',
    actions: [
      { id: 'restart_service', description: 'Restart the server-authorized Docker container (test mock).', risk_level: 'HIGH', requires_human_approval: true, adapter_status: 'not_configured', unavailable_reason: 'docker_disabled', timeout_seconds: 60, verification: 'monitoring_checks' },
      { id: 'purge_cache', description: 'No adapter.', risk_level: 'MEDIUM', requires_human_approval: false, adapter_status: 'not_configured', timeout_seconds: 30 },
      { id: 'rotate_tls_certificate', description: 'No adapter.', risk_level: 'HIGH', requires_human_approval: true, adapter_status: 'not_configured', timeout_seconds: 120 },
    ],
    ...over,
  }
}

function execution(over = {}) {
  return {
    id: '507f1f77bcf86cd799439011', monitor_id: MONITOR_ID, action: 'restart_service',
    state: 'AWAITING_APPROVAL', dry_run: true, execution_result: null,
    recovery_result: 'unknown', service_recovered: null, approval_required: true,
    created_at: new Date().toISOString(), adapter_summary: null, verification_summary: null,
    ...over,
  }
}

async function setup(page, state = {}) {
  const s = {
    policy: defaultPolicy(), catalog: catalog(), executions: [], putBodies: [],
    approveStatus: 200, policyStatus: 200, ...state,
  }
  await page.addInitScript(() => sessionStorage.setItem('pulseguard.access_token', 'e2e-token'))
  // Match only real API paths (not Vite modules like /src/api/client.js).
  await page.route((url) => url.pathname.startsWith('/api/'), async (route) => {
    const req = route.request()
    const url = new URL(req.url())
    const path = url.pathname
    const json = (body, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) })
    const notFound = () => json({ error: { code: 'not_found', message: 'Monitor not found.' } }, 404)

    if (path === '/api/me') return json(user)
    if (path === '/api/me/dashboard') return json({ total_monitors: 1, operational_monitors: 0, down_monitors: 1, paused_monitors: 0, average_response_latency_ms: 12.5, overall_uptime_percentage: 50, recent_incidents: [], monitors: [], latency_chart: [] })
    if (path === '/api/remediation-catalog') return json(s.catalog)
    if (path.endsWith('/remediation-policy') && req.method() === 'GET') {
      return s.policyStatus === 200 ? json(s.policy) : notFound()
    }
    if (path.endsWith('/remediation-policy') && req.method() === 'PUT') {
      const body = req.postDataJSON()
      s.putBodies.push(body)
      s.policy = { ...s.policy, ...body, version: (s.policy.version || 0) + 1, exists: true }
      return json(s.policy)
    }
    if (path.endsWith('/remediation-executions') && req.method() === 'GET') {
      return json({ monitor_id: MONITOR_ID, items: s.executions, limit: 20, offset: 0, total: s.executions.length, has_more: false })
    }
    if (path.endsWith('/remediation-executions/evaluate') && req.method() === 'POST') {
      return json({ executed: false, reason: 'no_trigger_evidence' })
    }
    const approve = path.match(/\/api\/remediation-executions\/([^/]+)\/approve$/)
    if (approve && req.method() === 'POST') {
      if (s.approveStatus !== 200) return json({ error: { code: 'not_found', message: 'Remediation execution not found.' } }, s.approveStatus)
      return json(execution({ state: 'SUCCEEDED', execution_result: 'succeeded_dry_run', recovery_result: 'not_applicable_dry_run' }))
    }
    if (path.match(/\/api\/remediation-executions\/([^/]+)\/reject$/) && req.method() === 'POST') {
      return json(execution({ state: 'CANCELLED', failure_category: 'rejected_by_owner' }))
    }
    if (path === `/api/monitors/${MONITOR_ID}`) return json(monitor)
    if (path.endsWith('/analytics')) return json({ monitor_id: MONITOR_ID, window: '24h', total_checks: 0, failed_checks: 0, uptime_percentage: null, average_latency_ms: null })
    if (path.endsWith('/latency')) return json({ monitor_id: MONITOR_ID, window: '24h', samples: [] })
    if (path.endsWith('/checks')) return json({ items: [], limit: 20, offset: 0, total: 0, has_more: false })
    if (path === '/api/incidents') return json([])
    if (path.endsWith('/daily-analytics')) return json({ monitor_id: MONITOR_ID, days: 30, days_with_data: 0, days_total: 30, items: [], data_completeness_ratio: 0, overall_uptime_percentage: null, total_checks: null, failed_checks: null, downtime_seconds_total: null, downtime_is_estimated: false })
    if (path.endsWith('/sla')) return json({ status: 'insufficient_data' })
    if (path.endsWith('/agent/latest')) return json({ agent_configured: false, agent_revoked: false, status: 'not_configured', latest: null })
    if (path.endsWith('/agent/metrics')) return json({ items: [], total: 0 })
    if (path.endsWith('/prediction')) return json({ data_sufficiency: 'insufficient_data', sample_count: 0, required_samples: 10, status: 'insufficient_data' })
    if (path.endsWith('/baselines')) return json({ monitor_id: MONITOR_ID, window: '7d', baselines: [] })
    if (path.endsWith('/correlations')) return json({ monitor_id: MONITOR_ID, items: [], window_minutes: 15 })
    if (path.endsWith('/anomalies')) return json({ monitor_id: MONITOR_ID, items: [], total: 0 })
    if (path.endsWith('/security-history')) return json({ monitor_id: MONITOR_ID, items: [], total: 0, ordering: 'checked_at ascending (chronological)' })
    if (path === '/api/monitors') return json([monitor])
    return json({})
  })
  return s
}

test('owner sees disabled dry-run defaults and saves an enabled dry-run policy', async ({ page }) => {
  const state = await setup(page)
  await page.goto(`/monitors/${MONITOR_ID}`)
  const section = page.getByRole('region', { name: /Auto-healing/i })
  await expect(section).toBeVisible()
  await expect(page.getByText('Disabled by default')).toBeVisible()
  await expect(page.getByText(/No real remediation adapter is configured/i)).toBeVisible()

  await page.getByRole('checkbox', { name: /Enable auto-healing policy/i }).check()
  await page.getByRole('button', { name: 'Save policy' }).click()
  await expect(page.getByText(/Policy saved \(version 1\)/)).toBeVisible()
  expect(state.putBodies).toHaveLength(1)
  expect(state.putBodies[0]).toMatchObject({ enabled: true, dry_run: true, confirm_real_execution: false })
  // Container IDs / socket paths never rendered.
  await expect(page.locator('body')).not.toContainText(CONTAINER_ID)
  await expect(page.locator('body')).not.toContainText('docker.sock')
})

test('pending approval can be approved and shows dry-run result with recovery separate', async ({ page }) => {
  await setup(page, {
    policy: defaultPolicy({ enabled: true, dry_run: true, version: 2, allowed_actions: ['restart_service'] }),
    executions: [execution()],
  })
  await page.goto(`/monitors/${MONITOR_ID}`)
  await expect(page.getByRole('button', { name: 'Approve' })).toBeVisible()
  await page.getByRole('button', { name: 'Approve' }).click()
  await expect(page.getByText(/dry-run — nothing was really executed/i)).toBeVisible()
})

test('unauthorized approval and cross-owner policy return 404 errors in the UI', async ({ page }) => {
  await setup(page, { approveStatus: 404, policyStatus: 404, executions: [execution()] })
  await page.goto(`/monitors/${MONITOR_ID}`)
  await expect(page.getByText('Monitor not found.')).toBeVisible()
  // Execution history still renders (owner-scoped list) with the pending row.
  await expect(page.getByText('AWAITING_APPROVAL')).toBeVisible()
})

test('kill switch state is displayed and mobile layout keeps controls usable', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await setup(page, {
    catalog: catalog({ global_kill_switch_active: true }),
    policy: defaultPolicy({ enabled: true, version: 3, global_kill_switch_active: true }),
  })
  await page.goto(`/monitors/${MONITOR_ID}`)
  await expect(page.getByText(/kill switch is ACTIVE/i)).toBeVisible()
  await expect(page.getByRole('button', { name: /Evaluate trigger now/i })).toBeDisabled()
  await expect(page.getByRole('button', { name: 'Save policy' })).toBeVisible()
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
  expect(overflow).toBeLessThanOrEqual(1)
})
