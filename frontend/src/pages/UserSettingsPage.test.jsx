import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'

const updateProfile = vi.fn()
const changePassword = vi.fn()
const deleteAccount = vi.fn()
const startEmailChange = vi.fn()
const verifyEmailChange = vi.fn()
const updateStatusPage = vi.fn()
vi.mock('../api/endpoints', () => ({
  endpoints: {},
  calls: {
    updateProfile: (...a) => updateProfile(...a),
    changePassword: (...a) => changePassword(...a),
    deleteAccount: (...a) => deleteAccount(...a),
    startEmailChange: (...a) => startEmailChange(...a),
    verifyEmailChange: (...a) => verifyEmailChange(...a),
    updateStatusPage: (...a) => updateStatusPage(...a),
  },
}))

const auth = {
  user: {
    username: 'alice',
    email: 'alice@example.com',
    role: 'user',
    status_page_public: false,
    created_at: '2026-01-01T00:00:00Z',
  },
  logout: vi.fn(),
  refreshUser: vi.fn(),
  clearSession: vi.fn(),
  setUser: vi.fn(),
}
vi.mock('../auth/AuthContext', () => ({
  useAuth: () => auth,
}))

import UserSettingsPage from './UserSettingsPage'

function wrap() {
  return render(
    <MemoryRouter initialEntries={['/settings']}>
      <Routes>
        <Route path="/settings" element={<UserSettingsPage />} />
        <Route path="/login" element={<div>Login page</div>} />
      </Routes>
    </MemoryRouter>,
  )
}

const apiError = (status, code, message) => ({
  response: { status, data: { error: { code, message } }, headers: {} },
})

