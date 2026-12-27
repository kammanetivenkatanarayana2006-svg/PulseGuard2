import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'

const notifications = vi.fn(); const listMonitors = vi.fn()
vi.mock('../api/endpoints', () => ({
  endpoints: {},
  calls: {
    notifications: (...a) => notifications(...a),
    listMonitors: (...a) => listMonitors(...a),
  },
}))

import NotificationsPage from './NotificationsPage'
import { ThemeProvider } from '../theme/ThemeContext'

function wrap(ui) {
  return render(<MemoryRouter><ThemeProvider>{ui}</ThemeProvider></MemoryRouter>)
}

const item = {
  id: 'n1', incident_id: '507f1f77bcf86cd799439011', monitor_id: '507f1f77bcf86cd799439012',
  event: 'downtime', channel: 'email', recipient: 'owner@example.com', status: 'failed',
  error: 'SMTP connection refused', sent_at: null, created_at: new Date().toISOString(),
  payload: { monitor_name: 'Primary API' },
}

describe('NotificationsPage', () => {
  const user = userEvent.setup()
  beforeEach(() => { vi.clearAllMocks(); listMonitors.mockResolvedValue({ data: [{ id: item.monitor_id, name: 'Primary API' }] }) })

  it('renders history rows with monitor link and failure outcome, no retry button', async () => {
    notifications.mockResolvedValue({ data: { items: [item], total: 1, limit: 20, offset: 0, has_more: false } })
    wrap(<NotificationsPage />)
    expect(await screen.findByText('Primary API')).toBeInTheDocument()
    expect(screen.getByText(/SMTP connection refused/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Incident 439011/ })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /retry/i })).toBeNull()
  })

  it('delivery_outcome_unknown is distinct from sent and failed — never implied delivered', async () => {
    const unknown = { ...item, id: 'n2', status: 'failed', error: 'delivery_outcome_unknown', sent_at: null }
    notifications.mockResolvedValue({ data: { items: [unknown], total: 1, limit: 20, offset: 0, has_more: false } })
    wrap(<NotificationsPage />)
    expect(await screen.findByText('Outcome unknown')).toBeInTheDocument()
    expect(screen.getByText(/May or may not have been delivered/i)).toBeInTheDocument()
    expect(screen.queryByText(/^Sent /)).toBeNull()
  })

  it('empty state and status filter re-query', async () => {
    notifications.mockResolvedValue({ data: { items: [], total: 0, limit: 20, offset: 0, has_more: false } })
    wrap(<NotificationsPage />)
    expect(await screen.findByText(/No notifications yet/i)).toBeInTheDocument()
    await user.selectOptions(screen.getByLabelText(/Filter by delivery status/i), 'sent')
    await waitFor(() => expect(notifications).toHaveBeenCalledWith(expect.objectContaining({ status: 'sent' }), expect.objectContaining({ signal: expect.anything() })))
  })
})
