import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'

const dashboard = vi.fn()
const monitorActiveAnomalies = vi.fn()
const monitorBaselines = vi.fn()
const remediationCatalog = vi.fn()
const listRemediationExecutions = vi.fn()
vi.mock('../api/endpoints', () => ({
  endpoints: {},
  calls: {
    dashboard: (...a) => dashboard(...a),
    monitorActiveAnomalies: (...a) => monitorActiveAnomalies(...a),
    monitorBaselines: (...a) => monitorBaselines(...a),
    remediationCatalog: (...a) => remediationCatalog(...a),
    listRemediationExecutions: (...a) => listRemediationExecutions(...a),
  },
}))

import DashboardPage, { LatencyTooltip } from './DashboardPage'
import { ThemeProvider, useTheme } from '../theme/ThemeContext'

// jsdom has no ResizeObserver for Recharts ResponsiveContainer.
globalThis.ResizeObserver ??= class { observe() {} unobserve() {} disconnect() {} }

const m1 = { id: 'm1', name: 'API Gateway', url: 'https://api.example.com/health', status: 'UP', last_checked_at: '2026-01-01T00:00:00Z', last_status_code: 200, last_latency_ms: 120 }
const m2 = { id: 'm2', name: 'Checkout', url: 'https://api.example.com/checkout', status: 'DOWN', last_checked_at: '2026-01-01T00:00:00Z', last_status_code: null, last_latency_ms: null }

function makeData(overrides = {}) {
  return {
    total_monitors: 2,
    operational_monitors: 1,
    down_monitors: 1,
    paused_monitors: 0,
    average_response_latency_ms: 100,
    overall_uptime_percentage: 99.5,
    recent_incidents: [{ id: 'inc-123456', monitor_id: 'm1', status: 'OPEN', start_time: '2026-01-01T00:00:00Z' }],
    monitors: [m1, m2],
    latency_chart: [
      { bucket: '2026-01-01T00:00:00Z', avg_latency_ms: 100, min_latency_ms: 80, max_latency_ms: 150, p95_latency_ms: 180 },
      { bucket: '2026-01-01T01:00:00Z', avg_latency_ms: null, min_latency_ms: null, max_latency_ms: null, p95_latency_ms: null },
      { bucket: '2026-01-01T02:00:00Z', avg_latency_ms: 130, min_latency_ms: 90, max_latency_ms: 200, p95_latency_ms: 210 },
    ],
    ...overrides,
  }
}

const anomaly = {
  anomaly_id: 'a1', severity: 'HIGH', metric: 'latency_ms', kind: 'spike', status: 'ACTIVE',
  first_seen: '2026-01-01T00:00:00Z', explanation: 'Latency is 3x baseline.',
}
const readyBaselines = { baselines: [{ metric: 'latency_ms', status: 'ready', sample_count: 50 }] }
const insufficientBaselines = { baselines: [{ metric: 'latency_ms', status: 'insufficient_data', sample_count: 3 }] }
const catalogKillOn = {
  global_kill_switch_active: true,
  real_execution_available: false,
  note: 'No trusted remediation adapter is configured in this deployment.',
  actions: [{ id: 'restart_service', adapter_status: 'not_configured', unavailable_reason: 'docker_disabled' }],
}

function defaults() {
  dashboard.mockResolvedValue({ data: makeData() })
  monitorActiveAnomalies.mockImplementation(async (id) => ({ data: { items: id === 'm1' ? [anomaly] : [], total: id === 'm1' ? 1 : 0 } }))
  monitorBaselines.mockResolvedValue({ data: readyBaselines })
  remediationCatalog.mockResolvedValue({ data: catalogKillOn })
  listRemediationExecutions.mockImplementation(async (id) => ({
    data: { items: id === 'm1' ? [{ id: 'ex1', state: 'AWAITING_APPROVAL', dry_run: true, action: 'restart_service', created_at: '2026-01-01T00:00:00Z' }] : [] },
  }))
}

function renderDashboard() {
  return render(
    <MemoryRouter>
      <ThemeProvider>
        <DashboardPage />
      </ThemeProvider>
    </MemoryRouter>,
  )
}

