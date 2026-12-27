import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'

const loginFn = vi.fn()
const forgotPasswordFn = vi.fn()
const resetPasswordFn = vi.fn()

vi.mock('../api/endpoints', () => ({
  endpoints: {},
  calls: {
    login: (...a) => loginFn(...a),
    forgotPassword: (...a) => forgotPasswordFn(...a),
    resetPassword: (...a) => resetPasswordFn(...a),
  },
}))

vi.mock('../auth/AuthContext', () => ({
  useAuth: () => ({ login: (...a) => loginFn(...a) }),
}))

import LoginPage from './LoginPage'
import AdminLoginPage from './AdminLoginPage'
import ForgotPasswordPage from './ForgotPasswordPage'
import { ThemeProvider } from '../theme/ThemeContext'

function wrap(ui, route = '/forgot-password') {
  return render(
    <MemoryRouter initialEntries={[route]}>
      <ThemeProvider>
        <Routes>
          <Route path="/forgot-password" element={<ForgotPasswordPage />} />
          <Route path="/login" element={<LoginPage />} />
          <Route path="/admin/login" element={<AdminLoginPage />} />
        </Routes>
      </ThemeProvider>
    </MemoryRouter>,
  )
}

describe('Forgot Password entry points', () => {
  beforeEach(() => vi.clearAllMocks())

  it('user login page links to Forgot Password', async () => {
    wrap(<LoginPage />, '/login')
    expect(await screen.findByRole('link', { name: /Forgot Password/i })).toBeInTheDocument()
  })

  it('admin login page links to Forgot Password', async () => {
    wrap(<AdminLoginPage />, '/admin/login')
    expect(await screen.findByRole('link', { name: /Forgot Password/i })).toBeInTheDocument()
  })
})

describe('ForgotPasswordPage', () => {
  beforeEach(() => vi.clearAllMocks())

  it('requests a code with a generic response, then resets with confirmation match', async () => {
    forgotPasswordFn.mockResolvedValue({ data: { status: 'accepted' } })
    resetPasswordFn.mockResolvedValue({ data: { status: 'password_updated' } })
    wrap(<ForgotPasswordPage />)

    fireEvent.change(screen.getByLabelText('Registered email'), { target: { value: 'alice@example.com' } })
    fireEvent.click(screen.getByRole('button', { name: /Send reset code/i }))
    expect(await screen.findByText(/a reset code was sent/i)).toBeInTheDocument()
    expect(forgotPasswordFn).toHaveBeenCalledWith({ email: 'alice@example.com' })

    fireEvent.change(screen.getByLabelText('Reset code'), { target: { value: '123456' } })
    fireEvent.change(screen.getByLabelText('New password'), { target: { value: 'newpass123' } })
    fireEvent.change(screen.getByLabelText('Confirm new password'), { target: { value: 'different123' } })
    fireEvent.click(screen.getByRole('button', { name: /Reset password/i }))
    expect(await screen.findByText(/Passwords do not match/i)).toBeInTheDocument()
    expect(resetPasswordFn).not.toHaveBeenCalled()

    fireEvent.change(screen.getByLabelText('Confirm new password'), { target: { value: 'newpass123' } })
    fireEvent.click(screen.getByRole('button', { name: /Reset password/i }))
    expect(await screen.findByText(/Password updated/)).toBeInTheDocument()
    expect(resetPasswordFn).toHaveBeenCalledWith({
      email: 'alice@example.com',
      code: '123456',
      new_password: 'newpass123',
    })
    expect(screen.getByRole('link', { name: /Back to user login/i })).toBeInTheDocument()
  })

  it('shows invalid-code error without losing the email step', async () => {
    forgotPasswordFn.mockResolvedValue({ data: { status: 'accepted' } })
    resetPasswordFn.mockRejectedValue({
      response: { status: 401, data: { error: { code: 'invalid_reset_code', message: 'Invalid or expired reset code.' } }, headers: {} },
    })
    wrap(<ForgotPasswordPage />)
    fireEvent.change(screen.getByLabelText('Registered email'), { target: { value: 'alice@example.com' } })
    fireEvent.click(screen.getByRole('button', { name: /Send reset code/i }))
    await screen.findByText(/a reset code was sent/i)
    fireEvent.change(screen.getByLabelText('Reset code'), { target: { value: '000000' } })
    fireEvent.change(screen.getByLabelText('New password'), { target: { value: 'newpass123' } })
    fireEvent.change(screen.getByLabelText('Confirm new password'), { target: { value: 'newpass123' } })
    fireEvent.click(screen.getByRole('button', { name: /Reset password/i }))
    expect(await screen.findByText(/Invalid or expired reset code/)).toBeInTheDocument()
  })
})
