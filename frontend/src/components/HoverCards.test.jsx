import fs from 'node:fs'
import path from 'node:path'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'

const daily = vi.fn()
const sla = vi.fn()
const prediction = vi.fn()
const secHist = vi.fn()
const agentLatest = vi.fn()
const agentMetrics = vi.fn()
const baselines = vi.fn()
const correlations = vi.fn()
const anomalies = vi.fn()
const incidentIntel = vi.fn()

vi.mock('../api/endpoints', () => ({
  endpoints: {},
  calls: {
    monitorDailyAnalytics: (...a) => daily(...a),
    monitorSla: (...a) => sla(...a),
    monitorPrediction: (...a) => prediction(...a),
    monitorSecurityHistory: (...a) => secHist(...a),
    monitorAgentLatest: (...a) => agentLatest(...a),
    monitorAgentMetrics: (...a) => agentMetrics(...a),
    monitorBaselines: (...a) => baselines(...a),
    monitorCorrelations: (...a) => correlations(...a),
    monitorAnomalies: (...a) => anomalies(...a),
    incidentIntelligence: (...a) => incidentIntel(...a),
    updateMonitor: vi.fn(),
  },
}))

import MetricCard from './MetricCard'
import { Dialog, Dropdown } from './ui'
import {
  AgentSection,
  DailyAnalyticsSection,
  PredictionSection,
  SecurityHistorySection,
  SlaSection,
} from './MonitorIntelligence'
import { IncidentIntelligenceSection, MonitorAiopsSection } from './AiopsSections'
import { ThemeProvider } from '../theme/ThemeContext'

globalThis.ResizeObserver ??= class { observe() {} unobserve() {} disconnect() {} }

const css = fs.readFileSync(path.resolve(globalThis.process.cwd(), 'src/index.css'), 'utf8')
const hoverStart = css.indexOf('Shared authenticated feature-card hover system')
const reducedStart = css.indexOf('@media (prefers-reduced-motion: reduce)')
const hoverCss = css.slice(hoverStart, reducedStart)
const reducedCss = css.slice(reducedStart)

function wrap(ui) {
  return render(<MemoryRouter><ThemeProvider>{ui}</ThemeProvider></MemoryRouter>)
}