describe('DashboardPage (Phase 5)', () => {
  const user = userEvent.setup()
  beforeEach(() => { vi.clearAllMocks(); localStorage.clear(); defaults() })

  it('loads KPIs, ribbon, monitors table, anomaly and remediation panels from real-shaped data', async () => {
    renderDashboard()
    expect(await screen.findByText('API Gateway')).toBeInTheDocument()
    // KPI + ribbon values
    expect(screen.getAllByText('99.5%').length).toBeGreaterThan(0)
    expect(screen.getByText(/Monitor health only/i)).toBeInTheDocument()
    // Latency: honest Average + P95 legend, no fabricated percentiles
    expect(screen.getByRole('heading', { name: '24-Hour Latency Distribution' })).toBeInTheDocument()
    expect(screen.getByText('Avg (24h)')).toBeInTheDocument()
    expect(screen.getByText('P95 peak')).toBeInTheDocument()
    expect(screen.getByText('P95')).toBeInTheDocument()
    expect(screen.queryByText(/P50|P99/)).toBeNull()
    // Monitor table navigation preserved (scoped: the AIOps panel can also
    // render an "API Gateway" link once it loads)
    const endpointsSection = screen.getByRole('heading', { name: /Core API & infrastructure endpoints/ }).closest('section')
    expect(within(endpointsSection).getByRole('link', { name: 'API Gateway' })).toHaveAttribute('href', '/monitors/m1')
    // Hover system: KPI + summary panels lift; chart/table panels use the restrained flat variant; donut keeps its bespoke hover.
    expect(screen.getByText('Global latency').closest('.card')).toHaveClass('card', 'pg-hover-card')
    expect(document.querySelector('section[aria-label="System status summary"]')).toHaveClass('card', 'pg-hover-card')
    const latencySection = screen.getByRole('heading', { name: /24-Hour Latency Distribution/ }).closest('section')
    expect(latencySection).toHaveClass('pg-hover-card', 'pg-hover-card--flat')
    expect(endpointsSection).toHaveClass('pg-hover-card', 'pg-hover-card--flat')
    const donutSection = screen.getByRole('heading', { name: 'Monitor status distribution' }).closest('section')
    expect(donutSection).toHaveClass('pg-status-card')
    expect(donutSection).not.toHaveClass('pg-hover-card')
    // AIOps panel: active anomaly with severity, distinct from incidents
    expect(await screen.findByText(/active anomal/i)).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: /Predictive AIOps/i }).closest('section')).toHaveClass('pg-hover-card')
    expect(screen.getByRole('heading', { name: /Recent incidents/i }).closest('section')).toHaveClass('pg-hover-card')
    expect(screen.getByText(/Latency is 3x baseline/)).toBeInTheDocument()
    expect(screen.getAllByText('HIGH').length).toBeGreaterThan(0)
    // Remediation panel: kill switch on, dry-run pending approval labelled, review link
    expect(await screen.findByText(/Kill switch ACTIVE/i)).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: /Secure auto-healing/i }).closest('section')).toHaveClass('pg-hover-card')
    expect(screen.getByText('restart_service')).toBeInTheDocument()
    expect(screen.getByText('Dry-run')).toBeInTheDocument()
    expect(screen.getAllByText('Awaiting approval').length).toBeGreaterThan(0)
    expect(screen.getByRole('link', { name: 'Review on monitor' })).toHaveAttribute('href', '/monitors/m1')
    expect(screen.queryByText(/Real execution/)).toBeNull()
  })

  it('zero monitors/incidents: honest empty states, panels make no per-monitor calls', async () => {
    dashboard.mockResolvedValue({
      data: makeData({ total_monitors: 0, operational_monitors: 0, down_monitors: 0, recent_incidents: [], monitors: [], latency_chart: [] }),
    })
    renderDashboard()
    expect(await screen.findByText('No monitors yet')).toBeInTheDocument()
    expect(screen.getByText('No monitors to analyse')).toBeInTheDocument()
    expect(screen.getByText('No incidents recorded')).toBeInTheDocument()
    expect(await screen.findByText(/No executions awaiting approval/i)).toBeInTheDocument()
    expect(monitorActiveAnomalies).not.toHaveBeenCalled()
    expect(screen.getByText('No latency samples yet')).toBeInTheDocument()
  })

  it('no anomalies with a ready baseline is stated as a genuine negative', async () => {
    monitorActiveAnomalies.mockResolvedValue({ data: { items: [] } })
    renderDashboard()
    expect(await screen.findByText('No active anomalies')).toBeInTheDocument()
    expect(screen.queryByText('Insufficient baseline data')).toBeNull()
  })

  it('insufficient baseline is distinct from "no anomalies"', async () => {
    monitorActiveAnomalies.mockResolvedValue({ data: { items: [] } })
    monitorBaselines.mockResolvedValue({ data: insufficientBaselines })
    renderDashboard()
    expect(await screen.findByText('Insufficient baseline data')).toBeInTheDocument()
    expect(screen.queryByText('No active anomalies')).toBeNull()
  })

  it('partial AIOps failure: failed monitor excluded with a notice, successes still shown', async () => {
    monitorActiveAnomalies.mockImplementation(async (id) => {
      if (id === 'm2') throw { response: { status: 503, data: { error: { code: 'x', message: 'boom' } }, headers: {} } }
      return { data: { items: [anomaly] } }
    })
    renderDashboard()
    expect(await screen.findByText(/could not be computed for 1 monitor/i)).toBeInTheDocument()
    expect(screen.getByText(/Latency is 3x baseline/)).toBeInTheDocument()
  })

  it('complete dashboard failure shows the error state and no panels', async () => {
    dashboard.mockRejectedValue({ response: { status: 503, data: { error: { code: 'database_unavailable', message: 'Database is unavailable.' } }, headers: {} } })
    renderDashboard()
    expect(await screen.findByText(/Database is unavailable/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Retry/ })).toBeInTheDocument()
    expect(screen.queryByText(/Remediation safety/)).toBeNull()
  })

  it('missing latency hours stay empty: all-null chart shows the empty state, never fabricated zeros', async () => {
    dashboard.mockResolvedValue({
      data: makeData({
        latency_chart: [
          { bucket: '2026-01-01T00:00:00Z', avg_latency_ms: null, p95_latency_ms: null },
          { bucket: '2026-01-01T01:00:00Z', avg_latency_ms: null, p95_latency_ms: null },
        ],
      }),
    })
    renderDashboard()
    expect(await screen.findByText('No latency samples yet')).toBeInTheDocument()
    expect(screen.getByText(/never shown as zero/i)).toBeInTheDocument()
  })

  it('kill switch off + no pending approvals is stated truthfully', async () => {
    remediationCatalog.mockResolvedValue({ data: { ...catalogKillOn, global_kill_switch_active: false } })
    listRemediationExecutions.mockResolvedValue({ data: { items: [] } })
    renderDashboard()
    expect(await screen.findByText(/Kill switch off/i)).toBeInTheDocument()
    expect(await screen.findByText(/No executions awaiting approval/i)).toBeInTheDocument()
    expect(screen.queryByText(/Kill switch ACTIVE/)).toBeNull()
  })

  it('catalog failure never assumes the kill switch is off', async () => {
    remediationCatalog.mockRejectedValue({ response: { status: 503, data: { error: { code: 'x', message: 'catalog down' } }, headers: {} } })
    renderDashboard()
    expect(await screen.findByText(/Kill-switch state is unknown/i)).toBeInTheDocument()
    expect(screen.queryByText(/Kill switch off/i)).toBeNull()
  })

  it('refresh force-reloads the dashboard and refetches panels, with progress and success feedback', async () => {
    renderDashboard()
    await screen.findByText(/Latency is 3x baseline/)
    const anomalyCallsBefore = monitorActiveAnomalies.mock.calls.length
    let resolveRefresh
    dashboard.mockImplementationOnce(() => new Promise((resolve) => { resolveRefresh = resolve }))
    await user.click(screen.getByRole('button', { name: 'Refresh', exact: true }))
    // In-flight: the control is disabled and a second click cannot fire.
    const pendingButton = screen.getByRole('button', { name: /Refreshing/ })
    expect(pendingButton).toBeDisabled()
    await user.click(pendingButton)
    expect(dashboard).toHaveBeenCalledTimes(2)
    expect(dashboard.mock.calls[1][0]).toMatchObject({ force: true })
    resolveRefresh({ data: makeData() })
    expect(await screen.findByText(/Dashboard refreshed with the latest data/)).toBeInTheDocument()
    await waitFor(() => expect(monitorActiveAnomalies.mock.calls.length).toBeGreaterThan(anomalyCallsBefore))
    expect(monitorActiveAnomalies.mock.calls.at(-1)[1]).toMatchObject({ force: true })
    expect(screen.getByRole('button', { name: 'Refresh', exact: true })).toBeEnabled()
  })

  it('a failed refresh keeps the last valid data and shows the error', async () => {
    renderDashboard()
    await screen.findByText('API Gateway')
    dashboard.mockRejectedValueOnce({ response: { status: 503, data: { error: { code: 'database_unavailable', message: 'Database is unavailable.' } }, headers: {} } })
    await user.click(screen.getByRole('button', { name: 'Refresh', exact: true }))
    expect(await screen.findByText(/Could not refresh dashboard data/)).toBeInTheDocument()
    expect(screen.getAllByText('API Gateway').length).toBeGreaterThan(0)
    expect(screen.getByRole('button', { name: 'Refresh', exact: true })).toBeEnabled()
  })

  it('legend toggles each latency series and both can be restored', async () => {
    renderDashboard()
    await screen.findByText('P95')
    const average = screen.getByRole('button', { name: 'Average' })
    const p95 = screen.getByRole('button', { name: 'P95' })
    expect(average).toHaveAttribute('aria-pressed', 'true')
    await user.click(average)
    expect(average).toHaveAttribute('aria-pressed', 'false')
    expect(p95).toHaveAttribute('aria-pressed', 'true')
    await user.click(p95)
    expect(p95).toHaveAttribute('aria-pressed', 'false')
    expect(screen.getByText(/Both series are hidden/)).toBeInTheDocument()
    await user.click(average)
    await user.click(p95)
    expect(average).toHaveAttribute('aria-pressed', 'true')
    expect(p95).toHaveAttribute('aria-pressed', 'true')
  })

  it('latency tooltip shows the exact timestamp and only genuine values', () => {
    const theme = { tooltipBg: '#000000', tooltipBorder: '#111111', tooltipText: '#ffffff' }
    const payload = [
      { dataKey: 'avg_latency_ms', name: 'Average', value: 120.4, color: '#22d3ee', payload: { bucket: '2026-01-01T05:00:00Z' } },
      { dataKey: 'p95_latency_ms', name: 'P95', value: null, color: '#f59e0b', payload: { bucket: '2026-01-01T05:00:00Z' } },
    ]
    render(<LatencyTooltip active payload={payload} theme={theme} />)
    expect(screen.getByText(/Average: 120\.4 ms/)).toBeInTheDocument()
    expect(screen.queryByText(/P95:/)).toBeNull()
    expect(screen.queryByText(/0\.0 ms/)).toBeNull()
    expect(screen.getByText(/2026/)).toBeInTheDocument()
  })

  it('status donut shows the API total in the center and percentage legend', async () => {
    renderDashboard()
    await screen.findByText('API Gateway')
    const section = screen.getByRole('heading', { name: 'Monitor status distribution' }).closest('section')
    expect(within(section).getByText('2')).toBeInTheDocument()
    expect(within(section).getByText('monitors')).toBeInTheDocument()
    expect(within(section).getAllByText(/50\.0%/)).toHaveLength(2)
  })

  it('status donut renders exact counts, percentages, total and accessible summary from API data', async () => {
    dashboard.mockResolvedValue({ data: makeData({ total_monitors: 6, operational_monitors: 3, down_monitors: 2, paused_monitors: 1 }) })
    renderDashboard()
    await screen.findByText('API Gateway')
    const section = screen.getByRole('heading', { name: 'Monitor status distribution' }).closest('section')
    expect(within(section).getByText('6')).toBeInTheDocument()
    expect(within(section).getByText('monitors')).toBeInTheDocument()
    expect(within(section).getByRole('button', { name: 'Operational: 3 monitors, 50.0%' })).toBeInTheDocument()
    expect(within(section).getByRole('button', { name: 'Down: 2 monitors, 33.3%' })).toBeInTheDocument()
    expect(within(section).getByRole('button', { name: 'Paused: 1 monitor, 16.7%' })).toBeInTheDocument()
    expect(within(section).getAllByText(/50\.0%/)).toHaveLength(1)
    expect(within(section).getAllByText(/33\.3%/)).toHaveLength(1)
    expect(within(section).getAllByText(/16\.7%/)).toHaveLength(1)
    const chart = within(section).getByRole('img', {
      name: 'Monitor status distribution chart. Total 6 monitors. Operational: 3 (50.0%), Down: 2 (33.3%), Paused: 1 (16.7%).',
    })
    expect(chart).toBeInTheDocument()
    // Arc lengths are derived from the same denominators (minus the 1.5 gap).
    const segments = section.querySelectorAll('.pg-donut-segment')
    expect(segments).toHaveLength(3)
    const dash = (cls) => Number(section.querySelector(`.pg-donut-seg-${cls}`).getAttribute('stroke-dasharray').split(' ')[0])
    expect(dash('up')).toBeCloseTo(48.5, 3)
    expect(dash('down')).toBeCloseTo((2 / 6) * 100 - 1.5, 3)
    expect(dash('paused')).toBeCloseTo((1 / 6) * 100 - 1.5, 3)
  })

  it('status donut renders zero-count categories with 0 and 0.0% and highlights on legend hover/focus', async () => {
    dashboard.mockResolvedValue({ data: makeData({ total_monitors: 2, operational_monitors: 2, down_monitors: 0, paused_monitors: 0 }) })
    renderDashboard()
    await screen.findByText('API Gateway')
    const section = screen.getByRole('heading', { name: 'Monitor status distribution' }).closest('section')
    const down = within(section).getByRole('button', { name: 'Down: 0 monitors, 0.0%' })
    expect(within(section).getByRole('button', { name: 'Paused: 0 monitors, 0.0%' })).toBeInTheDocument()
    expect(section.querySelector('.pg-donut-seg-up').getAttribute('stroke-dasharray')).toBe('100 0')
    expect(section.querySelector('.pg-donut-seg-down').getAttribute('stroke-dasharray')).toBe('0 100')
    expect(section.querySelector('.pg-donut-seg-paused').getAttribute('stroke-dasharray')).toBe('0 100')
    expect(section.textContent).not.toMatch(/NaN|Infinity/)

    fireEvent.mouseEnter(down)
    expect(section.querySelector('.pg-donut-seg-down')).toHaveClass('is-active')
    expect(section.querySelector('.pg-donut-seg-up')).toHaveClass('is-dimmed')
    fireEvent.mouseLeave(down)
    expect(section.querySelector('.pg-donut-seg-down')).not.toHaveClass('is-active')
    expect(section.querySelector('.pg-donut-seg-up')).not.toHaveClass('is-dimmed')

    fireEvent.focus(down)
    expect(section.querySelector('.pg-donut-seg-down')).toHaveClass('is-active')
    fireEvent.blur(down)
    expect(section.querySelector('.pg-donut-seg-down')).not.toHaveClass('is-active')
  })

  it('zero monitors shows the empty state, never a zero donut or NaN', async () => {
    dashboard.mockResolvedValue({
      data: makeData({ total_monitors: 0, operational_monitors: 0, down_monitors: 0, paused_monitors: 0, recent_incidents: [], monitors: [], latency_chart: [] }),
    })
    renderDashboard()
    const section = (await screen.findByRole('heading', { name: 'Monitor status distribution' })).closest('section')
    expect(within(section).getByText('No monitors to chart yet')).toBeInTheDocument()
    expect(section.querySelector('.pg-donut-segment')).toBeNull()
    expect(within(section).queryByText(/0\.0%/)).toBeNull()
    expect(section.textContent).not.toMatch(/NaN|Infinity/)
  })

  it('loading state shows the skeleton and does not fabricate zero status counts', () => {
    dashboard.mockImplementation(() => new Promise(() => {}))
    remediationCatalog.mockImplementation(() => new Promise(() => {}))
    renderDashboard()
    expect(screen.getByRole('heading', { name: 'Dashboard' })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Monitor status distribution' })).toBeNull()
    expect(screen.queryByText('No monitors to chart yet')).toBeNull()
    expect(screen.queryByText('0.0%')).toBeNull()
  })

  it('API error shows the error state and never a zero donut', async () => {
    dashboard.mockRejectedValue({ response: { status: 503, data: { error: { code: 'database_unavailable', message: 'Database is unavailable.' } }, headers: {} } })
    renderDashboard()
    expect(await screen.findByText(/Database is unavailable/)).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Monitor status distribution' })).toBeNull()
    expect(screen.queryByText('No monitors to chart yet')).toBeNull()
    expect(screen.queryByText('0.0%')).toBeNull()
  })

  it('status donut stays readable across theme switching and reduced motion', async () => {
    const originalMatchMedia = window.matchMedia
    window.matchMedia = vi.fn().mockImplementation((query) => ({
      matches: query === '(prefers-reduced-motion: reduce)',
      media: query,
      onchange: null,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn(() => false),
    }))
    function ThemeProbe() {
      const { theme, toggleTheme } = useTheme()
      return <button type="button" onClick={toggleTheme}>theme:{theme}</button>
    }
    try {
      dashboard.mockResolvedValue({ data: makeData({ total_monitors: 4, operational_monitors: 2, down_monitors: 1, paused_monitors: 1 }) })
      render(
        <MemoryRouter>
          <ThemeProvider>
            <ThemeProbe />
            <DashboardPage />
          </ThemeProvider>
        </MemoryRouter>,
      )
      await screen.findByText('API Gateway')
      const section = screen.getByRole('heading', { name: 'Monitor status distribution' }).closest('section')
      expect(within(section).getByRole('button', { name: 'Operational: 2 monitors, 50.0%' })).toBeInTheDocument()
      expect(within(section).getByRole('button', { name: 'Down: 1 monitor, 25.0%' })).toBeInTheDocument()
      expect(within(section).getByRole('button', { name: 'Paused: 1 monitor, 25.0%' })).toBeInTheDocument()
      const toggle = screen.getByRole('button', { name: 'theme:dark' })
      fireEvent.click(toggle)
      expect(screen.getByRole('button', { name: 'theme:light' })).toBeInTheDocument()
      expect(within(section).getByRole('button', { name: 'Operational: 2 monitors, 50.0%' })).toBeInTheDocument()
      expect(section.querySelectorAll('.pg-donut-segment')).toHaveLength(3)
      expect(section.textContent).not.toMatch(/NaN|Infinity/)
    } finally {
      window.matchMedia = originalMatchMedia
    }
  })

  it('unknown status counts are shown as Unknown and not charted as zero', async () => {
    dashboard.mockResolvedValue({ data: makeData({ total_monitors: 3, operational_monitors: undefined, down_monitors: 1, paused_monitors: 0 }) })
    renderDashboard()
    expect(await screen.findByText('Unknown')).toBeInTheDocument()
    expect(screen.getByText(/do not reconcile/)).toBeInTheDocument()
  })

  it('no known status counts shows an unavailable notice instead of a zero donut', async () => {
    dashboard.mockResolvedValue({ data: makeData({ total_monitors: 2, operational_monitors: undefined, down_monitors: undefined, paused_monitors: undefined }) })
    renderDashboard()
    expect(await screen.findByText(/Monitor status counts are unavailable/)).toBeInTheDocument()
  })

  it('links point at their real routes and the kill switch exposes no toggle', async () => {
    renderDashboard()
    await screen.findByText('API Gateway')
    const hrefs = screen.getAllByRole('link').map((link) => link.getAttribute('href'))
    for (const href of ['/monitors/new', '/monitors', '/incidents', '/aiops', '/monitors/m1']) {
      expect(hrefs).toContain(href)
    }
    // Kill switch is server-side configuration: display only, no control.
    expect(screen.queryByRole('button', { name: /kill switch/i })).toBeNull()
  })
})
