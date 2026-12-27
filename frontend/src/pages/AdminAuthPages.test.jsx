import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'

const loginFn = vi.fn()
const loginAdminFn = vi.fn()
const logoutFn = vi.fn()
const registerAdminFn = vi.fn()
const adminInvitationsFn = vi.fn()
const adminCreateInvitationFn = vi.fn()
const adminRevokeInvitationFn = vi.fn()

vi.mock('../api/endpoints', () => ({
  endpoints: {},
  calls: {
    login: (...a) => loginFn(...a),
    logout: (...a) => logoutFn(...a),
    registerAdmin: (...a) => registerAdminFn(...a),
    adminInvitations: (...a) => adminInvitationsFn(...a),
    adminCreateInvitation: (...a) => adminCreateInvitationFn(...a),
    adminRevokeInvitation: (...a) => adminRevokeInvitationFn(...a),
  },
}))

vi.mock('../auth/AuthContext', () => ({
  useAuth: () => ({
    login: (...a) => loginFn(...a),
    loginAdmin: (...a) => loginAdminFn(...a),
    logout: (...a) => logoutFn(...a),
  }),
}))

import LoginPage from './LoginPage'
import AdminLoginPage from './AdminLoginPage'
import AdminRegisterPage from './AdminRegisterPage'
import AdminInvitationsPage from './AdminInvitationsPage'
import { ThemeProvider } from '../theme/ThemeContext'

function wrap(ui, route = '/login') {
  return render(
    <MemoryRouter initialEntries={[route]}>
      <ThemeProvider>
        <Routes>
          <Route path="/login" element={ui} />
          <Route path="/admin/login" element={<AdminLoginPage />} />
          <Route path="/admin/register" element={<AdminRegisterPage />} />
          <Route path="/admin/invitations" element={<AdminInvitationsPage />} />
          <Route path="/admin" element={<div>Admin portal home</div>} />
          <Route path="/dashboard" element={<div>User dashboard</div>} />
        </Routes>
      </ThemeProvider>
    </MemoryRouter>,
  )
}

describe('LoginPage four auth options', () => {
  beforeEach(() => vi.clearAllMocks())

  it('shows Password Login, Email OTP, Admin Login and Admin Register', async () => {
    wrap(<LoginPage />)
    expect(await screen.findByRole('link', { name: /Password Login/i })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Email OTP/i })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Admin Login/i })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Admin Register/i })).toBeInTheDocument()
  })
})

describe('AdminLoginPage', () => {
  beforeEach(() => vi.clearAllMocks())

  it('denies a normal user with a clear message and creates no session', async () => {
    const denied = new Error('Access denied: administrator role required.')
    denied.code = 'admin_required'
    loginAdminFn.mockRejectedValue(denied)
    wrap(<AdminLoginPage />, '/admin/login')
    fireEvent.change(screen.getByLabelText('Username or email'), { target: { value: 'alice' } })
    fireEvent.change(screen.getByLabelText('Password', { exact: true }), { target: { value: 'password123' } })
    fireEvent.click(screen.getByRole('button', { name: /Admin Login/i }))
    expect(await screen.findByText(/does not have administrator privileges/i)).toBeInTheDocument()
    expect(loginAdminFn).toHaveBeenCalledWith({ identifier: 'alice', password: 'password123' })
    expect(screen.queryByText('Admin portal home')).toBeNull()
  })

  it('admits an administrator to the portal', async () => {
    loginAdminFn.mockResolvedValue({ username: 'root', role: 'admin' })
    wrap(<AdminLoginPage />, '/admin/login')
    fireEvent.change(screen.getByLabelText('Username or email'), { target: { value: 'root' } })
    fireEvent.change(screen.getByLabelText('Password', { exact: true }), { target: { value: 'password123' } })
    fireEvent.click(screen.getByRole('button', { name: /Admin Login/i }))
    expect(await screen.findByText('Admin portal home')).toBeInTheDocument()
  })

  it('shows the invalid-credentials error for a bad password', async () => {
    loginAdminFn.mockRejectedValue({ response: { status: 401, data: { error: { code: 'invalid_credentials', message: 'Invalid credentials.' } }, headers: {} } })
    wrap(<AdminLoginPage />, '/admin/login')
    fireEvent.change(screen.getByLabelText('Username or email'), { target: { value: 'root' } })
    fireEvent.change(screen.getByLabelText('Password', { exact: true }), { target: { value: 'wrong-password' } })
    fireEvent.click(screen.getByRole('button', { name: /Admin Login/i }))
    expect(await screen.findByText(/Invalid credentials/)).toBeInTheDocument()
  })
})

