import { useEffect, useRef, useState } from 'react'
import { Link, NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom'
import {
  Activity,
  Bell,
  ChevronDown,
  FileText,
  HeartPulse,
  LayoutDashboard,
  LogOut,
  MailPlus,
  Menu,
  Monitor,
  Moon,
  Settings,
  Shield,
  ShieldAlert,
  ShieldCheck,
  Sun,
  TriangleAlert,
  Users,
  X,
} from 'lucide-react'
import { useAuth } from '../auth/AuthContext'
import { useTheme } from '../theme/ThemeContext'
import { calls } from '../api/endpoints'
import { isCanceledError } from '../api/client'

const navItems = [
  { to: '/dashboard', label: 'Dashboard', icon: LayoutDashboard },
  { to: '/monitors', label: 'Monitors', icon: Monitor },
  { to: '/incidents', label: 'Incidents', icon: TriangleAlert },
  { to: '/aiops', label: 'AIOps', icon: Activity },
  { to: '/notifications', label: 'Notifications', icon: Bell },
  { to: '/settings/notifications', label: 'Notification settings', icon: Bell },
  { to: '/settings', label: 'User settings', icon: Settings },
]

// Primary destinations live in the sidebar; settings pages stay reachable
// through the user menu so no route is lost.
const primaryItems = navItems.filter((item) => ['/dashboard', '/monitors', '/incidents', '/aiops', '/notifications'].includes(item.to))

function Navigation({ onNavigate }) {
  const { user } = useAuth()
  const adminItems = user?.role === 'admin' ? [
    { to: '/admin', label: 'Admin dashboard', icon: Shield },
    { to: '/admin/users', label: 'User management', icon: Users },
    { to: '/admin/health', label: 'System health', icon: HeartPulse },
    { to: '/admin/invitations', label: 'Admin invitations', icon: MailPlus },
    { to: '/admin/audit-logs', label: 'Audit logs', icon: FileText },
  ] : []
  const items = [...navItems, ...adminItems]
  return (
    <nav className="flex flex-1 flex-col gap-1" aria-label="Primary">
      {items.map(({ to, label, icon: Icon }) => (
        <NavLink
          key={to}
          to={to}
          onClick={onNavigate}
          className={({ isActive }) =>
            `group flex items-center gap-3 rounded-xl px-3 py-2.5 text-sm font-medium transition ${
              isActive
                ? 'bg-brand-50 text-brand-700 shadow-sm dark:bg-cyan-500/15 dark:text-cyan-200 dark:shadow-[inset_0_0_0_1px_rgba(34,211,238,0.25)]'
                : 'text-slate-600 hover:bg-slate-100 hover:text-slate-900 dark:text-slate-400 dark:hover:bg-slate-800 dark:hover:text-slate-100'
            }`
          }
        >
          <Icon className="h-4 w-4 transition group-hover:scale-105" aria-hidden="true" />
          {label}
        </NavLink>
      ))}
    </nav>
  )
}

/* Desktop sidebar navigation: same routes as the drawer, with a neon
   accent rail on the active item. */
function SidebarNavigation() {
  const { user } = useAuth()
  const adminItems = user?.role === 'admin' ? [
    { to: '/admin', label: 'Admin dashboard', icon: Shield },
    { to: '/admin/users', label: 'User management', icon: Users },
    { to: '/admin/health', label: 'System health', icon: HeartPulse },
    { to: '/admin/invitations', label: 'Admin invitations', icon: MailPlus },
    { to: '/admin/audit-logs', label: 'Audit logs', icon: FileText },
  ] : []
  const renderItem = ({ to, label, icon: Icon }) => (
    <NavLink
      key={to}
      to={to}
      end={to === '/admin'}
      className={({ isActive }) =>
        `group relative flex items-center gap-3 rounded-xl px-3 py-2.5 text-sm font-medium transition-all duration-200 ${
          isActive
            ? 'bg-cyan-500/10 text-cyan-700 shadow-[inset_0_0_0_1px_rgba(34,211,238,0.22)] dark:text-cyan-200'
            : 'text-slate-600 hover:bg-slate-100 hover:text-slate-900 dark:text-slate-400 dark:hover:bg-white/5 dark:hover:text-slate-100'
        }`
      }
    >
      {({ isActive }) => (
        <>
          <span
            aria-hidden="true"
            className={`absolute left-0 top-1/2 h-5 w-0.5 -translate-y-1/2 rounded-full bg-gradient-to-b from-emerald-400 to-cyan-400 transition-opacity duration-200 ${isActive ? 'opacity-100' : 'opacity-0'}`}
          />
          <Icon className="h-4 w-4 transition group-hover:scale-105" aria-hidden="true" />
          {label}
        </>
      )}
    </NavLink>
  )
  return (
    <nav className="mt-6 flex flex-col gap-1" aria-label="Primary">
      {primaryItems.map(renderItem)}
      {adminItems.length > 0 ? (
        <>
          <p className="mt-4 px-3 text-[10px] font-semibold uppercase tracking-[0.14em] text-slate-400">Administration</p>
          {adminItems.map(renderItem)}
        </>
      ) : null}
    </nav>
  )
}

function Brand() {
  return (
    <div className="flex items-center gap-2.5 px-1">
      <span className="rounded-xl bg-gradient-to-br from-cyan-400 to-blue-600 p-2 text-white shadow-[0_0_18px_rgba(34,211,238,0.35)]">
        <Activity className="h-5 w-5" aria-hidden="true" />
      </span>
      <div>
        <p className="text-base font-bold tracking-tight text-slate-900 dark:text-white">PulseGuard</p>
        <p className="text-[10px] font-medium uppercase tracking-[0.14em] text-slate-400">
          Monitor · Detect · Alert · Recover
        </p>
      </div>
    </div>
  )
}

function ThemeToggle({ compact = false }) {
  const { theme, toggleTheme } = useTheme()
  const dark = theme === 'dark'
  return (
    <button
      type="button"
      className={compact ? 'btn-secondary px-2.5' : 'btn-secondary w-full justify-start'}
      onClick={toggleTheme}
      aria-label={`Switch to ${dark ? 'light' : 'dark'} theme`}
      title={`Switch to ${dark ? 'light' : 'dark'} theme`}
    >
      {dark ? <Sun className="h-4 w-4" aria-hidden="true" /> : <Moon className="h-4 w-4" aria-hidden="true" />}
      {compact ? null : dark ? 'Light theme' : 'Dark theme'}
    </button>
  )
}

/* Desktop user menu (restored after the navigation reversion). The profile
   card is the accessible trigger; the menu holds the existing settings
   routes (Admin only for admins) and carries aria-current for the section
   the user is currently in. Logout stays a single visible control below. */
function UserMenu({ user }) {
  const location = useLocation()
  const [open, setOpen] = useState(false)
  const triggerRef = useRef(null)
  const menuRef = useRef(null)
  const inSettings = location.pathname === '/settings' || location.pathname.startsWith('/settings/')
  const inAdmin = location.pathname.startsWith('/admin')
  const initial = (user?.username || 'A').slice(0, 1).toUpperCase()

  useEffect(() => {
    if (!open) return undefined
    menuRef.current?.querySelector('[role="menuitem"]')?.focus()
    const onPointerDown = (event) => {
      if (menuRef.current?.contains(event.target) || triggerRef.current?.contains(event.target)) return
      setOpen(false)
    }
    document.addEventListener('mousedown', onPointerDown)
    return () => document.removeEventListener('mousedown', onPointerDown)
  }, [open])

  // Close after navigating (also keeps focus behaviour predictable).
  useEffect(() => { setOpen(false) }, [location.pathname])

  const onMenuKeyDown = (event) => {
    if (event.key === 'Escape') {
      event.stopPropagation()
      setOpen(false)
      triggerRef.current?.focus()
      return
    }
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return
    event.preventDefault()
    const items = [...(menuRef.current?.querySelectorAll('[role="menuitem"]') || [])]
    if (items.length === 0) return
    const index = items.indexOf(document.activeElement)
    const next = event.key === 'ArrowDown' ? (index + 1) % items.length : (index - 1 + items.length) % items.length
    items[next]?.focus()
  }

  const itemClass = (active) =>
    `flex w-full items-center gap-2 rounded-lg px-3 py-2 text-left text-sm transition-colors ${
      active
        ? 'bg-cyan-500/10 font-semibold text-cyan-700 dark:text-cyan-200'
        : 'text-slate-700 hover:bg-slate-100 dark:text-slate-200 dark:hover:bg-slate-800'
    }`

  return (
    <div className="relative">
      <button
        ref={triggerRef}
        type="button"
        onClick={() => setOpen((value) => !value)}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls="sidebar-user-menu"
        aria-label={`User menu for ${user?.username || 'account'}`}
        className={`flex w-full items-center gap-2 rounded-xl px-1 py-1.5 text-left transition ${
          inSettings
            ? 'bg-cyan-500/10 ring-1 ring-inset ring-cyan-400/25'
            : 'hover:bg-slate-100 dark:hover:bg-white/5'
        }`}
      >
        <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-gradient-to-br from-cyan-500/30 to-blue-600/30 text-xs font-bold text-cyan-700 ring-1 ring-inset ring-cyan-500/30 dark:text-cyan-200" aria-hidden="true">{initial}</span>
        <span className="min-w-0 flex-1">
          <span className="block truncate text-sm font-semibold text-slate-800 dark:text-slate-100">{user?.username || 'Account'}</span>
          <span className="block truncate text-xs text-slate-500 dark:text-slate-400">{user?.email}</span>
        </span>
        <ChevronDown className={`h-4 w-4 shrink-0 text-slate-400 transition-transform ${open ? 'rotate-180' : ''}`} aria-hidden="true" />
      </button>
      {open ? (
        <div
          ref={menuRef}
          id="sidebar-user-menu"
          role="menu"
          aria-label="User menu"
          onKeyDown={onMenuKeyDown}
          className="card-elevated absolute bottom-full left-0 z-50 mb-2 w-full min-w-56 p-1.5"
        >
          <Link
            role="menuitem"
            to="/settings"
            aria-current={location.pathname === '/settings' ? 'page' : undefined}
            className={itemClass(location.pathname === '/settings')}
          >
            <Settings className="h-4 w-4" aria-hidden="true" /> User settings
          </Link>
          <Link
            role="menuitem"
            to="/settings/notifications"
            aria-current={location.pathname.startsWith('/settings/notifications') ? 'page' : undefined}
            className={itemClass(location.pathname.startsWith('/settings/notifications'))}
          >
            <Bell className="h-4 w-4" aria-hidden="true" /> Notification settings
          </Link>
          {user?.role === 'admin' ? (
            <Link
              role="menuitem"
              to="/admin"
              aria-current={inAdmin ? 'page' : undefined}
              className={itemClass(inAdmin)}
            >
              <Shield className="h-4 w-4" aria-hidden="true" /> Admin
            </Link>
          ) : null}
        </div>
      ) : null}
    </div>
  )
}

function KillSwitchChip({ state }) {
  const base = 'inline-flex items-center gap-1.5 whitespace-nowrap rounded-full border px-2.5 py-1 text-[10px] font-semibold'
  if (state.status === 'loading') {
    return <span className={`${base} border-pg-border text-slate-500 dark:text-slate-400`}>Kill switch: …</span>
  }
  if (state.status === 'error') {
    return (
      <span className={`${base} border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300`} title="The remediation catalog could not be loaded; the kill-switch state is unknown, not assumed off.">
        <ShieldAlert className="h-3 w-3" aria-hidden="true" /> Kill switch: unknown
      </span>
    )
  }
  const active = state.catalog?.global_kill_switch_active === true
  const adapterReady = state.catalog?.real_execution_available === true
  return (
    <span
      className={`${base} ${active ? 'border-rose-500/40 bg-rose-500/10 text-rose-700 dark:text-rose-300' : 'border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'}`}
      title={adapterReady
        ? 'Docker restart adapter is configured. Real execution still requires an enabled real-mode policy, approval where required, and signing.'
        : 'Docker restart adapter is not configured: dry-run only. The kill switch is enforced server-side.'}
    >
      {active ? <ShieldAlert className="h-3 w-3" aria-hidden="true" /> : <ShieldCheck className="h-3 w-3" aria-hidden="true" />}
      {`Kill switch: ${active ? 'ON' : 'OFF'}`}
    </span>
  )
}

function OperationalChip({ state }) {
  const base = 'inline-flex items-center gap-1.5 whitespace-nowrap rounded-full border px-2.5 py-1 text-[10px] font-semibold'
  if (state.status === 'loading') {
    return <span className={`${base} border-pg-border text-slate-500 dark:text-slate-400`}>Status: …</span>
  }
  if (state.status === 'error') {
    return <span className={`${base} border-pg-border text-slate-500 dark:text-slate-400`} title="Monitor status could not be loaded.">Status: unavailable</span>
  }
  const { operational, total } = state
  const tone = total === 0
    ? 'border-pg-border text-slate-500 dark:text-slate-400'
    : operational === total
      ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
      : operational === 0
        ? 'border-rose-500/40 bg-rose-500/10 text-rose-700 dark:text-rose-300'
        : 'border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300'
  return (
    <span className={`${base} ${tone}`} title="Operational monitors from your owner-scoped monitor list.">
      <span className="h-1.5 w-1.5 rounded-full bg-current" aria-hidden="true" />
      <span className="pg-tabular">{operational}/{total}</span> Operational
    </span>
  )
}

export default function Layout() {
  const [mobileOpen, setMobileOpen] = useState(false)
  const [loggingOut, setLoggingOut] = useState(false)
  const [opsState, setOpsState] = useState({ status: 'loading' })
  const [catalogState, setCatalogState] = useState({ status: 'loading' })
  const { user, logout } = useAuth()
  const navigate = useNavigate()
  const drawerRef = useRef(null)
  const closeRef = useRef(null)
  const triggerRef = useRef(null)
  // Synchronous guard: a second click in the same tick (before
  // `loggingOut` re-renders the disabled button) must not revoke or
  // navigate twice.
  const logoutInFlight = useRef(false)

  // Chips reuse the existing cached GETs (monitor list TTL, catalog 60s),
  // so this adds no redundant network traffic within the cache window.
  useEffect(() => {
    const controller = new AbortController()
    calls.listMonitors({}, { signal: controller.signal }).then((response) => {
      const list = response.data || []
      setOpsState({ status: 'ok', total: list.length, operational: list.filter((m) => m.status === 'UP').length })
    }).catch((err) => { if (!isCanceledError(err)) setOpsState({ status: 'error' }) })
    calls.remediationCatalog({ signal: controller.signal }).then((response) => {
      setCatalogState({ status: 'ok', catalog: response.data })
    }).catch((err) => { if (!isCanceledError(err)) setCatalogState({ status: 'error' }) })
    return () => controller.abort()
  }, [])

  useEffect(() => {
    if (!mobileOpen) return undefined
    const previous = document.activeElement
    closeRef.current?.focus()

    const onKeyDown = (event) => {
      if (event.key === 'Escape') {
        setMobileOpen(false)
        return
      }
      if (event.key !== 'Tab' || !drawerRef.current) return
      const focusable = drawerRef.current.querySelectorAll(
        'a[href], button:not([disabled]), input, select, textarea, [tabindex]:not([tabindex="-1"])',
      )
      if (focusable.length === 0) return
      const first = focusable[0]
      const last = focusable[focusable.length - 1]
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault()
        last.focus()
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault()
        first.focus()
      }
    }
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('keydown', onKeyDown)
      if (previous instanceof HTMLElement) previous.focus()
    }
  }, [mobileOpen])

  const handleLogout = () => {
    if (logoutInFlight.current) return
    logoutInFlight.current = true
    setLoggingOut(true)
    // AuthContext.logout() clears the local session (token, identity,
    // request cache) synchronously before it starts the best-effort
    // server revocation. Never await that revoke here: navigation must
    // not depend on the network, and a late completion must not
    // navigate away from (or clear) a newer session.
    try {
      Promise.resolve(logout()).catch(() => {})
    } catch {
      // Local clearing is owned by AuthContext; navigation still proceeds.
    }
    navigate('/', { replace: true })
  }

  return (
    <div className="min-h-screen bg-slate-50 dark:bg-obsidian-950">
      {/* Desktop vertical sidebar (lg+). Mobile keeps the header + drawer. */}
      <aside className="fixed inset-y-0 left-0 z-40 hidden w-64 flex-col overflow-y-auto border-r border-pg-border bg-white/95 px-4 py-5 backdrop-blur lg:flex dark:bg-obsidian-900/85">
        <Link to="/dashboard" aria-label="PulseGuard dashboard">
          <Brand />
        </Link>
        <p className="mt-2 px-1 text-[10px] font-medium uppercase tracking-[0.14em] text-slate-400">
          Workspace · {user?.username || 'Account'}
        </p>

        <SidebarNavigation />

        <div className="mt-auto space-y-3 border-t border-pg-border pt-4">
          <div className="flex flex-col items-start gap-2">
            <KillSwitchChip state={catalogState} />
            <OperationalChip state={opsState} />
          </div>
          <ThemeToggle />
          <UserMenu user={user} />
          <button type="button" className="btn-secondary w-full justify-start" onClick={handleLogout} disabled={loggingOut}>
            <LogOut className="h-4 w-4" aria-hidden="true" /> {loggingOut ? 'Signing out…' : 'Log out'}
          </button>
        </div>
      </aside>

      <header className="sticky top-0 z-30 flex items-center justify-between border-b border-slate-200 bg-white/85 px-4 py-3 backdrop-blur lg:hidden dark:border-slate-800 dark:bg-slate-900/85">
        <Brand />
        <div className="flex items-center gap-2">
          <ThemeToggle compact />
          <button ref={triggerRef} type="button" className="btn-secondary px-2.5" onClick={() => setMobileOpen(true)} aria-label="Open navigation" aria-expanded={mobileOpen}>
            <Menu className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>
      </header>

      {mobileOpen ? (
        <div className="fixed inset-0 z-50 lg:hidden">
          <div className="absolute inset-0 bg-slate-950/50 backdrop-blur-sm" onClick={() => setMobileOpen(false)} role="presentation" />
          <aside
            ref={drawerRef}
            className="absolute inset-y-0 left-0 flex w-72 flex-col overflow-y-auto bg-white px-4 py-5 shadow-2xl dark:bg-slate-900"
            role="dialog"
            aria-modal="true"
            aria-label="Primary navigation"
          >
            <div className="mb-6 flex items-center justify-between">
              <Brand />
              <button ref={closeRef} type="button" className="btn-secondary px-2.5" onClick={() => setMobileOpen(false)} aria-label="Close navigation">
                <X className="h-4 w-4" aria-hidden="true" />
              </button>
            </div>
            <Navigation onNavigate={() => setMobileOpen(false)} />
            <div className="mt-4 space-y-2 border-t border-slate-200 pt-4 dark:border-slate-800">
              <ThemeToggle />
              <button type="button" className="btn-secondary w-full justify-start" onClick={handleLogout} disabled={loggingOut}>
                <LogOut className="h-4 w-4" aria-hidden="true" /> {loggingOut ? 'Signing out…' : 'Log out'}
              </button>
            </div>
          </aside>
        </div>
      ) : null}

      <div className="lg:pl-64">
        <main className="mx-auto w-full max-w-7xl px-4 py-6 sm:px-6 lg:px-8 lg:py-8">
          <Outlet />
        </main>
      </div>
    </div>
  )
}