describe('shared card hover CSS contract', () => {
  it('defines light and dark hover tokens using existing theme variables', () => {
    expect(hoverStart).toBeGreaterThan(-1)
    expect(hoverCss).toContain('--pg-card-hover-border: rgba(8, 145, 178, 0.36);')
    expect(hoverCss).toContain('--pg-card-hover-shadow:')
    expect(hoverCss).toContain('--pg-tile-hover-border: rgba(8, 145, 178, 0.28);')
    expect(hoverCss).toMatch(/\.dark\s*\{[^}]*--pg-card-hover-border: rgba\(34, 211, 238, 0\.36\);/s)
    expect(hoverCss).toMatch(/\.dark\s*\{[^}]*--pg-card-hover-shadow:/s)
    expect(hoverCss).toContain('var(--pg-card-hover-border)')
    expect(hoverCss).toContain('var(--pg-card-hover-shadow)')
    expect(hoverCss).toContain('var(--pg-tile-hover-border)')
    expect(hoverCss).toContain('var(--pg-tile-hover-shadow)')
  })

  it('lifts standard cards and tiles only under fine-pointer hover, with flat variant and active reset', () => {
    expect(hoverCss).toMatch(/\.pg-hover-card,\s*\.pg-hover-tile\s*\{[^}]*transform 240ms cubic-bezier\(0\.22, 0\.61, 0\.36, 1\)/s)
    expect(hoverCss).toContain('border-color 240ms ease')
    expect(hoverCss).toContain('box-shadow 240ms ease')
    expect(hoverCss).toContain('.pg-hover-tile { transition-duration: 200ms; }')
    expect(hoverCss).toContain('@media (hover: hover) and (pointer: fine)')
    expect(hoverCss).toMatch(/\.pg-hover-card:hover\s*\{\s*transform: translateY\(-2px\);/)
    expect(hoverCss).toMatch(/\.pg-hover-card--flat:hover\s*\{\s*transform: none;\s*\}/)
    expect(hoverCss).toMatch(/\.pg-hover-tile:hover\s*\{[^}]*transform: translateY\(-1px\);/s)
    expect(hoverCss).toContain('.pg-hover-card:active { transform: translateY(0); }')
    expect(hoverCss).toContain('.pg-hover-card--flat:active { transform: none; }')
    expect(hoverCss).toContain('.pg-hover-tile:active { transform: translateY(0); }')
    // No global application to .card or existing bespoke/auth/donut cards.
    expect(hoverCss).not.toContain('.card:hover')
    expect(hoverCss).not.toContain('.pg-auth-card')
    expect(hoverCss).not.toContain('.pg-status-card')
  })

  it('keeps keyboard focus-visible styling visible on cards and tiles', () => {
    expect(hoverCss).toMatch(/\.pg-hover-card:focus-visible\s*\{[^}]*outline: none;[^}]*box-shadow: 0 0 0 2px var\(--pg-bg\), 0 0 0 4px var\(--pg-focus\)/s)
    expect(hoverCss).toMatch(/\.pg-hover-tile:focus-visible\s*\{[^}]*outline: none;[^}]*box-shadow: 0 0 0 2px var\(--pg-bg\), 0 0 0 4px var\(--pg-focus\)/s)
  })

  it('removes hover transforms/transitions under prefers-reduced-motion while keeping focus styles', () => {
    expect(reducedCss).toMatch(/\.pg-hover-card,\s*\.pg-hover-card--flat,\s*\.pg-hover-tile \{ transition: none !important; \}/)
    expect(reducedCss).toMatch(/\.pg-hover-card:hover,\s*\.pg-hover-card:active,\s*\.pg-hover-card--flat:hover,\s*\.pg-hover-tile:hover,\s*\.pg-hover-tile:active \{ transform: none !important; \}/)
    // Focus-visible rules live outside the reduced-motion block and remain intact.
    expect(hoverCss).toContain('.pg-hover-card:focus-visible')
  })
})