describe('AdminRegisterPage', () => {
  beforeEach(() => vi.clearAllMocks())

  it('submits username, email, password and invitation token', async () => {
    registerAdminFn.mockResolvedValue({ data: { id: 'u9', username: 'newadmin', role: 'admin' } })
    wrap(<AdminRegisterPage />, '/admin/register')
    fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'newadmin' } })
    fireEvent.change(screen.getByLabelText(/Email \(must match the invitation\)/i), { target: { value: 'newadmin@example.com' } })
    fireEvent.change(screen.getByLabelText('Password', { exact: true }), { target: { value: 'password12345' } })
    fireEvent.change(screen.getByLabelText('Invitation token'), { target: { value: 'invite-token-123' } })
    fireEvent.click(screen.getByRole('button', { name: /Admin Register/i }))
    await waitFor(() => expect(registerAdminFn).toHaveBeenCalledWith({
      username: 'newadmin',
      email: 'newadmin@example.com',
      password: 'password12345',
      invitation_token: 'invite-token-123',
    }))
    // Success navigates to the admin login page.
    expect(await screen.findByLabelText('Username or email')).toBeInTheDocument()
  })

  it('shows the uniform invalid-invitation error', async () => {
    registerAdminFn.mockRejectedValue({ response: { status: 400, data: { error: { code: 'invalid_invitation', message: 'Invitation is invalid or expired.' } }, headers: {} } })
    wrap(<AdminRegisterPage />, '/admin/register')
    fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'newadmin' } })
    fireEvent.change(screen.getByLabelText(/Email \(must match the invitation\)/i), { target: { value: 'newadmin@example.com' } })
    fireEvent.change(screen.getByLabelText('Password', { exact: true }), { target: { value: 'password12345' } })
    fireEvent.change(screen.getByLabelText('Invitation token'), { target: { value: 'bad-token-123456' } })
    fireEvent.click(screen.getByRole('button', { name: /Admin Register/i }))
    expect(await screen.findByText(/Invitation is invalid or expired/)).toBeInTheDocument()
  })
})

describe('AdminInvitationsPage', () => {
  beforeEach(() => vi.clearAllMocks())

  const pending = {
    id: 'inv1', email: 'future@example.com', status: 'pending',
    created_at: '2026-01-01T00:00:00Z', expires_at: '2026-01-04T00:00:00Z',
    consumed_at: null, revoked_at: null, created_by: 'admin1',
  }

  it('lists invitations without any token material and shows a new token once', async () => {
    adminInvitationsFn.mockResolvedValue({ data: { items: [pending], total: 1, page: 1, page_size: 20, pages: 1 } })
    adminCreateInvitationFn.mockResolvedValue({
      data: { id: 'inv2', email: 'second@example.com', status: 'pending', expires_at: '2026-01-05T00:00:00Z', invitation_token: 'raw-token-shown-once' },
    })
    wrap(<AdminInvitationsPage />, '/admin/invitations')
    expect(await screen.findByText('future@example.com')).toBeInTheDocument()

    fireEvent.change(screen.getByPlaceholderText(/future-admin@example\.com/i), { target: { value: 'second@example.com' } })
    fireEvent.click(screen.getByRole('button', { name: /Create invitation/i }))
    expect(await screen.findByDisplayValue('raw-token-shown-once')).toBeInTheDocument()
    expect(screen.getAllByText(/shown only once/i).length).toBeGreaterThan(0)
    expect(adminCreateInvitationFn).toHaveBeenCalledWith({ email: 'second@example.com', expires_in_hours: 72 })
  })

  it('revokes a pending invitation with a reason', async () => {
    adminInvitationsFn.mockResolvedValue({ data: { items: [pending], total: 1, page: 1, page_size: 20, pages: 1 } })
    adminRevokeInvitationFn.mockResolvedValue({ data: { ...pending, status: 'revoked' } })
    wrap(<AdminInvitationsPage />, '/admin/invitations')
    fireEvent.click(await screen.findByRole('button', { name: 'Revoke' }))
    fireEvent.change(screen.getByLabelText(/Reason \(required\)/i), { target: { value: 'issued in error' } })
    fireEvent.click(screen.getByRole('button', { name: /Confirm revocation/i }))
    await waitFor(() => expect(adminRevokeInvitationFn).toHaveBeenCalledWith('inv1', { reason: 'issued in error' }))
  })
})
