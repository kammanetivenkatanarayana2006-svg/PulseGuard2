import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'

const baselines = vi.fn(); const correlations = vi.fn(); const anomalies = vi.fn(); const incidentIntel = vi.fn()
vi.mock('../api/endpoints', () => ({
  endpoints: {},
  calls: {
    monitorBaselines: (...a) => baselines(...a),
    monitorCorrelations: (...a) => correlations(...a),
    monitorAnomalies: (...a) => anomalies(...a),
    incidentIntelligence: (...a) => incidentIntel(...a),
  },
}))

import { MonitorAiopsSection, IncidentIntelligenceSection } from './AiopsSections'
import { ThemeProvider } from '../theme/ThemeContext'

function wrap(ui) {
  return render(<MemoryRouter><ThemeProvider>{ui}</ThemeProvider></MemoryRouter>)
}

const anomaly = {
  anomaly_id: 'an_abc123', monitor_id: 'm1', metric: 'latency_ms', category: 'latency_anomaly',
  kind: 'sustained', severity: 'HIGH', status: 'ACTIVE', observed_value: 900, baseline_value: 100,
  deviation: 800, robust_z: 9.1, classic_z: 8.0, first_seen: new Date().toISOString(),
  last_seen: new Date().toISOString(), recovered_at: null, observation_count: 4,
  explanation: 'latency_ms reached 900 (above baseline median 100 by 800); robust z-score 9.1. Evidence quality: high (not a probability).',
  related_anomaly_ids: [],
}

const recoveredAnomaly = {
  ...anomaly, anomaly_id: 'an_rec1', status: 'RECOVERED', severity: 'MEDIUM', metric: 'failure_rate',
  recovered_at: new Date().toISOString(), explanation: 'failure_rate reached 40 against baseline 0.',
  related_anomaly_ids: ['an_abc123'],
}

const apiFailure = {
  response: { status: 503, data: { error: { code: 'database_unavailable', message: 'Database is unavailable.' } }, headers: {} },
}

