import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'

const listMonitors = vi.fn()
const listIncidents = vi.fn()
const checkMonitorNow = vi.fn()
const pauseMonitor = vi.fn()
const resumeMonitor = vi.fn()
const deleteMonitor = vi.fn()

vi.mock('../api/endpoints', () => ({
  endpoints: {},
  calls: {
    listMonitors: (...args) => listMonitors(...args),
    listIncidents: (...args) => listIncidents(...args),
    checkMonitorNow: (...args) => checkMonitorNow(...args),
    pauseMonitor: (...args) => pauseMonitor(...args),
    resumeMonitor: (...args) => resumeMonitor(...args),
    deleteMonitor: (...args) => deleteMonitor(...args),
  },
}))

import MonitorsPage from './MonitorsPage'
import { ThemeProvider } from '../theme/ThemeContext'

function wrap(ui) {
  return render(<MemoryRouter><ThemeProvider>{ui}</ThemeProvider></MemoryRouter>)
}

const monitor = (id, name) => ({
  id,
  name,
  url: `https://${id}.example.com/health`,
  status: 'UP',
  interval_minutes: 5,
  last_checked_at: new Date().toISOString(),
  last_latency_ms: 42,
})

const m1 = monitor('m1', 'Primary API')
const m2 = monitor('m2', 'Worker API')
const incident = (monitorId) => ({ id: `i-${Math.random()}`, monitor_id: monitorId, status: 'OPEN' })
const apiFailure = {
  response: { status: 503, data: { error: { code: 'database_unavailable', message: 'Database is unavailable.' } } },
}

function rowFor(name) {
  return screen.getByText(name).closest('tr')
}

