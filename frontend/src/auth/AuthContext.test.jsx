import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { AuthProvider, useAuth } from './AuthContext'
import { TOKEN_KEY } from '../api/client'

vi.mock('../api/endpoints', () => ({
  calls: {
    me: vi.fn(),
    login: vi.fn(),
    register: vi.fn(),
    logout: vi.fn(),
  },
}))
vi.mock('../api/requestCache', () => ({
  clearRequestCache: vi.fn(),
}))

import { calls } from '../api/endpoints'
import { clearRequestCache } from '../api/requestCache'

function Probe() {
  const { user, loading, authError, logout, login } = useAuth()
  return (
    <div>
      <p data-testid="loading">{String(loading)}</p>
      <p data-testid="user">{user?.username || 'none'}</p>
      <p data-testid="error">{authError?.code || 'none'}</p>
      <button type="button" data-testid="logout" onClick={() => logout().catch(() => {})}>Log out</button>
      <button
        type="button"
        data-testid="login"
        onClick={() => login({ email: 'a@example.com', password: 'secret' }).catch(() => {})}
      >
        Log in
      </button>
    </div>
  )
}

describe('AuthProvider', () => {
  beforeEach(() => {
    sessionStorage.clear()
    vi.clearAllMocks()
  })
  afterEach(() => sessionStorage.clear())

  it('resolves the user once on initialization', async () => {
    sessionStorage.setItem(TOKEN_KEY, 'token')
    calls.me.mockResolvedValue({ data: { username: 'alice', role: 'user' } })

    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    )

    await screen.findByText('alice')
    expect(calls.me).toHaveBeenCalledTimes(1)
  })

  it('clears the session on 401', async () => {
    sessionStorage.setItem(TOKEN_KEY, 'token')
    calls.me.mockRejectedValue({ response: { status: 401 } })

    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    )

    await waitFor(() => expect(sessionStorage.getItem(TOKEN_KEY)).toBeNull())
    expect(screen.getByTestId('error')).toHaveTextContent('none')
  })

  it('clears the request cache on logout', async () => {
    const user = userEvent.setup()
    sessionStorage.setItem(TOKEN_KEY, 'token')
    calls.me.mockResolvedValue({ data: { username: 'alice', role: 'user' } })
    calls.logout.mockResolvedValue({ data: {} })
    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    )
    await screen.findByText('alice')
    vi.clearAllMocks()
    await user.click(screen.getByTestId('logout'))
    await waitFor(() => expect(clearRequestCache).toHaveBeenCalled())
    expect(sessionStorage.getItem(TOKEN_KEY)).toBeNull()
    expect(screen.getByTestId('user')).toHaveTextContent('none')
  })

  it('clears the request cache when the session expires (401)', async () => {
    sessionStorage.setItem(TOKEN_KEY, 'token')
    calls.me.mockRejectedValue({ response: { status: 401 } })
    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    )
    await waitFor(() => expect(sessionStorage.getItem(TOKEN_KEY)).toBeNull())
    expect(clearRequestCache).toHaveBeenCalled()
  })

  it('clears the request cache on login/account switch before loading the new user', async () => {
    const user = userEvent.setup()
    calls.login.mockResolvedValue({ data: { access_token: 'new-token' } })
    calls.me.mockResolvedValue({ data: { username: 'bob', role: 'user' } })
    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    )
    await user.click(screen.getByTestId('login'))
    expect(await screen.findByText('bob')).toBeInTheDocument()
    expect(sessionStorage.getItem(TOKEN_KEY)).toBe('new-token')
    expect(clearRequestCache).toHaveBeenCalled()
    const clearOrder = clearRequestCache.mock.invocationCallOrder[0]
    const meOrder = calls.me.mock.invocationCallOrder[0]
    expect(clearOrder).toBeLessThan(meOrder)
  })

  it('never stores a missing access_token from a malformed sign-in response (Prompt 16)', async () => {
    const user = userEvent.setup()
    calls.login.mockResolvedValue({ data: { token_type: 'Bearer' } })
    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    )
    await user.click(screen.getByTestId('login'))
    // Nothing bogus (e.g. the string "undefined") may be persisted.
    expect(sessionStorage.getItem(TOKEN_KEY)).toBeNull()
    expect(screen.getByTestId('user')).toHaveTextContent('none')
  })

  it('keeps the token but exposes a retryable error on 5xx', async () => {
    sessionStorage.setItem(TOKEN_KEY, 'token')
    calls.me.mockRejectedValue({
      response: {
        status: 500,
        data: { error: { code: 'internal_error', message: 'Server error' } },
        headers: {},
      },
    })

    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    )

    await screen.findByText('internal_error')
    expect(sessionStorage.getItem(TOKEN_KEY)).toBe('token')
    expect(screen.getByTestId('loading')).toHaveTextContent('false')
  })

  it('clears local session immediately on logout, before the server revoke resolves', async () => {
    const user = userEvent.setup()
    sessionStorage.setItem(TOKEN_KEY, 'token')
    calls.me.mockResolvedValue({ data: { username: 'alice', role: 'user' } })
    let resolveLogout
    calls.logout.mockReturnValue(new Promise((resolve) => { resolveLogout = resolve }))
    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    )
    await screen.findByText('alice')

    await user.click(screen.getByTestId('logout'))

    // Revoke still in flight, but nothing authenticated remains locally,
    // and the captured credential is what gets revoked server-side.
    expect(sessionStorage.getItem(TOKEN_KEY)).toBeNull()
    expect(screen.getByTestId('user')).toHaveTextContent('none')
    expect(calls.logout).toHaveBeenCalledWith('token')
    resolveLogout({ data: {} })
  })

  it('clears local state immediately even when server revocation fails', async () => {
    const user = userEvent.setup()
    sessionStorage.setItem(TOKEN_KEY, 'token')
    calls.me.mockResolvedValue({ data: { username: 'alice', role: 'user' } })
    calls.logout.mockRejectedValue(new Error('API unreachable'))
    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    )
    await screen.findByText('alice')
    await user.click(screen.getByTestId('logout'))
    expect(sessionStorage.getItem(TOKEN_KEY)).toBeNull()
    expect(screen.getByTestId('user')).toHaveTextContent('none')
    expect(calls.logout).toHaveBeenCalledWith('token')
  })

  it('a pending /api/me response from the previous session cannot restore authentication after logout', async () => {
    const user = userEvent.setup()
    sessionStorage.setItem(TOKEN_KEY, 'token')
    let resolveMe
    calls.me.mockReturnValue(new Promise((resolve) => { resolveMe = resolve }))
    calls.logout.mockResolvedValue({ data: {} })
    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    )
    await waitFor(() => expect(calls.me).toHaveBeenCalledTimes(1))
    await user.click(screen.getByTestId('logout'))
    expect(sessionStorage.getItem(TOKEN_KEY)).toBeNull()

    await act(async () => {
      resolveMe({ data: { username: 'alice', role: 'user' } })
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
    expect(screen.getByTestId('user')).toHaveTextContent('none')
    expect(sessionStorage.getItem(TOKEN_KEY)).toBeNull()
    expect(screen.getByTestId('loading')).toHaveTextContent('false')
  })

  it('a stale logout completion cannot clear a newly established session', async () => {
    const user = userEvent.setup()
    sessionStorage.setItem(TOKEN_KEY, 'old-token')
    calls.me
      .mockResolvedValueOnce({ data: { username: 'alice', role: 'user' } })
      .mockResolvedValueOnce({ data: { username: 'bob', role: 'user' } })
    let rejectLogout
    calls.logout.mockReturnValue(new Promise((_, reject) => { rejectLogout = reject }))
    calls.login.mockResolvedValue({ data: { access_token: 'new-token' } })
    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    )
    await screen.findByText('alice')

    await user.click(screen.getByTestId('logout'))
    expect(sessionStorage.getItem(TOKEN_KEY)).toBeNull()
    expect(calls.logout).toHaveBeenCalledWith('old-token')

    // Establish a brand-new session while the old revoke is still pending.
    await user.click(screen.getByTestId('login'))
    expect(await screen.findByText('bob')).toBeInTheDocument()
    expect(sessionStorage.getItem(TOKEN_KEY)).toBe('new-token')

    // The old revoke now completes (as a failure) after the new session.
    await act(async () => {
      rejectLogout(new Error('revoked late'))
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
    expect(sessionStorage.getItem(TOKEN_KEY)).toBe('new-token')
    expect(screen.getByTestId('user')).toHaveTextContent('bob')
    expect(calls.logout).toHaveBeenCalledTimes(1)
  })

  it('ignores a pulseguard:unauthorized event scoped to a previous session token', async () => {
    sessionStorage.setItem(TOKEN_KEY, 'current-token')
    calls.me.mockResolvedValue({ data: { username: 'alice', role: 'user' } })
    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    )
    await screen.findByText('alice')

    window.dispatchEvent(
      new CustomEvent('pulseguard:unauthorized', { detail: { token: 'stale-token' } }),
    )
    expect(sessionStorage.getItem(TOKEN_KEY)).toBe('current-token')
    expect(screen.getByTestId('user')).toHaveTextContent('alice')

    window.dispatchEvent(
      new CustomEvent('pulseguard:unauthorized', { detail: { token: 'current-token' } }),
    )
    await waitFor(() => expect(sessionStorage.getItem(TOKEN_KEY)).toBeNull())
    expect(screen.getByTestId('user')).toHaveTextContent('none')
  })
})
