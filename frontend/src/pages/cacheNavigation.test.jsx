import React from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'

/* Real endpoints + real requestCache; only the transport (client.api)
 * is stubbed, so dedupe/TTL behavior is exercised end-to-end. */

const get = vi.fn()
vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal()
  return { ...actual, api: { get: (...a) => get(...a) } }
})

import NotificationsPage from './NotificationsPage'
import MonitorDetailPage from './MonitorDetailPage'
import DashboardPage from './DashboardPage'
import { ThemeProvider } from '../theme/ThemeContext'
import { clearRequestCache } from '../api/requestCache'

const ISO = new Date().toISOString()
const monitor = {
  id: 'm1', name: 'Primary API', url: 'https://example.com', status: 'UP',
  last_checked_at: ISO, last_status_code: 200, last_latency_ms: 42,
  interval_minutes: 5, timeout_seconds: 5, alert_email: 'owner@example.com',
  status_visible: false, assertion_type: '', hsts_present: null,
  csp_present: null, x_frame_options_present: null, ssl_days_remaining: null,
  certificate_expiry: null, security_grade: null,
}
const notificationItem = {
  id: 'n1', incident_id: null, monitor_id: 'm1', event: 'downtime',
  channel: 'email', recipient: 'owner@example.com', status: 'sent',
  error: null, sent_at: ISO, created_at: ISO, payload: { monitor_name: 'Primary API' },
}

function routeByUrl(url) {
  if (url === '/api/notifications') return { data: { items: [notificationItem], total: 1, limit: 20, offset: 0, has_more: false } }
  if (url === '/api/monitors') return { data: [{ id: 'm1', name: 'Primary API' }] }
  if (url === '/api/monitors/m1') return { data: monitor }
  if (url.endsWith('/analytics')) return { data: { uptime_percentage: 99.9, average_latency_ms: 120, total_checks: 100, failed_checks: 1 } }
  if (url.endsWith('/latency')) return { data: { samples: [] } }
  if (url === '/api/incidents') return { data: [] }
  if (url.endsWith('/checks')) return { data: { items: [], total: 0, has_more: false } }
  if (url.endsWith('/daily-analytics')) return { data: { items: [], days_with_data: 0, days_total: 30, overall_uptime_percentage: null, data_completeness_ratio: 0, failed_checks: 0, total_checks: 0, downtime_seconds_total: null, downtime_is_estimated: false } }
  if (url.endsWith('/sla')) return { data: { status: 'insufficient_data' } }
  if (url.endsWith('/agent/latest')) return { data: { agent_configured: false, status: 'not_configured', latest: null } }
  if (url.endsWith('/agent/metrics')) return { data: { items: [] } }
  if (url.endsWith('/prediction')) return { data: { data_sufficiency: 'insufficient_data', sample_count: 0, required_samples: 10, metric: 'latency_ms' } }
  if (url.endsWith('/baselines')) return { data: { baselines: [] } }
  if (url.endsWith('/correlations')) return { data: { items: [] } }
  if (url.endsWith('/anomalies')) return { data: { items: [], total: 0 } }
  if (url.endsWith('/security-history')) return { data: { items: [], total: 0, ordering: 'checked_at descending (newest first)' } }
  if (url === '/api/remediation-catalog') return { data: { real_execution_available: false, global_kill_switch_active: false, actions: [] } }
  if (url.endsWith('/remediation-policy')) return { data: { monitor_id: 'm1', enabled: false, dry_run: true, allowed_actions: [], trigger_min_severity: 'HIGH', trigger_required_consecutive_failures: 3, trigger_require_open_incident: true, cooldown_seconds: 600, max_attempts: 3, attempt_window_minutes: 60, execution_timeout_seconds: 30, require_human_approval: false, approval_timeout_minutes: 60, maintenance_enabled: false, maintenance_start: null, maintenance_end: null, version: 0, exists: false, circuit_open: false, circuit_open_until: null, consecutive_failures: 0, global_kill_switch_active: false, created_at: null, updated_at: null } }
  if (url.endsWith('/remediation-executions')) return { data: { items: [], total: 0 } }
  throw new Error(`unexpected GET ${url}`)
}

