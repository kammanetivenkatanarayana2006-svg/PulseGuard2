import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { ThemeProvider } from '../theme/ThemeContext'

const agentLatest = vi.fn()
const agentMetrics = vi.fn()
const createAgentKey = vi.fn()
const revokeAgentKey = vi.fn()
vi.mock('../api/endpoints', () => ({
  endpoints: {},
  calls: {
    monitorAgentLatest: (...a) => agentLatest(...a),
    monitorAgentMetrics: (...a) => agentMetrics(...a),
    createAgentKey: (...a) => createAgentKey(...a),
    revokeAgentKey: (...a) => revokeAgentKey(...a),
  },
}))

import { AgentSection } from './MonitorIntelligence'

// jsdom has no ResizeObserver for Recharts ResponsiveContainer.
globalThis.ResizeObserver ??= class { observe() {} unobserve() {} disconnect() {} }

const KEY = 'pgagent_test_plaintext_key_123'

function renderSection(props = {}) {
  return render(
    <ThemeProvider>
      <AgentSection monitorId="m1" {...props} />
    </ThemeProvider>,
  )
}

describe('AgentSection key management', () => {
  const user = userEvent.setup()
  let writeText
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    agentLatest.mockResolvedValue({ data: { agent_configured: false, status: 'not_configured', latest: null } })
    agentMetrics.mockResolvedValue({ data: { items: [] } })
    writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
  })

  it('not configured: shows the state and only the Create action', async () => {
    renderSection({ agentConfigured: false })
    expect(await screen.findByText('No agent key configured')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Create agent key' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Rotate agent key' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Revoke agent key' })).toBeNull()
  })

  it('creates a key and reveals it exactly once with the warning', async () => {
    const onAgentKeyChanged = vi.fn()
    createAgentKey.mockResolvedValue({ data: { monitor_id: 'm1', agent_key: KEY, key_created_at: '2026-01-01T00:00:00Z' } })
    renderSection({ agentConfigured: false, onAgentKeyChanged })
    await user.click(await screen.findByRole('button', { name: 'Create agent key' }))
    const dialog = await screen.findByRole('dialog', { name: 'Agent key created' })
    expect(dialog).toHaveTextContent(KEY)
    expect(screen.getByText(/shown only once/i)).toBeInTheDocument()
    expect(createAgentKey).toHaveBeenCalledWith('m1')
    expect(onAgentKeyChanged).toHaveBeenCalled()
  })

  it('copies the key to the clipboard with success feedback', async () => {
    createAgentKey.mockResolvedValue({ data: { monitor_id: 'm1', agent_key: KEY, key_created_at: '2026-01-01T00:00:00Z' } })
    renderSection({ agentConfigured: false })
    await user.click(await screen.findByRole('button', { name: 'Create agent key' }))
    await user.click(await screen.findByRole('button', { name: 'Copy key' }))
    expect(writeText).toHaveBeenCalledWith(KEY)
    expect(await screen.findByText('Copied to clipboard.')).toBeInTheDocument()
  })

  it('closing the reveal clears the plaintext key from the DOM', async () => {
    createAgentKey.mockResolvedValue({ data: { monitor_id: 'm1', agent_key: KEY, key_created_at: '2026-01-01T00:00:00Z' } })
    renderSection({ agentConfigured: false })
    await user.click(await screen.findByRole('button', { name: 'Create agent key' }))
    expect(await screen.findByText(KEY)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Done' }))
    await waitFor(() => expect(screen.queryByText(KEY)).toBeNull())
    expect(screen.queryByRole('dialog', { name: 'Agent key created' })).toBeNull()
  })

  it('rotation requires confirmation before replacing the key', async () => {
    const onAgentKeyChanged = vi.fn()
    createAgentKey.mockResolvedValue({ data: { monitor_id: 'm1', agent_key: 'pgagent_rotated', key_created_at: '2026-01-01T00:00:00Z' } })
    renderSection({ agentConfigured: true, onAgentKeyChanged })
    await user.click(await screen.findByRole('button', { name: 'Rotate agent key' }))
    expect(createAgentKey).not.toHaveBeenCalled()
    const confirm = await screen.findByRole('alertdialog')
    expect(confirm).toHaveTextContent('Rotate agent key?')
    await user.click(screen.getByRole('button', { name: 'Rotate key' }))
    await waitFor(() => expect(createAgentKey).toHaveBeenCalledWith('m1'))
    expect(await screen.findByRole('dialog', { name: 'Agent key created' })).toHaveTextContent('pgagent_rotated')
  })

  it('revocation requires confirmation and refreshes configuration state', async () => {
    const onAgentKeyChanged = vi.fn()
    revokeAgentKey.mockResolvedValue({ status: 204, data: '' })
    renderSection({ agentConfigured: true, onAgentKeyChanged })
    await user.click(await screen.findByRole('button', { name: 'Revoke agent key' }))
    expect(revokeAgentKey).not.toHaveBeenCalled()
    const confirm = await screen.findByRole('alertdialog')
    expect(confirm).toHaveTextContent('Revoke agent key?')
    await user.click(screen.getByRole('button', { name: 'Revoke key' }))
    await waitFor(() => expect(revokeAgentKey).toHaveBeenCalledWith('m1'))
    expect(onAgentKeyChanged).toHaveBeenCalled()
    expect(await screen.findByText('No agent key configured')).toBeInTheDocument()
  })

  it('a failed request shows the classified error and never exposes a key', async () => {
    createAgentKey.mockRejectedValue({ response: { status: 503, data: { error: { code: 'database_unavailable', message: 'Database is unavailable.' } }, headers: {} } })
    renderSection({ agentConfigured: false })
    await user.click(await screen.findByRole('button', { name: 'Create agent key' }))
    expect(await screen.findByText(/Database is unavailable/)).toBeInTheDocument()
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(document.body.textContent).not.toContain('pgagent_')
  })

  it('disables the action while a request is in flight (no duplicates)', async () => {
    let resolveCreate
    createAgentKey.mockImplementation(() => new Promise((resolve) => { resolveCreate = resolve }))
    renderSection({ agentConfigured: false })
    const button = await screen.findByRole('button', { name: 'Create agent key' })
    await user.click(button)
    await waitFor(() => expect(button).toBeDisabled())
    await user.click(button)
    expect(createAgentKey).toHaveBeenCalledTimes(1)
    resolveCreate({ data: { monitor_id: 'm1', agent_key: KEY, key_created_at: '2026-01-01T00:00:00Z' } })
    await screen.findByRole('dialog', { name: 'Agent key created' })
  })

  it('follows the authoritative agent_configured prop when it refreshes', async () => {
    const view = renderSection({ agentConfigured: false })
    expect(await screen.findByText('No agent key configured')).toBeInTheDocument()
    view.rerender(
      <ThemeProvider>
        <AgentSection monitorId="m1" agentConfigured onAgentKeyChanged={() => {}} />
      </ThemeProvider>,
    )
    expect(await screen.findByText('Agent key configured')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Rotate agent key' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Create agent key' })).toBeNull()
  })

  it('keeps the existing telemetry display intact', async () => {
    agentLatest.mockResolvedValue({
      data: {
        agent_configured: true, status: 'ok', sample_age_seconds: 10,
        latest: { recorded_at: '2026-01-01T00:00:00Z', cpu_percent: 12.3, ram_percent: 40, disk_percent: 55, net_connections: 3 },
      },
    })
    agentMetrics.mockResolvedValue({ data: { items: [{ recorded_at: '2026-01-01T00:00:00Z', cpu_percent: 12.3, ram_percent: 40, disk_percent: 55 }] } })
    renderSection({ agentConfigured: true })
    expect(await screen.findByText('Receiving telemetry')).toBeInTheDocument()
    expect(screen.getByText('CPU')).toBeInTheDocument()
    expect(screen.getByText('12.3%')).toBeInTheDocument()
    expect(screen.getByText(/Latest sample/)).toBeInTheDocument()
  })
})