describe('shared hover classes on rendered components', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    daily.mockResolvedValue({ data: { days_with_data: 0, days_total: 30, items: [] } })
    sla.mockResolvedValue({ data: { status: 'insufficient_data' } })
    prediction.mockResolvedValue({ data: { data_sufficiency: 'insufficient_data', sample_count: 0, required_samples: 10, status: 'insufficient_data' } })
    secHist.mockResolvedValue({ data: { items: [], total: 0, ordering: 'checked_at descending (newest first)' } })
    agentLatest.mockResolvedValue({
      data: {
        agent_configured: true, status: 'ok', sample_age_seconds: 2,
        latest: { cpu_percent: 12.5, ram_percent: 40.2, disk_percent: 55.1, net_connections: 7 },
      },
    })
    agentMetrics.mockResolvedValue({ data: { items: [] } })
    baselines.mockResolvedValue({ data: { baselines: [{ metric: 'latency_ms', median: 100, latest_value: 120, sample_count: 42, status: 'ready' }] } })
    correlations.mockResolvedValue({ data: { items: [{ correlation_id: 'c1', explanation: 'Shared window', score: 0.5, metrics: ['latency_ms'], window_minutes: 15, evidence: [] }] } })
    anomalies.mockResolvedValue({ data: { items: [{ anomaly_id: 'a1', metric: 'latency_ms', kind: 'sustained', severity: 'HIGH', status: 'ACTIVE', first_seen: new Date().toISOString(), explanation: 'spike', observed_value: 120, baseline_value: 100, deviation: 20, robust_z: 3, observation_count: 5 }], total: 1 } })
    incidentIntel.mockResolvedValue({ data: { related_anomaly_count: 0 } })
  })

  it('MetricCard uses the standard lift class and keeps its content', () => {
    render(<MetricCard label="Uptime" value="99.9%" hint="Selected window" />)
    const card = screen.getByText('Uptime').closest('.card')
    expect(card).toHaveClass('card', 'pg-hover-card')
    expect(card).not.toHaveClass('pg-hover-card--flat')
    expect(screen.getByText('99.9%')).toBeInTheDocument()
    expect(screen.getByText('Selected window')).toBeInTheDocument()
  })

  it('dialogs and dropdown menus are excluded from the hover-card system', async () => {
    const user = userEvent.setup()
    const { unmount } = render(
      <MemoryRouter>
        <Dialog open title="Hover exclusion dialog"><p>Dialog body</p></Dialog>
      </MemoryRouter>,
    )
    const panel = screen.getByRole('dialog')
    expect(panel).toHaveClass('card', 'pg-dialog-panel')
    expect(panel).not.toHaveClass('pg-hover-card')
    expect(panel).not.toHaveClass('pg-hover-tile')
    unmount()

    render(
      <MemoryRouter>
        <Dropdown trigger={<span>Account</span>}><button type="button" role="menuitem">Menu item</button></Dropdown>
      </MemoryRouter>,
    )
    await user.click(screen.getByRole('button', { name: /Account/i }))
    const menu = screen.getByRole('menu')
    expect(menu).toHaveClass('card-elevated')
    expect(menu).not.toHaveClass('pg-hover-card')
  })

  it('MonitorIntelligence sections apply lift vs flat vs tile classes as designed', async () => {
    const dailyView = wrap(<DailyAnalyticsSection monitorId="m1" />)
    expect(await screen.findByRole('heading', { name: /Daily uptime history/i })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: /Daily uptime history/i }).closest('section')).toHaveClass('card', 'pg-hover-card', 'pg-hover-card--flat')
    dailyView.unmount()

    const slaView = wrap(<SlaSection monitorId="m1" />)
    expect(await screen.findByRole('heading', { name: /SLA & SRE/i })).toBeInTheDocument()
    const slaSection = screen.getByRole('heading', { name: /SLA & SRE/i }).closest('section')
    expect(slaSection).toHaveClass('pg-hover-card')
    expect(slaSection).not.toHaveClass('pg-hover-card--flat')
    slaView.unmount()

    const agentView = wrap(<AgentSection monitorId="m1" agentConfigured onAgentKeyChanged={() => {}} />)
    expect(await screen.findByText('CPU')).toBeInTheDocument()
    const agentSection = screen.getByRole('heading', { name: /Agent telemetry/i }).closest('section')
    expect(agentSection).toHaveClass('card', 'pg-hover-card', 'pg-hover-card--flat')
    expect(agentSection.querySelectorAll('.pg-hover-tile').length).toBe(4)
    agentView.unmount()

    const predictionView = wrap(<PredictionSection monitorId="m1" />)
    expect(await screen.findByRole('heading', { name: /Predictive insights/i })).toBeInTheDocument()
    const predictionSection = screen.getByRole('heading', { name: /Predictive insights/i }).closest('section')
    expect(predictionSection).toHaveClass('pg-hover-card')
    expect(predictionSection).not.toHaveClass('pg-hover-card--flat')
    predictionView.unmount()

    wrap(<SecurityHistorySection monitorId="m1" />)
    expect(await screen.findByRole('heading', { name: /Security audit history/i })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: /Security audit history/i }).closest('section')).toHaveClass('card', 'pg-hover-card', 'pg-hover-card--flat')
  })

  it('AIOps and incident intelligence sections use flat/lift classes and nested result tiles', async () => {
    const aiopsView = wrap(<MonitorAiopsSection monitorId="m1" />)
    expect(await screen.findByText(/first seen/)).toBeInTheDocument()
    const aiopsSection = screen.getByRole('heading', { name: /AIOps intelligence/i }).closest('section')
    expect(aiopsSection).toHaveClass('card', 'pg-hover-card', 'pg-hover-card--flat')
    expect(aiopsSection.querySelectorAll('.pg-hover-tile').length).toBeGreaterThanOrEqual(2)
    aiopsView.unmount()

    wrap(<IncidentIntelligenceSection incidentId="i1" />)
    expect(await screen.findByRole('heading', { name: /Incident intelligence/i })).toBeInTheDocument()
    const intelSection = screen.getByRole('heading', { name: /Incident intelligence/i }).closest('section')
    expect(intelSection).toHaveClass('pg-hover-card')
    expect(intelSection).not.toHaveClass('pg-hover-card--flat')
  })
})
