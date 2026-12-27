import fs from 'node:fs'
import path from 'node:path'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'

const login = vi.fn()
const register = vi.fn()
const me = vi.fn()
vi.mock('../api/endpoints', () => ({
  endpoints: {},
  calls: {
    login: (...a) => login(...a),
    register: (...a) => register(...a),
    me: (...a) => me(...a),
    logout: vi.fn(),
    sendOtp: vi.fn(),
    verifyOtp: vi.fn(),
  },
}))

import LoginPage from './LoginPage'
import RegisterPage from './RegisterPage'
import { AuthProvider } from '../auth/AuthContext'
import { ThemeProvider } from '../theme/ThemeContext'

// Read the real stylesheet source so the hover-glow contract is checked
// against production CSS (jsdom does not apply stylesheets or :hover).
const authCss = fs.readFileSync(path.resolve(globalThis.process.cwd(), 'src/index.css'), 'utf8')

function renderAuth(initialEntry = '/login') {
  return render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <ThemeProvider>
        <AuthProvider>
          <Routes>
            <Route path="/login" element={<LoginPage />} />
            <Route path="/login/otp" element={<p>otp stub</p>} />
            <Route path="/register" element={<RegisterPage />} />
            <Route path="/dashboard" element={<p>dashboard stub</p>} />
          </Routes>
        </AuthProvider>
      </ThemeProvider>
    </MemoryRouter>,
  )
}

