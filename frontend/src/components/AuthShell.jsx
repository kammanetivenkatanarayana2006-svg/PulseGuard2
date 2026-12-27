import { Link } from 'react-router-dom'
import { Moon, Sun } from 'lucide-react'
import { useTheme } from '../theme/ThemeContext'
import AuthHeroArt from './AuthHeroArt'

/* Shared full-screen split layout for the public auth pages.
   Presentation only: the left panel is decorative/illustrative and makes
   no live-telemetry claims; the password/OTP switch is plain navigation
   between the two existing routes. All auth form logic stays in the
   page components. */

function BrandMark({ className = '' }) {
  return (
    <Link to="/" className={`pg-auth-brand ${className}`} aria-label="PulseGuard home">
      <span className="pg-auth-logo">
        <svg viewBox="0 0 24 24" className="h-6 w-6" aria-hidden="true">
          <defs>
            <linearGradient id="pgAuthLogoStroke" x1="0" y1="0" x2="1" y2="1">
              <stop offset="0%" stopColor="#38F5C5" />
              <stop offset="55%" stopColor="#19E6DF" />
              <stop offset="100%" stopColor="#328CFF" />
            </linearGradient>
          </defs>
          <path
            d="M2 12h4l2.5-6 3 12 2.5-6H22"
            fill="none"
            stroke="url(#pgAuthLogoStroke)"
            strokeWidth="2"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      </span>
      <span className="pg-auth-brand-name">PulseGuard</span>
    </Link>
  )
}

function AuthModeTabs({ activeTab }) {
  const tabs = [
    { key: 'password', label: 'Password Login', to: '/login' },
    { key: 'otp', label: 'Email OTP', to: '/login/otp' },
  ]
  const activeIndex = Math.max(0, tabs.findIndex((tab) => tab.key === activeTab))
  return (
    <nav className="pg-auth-tabs" aria-label="Sign-in method">
      <span
        aria-hidden="true"
        className="pg-auth-tab-indicator"
        style={{ transform: `translateX(${activeIndex * 100}%)` }}
      />
      {tabs.map(({ key, label, to }) => {
        const active = activeTab === key
        return (
          <Link
            key={key}
            to={to}
            aria-current={active ? 'page' : undefined}
            className={`pg-auth-tab ${active ? 'is-active' : ''}`}
          >
            {label}
          </Link>
        )
      })}
    </nav>
  )
}

export default function AuthShell({ children, activeTab = null, title, subtitle }) {
  const { theme, toggleTheme } = useTheme()
  const dark = theme === 'dark'
  return (
    <div className="pg-auth-shell">
      <aside className="pg-auth-visual" aria-label="Illustrative artwork, not live telemetry">
        <div className="pg-auth-dots" aria-hidden="true" />
        <div className="pg-auth-glow pg-auth-glow-a" aria-hidden="true" />
        <div className="pg-auth-glow pg-auth-glow-b" aria-hidden="true" />
        <div className="pg-auth-visual-inner">
          <AuthHeroArt />
        </div>
        <p className="pg-auth-visual-note">Illustrative artwork — not live telemetry</p>
      </aside>

      <main className="pg-auth-main">
        <button
          type="button"
          className="pg-auth-theme"
          onClick={toggleTheme}
          aria-label={`Switch to ${dark ? 'light' : 'dark'} theme`}
        >
          {dark ? <Sun className="h-4 w-4" aria-hidden="true" /> : <Moon className="h-4 w-4" aria-hidden="true" />}
        </button>

        <div className="pg-auth-card">
          <BrandMark className="pg-auth-brand-center" />
          {title ? <h1 className="pg-auth-title">{title}</h1> : null}
          {subtitle ? <p className="pg-auth-subtitle">{subtitle}</p> : null}
          {activeTab ? (
            <div className="mt-5">
              <AuthModeTabs activeTab={activeTab} />
            </div>
          ) : (
            <div className="mt-5" />
          )}
          {children}
        </div>
      </main>
    </div>
  )
}
