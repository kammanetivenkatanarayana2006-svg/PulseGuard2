import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'

const listMonitors = vi.fn(); const active = vi.fn(); const correlations = vi.fn()
vi.mock('../api/endpoints', () => ({
  endpoints: {},
  calls: {
    listMonitors: (...a) => listMonitors(...a),
    monitorActiveAnomalies: (...a) => active(...a),
    monitorCorrelations: (...a) => correlations(...a),
  },
}))

import AiopsPage from './AiopsPage'
import { ThemeProvider } from '../theme/ThemeContext'
import { AuthProvider } from '../auth/AuthContext'

function wrap(ui) {
  return render(<MemoryRouter><ThemeProvider><AuthProvider>{ui}</AuthProvider></ThemeProvider></MemoryRouter>)
}

describe('AiopsPage', () => {
  beforeEach(() => vi.clearAllMocks())

  it('genuine empty state when no monitors have anomalies', async () => {
    listMonitors.mockResolvedValue({ data: [{ id: 'm1', name: 'Primary API' }] })
    active.mockResolvedValue({ data: { items: [] } })
    correlations.mockResolvedValue({ data: { items: [] } })
    wrap(<AiopsPage />)
    expect(await screen.findByText(/No active anomalies/i)).toBeInTheDocument()
  })

  it('aggregates severity distribution and affected monitors from real APIs', async () => {
    listMonitors.mockResolvedValue({ data: [{ id: 'm1', name: 'Primary API' }, { id: 'm2', name: 'Quiet API' }] })
    active.mockImplementation(async (id) => ({
      data: { items: id === 'm1' ? [{
        anomaly_id: 'an_1', metric: 'latency_ms', severity: 'HIGH', kind: 'sustained',
        first_seen: new Date().toISOString(), explanation: 'latency jumped',
      }] : [] },
    }))
    correlations.mockResolvedValue({ data: { items: [] } })
    wrap(<AiopsPage />)
    expect(await screen.findByText(/Recent active anomalies/i)).toBeInTheDocument()
    expect(screen.getByText('Primary API')).toBeInTheDocument()
    expect(screen.queryByText('Quiet API')).toBeNull()
    // Metric KPI cards lift; the feature sections share the hover system.
    expect(screen.getByText('Active anomalies').closest('.card')).toHaveClass('card', 'pg-hover-card')
    expect(screen.getByRole('heading', { name: /Severity distribution/i }).closest('section')).toHaveClass('card', 'pg-hover-card')
    expect(screen.getByRole('heading', { name: /Recent active anomalies/i }).closest('section')).toHaveClass('card', 'pg-hover-card')
  })

  it('shows a loading state while monitors are analyzed', () => {
    listMonitors.mockReturnValue(new Promise(() => {}))
    wrap(<AiopsPage />)
    expect(screen.getByText(/Analyzing monitors/i)).toBeInTheDocument()
  })

  it('shows a page error with retry when monitors cannot be loaded', async () => {
    listMonitors.mockRejectedValue({ response: { status: 503, data: { error: { code: 'database_unavailable', message: 'Database is unavailable.' } }, headers: {} } })
    wrap(<AiopsPage />)
    expect(await screen.findByText('Database is unavailable.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Retry/i })).toBeInTheDocument()
  })

  it('all monitors failing is an API failure, not an empty result', async () => {
    listMonitors.mockResolvedValue({ data: [{ id: 'm1', name: 'Primary API' }] })
    active.mockRejectedValue({ response: { status: 503, data: { error: { code: 'database_unavailable', message: 'Database is unavailable.' } }, headers: {} } })
    correlations.mockResolvedValue({ data: { items: [] } })
    wrap(<AiopsPage />)
    expect(await screen.findByText(/AIOps analysis unavailable/i)).toBeInTheDocument()
    expect(screen.getByText(/not an empty result/i)).toBeInTheDocument()
    expect(screen.queryByText(/No active anomalies/i)).toBeNull()
  })

  it('excludes monitors whose intelligence failed instead of showing zero', async () => {
    listMonitors.mockResolvedValue({ data: [{ id: 'm1', name: 'Primary API' }, { id: 'm2', name: 'Broken API' }] })
    active.mockImplementation(async (id) => {
      if (id === 'm2') throw { response: { status: 503, data: { error: { code: 'database_unavailable', message: 'Database is unavailable.' } }, headers: {} } }
      return { data: { items: [] } }
    })
    correlations.mockResolvedValue({ data: { items: [] } })
    wrap(<AiopsPage />)
    expect(await screen.findByText(/could not be computed for 1 monitor/i)).toBeInTheDocument()
    expect(screen.getByText(/excluded from counts rather than shown as zero/i)).toBeInTheDocument()
  })
})
