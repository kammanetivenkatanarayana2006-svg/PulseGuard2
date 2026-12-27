import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'

const authState = { token: 't', user: { id: '1' }, loading: false, authError: null, retryAuth: vi.fn(), clearSession: vi.fn() }
vi.mock('./AuthContext', () => ({ useAuth: () => authState }))

import ProtectedRoute, { sessionErrorPresentation } from './ProtectedRoute'

function renderRoute() {
  return render(
    <MemoryRouter initialEntries={['/dashboard']}>
      <Routes>
        <Route path="/dashboard" element={<ProtectedRoute><p>secret dashboard</p></ProtectedRoute>} />
        <Route path="/login" element={<p>login page</p>} />
      </Routes>
    </MemoryRouter>,
  )
}

describe('ProtectedRoute error presentation', () => {
  beforeEach(() => Object.assign(authState, { token: 't', user: { id: '1' }, loading: false, authError: null }))

  it('renders children with a valid session', () => {
    renderRoute()
    expect(screen.getByText('secret dashboard')).toBeInTheDocument()
  })

  it('labels rate limiting accurately instead of blaming the session', () => {
    Object.assign(authState, { user: null, authError: { status: 429, message: 'Too many requests.', retryAfter: '30' } })
    renderRoute()
    expect(screen.getByRole('heading', { name: 'Too many requests' })).toBeInTheDocument()
    expect(screen.getByText(/still valid/i)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Sign in again/i })).toBeNull()
  })

  it('labels service unavailability and generic failures appropriately', () => {
    expect(sessionErrorPresentation({ status: 503, message: 'Database is unavailable.' }).title).toBe('Service temporarily unavailable')
    expect(sessionErrorPresentation({ status: 0, message: 'offline' }).title).toBe('Cannot reach PulseGuard')
    expect(sessionErrorPresentation(null).title).toBe('We could not verify your session')
    expect(sessionErrorPresentation(null).showSignInAgain).toBe(true)
  })

  it('redirects to login without a token', () => {
    Object.assign(authState, { token: null, user: null })
    renderRoute()
    expect(screen.getByText('login page')).toBeInTheDocument()
  })
})