function deferred() {
  let resolve
  let reject
  const promise = new Promise((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

describe('MonitorsPage active incident counts (AUD-011)', () => {
  const user = userEvent.setup()
  beforeEach(() => {
    vi.resetAllMocks()
    listMonitors.mockResolvedValue({ data: [m1, m2] })
    listIncidents.mockResolvedValue({ data: [] })
    checkMonitorNow.mockResolvedValue({ data: {} })
    pauseMonitor.mockResolvedValue({ data: {} })
    resumeMonitor.mockResolvedValue({ data: {} })
    deleteMonitor.mockResolvedValue({ data: {} })
  })

  it('shows a loading placeholder instead of zero before incidents load', async () => {
    const pending = deferred()
    listIncidents.mockReturnValue(pending.promise)
    wrap(<MonitorsPage />)
    await screen.findByText('Primary API')
    // Table panel gets the restrained flat response, never the lifting class; filter toolbar is excluded.
    expect(screen.getByRole('table').closest('.card')).toHaveClass('card', 'pg-hover-card', 'pg-hover-card--flat')
    expect(screen.getByLabelText('Search monitors').closest('.card')).not.toHaveClass('pg-hover-card')
    const row = rowFor('Primary API')
    expect(within(row).getByText('Loading active incidents')).toBeInTheDocument()
    expect(row).not.toHaveTextContent('Unavailable')
    pending.resolve({ data: [] })
    await waitFor(() => expect(within(row).getByText('0')).toBeInTheDocument())
  })

  it('displays confirmed zero and positive counts from a successful response', async () => {
    listIncidents.mockResolvedValue({
      data: [incident('m1'), incident('m1'), incident('m2')],
    })
    wrap(<MonitorsPage />)
    await screen.findByText('Primary API')
    await waitFor(() => expect(within(rowFor('Primary API')).getByText('2')).toBeInTheDocument())
    expect(within(rowFor('Worker API')).getByText('1')).toBeInTheDocument()

    listMonitors.mockResolvedValue({ data: [m1, m2] })
    listIncidents.mockResolvedValue({ data: [] })
    await user.click(screen.getByRole('button', { name: /Refresh/ }))
    await waitFor(() => expect(within(rowFor('Primary API')).getByText('0')).toBeInTheDocument())
    expect(within(rowFor('Worker API')).getByText('0')).toBeInTheDocument()
  })

  it('shows unavailable instead of zero when the incidents API fails, without hiding monitors', async () => {
    listIncidents.mockRejectedValue(apiFailure)
    wrap(<MonitorsPage />)
    await screen.findByText('Primary API')
    await waitFor(() => expect(within(rowFor('Primary API')).getByText('Unavailable')).toBeInTheDocument())
    expect(within(rowFor('Worker API')).getByText('Unavailable')).toBeInTheDocument()
    expect(screen.getByText('Primary API')).toBeInTheDocument()
    expect(screen.getByText('Worker API')).toBeInTheDocument()
    expect(within(rowFor('Primary API')).queryByText('0')).toBeNull()
  })

  it('retry success replaces unavailable with the actual count; retry failure keeps unavailable', async () => {
    listIncidents.mockRejectedValueOnce(apiFailure).mockRejectedValueOnce(apiFailure)
      .mockResolvedValue({ data: [incident('m1')] })
    wrap(<MonitorsPage />)
    await screen.findByText('Primary API')
    const retry = await within(rowFor('Primary API')).findByRole('button', { name: /Retry loading active incidents for Primary API/ })
    await user.click(retry)
    await waitFor(() => expect(listIncidents).toHaveBeenCalledTimes(2))
    expect(await within(rowFor('Primary API')).findByRole('button', { name: /Retry loading active incidents/ })).toBeInTheDocument()
    expect(within(rowFor('Primary API')).getByText('Unavailable')).toBeInTheDocument()

    await user.click(within(rowFor('Primary API')).getByRole('button', { name: /Retry loading active incidents/ }))
    await waitFor(() => expect(within(rowFor('Primary API')).getByText('1')).toBeInTheDocument())
    expect(within(rowFor('Primary API')).queryByText('Unavailable')).toBeNull()
    expect(listIncidents).toHaveBeenCalledTimes(3)
  })

  it('keeps a previously confirmed count marked stale when a refresh fails', async () => {
    listIncidents.mockResolvedValueOnce({ data: [incident('m1'), incident('m1')] })
      .mockRejectedValue(apiFailure)
    wrap(<MonitorsPage />)
    await screen.findByText('Primary API')
    await waitFor(() => expect(within(rowFor('Primary API')).getByText('2')).toBeInTheDocument())

    await user.click(screen.getByRole('button', { name: /Refresh/ }))
    await waitFor(() => expect(rowFor('Primary API')).toHaveTextContent('2 (stale)'))
    expect(within(rowFor('Primary API')).getByRole('button', { name: /Retry loading active incidents/ })).toBeInTheDocument()
    // Worker's previously confirmed zero is retained only as stale data.
    expect(rowFor('Worker API')).toHaveTextContent('0 (stale)')
  })

  it('a stale incidents response cannot overwrite a newer response', async () => {
    const stale = deferred()
    listIncidents.mockReturnValueOnce(stale.promise)
      .mockResolvedValue({ data: [incident('m1')] })
    wrap(<MonitorsPage />)
    await screen.findByText('Primary API')
    expect(within(rowFor('Primary API')).getByText('Loading active incidents')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: /Refresh/ }))
    await waitFor(() => expect(within(rowFor('Primary API')).getByText('1')).toBeInTheDocument())

    stale.resolve({ data: [incident('m1'), incident('m1'), incident('m1'), incident('m1')] })
    await Promise.resolve()
    await Promise.resolve()
    expect(within(rowFor('Primary API')).getByText('1')).toBeInTheDocument()
    expect(within(rowFor('Primary API')).queryByText('4')).toBeNull()
  })

  it('an older failed request cannot overwrite a newer successful response', async () => {
    const stale = deferred()
    listIncidents.mockReturnValueOnce(stale.promise)
      .mockResolvedValue({ data: [incident('m1')] })
    wrap(<MonitorsPage />)
    await screen.findByText('Primary API')

    await user.click(screen.getByRole('button', { name: /Refresh/ }))
    await waitFor(() => expect(within(rowFor('Primary API')).getByText('1')).toBeInTheDocument())

    stale.reject(apiFailure)
    await Promise.resolve()
    await Promise.resolve()
    expect(within(rowFor('Primary API')).getByText('1')).toBeInTheDocument()
    expect(rowFor('Primary API')).not.toHaveTextContent('Unavailable')
    expect(rowFor('Primary API')).not.toHaveTextContent('(stale)')
  })

  it('a newly appearing monitor shows loading instead of a fabricated zero', async () => {
    const pending = deferred()
    listMonitors.mockResolvedValueOnce({ data: [m1] }).mockResolvedValue({ data: [m1, m2] })
    listIncidents.mockResolvedValueOnce({ data: [incident('m1')] }).mockReturnValue(pending.promise)
    wrap(<MonitorsPage />)
    await screen.findByText('Primary API')
    await waitFor(() => expect(within(rowFor('Primary API')).getByText('1')).toBeInTheDocument())

    await user.click(screen.getByRole('button', { name: /Refresh/ }))
    await screen.findByText('Worker API')
    expect(rowFor('Primary API')).toHaveTextContent('1 (stale)')
    expect(within(rowFor('Worker API')).getByText('Loading active incidents')).toBeInTheDocument()
    expect(within(rowFor('Worker API')).queryByText('0')).toBeNull()

    pending.resolve({ data: [] })
    await waitFor(() => expect(within(rowFor('Worker API')).getByText('0')).toBeInTheDocument())
    expect(within(rowFor('Primary API')).getByText('0')).toBeInTheDocument()
  })

  it('prunes a deleted monitor id so a later reappearance is not shown as stale', async () => {
    const pending = deferred()
    listMonitors.mockResolvedValueOnce({ data: [m1, m2] })
      .mockResolvedValueOnce({ data: [m2] })
      .mockResolvedValue({ data: [m1, m2] })
    listIncidents.mockResolvedValueOnce({ data: [incident('m1'), incident('m1'), incident('m2')] })
      .mockResolvedValueOnce({ data: [incident('m2')] })
      .mockReturnValue(pending.promise)
    wrap(<MonitorsPage />)
    await screen.findByText('Primary API')
    await waitFor(() => expect(within(rowFor('Primary API')).getByText('2')).toBeInTheDocument())

    await user.click(within(rowFor('Primary API')).getByRole('button', { name: 'Delete' }))
    const dialog = await screen.findByRole('alertdialog')
    await user.click(within(dialog).getByRole('button', { name: 'Delete monitor' }))
    await waitFor(() => expect(screen.queryByText('Primary API')).toBeNull())

    await user.click(screen.getByRole('button', { name: /Refresh/ }))
    await screen.findByText('Primary API')
    expect(within(rowFor('Primary API')).getByText('Loading active incidents')).toBeInTheDocument()
    expect(rowFor('Primary API')).not.toHaveTextContent('2 (stale)')

    pending.resolve({ data: [incident('m1')] })
    await waitFor(() => expect(within(rowFor('Primary API')).getByText('1')).toBeInTheDocument())
  })

  it('ignores an incidents response arriving after unmount', async () => {
    const pending = deferred()
    listIncidents.mockReturnValue(pending.promise)
    const errorSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    try {
      const { unmount } = wrap(<MonitorsPage />)
      await screen.findByText('Primary API')
      unmount()
      pending.resolve({ data: [incident('m1')] })
      await Promise.resolve()
      await Promise.resolve()
      expect(screen.queryByText('Primary API')).toBeNull()
      expect(errorSpy.mock.calls.some((args) => String(args[0]).includes('unmounted'))).toBe(false)
    } finally {
      errorSpy.mockRestore()
    }
  })

  it('deleting a monitor removes its row and does not leave an obsolete count', async () => {
    listMonitors.mockResolvedValueOnce({ data: [m1, m2] }).mockResolvedValue({ data: [m2] })
    listIncidents.mockResolvedValueOnce({ data: [incident('m1'), incident('m1'), incident('m2')] })
      .mockResolvedValue({ data: [incident('m2')] })
    wrap(<MonitorsPage />)
    await screen.findByText('Primary API')
    await waitFor(() => expect(within(rowFor('Primary API')).getByText('2')).toBeInTheDocument())

    await user.click(within(rowFor('Primary API')).getByRole('button', { name: 'Delete' }))
    const dialog = await screen.findByRole('alertdialog')
    await user.click(within(dialog).getByRole('button', { name: 'Delete monitor' }))
    await waitFor(() => expect(deleteMonitor).toHaveBeenCalledWith('m1'))
    await waitFor(() => expect(screen.queryByText('Primary API')).toBeNull())
    expect(within(rowFor('Worker API')).getByText('1')).toBeInTheDocument()
  })

  it('preserves the genuine empty monitor list state', async () => {
    listMonitors.mockResolvedValue({ data: [] })
    listIncidents.mockResolvedValue({ data: [] })
    wrap(<MonitorsPage />)
    expect(await screen.findByText('No monitors yet')).toBeInTheDocument()
    expect(screen.queryByText('Active incidents')).toBeNull()
  })
})
