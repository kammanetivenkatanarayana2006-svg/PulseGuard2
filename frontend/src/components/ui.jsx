import { forwardRef, useEffect, useId, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { ChevronDown } from 'lucide-react'

/* Prompt 3 design system primitives. Thin, accessible wrappers around the
   shared .btn/.input/.card classes so pages stop duplicating styles.
   Existing components (MetricCard, PageHeader, States, ConfirmDialog)
   remain supported and are re-exported conceptually via aliases below. */

export function Button({ variant = 'primary', type = 'button', className = '', ...props }) {
  const cls = { primary: 'btn-primary', secondary: 'btn-secondary', danger: 'btn-danger', ghost: 'btn-ghost' }[variant] || 'btn-primary'
  return <button type={type} className={`${cls} ${className}`} {...props} />
}

export const Input = forwardRef(function Input({ className = '', ...props }, ref) {
  return <input ref={ref} className={`input ${className}`} {...props} />
})

export function Field({ label, hint, error, htmlFor, children }) {
  return (
    <div>
      {label ? <label className="label" htmlFor={htmlFor}>{label}</label> : null}
      {children}
      {error ? <p className="hint !text-rose-600" role="alert">{error}</p> : hint ? <p className="hint">{hint}</p> : null}
    </div>
  )
}

export function Select({ className = '', children, ...props }) {
  return (
    <span className="relative block">
      <select className={`input appearance-none pr-9 ${className}`} {...props}>{children}</select>
      <ChevronDown className="pointer-events-none absolute right-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" aria-hidden="true" />
    </span>
  )
}

export function Card({ className = '', children, ...props }) {
  return <section className={`card ${className}`} {...props}>{children}</section>
}

const badgeTones = {
  success: 'bg-emerald-50 text-emerald-700 ring-emerald-200 dark:bg-emerald-500/10 dark:text-emerald-300 dark:ring-emerald-500/30',
  danger: 'bg-rose-50 text-rose-700 ring-rose-200 dark:bg-rose-500/10 dark:text-rose-300 dark:ring-rose-500/30',
  warning: 'bg-amber-50 text-amber-700 ring-amber-200 dark:bg-amber-500/10 dark:text-amber-300 dark:ring-amber-500/30',
  neutral: 'bg-slate-100 text-slate-600 ring-slate-200 dark:bg-slate-500/10 dark:text-slate-300 dark:ring-slate-500/30',
  info: 'bg-brand-50 text-brand-700 ring-brand-200 dark:bg-brand-500/10 dark:text-brand-200 dark:ring-brand-500/30',
}

export function Badge({ tone = 'neutral', dot = false, className = '', children }) {
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-semibold ring-1 ring-inset ${badgeTones[tone] || badgeTones.neutral} ${className}`}>
      {dot ? <span className="h-1.5 w-1.5 rounded-full bg-current" aria-hidden="true" /> : null}
      {children}
    </span>
  )
}

const statusMap = {
  UP: ['success', 'Operational'], DOWN: ['danger', 'Down'], PAUSED: ['neutral', 'Paused'],
  OPEN: ['danger', 'Open'], RESOLVED: ['success', 'Resolved'], SENT: ['success', 'Sent'],
  FAILED: ['danger', 'Failed'], PENDING: ['warning', 'Pending'],
}

export function StatusIndicator({ status, label }) {
  const value = String(status || 'UNKNOWN').toUpperCase()
  const [tone, defaultLabel] = statusMap[value] || ['neutral', value]
  return <Badge tone={tone} dot>{label || defaultLabel}</Badge>
}

/* Minimal tooltip: accessible via title + aria-label on the trigger. */
export function Tooltip({ label, children }) {
  return <span title={label} aria-label={label}>{children}</span>
}

/* Accessible dropdown menu (user profile etc.). Closes on Escape/outside. */
export function Dropdown({ trigger, children, align = 'right' }) {
  const [open, setOpen] = useState(false)
  const ref = useRef(null)
  const id = useId()
  useEffect(() => {
    if (!open) return undefined
    const onDown = (e) => { if (ref.current && !ref.current.contains(e.target)) setOpen(false) }
    const onKey = (e) => { if (e.key === 'Escape') setOpen(false) }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey)
    return () => { document.removeEventListener('mousedown', onDown); document.removeEventListener('keydown', onKey) }
  }, [open])
  return (
    <div className="relative" ref={ref}>
      <button type="button" aria-haspopup="menu" aria-expanded={open} aria-controls={id} onClick={() => setOpen((v) => !v)} className="btn-ghost px-2.5">
        {trigger}<ChevronDown className="h-4 w-4" aria-hidden="true" />
      </button>
      {open ? (
        <div id={id} role="menu" className={`card-elevated absolute z-50 mt-2 min-w-52 p-1.5 ${align === 'right' ? 'right-0' : 'left-0'}`} onClick={() => setOpen(false)}>
          {children}
        </div>
      ) : null}
    </div>
  )
}

export function SectionHeader({ title, description, actions }) {
  return (
    <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
      <div>
        <h2 className="section-title">{title}</h2>
        {description ? <p className="mt-0.5 text-sm text-slate-500">{description}</p> : null}
      </div>
      {actions ? <div className="flex flex-wrap gap-2">{actions}</div> : null}
    </div>
  )
}

/* Generic dialog shell with focus trap; ConfirmDialog builds on the same
   pattern for destructive confirmations. */
export function Dialog({ open, title, onClose, children }) {
  const ref = useRef(null)
  const titleId = useId()
  useEffect(() => {
    if (!open) return undefined
    const prev = document.activeElement
    ref.current?.querySelector('button,input,[href]')?.focus?.()
    const onKey = (e) => {
      if (e.key === 'Escape') { onClose?.(); return }
      if (e.key !== 'Tab' || !ref.current) return
      const f = ref.current.querySelectorAll('button:not([disabled]),[href],input,select,textarea,[tabindex]:not([tabindex="-1"])')
      if (!f.length) return
      if (e.shiftKey && document.activeElement === f[0]) { e.preventDefault(); f[f.length - 1].focus() }
      else if (!e.shiftKey && document.activeElement === f[f.length - 1]) { e.preventDefault(); f[0].focus() }
    }
    document.addEventListener('keydown', onKey)
    return () => { document.removeEventListener('keydown', onKey); if (prev instanceof HTMLElement) prev.focus() }
  }, [open, onClose])
  if (!open) return null
  // Portal to <body> so fixed positioning is viewport-relative even when
  // rendered inside a backdrop-filtered glass card.
  return createPortal(
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/60 p-4 backdrop-blur-sm" role="presentation" onClick={onClose}>
      <div ref={ref} role="dialog" aria-modal="true" aria-labelledby={titleId} className="card pg-dialog-panel w-full max-w-md animate-[dialog-in_.16s_ease-out] p-5" onClick={(e) => e.stopPropagation()}>
        <h2 id={titleId} className="text-lg font-semibold text-slate-900 dark:text-slate-100">{title}</h2>
        <div className="mt-3">{children}</div>
      </div>
    </div>,
    document.body,
  )
}