describe('MonitorAiopsSection', () => {
  const user = userEvent.setup()
  beforeEach(() => {
    vi.clearAllMocks()
    baselines.mockResolvedValue({ data: { baselines: [{ metric: 'latency_ms', median: 100, latest_value: 900, sample_count: 42, status: 'ready' }] } })
    correlations.mockResolvedValue({ data: { items: [] } })
    anomalies.mockResolvedValue({ data: { items: [anomaly], total: 1 } })
  })

  it('renders baseline vs observed and anomaly with severity filter re-query', async () => {
    wrap(<MonitorAiopsSection monitorId="m1" />)
    expect((await screen.findAllByText(/900/)).length).toBeGreaterThan(0)
    expect(await screen.findByText(/first seen/)).toBeInTheDocument()
    expect(screen.getAllByText('HIGH').length).toBeGreaterThan(0)
    expect(screen.getByText(/No potential correlations/i)).toBeInTheDocument()

    await user.selectOptions(screen.getByLabelText(/Filter anomalies by severity/i), 'CRITICAL')
    await waitFor(() => expect(anomalies).toHaveBeenCalledWith('m1', expect.objectContaining({ severity: 'CRITICAL' }), expect.objectContaining({ signal: expect.anything() })))
  })

  it('genuine empty state when no anomalies', async () => {
    anomalies.mockResolvedValue({ data: { items: [], total: 0 } })
    wrap(<MonitorAiopsSection monitorId="m1" />)
    expect(await screen.findByText(/No anomalies detected/i)).toBeInTheDocument()
    expect(screen.getByText(/nothing is fabricated/i)).toBeInTheDocument()
  })

  it('reports insufficient history instead of claiming normal behaviour', async () => {
    baselines.mockResolvedValue({ data: { baselines: [{
      metric: 'latency_ms', median: null, latest_value: null, sample_count: 3,
      status: 'insufficient_data', explanation: 'only 3 usable samples; at least 10 required before a baseline can be trusted',
    }] } })
    anomalies.mockResolvedValue({ data: { items: [], total: 0 } })
    wrap(<MonitorAiopsSection monitorId="m1" />)
    expect(await screen.findByText(/Not enough history to detect anomalies/i)).toBeInTheDocument()
    expect(screen.getByText(/at least 10 required before a baseline can be trusted/i)).toBeInTheDocument()
    expect(screen.queryByText(/No anomalies detected/i)).toBeNull()
  })

  it('shows loading states while intelligence requests are pending', () => {
    baselines.mockReturnValue(new Promise(() => {}))
    correlations.mockReturnValue(new Promise(() => {}))
    anomalies.mockReturnValue(new Promise(() => {}))
    wrap(<MonitorAiopsSection monitorId="m1" />)
    expect(screen.getByText(/Loading baselines/i)).toBeInTheDocument()
    expect(screen.getByText(/Detecting anomalies/i)).toBeInTheDocument()
    expect(screen.getByText(/Checking correlations/i)).toBeInTheDocument()
  })

  it('surfaces API failures instead of an empty anomaly result and retries all sections', async () => {
    const user = userEvent.setup()
    baselines.mockRejectedValue(apiFailure)
    correlations.mockRejectedValue(apiFailure)
    anomalies.mockRejectedValue(apiFailure)
    wrap(<MonitorAiopsSection monitorId="m1" />)
    expect(await screen.findByText('Database is unavailable.')).toBeInTheDocument()
    expect(screen.getByText(/Anomalies unavailable/i)).toBeInTheDocument()
    expect(screen.queryByText(/No anomalies detected/i)).toBeNull()

    baselines.mockResolvedValue({ data: { baselines: [] } })
    correlations.mockResolvedValue({ data: { items: [] } })
    anomalies.mockResolvedValue({ data: { items: [], total: 0 } })
    await user.click(screen.getByRole('button', { name: /Retry/i }))
    await waitFor(() => expect(baselines).toHaveBeenCalledTimes(2))
    expect(anomalies).toHaveBeenCalledTimes(2)
  })

  it('renders recovered anomalies, related ids, and truncation notes from the API', async () => {
    anomalies.mockResolvedValue({ data: { items: [recoveredAnomaly], total: 140 } })
    correlations.mockResolvedValue({ data: { items: [], note: 'Potential correlations only — not confirmed root causes.' } })
    wrap(<MonitorAiopsSection monitorId="m1" />)
    expect(await screen.findByText('RECOVERED')).toBeInTheDocument()
    expect(screen.getByText(/failure_rate reached 40/)).toBeInTheDocument()
    expect(screen.getByText(/related:/i)).toBeInTheDocument()
    expect(screen.getByText(/Showing 1 of 140 anomalies/i)).toBeInTheDocument()
    expect(screen.getByText(/not confirmed root causes/i)).toBeInTheDocument()
  })
})

describe('IncidentIntelligenceSection', () => {
  beforeEach(() => vi.clearAllMocks())

  it('renders related anomalies and timeline', async () => {
    incidentIntel.mockResolvedValue({ data: {
      related_anomaly_count: 1, highest_severity: 'HIGH', related_anomalies: [anomaly],
      correlations: [], recovery_evidence: [], timeline: [{ at: anomaly.first_seen, event: 'latency_anomaly detected' }],
      explanation: 'Statistical anomaly context computed independently.',
    } })
    wrap(<IncidentIntelligenceSection incidentId="i1" />)
    expect(await screen.findByText(/1 related anomaly/i)).toBeInTheDocument()
    expect(screen.getByText(/Detection timeline/i)).toBeInTheDocument()
  })

  it('empty state when no related anomalies', async () => {
    incidentIntel.mockResolvedValue({ data: { related_anomaly_count: 0, related_anomalies: [], correlations: [], timeline: [], explanation: '' } })
    wrap(<IncidentIntelligenceSection incidentId="i1" />)
    expect(await screen.findByText(/No related anomalies/i)).toBeInTheDocument()
  })
})
