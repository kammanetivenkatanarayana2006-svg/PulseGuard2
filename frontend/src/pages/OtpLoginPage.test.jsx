import { describe, expect, it, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'

const sendOtp = vi.fn()
const verifyOtp = vi.fn()
const me = vi.fn()
vi.mock('../api/endpoints', () => ({
  endpoints: {},
  calls: {
    sendOtp: (...a) => sendOtp(...a),
    verifyOtp: (...a) => verifyOtp(...a),
    me: (...a) => me(...a),
    login: vi.fn(), register: vi.fn(), logout: vi.fn(),
  },
}))

import OtpLoginPage from './OtpLoginPage'
import { AuthProvider } from '../auth/AuthContext'
import { ThemeProvider } from '../theme/ThemeContext'

function renderOtp() {
  return render(
    <MemoryRouter>
      <ThemeProvider>
        <AuthProvider>
          <OtpLoginPage />
        </AuthProvider>
      </ThemeProvider>
    </MemoryRouter>,
  )
}

describe('OtpLoginPage', () => {
  const user = userEvent.setup()
  beforeEach(() => { vi.clearAllMocks(); sessionStorage.clear() })

  it('sends a code, shows resend countdown, and verifies into the shared session', async () => {
    sendOtp.mockResolvedValue({ data: { status: 'accepted' } })
    verifyOtp.mockResolvedValue({ data: { access_token: 'tok-123', token_type: 'Bearer', expires_in: 900 } })
    me.mockResolvedValue({ data: { id: '1', username: 'alice', email: 'alice@example.com', role: 'user', status_page_public: false } })

    renderOtp()
    await user.type(screen.getByLabelText('Email'), 'alice@example.com')
    await user.click(screen.getByRole('button', { name: /Send verification code/i }))
    await waitFor(() => expect(sendOtp).toHaveBeenCalledWith({ email: 'alice@example.com' }))
    expect(await screen.findByText(/six-digit code sent to/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Resend in 30s/i })).toBeDisabled()

    const boxes = screen.getAllByLabelText(/Digit \d of 6/)
    await user.click(boxes[0])
    await user.paste('123456')
    await user.click(screen.getByRole('button', { name: /Verify and sign in/i }))
    await waitFor(() => expect(verifyOtp).toHaveBeenCalledWith({ email: 'alice@example.com', code: '123456' }))
    await waitFor(() => expect(sessionStorage.getItem('pulseguard.access_token')).toBe('tok-123'))
  }, 15000)

  it('shows a clear invalid-code error without storing a token', async () => {
    sendOtp.mockResolvedValue({ data: { status: 'accepted' } })
    verifyOtp.mockRejectedValue({ response: { status: 401, data: { error: { code: 'invalid_otp', message: 'Invalid or expired verification code.' } }, headers: {} } })
    renderOtp()
    await user.type(screen.getByLabelText('Email'), 'alice@example.com')
    await user.click(screen.getByRole('button', { name: /Send verification code/i }))
    await screen.findByText(/six-digit code sent to/i)
    const boxes = screen.getAllByLabelText(/Digit \d of 6/)
    await user.click(boxes[0])
    await user.paste('000000')
    await user.click(screen.getByRole('button', { name: /Verify and sign in/i }))
    expect(await screen.findByText(/invalid or expired/i)).toBeInTheDocument()
    expect(sessionStorage.getItem('pulseguard.access_token')).toBeNull()
  }, 15000)
})