describe('Auth pages (Phase 4)', () => {
  const user = userEvent.setup()
  beforeEach(() => { vi.clearAllMocks(); sessionStorage.clear(); localStorage.clear() })

  it('login: modes are obvious, password visibility toggles, submit authenticates', async () => {
    login.mockResolvedValue({ data: { access_token: 'tok-1' } })
    me.mockResolvedValue({ data: { id: '1', username: 'alice', role: 'user' } })
    renderAuth()
    expect(screen.getByRole('heading', { name: 'Welcome Back, Operator' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Password Login' })).toHaveAttribute('aria-current', 'page')
    expect(screen.getByRole('link', { name: 'Email OTP' })).toHaveAttribute('href', '/login/otp')

    const password = screen.getByLabelText('Password')
    expect(password).toHaveAttribute('type', 'password')
    await user.click(screen.getByRole('button', { name: 'Show password' }))
    expect(password).toHaveAttribute('type', 'text')

    await user.type(screen.getByLabelText('Username or email'), 'alice')
    await user.type(password, 'password123')
    await user.click(screen.getByRole('button', { name: 'Sign in' }))
    await waitFor(() => expect(login).toHaveBeenCalledWith({ identifier: 'alice', password: 'password123' }))
    expect(await screen.findByText('dashboard stub')).toBeInTheDocument()
  })

  it('login: 429 stays a visible retryable error, not a session failure', async () => {
    login.mockRejectedValue({
      response: { status: 429, data: { error: { code: 'rate_limited', message: 'Too many requests.' } }, headers: { 'retry-after': '30' } },
    })
    renderAuth()
    await user.type(screen.getByLabelText('Username or email'), 'alice')
    await user.type(screen.getByLabelText('Password'), 'password123')
    await user.click(screen.getByRole('button', { name: 'Sign in' }))
    expect(await screen.findByText(/Too many requests/)).toBeInTheDocument()
    await waitFor(() => expect(screen.getByRole('button', { name: /Retry in \d+s/ })).toBeDisabled())
    expect(sessionStorage.getItem('pulseguard.access_token')).toBeNull()
  })

  it('register: missing email is blocked before the API request', async () => {
    renderAuth('/register')
    await user.type(screen.getByLabelText('Username'), 'bob_1')
    await user.type(screen.getByLabelText('Password'), 'password123')
    await user.click(screen.getByRole('button', { name: 'Create account' }))
    expect(screen.getByLabelText('Email')).toBeInvalid()
    expect(register).not.toHaveBeenCalled()
  })

  it('register: malformed email is blocked before the API request', async () => {
    renderAuth('/register')
    await user.type(screen.getByLabelText('Username'), 'bob_1')
    await user.type(screen.getByLabelText('Email'), 'not-an-email')
    await user.type(screen.getByLabelText('Password'), 'password123')
    await user.click(screen.getByRole('button', { name: 'Create account' }))
    expect(screen.getByLabelText('Email')).toBeInvalid()
    expect(register).not.toHaveBeenCalled()
  })

  it('login: renders the animated hero artwork, gradient card and icon inputs', async () => {
    renderAuth()
    expect(screen.getByText('Authenticate to access the PulseGuard mission control console.')).toBeInTheDocument()
    // Three independently animated orbital rings (cw / ccw / slow cw).
    const rings = document.querySelectorAll('.pg-orbit')
    expect(rings).toHaveLength(3)
    expect(document.querySelector('.pg-orbit-cw')).not.toBeNull()
    expect(document.querySelector('.pg-orbit-ccw')).not.toBeNull()
    expect(document.querySelector('.pg-orbit-slow')).not.toBeNull()
    // Animated waveform, flowing wave dashes, particles and orbit nodes.
    expect(document.querySelectorAll('.pg-heartbeat-sweep').length).toBeGreaterThan(0)
    expect(document.querySelectorAll('.pg-wave').length).toBeGreaterThan(0)
    expect(document.querySelectorAll('.pg-particle').length).toBeGreaterThan(5)
    expect(document.querySelectorAll('.pg-node').length).toBeGreaterThan(5)
    // Card + icon input wrappers + primary button visible label.
    expect(document.querySelector('.pg-auth-card')).not.toBeNull()
    expect(document.querySelectorAll('.pg-auth-input-icon').length).toBe(2)
    const submit = screen.getByRole('button', { name: 'Sign in' })
    expect(submit).toHaveTextContent('Sign in to Dashboard')
  })

  it('login: hover/focus glow is attached to the auth card itself, not the right panel', () => {
    renderAuth()
    const card = document.querySelector('.pg-auth-card')
    const main = document.querySelector('.pg-auth-main')
    expect(card).not.toBeNull()
    expect(main).toContainElement(card)
    expect(main).not.toHaveClass('pg-auth-card')

    // The card transitions border/shadow (250-400ms) and its hover rule
    // lives inside a fine-pointer media query.
    const cardRule = authCss.slice(authCss.indexOf('.pg-auth-card {'), authCss.indexOf(':root:not(.dark) .pg-auth-card {'))
    expect(cardRule).toMatch(/transition:\s*border-color 320ms ease,\s*box-shadow 320ms ease;/)
    expect(authCss).toMatch(/@media \(hover: hover\) and \(pointer: fine\) \{\s*\.pg-auth-card:hover \{/)
    expect(authCss).not.toMatch(/\.pg-auth-main:hover/)
    expect(authCss).toMatch(/\.pg-auth-card:focus-within \{/)

    // Hover changes only the border/shadow: the card stays stationary.
    const hoverStart = authCss.indexOf('.pg-auth-card:hover {')
    const hoverEnd = authCss.indexOf(':root:not(.dark) .pg-auth-card:hover {')
    const hoverRule = authCss.slice(hoverStart, hoverEnd)
    expect(hoverRule).toMatch(/border-color:\s*rgba\(56, 245, 197, 0\.42\)/)
    expect(hoverRule).toMatch(/box-shadow:/)
    expect(hoverRule).not.toMatch(/transform:/)

    // Light theme has its own restrained hover equivalent.
    const lightHoverStart = authCss.indexOf(':root:not(.dark) .pg-auth-card:hover {')
    const lightHoverEnd = authCss.indexOf('@keyframes pg-card-in', lightHoverStart)
    const lightHoverRule = authCss.slice(lightHoverStart, lightHoverEnd)
    expect(lightHoverRule).toMatch(/border-color:\s*rgba\(14, 116, 144, 0\.34\)/)
    expect(lightHoverRule).toMatch(/box-shadow:/)

    // Reduced motion removes the transition and relies on instant glow.
    const reducedMotion = authCss.slice(authCss.indexOf('@media (prefers-reduced-motion: reduce)'))
    expect(reducedMotion).toMatch(/\.pg-auth-card \{[^}]*transition: none !important;/s)
  })

  it('login: primary button keeps its gradient/label while the glow is toned down from the old neon bloom', () => {
    renderAuth()
    const submit = screen.getByRole('button', { name: 'Sign in' })
    expect(submit).toHaveClass('btn-auth')
    expect(submit).toHaveTextContent('Sign in to Dashboard')

    const start = authCss.indexOf('/* Primary gradient button */')
    const end = authCss.indexOf('/* ---------- responsive ---------- */', start)
    const buttonCss = authCss.slice(start, end)
    const baseStart = buttonCss.indexOf('.btn-auth {')
    const baseEnd = buttonCss.indexOf('.btn-auth:hover:not(:disabled) {', baseStart)
    const baseRule = buttonCss.slice(baseStart, baseEnd)
    const hoverStart = buttonCss.indexOf('.btn-auth:hover:not(:disabled) {')
    const hoverEnd = buttonCss.indexOf('.btn-auth:active:not(:disabled) {', hoverStart)
    const hoverRule = buttonCss.slice(hoverStart, hoverEnd)
    const focusStart = buttonCss.indexOf('.btn-auth:focus-visible {')
    const focusEnd = buttonCss.indexOf('.btn-auth:disabled {', focusStart)
    const focusRule = buttonCss.slice(focusStart, focusEnd)

    // Gradient, dimensions and disabled behavior unchanged.
    expect(baseRule).toMatch(/background-image:\s*linear-gradient\(105deg, #16C7D2 0%, #168FE8 55%, #3158F4 100%\);/)
    expect(baseRule).toMatch(/height:\s*46px;/)
    expect(buttonCss).toMatch(/\.btn-auth:disabled \{ opacity: 0\.6; cursor: not-allowed; \}/)
    expect(buttonCss).toMatch(/\.btn-auth \.pg-auth-arrow \{ transition: transform 200ms ease; \}/)
    expect(buttonCss).toMatch(/\.btn-auth:hover:not\(:disabled\) \.pg-auth-arrow \{ transform: translateX\(4px\); \}/)

    // Glow is present but reduced: smaller blur/spread and lower alpha.
    expect(baseRule).toMatch(/0 0 0 1px rgba\(22, 216, 208, 0\.22\)/)
    expect(baseRule).toMatch(/0 8px 20px -12px rgba\(22, 143, 232, 0\.5\)/)
    expect(baseRule).toMatch(/0 0 18px -10px rgba\(22, 216, 208, 0\.38\)/)
    expect(hoverRule).toMatch(/filter:\s*brightness\(1\.06\) saturate\(1\.02\);/)
    expect(hoverRule).toMatch(/0 12px 26px -12px rgba\(22, 143, 232, 0\.62\)/)
    expect(hoverRule).toMatch(/0 0 24px -10px rgba\(22, 216, 208, 0\.46\)/)
    // The excessive previous bloom declarations are gone.
    expect(baseRule).not.toContain('0 12px 28px -14px rgba(22, 143, 232, 0.85)')
    expect(hoverRule).not.toContain('0 18px 40px -14px rgba(22, 143, 232, 0.95)')
    expect(hoverRule).not.toContain('0 0 32px -6px rgba(22, 216, 208, 0.6)')
    expect(hoverRule).not.toContain('brightness(1.13)')
    expect(hoverRule).toMatch(/transform:\s*translateY\(-2px\);/)
    expect(buttonCss).toMatch(/\.btn-auth:active:not\(:disabled\) \{[^}]*transform:\s*translateY\(0\) scale\(0\.985\);/s)
    // Keyboard focus keeps a clear two-ring indicator.
    expect(focusRule).toMatch(/0 0 0 2px #08141C, 0 0 0 4px #16D8D0/)
  })

  it('login: sign-in loading state still disables the button and keeps the workflow intact', async () => {
    let resolveLogin
    login.mockImplementation(() => new Promise((resolve) => { resolveLogin = resolve }))
    me.mockResolvedValue({ data: { id: '1', username: 'alice', role: 'user' } })
    renderAuth()
    await user.type(screen.getByLabelText('Username or email'), 'alice')
    await user.type(screen.getByLabelText('Password'), 'password123')
    await user.click(screen.getByRole('button', { name: 'Sign in' }))
    const busyButton = await screen.findByRole('button', { name: /Signing in/ })
    expect(busyButton).toBeDisabled()
    expect(busyButton).toHaveTextContent('Signing in…')
    resolveLogin({ data: { access_token: 'tok-1' } })
    expect(await screen.findByText('dashboard stub')).toBeInTheDocument()
  })

  it('login: left artwork is theme-aware and its palette follows the active theme', async () => {
    renderAuth()
    expect(document.documentElement.classList.contains('dark')).toBe(true)
    const visual = document.querySelector('.pg-auth-visual')
    const svg = document.querySelector('.pg-auth-art-svg')
    expect(visual).not.toBeNull()
    expect(svg).not.toBeNull()
    // Globe, mesh, links, orbitals, waves, particles, heartbeat and badges are present.
    expect(document.querySelectorAll('.pg-orbit')).toHaveLength(3)
    expect(document.querySelectorAll('.pg-art-mesh').length).toBeGreaterThan(5)
    expect(document.querySelectorAll('.pg-art-mesh-violet').length).toBeGreaterThan(0)
    expect(document.querySelectorAll('.pg-art-mesh-blue').length).toBeGreaterThan(0)
    expect(document.querySelectorAll('.pg-art-link').length).toBeGreaterThan(10)
    expect(document.querySelectorAll('.pg-art-node-halo').length).toBeGreaterThan(5)
    expect(document.querySelectorAll('.pg-particle')).toHaveLength(16)
    expect(document.querySelectorAll('.pg-wave')).toHaveLength(3)
    expect(document.querySelectorAll('.pg-heartbeat-sweep')).toHaveLength(1)
    expect(document.querySelector('.pg-art-globe-outline')).not.toBeNull()
    expect(document.querySelectorAll('.pg-art-stop-cyan').length).toBeGreaterThan(0)
    expect(document.querySelectorAll('.pg-art-stop-turquoise').length).toBeGreaterThan(0)
    expect(document.querySelectorAll('.pg-auth-badge')).toHaveLength(4)
    expect(document.querySelector('.pg-auth-badges')).toHaveTextContent('Predictive AIOps')
    // No hardcoded paint attributes remain on the theme-aware artwork.
    expect(svg.innerHTML).not.toMatch(/fill="#[0-9A-Fa-f]{3,8}"/)
    expect(svg.innerHTML).not.toMatch(/stroke="#[0-9A-Fa-f]{3,8}"/)

    // Dark defaults and light overrides come from the real stylesheet.
    const visualStart = authCss.indexOf('.pg-auth-visual {')
    const visualEnd = authCss.indexOf('.pg-auth-visual::after {', visualStart)
    const darkVariables = authCss.slice(visualStart, visualEnd)
    expect(darkVariables).toMatch(/--pg-art-cyan:\s*#19E6DF;/)
    expect(darkVariables).toMatch(/--pg-art-turquoise:\s*#38F5C5;/)
    expect(darkVariables).toMatch(/linear-gradient\(160deg, #08141C 0%, #0A2029 55%, #0B1725 100%\)/)
    const lightStart = authCss.indexOf(':root:not(.dark) .pg-auth-visual {')
    const lightEnd = authCss.indexOf('.pg-auth-visual::after {', lightStart)
    const lightVariables = authCss.slice(lightStart, lightEnd)
    expect(lightVariables).toMatch(/--pg-art-cyan:\s*#0B8F9B;/)
    expect(lightVariables).toMatch(/--pg-art-globe-1:\s*#eafcff;/)
    expect(lightVariables).toMatch(/background-image:/)
    expect(lightVariables).toMatch(/#f7fbfd/)
    expect(authCss).toMatch(/:root:not\(\.dark\) \.pg-auth-dots \{[^}]*background-image:/s)
    expect(authCss).toMatch(/:root:not\(\.dark\) \.pg-auth-badge \{[^}]*background:\s*rgba\(255, 255, 255, 0\.86\)/s)
    expect(authCss).toMatch(/:root:not\(\.dark\) \.pg-auth-glow-a \{[^}]*background:/s)
    expect(authCss).toMatch(/\.pg-art-fill-cyan \{ fill: var\(--pg-art-cyan\); \}/)
    expect(authCss).toMatch(/\.pg-art-stop-cyan \{ stop-color: var\(--pg-art-cyan\); \}/)

    // Switching themes updates the root class immediately; artwork nodes stay mounted.
    await user.click(screen.getByRole('button', { name: 'Switch to light theme' }))
    expect(document.documentElement.classList.contains('dark')).toBe(false)
    expect(document.querySelector('.pg-auth-art-svg')).toBe(svg)
    expect(document.querySelectorAll('.pg-orbit')).toHaveLength(3)
    expect(document.querySelectorAll('.pg-particle')).toHaveLength(16)
    await user.click(screen.getByRole('button', { name: 'Switch to dark theme' }))
    expect(document.documentElement.classList.contains('dark')).toBe(true)
    expect(document.querySelector('.pg-auth-art-svg')).toBe(svg)

    // Reduced motion disables orbit, particle, wave, heartbeat and badge motion.
    const reduced = authCss.slice(authCss.indexOf('@media (prefers-reduced-motion: reduce)'))
    for (const selector of ['.pg-orbit', '.pg-particle', '.pg-node', '.pg-wave', '.pg-heartbeat-sweep', '.pg-heartbeat-dot', '.pg-wave-dot', '.pg-auth-badge']) {
      expect(reduced).toContain(selector)
    }
    expect(reduced).toMatch(/animation: none !important;/)
  })

  it('login: theme toggle still switches the card between dark and light', async () => {
    renderAuth()
    expect(document.documentElement.classList.contains('dark')).toBe(true)
    await user.click(screen.getByRole('button', { name: 'Switch to light theme' }))
    expect(document.documentElement.classList.contains('dark')).toBe(false)
    expect(screen.getByRole('button', { name: 'Switch to dark theme' })).toBeInTheDocument()
    expect(document.querySelector('.pg-auth-card')).not.toBeNull()
    await user.click(screen.getByRole('button', { name: 'Switch to dark theme' }))
    expect(document.documentElement.classList.contains('dark')).toBe(true)
  })

  it('register: submits the unchanged payload and navigates to login', async () => {
    register.mockResolvedValue({ data: { id: '2' } })
    renderAuth('/register')
    expect(screen.getByRole('heading', { name: 'Create your account' })).toBeInTheDocument()
    expect(screen.getByLabelText('Email')).toHaveAttribute('type', 'email')
    await user.type(screen.getByLabelText('Username'), 'bob_1')
    await user.type(screen.getByLabelText('Email'), 'bob@example.com')
    await user.type(screen.getByLabelText('Password'), 'password123')
    await user.click(screen.getByRole('button', { name: 'Create account' }))
    await waitFor(() => expect(register).toHaveBeenCalledWith({ username: 'bob_1', email: 'bob@example.com', password: 'password123' }))
    // Lands on the (stubbed-out-of-routes) login route with the welcome heading of the real page not rendered; navigation away from register is asserted:
    await waitFor(() => expect(screen.queryByRole('heading', { name: 'Create your account' })).toBeNull())
  })
})
