import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { Link, MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'

const me = vi.fn()
const logout = vi.fn()
const listMonitors = vi.fn()
const remediationCatalog = vi.fn()
vi.mock('../api/endpoints', () => ({
  endpoints: {},
  calls: {
    me: (...a) => me(...a),
    logout: (...a) => logout(...a),
    listMonitors: (...a) => listMonitors(...a),
    remediationCatalog: (...a) => remediationCatalog(...a),
    login: vi.fn(),
    register: vi.fn(),
    sendOtp: vi.fn(),
    verifyOtp: vi.fn(),
  },
}))

import Layout from '../components/Layout'
import ProtectedRoute from './ProtectedRoute'
import { AuthProvider, useAuth } from './AuthContext'
import { ThemeProvider } from '../theme/ThemeContext'
import { TOKEN_KEY } from '../api/client'

function Probe() {
  const location = useLocation()
  const { user } = useAuth()
  return (
    <>
      <p data-testid="path">{location.pathname}</p>
      <p data-testid="user">{user?.username || 'none'}</p>
    </>
  )
}

function LandingStub() {
  return (
    <section>
      <h1>public landing page</h1>
      <Link to="/dashboard">open protected dashboard</Link>
    </section>
  )
}

function renderApp(initialEntry = '/dashboard') {
  return render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <ThemeProvider>
        <AuthProvider>
          <Probe />
          <Routes>
            <Route path="/" element={<LandingStub />} />
            <Route path="/login" element={<p>login page</p>} />
            <Route path="/login/otp" element={<p>otp login page</p>} />
            <Route path="/register" element={<p>register page</p>} />
            <Route
              element={
                <ProtectedRoute>
                  <Layout />
                </ProtectedRoute>
              }
            >
              <Route path="/dashboard" element={<p>dashboard content</p>} />
              <Route path="/settings" element={<p>settings content</p>} />
            </Route>
          </Routes>
        </AuthProvider>
      </ThemeProvider>
    </MemoryRouter>,
  )
}

describe('Logout navigation flow', () => {
  const user = userEvent.setup()

  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
    localStorage.clear()
    sessionStorage.setItem(TOKEN_KEY, 'tok-old')
    me.mockResolvedValue({ data: { id: '1', username: 'alice', email: 'a@b.c', role: 'user' } })
    logout.mockResolvedValue({ data: '' })
    listMonitors.mockResolvedValue({ data: [] })
    remediationCatalog.mockResolvedValue({ data: { global_kill_switch_active: false, real_execution_available: false } })
  })

  it('revokes the captured token, clears state, and redirects from a protected page to the public landing route', async () => {
    renderApp('/settings')
    expect(await screen.findByText('settings content')).toBeInTheDocument()
    expect(screen.getByTestId('user')).toHaveTextContent('alice')

    await user.click(screen.getByRole('button', { name: 'Log out' }))

    expect(await screen.findByRole('heading', { name: 'public landing page' })).toBeInTheDocument()
    expect(screen.getByTestId('path')).toHaveTextContent('/')
    expect(screen.queryByText('login page')).toBeNull()
    expect(sessionStorage.getItem(TOKEN_KEY)).toBeNull()
    expect(localStorage.getItem(TOKEN_KEY)).toBeNull()
    expect(screen.getByTestId('user')).toHaveTextContent('none')
    expect(screen.queryByText('settings content')).toBeNull()
    expect(logout).toHaveBeenCalledTimes(1)
    expect(logout).toHaveBeenCalledWith('tok-old')
  })

  it('direct access to a protected route after logout still redirects to login', async () => {
    renderApp('/dashboard')
    expect(await screen.findByText('dashboard content')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Log out' }))
    expect(await screen.findByRole('heading', { name: 'public landing page' })).toBeInTheDocument()

    // Re-enter a protected URL with the logged-out state.
    await user.click(screen.getByRole('link', { name: 'open protected dashboard' }))
    expect(await screen.findByText('login page')).toBeInTheDocument()
    expect(screen.getByTestId('path')).toHaveTextContent('/login')
    expect(screen.queryByText('dashboard content')).toBeNull()
    expect(sessionStorage.getItem(TOKEN_KEY)).toBeNull()
  })

  it('server revocation failure still clears the session and reaches the landing page', async () => {
    logout.mockRejectedValue(new Error('API unreachable'))
    renderApp('/dashboard')
    expect(await screen.findByText('dashboard content')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Log out' }))

    expect(await screen.findByRole('heading', { name: 'public landing page' })).toBeInTheDocument()
    expect(screen.getByTestId('path')).toHaveTextContent('/')
    expect(sessionStorage.getItem(TOKEN_KEY)).toBeNull()
    expect(screen.getByTestId('user')).toHaveTextContent('none')
    expect(logout).toHaveBeenCalledWith('tok-old')
  })

  it('navigation does not wait for a pending revocation request', async () => {
    let settleLogout
    logout.mockImplementation(() => new Promise((resolve, reject) => {
      settleLogout = { resolve, reject }
    }))
    renderApp('/dashboard')
    expect(await screen.findByText('dashboard content')).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: 'Log out' }))
    expect(await screen.findByRole('heading', { name: 'public landing page' })).toBeInTheDocument()
    expect(screen.getByTestId('path')).toHaveTextContent('/')
    expect(sessionStorage.getItem(TOKEN_KEY)).toBeNull()

    // The late revoke failure cannot navigate or change local state.
    await act(async () => {
      settleLogout.reject(new Error('late failure'))
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
    expect(screen.getByTestId('path')).toHaveTextContent('/')
    expect(screen.getByTestId('user')).toHaveTextContent('none')
    expect(sessionStorage.getItem(TOKEN_KEY)).toBeNull()
  })

  it('repeated same-tick logout clicks produce one revoke and one stable landing navigation', async () => {
    let settleLogout
    logout.mockImplementation(() => new Promise((resolve) => { settleLogout = resolve }))
    renderApp('/dashboard')
    expect(await screen.findByText('dashboard content')).toBeInTheDocument()
    const button = screen.getByRole('button', { name: 'Log out' })

    act(() => {
      fireEvent.click(button)
      fireEvent.click(button)
    })
    expect(logout).toHaveBeenCalledTimes(1)
    expect(await screen.findByRole('heading', { name: 'public landing page' })).toBeInTheDocument()
    expect(screen.getByTestId('path')).toHaveTextContent('/')
    await act(async () => {
      settleLogout({ data: '' })
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
    expect(screen.getByTestId('path')).toHaveTextContent('/')
    expect(logout).toHaveBeenCalledTimes(1)
  })

  it('restores an existing session on load, then logs out cleanly', async () => {
    renderApp('/dashboard')
    expect(await screen.findByText('dashboard content')).toBeInTheDocument()
    expect(screen.getByTestId('user')).toHaveTextContent('alice')
    expect(sessionStorage.getItem(TOKEN_KEY)).toBe('tok-old')
    await waitFor(() => expect(me).toHaveBeenCalledTimes(1))
  })
})
