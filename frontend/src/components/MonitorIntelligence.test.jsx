import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'

const daily = vi.fn(); const sla = vi.fn(); const prediction = vi.fn()
const secHist = vi.fn(); const agentLatest = vi.fn(); const agentMetrics = vi.fn()
vi.mock('../api/endpoints', () => ({
  endpoints: {},
  calls: {
    monitorDailyAnalytics: (...a) => daily(...a),
    monitorSla: (...a) => sla(...a),
    monitorPrediction: (...a) => prediction(...a),
    monitorSecurityHistory: (...a) => secHist(...a),
    monitorAgentLatest: (...a) => agentLatest(...a),
    monitorAgentMetrics: (...a) => agentMetrics(...a),
    updateMonitor: vi.fn(),
  },
}))

import { DailyAnalyticsSection, PredictionSection, SecurityHistorySection, SlaSection, AgentSection } from './MonitorIntelligence'
import { ThemeProvider } from '../theme/ThemeContext'

function wrap(ui) {
  return render(<MemoryRouter><ThemeProvider>{ui}</ThemeProvider></MemoryRouter>)
}

describe('MonitorIntelligence sections', () => {
  beforeEach(() => vi.clearAllMocks())

  it('daily analytics shows explicit missing-data empty state, never fake uptime', async () => {
    daily.mockResolvedValue({ data: { monitor_id: 'm1', days: 30, days_with_data: 0, days_total: 30, items: [], overall_uptime_percentage: null, total_checks: null, failed_checks: null, downtime_seconds_total: null, downtime_is_estimated: false, data_completeness_ratio: 0 } })
    wrap(<DailyAnalyticsSection monitorId="m1" />)
    expect(await screen.findByText(/No daily aggregates yet/i)).toBeInTheDocument()
    expect(daily).toHaveBeenCalledWith('m1', { days: 30 }, expect.objectContaining({ signal: expect.anything() }))
  })

  it('SLA insufficient data state is honest', async () => {
    sla.mockResolvedValue({ data: { status: 'insufficient_data' } })
    wrap(<SlaSection monitorId="m1" />)
    expect(await screen.findByText(/Insufficient data for SLA/i)).toBeInTheDocument()
  })

  it('prediction insufficient data requires 10 samples', async () => {
    prediction.mockResolvedValue({ data: { data_sufficiency: 'insufficient_data', sample_count: 3, required_samples: 10, status: 'insufficient_data' } })
    wrap(<PredictionSection monitorId="m1" />)
    expect(await screen.findByText(/Only 3 usable/i)).toBeInTheDocument()
  })

  it('prediction renders trend and ETA-unavailable reasoning', async () => {
    prediction.mockResolvedValue({ data: {
      data_sufficiency: 'sufficient', sample_count: 42, required_samples: 10, trend_direction: 'decreasing', status: 'normal',
      current_value: 120, mean: 200, standard_deviation: 40, z_score: -1.2, velocity_per_minute: -2,
      threshold: 1000, threshold_unit: 'ms', threshold_source: 'documented default', eta_status: 'unavailable',
      eta_reason: 'negative velocity: metric is moving away from the threshold', estimated_minutes_to_threshold: null,
      confidence: 0.65, explanation: ['moving away'], disclaimer: 'Predictive monitoring estimate only',
    } })
    wrap(<PredictionSection monitorId="m1" />)
    expect(await screen.findByText(/decreasing/i)).toBeInTheDocument()
    expect(await screen.findByText(/Estimate unavailable/i)).toBeInTheDocument()
    expect(screen.getByText(/heuristic.*not a probability/i)).toBeInTheDocument()
  })

  it('prediction shows a loading state and queries the selected metric', async () => {
    const user = userEvent.setup()
    prediction.mockReturnValue(new Promise(() => {}))
    wrap(<PredictionSection monitorId="m1" />)
    expect(screen.getByText(/Analyzing metric/i)).toBeInTheDocument()
    expect(prediction).toHaveBeenCalledWith('m1', { metric: 'latency_ms' }, expect.objectContaining({ signal: expect.anything() }))
    await user.click(screen.getByRole('button', { name: 'CPU (agent)' }))
    await waitFor(() => expect(prediction).toHaveBeenCalledWith('m1', { metric: 'cpu_percent' }, expect.objectContaining({ signal: expect.anything() })))
  })

  it('prediction API failure shows the error with retry', async () => {
    prediction.mockRejectedValue({ response: { status: 503, data: { error: { code: 'database_unavailable', message: 'Database is unavailable.' } }, headers: {} } })
    wrap(<PredictionSection monitorId="m1" />)
    expect(await screen.findByText('Database is unavailable.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Retry/i })).toBeInTheDocument()
  })

  it('security history distinguishes present / not present / not captured', async () => {
    secHist.mockResolvedValue({ data: { total: 1, ordering: 'checked_at descending (newest first)', items: [{
      checked_at: new Date().toISOString(), certificate_status: 'captured', ssl_days_remaining: 44,
      certificate_expiry: new Date(Date.now() + 44 * 86400000).toISOString(), security_grade: 'A',
      hsts_status: 'present', csp_status: 'not_present', x_frame_options_status: 'not_captured', audit_status: 'captured',
    }] } })
    wrap(<SecurityHistorySection monitorId="m1" />)
    expect((await screen.findAllByText('Present')).length).toBeGreaterThan(0)
    expect(screen.getByText('Not present')).toBeInTheDocument()
    expect(screen.getByText('Not captured')).toBeInTheDocument()
    expect(screen.getByText(/44d left/)).toBeInTheDocument()
  })

  it('agent section shows not-configured empty state without fabricated telemetry', async () => {
    agentLatest.mockResolvedValue({ data: { agent_configured: false, agent_revoked: false, status: 'not_configured', latest: null } })
    agentMetrics.mockResolvedValue({ data: { items: [] } })
    wrap(<AgentSection monitorId="m1" />)
    expect(await screen.findByText(/No agent configured/i)).toBeInTheDocument()
  })

  it('daily analytics error state offers retry', async () => {
    daily.mockRejectedValue({ response: { status: 503, data: { error: { code: 'database_unavailable', message: 'Database is unavailable.' } }, headers: {} } })
    wrap(<DailyAnalyticsSection monitorId="m1" />)
    await waitFor(() => expect(screen.getByRole('button', { name: /Retry/i })).toBeInTheDocument())
  })

  describe('AUD-008 security history newest window', () => {
    const user = userEvent.setup()
    const api503 = { response: { status: 503, data: { error: { code: 'database_unavailable', message: 'Database is unavailable.' } }, headers: {} } }
    // Newest-first (backend sort=desc) fixture: 12 items, ssl days are
    // unique markers (44 = newest … 33 = 12th). checked_at descends.
    const baseMs = Date.parse('2026-12-24T12:00:00Z')
    const makeItem = (i, over = {}) => ({
      checked_at: new Date(baseMs - i * 60000).toISOString(),
      certificate_status: 'captured', ssl_days_remaining: 44 - i,
      certificate_expiry: null, security_grade: 'A',
      hsts_status: 'present', csp_status: 'present', x_frame_options_status: 'present',
      audit_status: 'captured', ...over,
    })
    const page = (items, total = 605) => ({ data: { total, ordering: 'checked_at descending (newest first)', items } })
    const dataRows = () => screen.getAllByRole('row').slice(1)

    it('requests sort=desc bounded window and displays the newest 10 newest-first', async () => {
      const items = Array.from({ length: 12 }, (_, i) => makeItem(i))
      secHist.mockResolvedValue(page(items))
      wrap(<SecurityHistorySection monitorId="m1" />)
      expect(await screen.findByText(/44d left/)).toBeInTheDocument()
      expect(secHist).toHaveBeenCalledWith('m1', { limit: 500, sort: 'desc' }, expect.objectContaining({ signal: expect.anything() }))
      const rows = dataRows()
      expect(rows).toHaveLength(10)
      // Newest first: 44d, 43d, 42d … 35d; 34d/33d (outside top-10) absent.
      expect(rows[0]).toHaveTextContent('44d left')
      expect(rows[1]).toHaveTextContent('43d left')
      expect(rows[9]).toHaveTextContent('35d left')
      expect(screen.queryByText(/34d left/)).toBeNull()
      expect(screen.queryByText(/33d left/)).toBeNull()
      expect(screen.getByText(/Showing the 10 most recent of 605 captured checks/)).toBeInTheDocument()
      expect(screen.getByText(/checked_at descending \(newest first\)/)).toBeInTheDocument()
    })

    it('equal timestamps render stably in backend order without key collisions', async () => {
      const same = '2026-12-24T12:00:00.000Z'
      secHist.mockResolvedValue(page([
        makeItem(0, { checked_at: same, security_grade: 'A', ssl_days_remaining: 44 }),
        makeItem(1, { checked_at: same, security_grade: 'B', ssl_days_remaining: 43 }),
      ], 2))
      wrap(<SecurityHistorySection monitorId="m1" />)
      expect(await screen.findByText('44d left')).toBeInTheDocument()
      const rows = dataRows()
      expect(rows).toHaveLength(2)
      expect(rows[0]).toHaveTextContent('44d left')
      expect(rows[1]).toHaveTextContent('43d left')
    })

    it('refresh shows a newly created event first and does not duplicate rows', async () => {
      const first = Array.from({ length: 12 }, (_, i) => makeItem(i))
      const newer = makeItem(-1, { checked_at: new Date(baseMs + 60000).toISOString(), ssl_days_remaining: 45 })
      secHist.mockResolvedValueOnce(page(first)).mockResolvedValueOnce(page([newer, ...first], 606))
      wrap(<SecurityHistorySection monitorId="m1" />)
      expect(await screen.findByText('44d left')).toBeInTheDocument()
      await user.click(screen.getByRole('button', { name: 'Refresh' }))
      expect(await screen.findByText('45d left')).toBeInTheDocument()
      const rows = dataRows()
      expect(rows).toHaveLength(10)
      expect(rows[0]).toHaveTextContent('45d left')
      expect(rows[1]).toHaveTextContent('44d left')
      expect(screen.getAllByText('45d left')).toHaveLength(1)
      expect(screen.getByText(/of 606 captured checks/)).toBeInTheDocument()
    })

    it('failed refresh keeps the loaded history visible with a warning, never an empty state', async () => {
      secHist.mockResolvedValueOnce(page([makeItem(0), makeItem(1)], 2)).mockRejectedValueOnce(api503)
      wrap(<SecurityHistorySection monitorId="m1" />)
      expect(await screen.findByText('44d left')).toBeInTheDocument()
      await user.click(screen.getByRole('button', { name: 'Refresh' }))
      expect(await screen.findByText(/Could not refresh audit history: Database is unavailable/)).toBeInTheDocument()
      expect(screen.getByText('44d left')).toBeInTheDocument()
      expect(screen.queryByText(/No audit history in range/)).toBeNull()
    })

    it('initial API failure shows the error state with retry, not empty history', async () => {
      secHist.mockRejectedValue(api503)
      wrap(<SecurityHistorySection monitorId="m1" />)
      expect(await screen.findByText('Database is unavailable.')).toBeInTheDocument()
      expect(screen.getByRole('button', { name: /Retry/i })).toBeInTheDocument()
      expect(screen.queryByText(/No audit history in range/)).toBeNull()
    })

    it('empty history remains an honest empty state', async () => {
      secHist.mockResolvedValue(page([], 0))
      wrap(<SecurityHistorySection monitorId="m1" />)
      expect(await screen.findByText(/No audit history in range/)).toBeInTheDocument()
    })

    it('a stale load for a previous monitor cannot overwrite the newer selection', async () => {
      let resolveM1
      const m2Items = [makeItem(0, { ssl_days_remaining: 77 })]
      secHist.mockImplementation((id) => (id === 'm2'
        ? Promise.resolve(page(m2Items, 1))
        : new Promise((res) => { resolveM1 = res })))
      const view = wrap(<SecurityHistorySection monitorId="m1" />)
      view.rerender(
        <MemoryRouter><ThemeProvider><SecurityHistorySection monitorId="m2" /></ThemeProvider></MemoryRouter>,
      )
      expect(await screen.findByText('77d left')).toBeInTheDocument()
      await act(async () => { resolveM1(page([makeItem(0)], 1)) })
      await waitFor(() => expect(screen.getByText('77d left')).toBeInTheDocument())
      expect(screen.queryByText('44d left')).toBeNull()
    })
  })
})
