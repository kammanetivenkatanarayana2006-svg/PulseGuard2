import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'

const me = vi.fn()
const listMonitors = vi.fn()
const remediationCatalog = vi.fn()
const logout = vi.fn()
vi.mock('../api/endpoints', () => ({
  endpoints: {},
  calls: {
    me: (...a) => me(...a),
    listMonitors: (...a) => listMonitors(...a),
    remediationCatalog: (...a) => remediationCatalog(...a),
    logout: (...a) => logout(...a),
  },
}))

import Layout from './Layout'
import { AuthProvider, useAuth } from '../auth/AuthContext'
import { ThemeProvider } from '../theme/ThemeContext'

function LocationProbe() {
  const { user } = useAuth()
  return (
    <>
      <p data-testid="path">{useLocation().pathname}</p>
      <p data-testid="user">{user?.username || ''}</p>
    </>
  )
}

function renderLayout(path = '/dashboard') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <ThemeProvider>
        <AuthProvider>
          <LocationProbe />
          <Routes>
            <Route element={<Layout />}>
              <Route path="/dashboard" element={<p>dashboard content</p>} />
              <Route path="/settings" element={<p>settings content</p>} />
            </Route>
            <Route path="/" element={<p>landing page</p>} />
            <Route path="/login" element={<p>login page</p>} />
          </Routes>
        </AuthProvider>
      </ThemeProvider>
    </MemoryRouter>,
  )
}

describe('Layout shell', () => {
  const user = userEvent.setup()
  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
    sessionStorage.setItem('pulseguard.access_token', 'tok')
    localStorage.clear()
    me.mockResolvedValue({ data: { id: '1', username: 'admin', email: 'a@b.c', role: 'admin' } })
    listMonitors.mockResolvedValue({ data: [{ id: 'm1', status: 'UP' }, { id: 'm2', status: 'DOWN' }] })
    remediationCatalog.mockResolvedValue({ data: { global_kill_switch_active: true, real_execution_available: false } })
    logout.mockResolvedValue({ data: '' })
  })

  it('shows real operational counts and kill-switch state from the APIs', async () => {
    renderLayout()
    expect(await screen.findByText('1/2', { exact: false })).toBeInTheDocument()
    expect(await screen.findByText('Kill switch: ON')).toBeInTheDocument()
  })

  it('never assumes the kill switch is off when the catalog fails', async () => {
    remediationCatalog.mockRejectedValue({ response: { status: 503, data: { error: { code: 'x', message: 'down' } }, headers: {} } })
    renderLayout()
    expect(await screen.findByText('Kill switch: unknown')).toBeInTheDocument()
    expect(screen.queryByText('Kill switch: OFF')).toBeNull()
  })

  it('theme toggle uses the existing theme provider and persists', async () => {
    renderLayout()
    // Sidebar and mobile header both render a toggle; CSS hides one in a
    // real browser (jsdom does not apply CSS), so click the first.
    const toggles = await screen.findAllByRole('button', { name: 'Switch to light theme' })
    await user.click(toggles[0])
    expect(document.documentElement.classList.contains('dark')).toBe(false)
    expect(localStorage.getItem('pulseguard.theme')).toBe('light')
  })

  it('logout runs once even with repeated clicks and redirects to the public landing page', async () => {
    let resolveLogout
    logout.mockImplementation(() => new Promise((resolve) => { resolveLogout = resolve }))
    renderLayout()
    const button = await screen.findByRole('button', { name: 'Log out' })
    // Two clicks in the same tick, before React re-renders the disabled
    // button: the synchronous ref guard must still allow only one revoke.
    act(() => {
      fireEvent.click(button)
      fireEvent.click(button)
    })
    expect(logout).toHaveBeenCalledTimes(1)
    expect(await screen.findByText('landing page')).toBeInTheDocument()
    expect(screen.getByTestId('path')).toHaveTextContent('/')
    expect(screen.queryByText('login page')).toBeNull()
    expect(sessionStorage.getItem('pulseguard.access_token')).toBeNull()
    resolveLogout({ data: '' })
  })

  it('redirects to the landing page immediately and clears local state when server revocation fails', async () => {
    logout.mockRejectedValue(new Error('API unreachable'))
    renderLayout('/settings')
    const button = await screen.findByRole('button', { name: 'Log out' })
    await user.click(button)
    // Navigation does not wait for (or depend on) the revoke request.
    expect(await screen.findByText('landing page')).toBeInTheDocument()
    expect(screen.getByTestId('path')).toHaveTextContent('/')
    expect(sessionStorage.getItem('pulseguard.access_token')).toBeNull()
    expect(screen.getByTestId('user')).toBeEmptyDOMElement()
  })

  it('mobile drawer opens, is focus-trapped and closes with Escape', async () => {
    renderLayout()
    const trigger = await screen.findByRole('button', { name: 'Open navigation' })
    await user.click(trigger)
    const drawer = await screen.findByRole('dialog', { name: 'Primary navigation' })
    expect(drawer).toBeInTheDocument()
    expect(document.activeElement).toBe(within(drawer).getByRole('button', { name: 'Close navigation' }))
    await user.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Primary navigation' })).toBeNull())
  })

  it('mobile drawer exposes a working Log out for administrators', async () => {
    renderLayout()
    const trigger = await screen.findByRole('button', { name: 'Open navigation' })
    await user.click(trigger)
    const drawer = await screen.findByRole('dialog', { name: 'Primary navigation' })
    const drawerLogout = within(drawer).getByRole('button', { name: 'Log out' })
    expect(drawerLogout).toBeInTheDocument()
    await user.click(drawerLogout)
    expect(await screen.findByText('landing page')).toBeInTheDocument()
    expect(sessionStorage.getItem('pulseguard.access_token')).toBeNull()
  })
})