beforeEach(() => {
  vi.clearAllMocks()
  clearRequestCache()
  sessionStorage.clear()
  get.mockReset()
  get.mockImplementation(async (url) => routeByUrl(url))
})

describe('navigation caching', () => {
  it('remounting NotificationsPage within the TTL issues no new requests; Refresh forces new ones', async () => {
    function wrap() {
      return render(
        <MemoryRouter>
          <NotificationsPage />
        </MemoryRouter>,
      )
    }
    const first = wrap()
    expect(await screen.findByText('Primary API')).toBeInTheDocument()
    const afterFirst = get.mock.calls.length
    expect(afterFirst).toBe(2) // notifications + monitors
    first.unmount()

    const second = wrap()
    expect(await screen.findByText('Primary API')).toBeInTheDocument()
    expect(get.mock.calls.length).toBe(afterFirst)

    const user = userEvent.setup()
    await user.click(screen.getByRole('button', { name: /Refresh/i }))
    await waitFor(() => expect(get.mock.calls.length).toBe(afterFirst + 2))
    second.unmount()
  })
})

describe('DashboardPage canceled-load race (Prompt 15 regression)', () => {
  it('StrictMode remount with a deferred response renders data, never the error boundary', async () => {
    let resolveDashboard
    get.mockImplementation((url) => {
      if (url === '/api/me/dashboard') {
        return new Promise((res) => { resolveDashboard = res })
      }
      return Promise.resolve(routeByUrl(url))
    })
    render(
      <React.StrictMode>
        <MemoryRouter>
          <ThemeProvider>
            <DashboardPage />
          </ThemeProvider>
        </MemoryRouter>
      </React.StrictMode>,
    )
    // Both StrictMode effects joined one in-flight request; loading
    // skeleton (with its heading) must show, not an error boundary.
    expect(await screen.findByRole('heading', { name: 'Dashboard' })).toBeInTheDocument()
    expect(screen.queryByText(/Something went wrong/i)).toBeNull()
    expect(get.mock.calls.filter(([url]) => url === '/api/me/dashboard').length).toBe(1)

    resolveDashboard({
      data: {
        // Zero monitors keeps Dashboard on its empty-chart branches
        // (jsdom has no ResizeObserver for recharts containers).
        total_monitors: 0, operational_monitors: 0, down_monitors: 0, paused_monitors: 0,
        average_response_latency_ms: null, overall_uptime_percentage: null,
        recent_incidents: [], monitors: [], latency_chart: [],
      },
    })
    expect(await screen.findByText('Total monitors')).toBeInTheDocument()
    expect(screen.queryByText(/Something went wrong/i)).toBeNull()
  })
})

describe('MonitorDetailPage fan-out', () => {
  function wrapDetail() {
    return render(
      <React.StrictMode>
        <MemoryRouter initialEntries={['/monitors/m1']}>
          <ThemeProvider>
            <Routes>
              <Route path="/monitors/:id" element={<MonitorDetailPage />} />
            </Routes>
          </ThemeProvider>
        </MemoryRouter>
      </React.StrictMode>,
    )
  }

  it('StrictMode mount issues each of the 17 unique GETs exactly once and renders correct data', async () => {
    const view = wrapDetail()
    expect(await screen.findByRole('heading', { name: 'Primary API' })).toBeInTheDocument()
    await waitFor(() => expect(get.mock.calls.length).toBe(17))
    // Give any stray duplicate effect a chance to fire, then re-check.
    await new Promise((r) => setTimeout(r, 60))
    expect(get.mock.calls.length).toBe(17)
    const urls = get.mock.calls.map(([url]) => url)
    expect(new Set(urls).size).toBe(17)
    // Sections rendered their genuine empty states (no fabricated data).
    expect(await screen.findByText(/No daily aggregates yet/i)).toBeInTheDocument()
    expect(await screen.findByText(/No agent configured/i)).toBeInTheDocument()
    view.unmount()

    // Immediate remount (back navigation within TTL): zero new requests.
    const again = wrapDetail()
    expect(await screen.findByRole('heading', { name: 'Primary API' })).toBeInTheDocument()
    await new Promise((r) => setTimeout(r, 60))
    expect(get.mock.calls.length).toBe(17)
    again.unmount()
  })
})
