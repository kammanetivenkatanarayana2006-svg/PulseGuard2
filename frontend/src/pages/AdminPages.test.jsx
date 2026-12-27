import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'

const adminDashboard = vi.fn()
const adminUsers = vi.fn()
const adminUser = vi.fn()
const adminSuspendUser = vi.fn()
const adminReactivateUser = vi.fn()
const adminHealth = vi.fn()
const adminAuditLogs = vi.fn()

vi.mock('../api/endpoints', () => ({
  endpoints: {},
  calls: {
    adminDashboard: (...a) => adminDashboard(...a),
    adminUsers: (...a) => adminUsers(...a),
    adminUser: (...a) => adminUser(...a),
    adminSuspendUser: (...a) => adminSuspendUser(...a),
    adminReactivateUser: (...a) => adminReactivateUser(...a),
    adminHealth: (...a) => adminHealth(...a),
    adminAuditLogs: (...a) => adminAuditLogs(...a),
  },
}))

import AdminDashboardPage from './AdminDashboardPage'
import AdminUsersPage from './AdminUsersPage'
import AdminUserDetailPage from './AdminUserDetailPage'
import AdminHealthPage from './AdminHealthPage'
import AdminAuditLogsPage from './AdminAuditLogsPage'
import { ThemeProvider } from '../theme/ThemeContext'
import { AuthProvider } from '../auth/AuthContext'

function wrap(ui, route = '/admin') {
  return render(
    <MemoryRouter initialEntries={[route]}>
      <ThemeProvider>
        <AuthProvider>
          <Routes>
            <Route path="/admin" element={ui} />
            <Route path="/admin/users" element={ui} />
            <Route path="/admin/users/:id" element={<AdminUserDetailPage />} />
            <Route path="/admin/health" element={ui} />
            <Route path="/admin/audit-logs" element={ui} />
          </Routes>
        </AuthProvider>
      </ThemeProvider>
    </MemoryRouter>,
  )
}

const dashboardData = {
  total_users: 3, active_users: 2, suspended_users: 1, total_admins: 1,
  total_monitors: 4, active_monitors: 3, open_incidents: 1, resolved_incidents: 2,
  recent_registrations_7d: 1, backend_health: 'healthy', database_health: 'unavailable', scheduler_health: 'unknown',
}

describe('AdminDashboardPage', () => {
  beforeEach(() => vi.clearAllMocks())

  it('renders real metrics and health states', async () => {
    adminDashboard.mockResolvedValue({ data: dashboardData })
    wrap(<AdminDashboardPage />)
    expect(await screen.findByText('Total registered users')).toBeInTheDocument()
    expect(screen.getAllByText('3').length).toBeGreaterThan(0)
    expect(screen.getByText(/Database: unavailable/)).toBeInTheDocument()
  })

  it('shows error with retry', async () => {
    adminDashboard.mockRejectedValueOnce({ response: { status: 503, data: { error: { code: 'database_unavailable', message: 'Database is unavailable.' } }, headers: {} } })
    adminDashboard.mockResolvedValue({ data: dashboardData })
    wrap(<AdminDashboardPage />)
    expect(await screen.findByText('Admin metrics unavailable')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /retry/i }))
    expect(await screen.findByText('Total registered users')).toBeInTheDocument()
  })
})

describe('AdminUsersPage', () => {
  beforeEach(() => vi.clearAllMocks())

  const alice = { id: 'u1', username: 'alice', email: 'alice@example.com', role: 'user', account_status: 'active', created_at: '2026-01-01T00:00:00Z' }

  it('lists users and suspends with reason confirmation', async () => {
    adminUsers.mockResolvedValue({ data: { items: [alice], total: 1, page: 1, page_size: 20, pages: 1 } })
    adminSuspendUser.mockResolvedValue({ data: { ...alice, account_status: 'suspended' } })
    wrap(<AdminUsersPage />, '/admin/users')
    expect(await screen.findByText('alice')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Suspend' }))
    const reason = screen.getByLabelText(/Reason \(required\)/i)
    fireEvent.change(reason, { target: { value: 'abuse investigation' } })
    fireEvent.click(screen.getByRole('button', { name: /Confirm suspension/i }))
    expect(await screen.findByText(/Suspended alice/)).toBeInTheDocument()
    expect(adminSuspendUser).toHaveBeenCalledWith('u1', { reason: 'abuse investigation' })
  })

  it('empty state when no users match', async () => {
    adminUsers.mockResolvedValue({ data: { items: [], total: 0, page: 1, page_size: 20, pages: 0 } })
    wrap(<AdminUsersPage />, '/admin/users')
    expect(await screen.findByText('No users match')).toBeInTheDocument()
  })
})

describe('AdminUserDetailPage', () => {
  beforeEach(() => vi.clearAllMocks())

  it('shows safe details without credential fields', async () => {
    adminUser.mockResolvedValue({
      data: {
        id: 'u1', username: 'alice', email: 'alice@example.com', role: 'user', account_status: 'active',
        created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-02T00:00:00Z', first_login_at: null,
        status_page_public: false, suspended_at: null, suspended_by: null, suspension_reason: null,
        monitors_count: 2, open_incidents_count: 1,
      },
    })
    wrap(<AdminUserDetailPage />, '/admin/users/u1')
    expect(await screen.findByText('alice@example.com')).toBeInTheDocument()
    expect(screen.queryByText(/password_hash/i)).toBeNull()
    expect(screen.getByRole('button', { name: 'Suspend user' })).toBeInTheDocument()
  })
})

describe('AdminHealthPage', () => {
  beforeEach(() => vi.clearAllMocks())

  it('renders component health without config values', async () => {
    adminHealth.mockResolvedValue({
      data: {
        status: 'degraded', environment: 'test', app_version: 'unknown',
        backend: { status: 'healthy', detail: 'API request is being served.' },
        database: { status: 'unavailable', detail: 'Database ping failed.' },
        scheduler: { status: 'unknown', detail: 'Scheduler state could not be verified.' },
        checked_at: new Date().toISOString(),
      },
    })
    wrap(<AdminHealthPage />, '/admin/health')
    expect(await screen.findByText(/Overall: degraded/)).toBeInTheDocument()
    expect(screen.getByText('unavailable')).toBeInTheDocument()
  })
})

describe('AdminAuditLogsPage', () => {
  beforeEach(() => vi.clearAllMocks())

  it('renders audit events', async () => {
    adminAuditLogs.mockResolvedValue({
      data: {
        items: [{ id: 'a1', event_type: 'user_suspended', actor_id: 'admin1', target_user_id: 'u1', reason: 'abuse', request_id: null, created_at: '2026-01-03T00:00:00Z' }],
        total: 1, page: 1, page_size: 20, pages: 1,
      },
    })
    wrap(<AdminAuditLogsPage />, '/admin/audit-logs')
    expect(await screen.findByText('user_suspended')).toBeInTheDocument()
    expect(screen.getByText('abuse')).toBeInTheDocument()
  })
})
