import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import LandingPage from './LandingPage'
import { ThemeProvider } from '../theme/ThemeContext'
import { AuthProvider } from '../auth/AuthContext'
import { UptimeBars } from './PublicStatusPage'

const authMock = vi.hoisted(() => ({ token: null }))
vi.mock('../auth/AuthContext', () => ({
  AuthProvider: ({ children }) => children,
  useAuth: () => ({ token: authMock.token }),
}))

function renderLanding() {
  return render(
    <MemoryRouter>
      <ThemeProvider>
        <AuthProvider>
          <LandingPage />
        </AuthProvider>
      </ThemeProvider>
    </MemoryRouter>,
  )
}

describe('LandingPage', () => {
  beforeEach(() => {
    authMock.token = null
    localStorage.clear()
  })

  it('renders hero CTAs, features with availability, and globe fallback labelling', async () => {
    renderLanding()
    expect(screen.getByRole('heading', { name: /Know Before/i })).toBeInTheDocument()
    const startLinks = screen.getAllByRole('link', { name: /Start Monitoring/i })
    expect(startLinks.length).toBeGreaterThan(0)
    // Unauthenticated: primary CTA goes to registration, secondary to sign-in.
    expect(startLinks[0]).toHaveAttribute('href', '/register')
    expect(screen.getAllByRole('link', { name: 'Sign in' }).some((l) => l.getAttribute('href') === '/login')).toBe(true)
    expect(await screen.findByText(/Illustrative global network/i)).toBeInTheDocument()
    expect(screen.getByText(/Preview only/i)).toBeInTheDocument()
    expect(screen.getByText(/Predictive Anomaly Detection/i)).toBeInTheDocument()
    // Predictive detection ships in Monitor Intelligence today — the old
    // "not yet in UI" labelling was corrected in Phase 3.
    expect(screen.getByText(/Now Available in UI/i)).toBeInTheDocument()
    expect(screen.queryByText(/Foundation — not yet in UI/i)).toBeNull()
  })

  it('routes authenticated users to the dashboard', async () => {
    authMock.token = 'test-token'
    renderLanding()
    expect(screen.getAllByRole('link', { name: /Go to dashboard/i }).length).toBeGreaterThan(0)
    expect(screen.getAllByRole('link', { name: /Start Monitoring/i })[0]).toHaveAttribute('href', '/dashboard')
    expect(screen.getAllByRole('link', { name: /Explore Dashboard/i }).every((l) => l.getAttribute('href') === '/dashboard')).toBe(true)
  })

  it('category pills genuinely filter the capability cards', () => {
    renderLanding()
    expect(screen.getByText('API Uptime Monitoring')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'AIOps & Alerting' }))
    expect(screen.getByText(/Predictive Anomaly Detection/i)).toBeInTheDocument()
    expect(screen.queryByText('API Uptime Monitoring')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'All Capabilities' }))
    expect(screen.getByText('API Uptime Monitoring')).toBeInTheDocument()
  })

  it('theme toggle persists the preference', () => {
    renderLanding()
    fireEvent.click(screen.getByRole('button', { name: /Switch to light theme/i }))
    expect(localStorage.getItem('pulseguard.theme')).toBe('light')
    expect(screen.getByRole('button', { name: /Switch to dark theme/i })).toBeInTheDocument()
  })
})

describe('UptimeBars (public status history)', () => {
  it('labels history unavailable instead of fabricating bars', () => {
    render(<UptimeBars days={undefined} />)
    expect(screen.getByText(/not available from the API/i)).toBeInTheDocument()
  })

  it('renders bars only from provided daily data', () => {
    render(<UptimeBars days={[{ date: '2026-01-01', uptime_percentage: 100 }, { date: '2026-01-02', uptime_percentage: null }]} />)
    expect(screen.getByRole('img', { name: /Daily uptime for 2 days/i })).toBeInTheDocument()
    expect(screen.getByText(/grey = no data/i)).toBeInTheDocument()
  })
})