function deferred() {
  let resolve
  let reject
  const promise = new Promise((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

describe('UserSettingsPage account management (Prompt 17)', () => {
  const user = userEvent.setup()
  beforeEach(() => {
    vi.clearAllMocks()
    auth.refreshUser.mockResolvedValue({ username: 'alice2' })
    auth.logout.mockResolvedValue(undefined)
    updateStatusPage.mockResolvedValue({ data: {} })
  })

  it('profile: renders current identity and saves a changed username', async () => {
    updateProfile.mockResolvedValue({ data: { username: 'alice2' } })
    wrap()
    const input = await screen.findByLabelText('Username')
    // Account actions lifts; form-heavy settings cards use the restrained flat variant.
    expect(screen.getByRole('heading', { name: 'Account actions' }).closest('section')).toHaveClass('card', 'pg-hover-card')
    expect(screen.getByRole('heading', { name: 'Profile details' }).closest('section')).toHaveClass('pg-hover-card', 'pg-hover-card--flat')
    expect(screen.getByRole('heading', { name: /Password security/i }).closest('section')).toHaveClass('pg-hover-card', 'pg-hover-card--flat')
    expect(screen.getByRole('heading', { name: /Danger zone/i }).closest('section')).toHaveClass('pg-hover-card', 'pg-hover-card--flat')
    expect(input).toHaveValue('alice')
    // Save disabled while unchanged.
    expect(screen.getByRole('button', { name: 'Save profile' })).toBeDisabled()
    await user.clear(input)
    await user.type(input, 'alice2')
    await user.click(screen.getByRole('button', { name: 'Save profile' }))
    await waitFor(() => expect(updateProfile).toHaveBeenCalledWith({ username: 'alice2' }))
    // Authoritative PATCH response is applied directly (no /me reload
    // spinner that would unmount the page and drop the notice).
    await waitFor(() => expect(auth.setUser).toHaveBeenCalledWith(expect.objectContaining({ username: 'alice2' })))
    expect(auth.refreshUser).not.toHaveBeenCalled()
    expect(await screen.findByText('Profile updated.')).toBeInTheDocument()
  })

  it('profile: client-side validation blocks malformed usernames without a request', async () => {
    wrap()
    const input = await screen.findByLabelText('Username')
    await user.clear(input)
    await user.type(input, 'a!')
    await user.click(screen.getByRole('button', { name: 'Save profile' }))
    expect(await screen.findByText(/Username must be 3–50 characters/)).toBeInTheDocument()
    expect(updateProfile).not.toHaveBeenCalled()
  })

  it('password: mismatched confirmation is blocked locally and fields cleared', async () => {
    wrap()
    await user.type(screen.getByLabelText('Current password'), 'OldPass123!')
    await user.type(screen.getByLabelText('New password'), 'NewPass123!')
    await user.type(screen.getByLabelText('Confirm new password'), 'Different123!')
    await user.click(screen.getByRole('button', { name: 'Change password' }))
    expect(await screen.findByText('New password and confirmation do not match.')).toBeInTheDocument()
    expect(changePassword).not.toHaveBeenCalled()
    expect(screen.getByLabelText('New password')).toHaveValue('')
    expect(auth.clearSession).not.toHaveBeenCalled()
  })

  it('password: success clears the session and navigates to login', async () => {
    changePassword.mockResolvedValue({ data: { status: 'password_changed' } })
    wrap()
    await user.type(screen.getByLabelText('Current password'), 'OldPass123!')
    await user.type(screen.getByLabelText('New password'), 'NewPass123!')
    await user.type(screen.getByLabelText('Confirm new password'), 'NewPass123!')
    await user.click(screen.getByRole('button', { name: 'Change password' }))
    expect(await screen.findByText('Login page')).toBeInTheDocument()
    expect(changePassword).toHaveBeenCalledWith({
      current_password: 'OldPass123!',
      new_password: 'NewPass123!',
    })
    expect(auth.clearSession).toHaveBeenCalled()
  })

  it('password: server failure keeps the session and clears new values', async () => {
    changePassword.mockRejectedValue(apiError(401, 'invalid_credentials', 'Invalid credentials.'))
    wrap()
    await user.type(screen.getByLabelText('Current password'), 'WrongPass123!')
    await user.type(screen.getByLabelText('New password'), 'NewPass123!')
    await user.type(screen.getByLabelText('Confirm new password'), 'NewPass123!')
    await user.click(screen.getByRole('button', { name: 'Change password' }))
    expect(await screen.findByText('Invalid credentials.')).toBeInTheDocument()
    expect(auth.clearSession).not.toHaveBeenCalled()
    expect(screen.getByLabelText('Current password')).toHaveValue('')
    expect(screen.getByLabelText('New password')).toHaveValue('')
    expect(screen.getByLabelText('Confirm new password')).toHaveValue('')
  })

  it('password: a concurrent winner clears the now-stale session', async () => {
    changePassword.mockRejectedValue(
      apiError(409, 'password_changed_concurrently', 'Your password was changed by another request. Sign in again.'),
    )
    wrap()
    await user.type(screen.getByLabelText('Current password'), 'OldPass123!')
    await user.type(screen.getByLabelText('New password'), 'NewPass123!')
    await user.type(screen.getByLabelText('Confirm new password'), 'NewPass123!')
    await user.click(screen.getByRole('button', { name: 'Change password' }))
    expect(await screen.findByText('Login page')).toBeInTheDocument()
    expect(auth.clearSession).toHaveBeenCalled()
  })

  it('email change: start shows code step; verify success ends session and goes to login', async () => {
    startEmailChange.mockResolvedValue({ data: { status: 'accepted' } })
    verifyEmailChange.mockResolvedValue({ data: { status: 'email_changed' } })
    wrap()
    await user.type(screen.getByLabelText('New email address'), 'new@example.com')
    await user.type(screen.getByLabelText('Your current password'), 'OldPass123!')
    await user.click(screen.getByRole('button', { name: 'Send verification code' }))
    await waitFor(() => expect(startEmailChange).toHaveBeenCalledWith({ new_email: 'new@example.com', password: 'OldPass123!' }))
    expect(await screen.findByText(/six-digit code sent to/)).toBeInTheDocument()
    await user.type(screen.getByLabelText('Digit 1 of 6'), '123456')
    await user.click(screen.getByRole('button', { name: 'Verify and change email' }))
    expect(await screen.findByText('Login page')).toBeInTheDocument()
    expect(verifyEmailChange).toHaveBeenCalledWith({ code: '123456' })
    expect(auth.clearSession).toHaveBeenCalled()
  })

  it('delete: submit stays disabled until password and exact DELETE phrase are present', async () => {
    wrap()
    const button = screen.getByRole('button', { name: /Delete my account permanently/ })
    expect(button).toBeDisabled()
    await user.type(screen.getByLabelText('Type DELETE to confirm'), 'DELETE')
    expect(button).toBeDisabled()
    await user.type(screen.getByLabelText('Enter your password'), 'OldPass123!')
    expect(button).toBeEnabled()
    await user.clear(screen.getByLabelText('Type DELETE to confirm'))
    await user.type(screen.getByLabelText('Type DELETE to confirm'), 'DELET')
    expect(button).toBeDisabled()
    expect(deleteAccount).not.toHaveBeenCalled()
  })

  it('delete: success clears session and navigates to login', async () => {
    deleteAccount.mockResolvedValue({ data: null, status: 204 })
    wrap()
    await user.type(screen.getByLabelText('Enter your password'), 'OldPass123!')
    await user.type(screen.getByLabelText('Type DELETE to confirm'), 'DELETE')
    await user.click(screen.getByRole('button', { name: /Delete my account permanently/ }))
    expect(await screen.findByText('Login page')).toBeInTheDocument()
    expect(deleteAccount).toHaveBeenCalledWith({ password: 'OldPass123!', confirmation: 'DELETE' })
    expect(auth.clearSession).toHaveBeenCalled()
  })

  it('delete: a second submit while the first is in flight is ignored', async () => {
    const pending = deferred()
    deleteAccount.mockReturnValue(pending.promise)
    wrap()
    await user.type(screen.getByLabelText('Enter your password'), 'OldPass123!')
    await user.type(screen.getByLabelText('Type DELETE to confirm'), 'DELETE')
    const button = screen.getByRole('button', { name: /Delete my account permanently/ })
    await user.click(button)
    await user.click(button)
    expect(deleteAccount).toHaveBeenCalledTimes(1)
    pending.resolve({ data: null, status: 204 })
    expect(await screen.findByText('Login page')).toBeInTheDocument()
  })

  it('delete: failure preserves the session and shows the error', async () => {
    deleteAccount.mockRejectedValue(
      apiError(409, 'remediation_active', 'Account deletion is temporarily unavailable while remediation is active.'),
    )
    wrap()
    await user.type(screen.getByLabelText('Enter your password'), 'OldPass123!')
    await user.type(screen.getByLabelText('Type DELETE to confirm'), 'DELETE')
    await user.click(screen.getByRole('button', { name: /Delete my account permanently/ }))
    expect(await screen.findByText(/temporarily unavailable/)).toBeInTheDocument()
    expect(auth.clearSession).not.toHaveBeenCalled()
    expect(screen.getByLabelText('Enter your password')).toHaveValue('')
  })

  it('delete: concurrent credential change clears the stale session', async () => {
    deleteAccount.mockRejectedValue(
      apiError(409, 'account_changed', 'Account credentials changed concurrently. Sign in again.'),
    )
    wrap()
    await user.type(screen.getByLabelText('Enter your password'), 'OldPass123!')
    await user.type(screen.getByLabelText('Type DELETE to confirm'), 'DELETE')
    await user.click(screen.getByRole('button', { name: /Delete my account permanently/ }))
    expect(await screen.findByText('Login page')).toBeInTheDocument()
    expect(auth.clearSession).toHaveBeenCalled()
  })
})
