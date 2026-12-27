import { useEffect, useRef, useState } from 'react'

/* Local SVG donut for the dashboard monitor-status card. Recharts' Pie
   restarts its mount animation on data changes and cannot tween stable
   segment arcs between values, so this small component uses pathLength=100
   circles whose stroke-dasharray/dashoffset transition in CSS. Data still
   comes exclusively from donutSegments() over the real dashboard counts. */

const TONES = { UP: 'up', DOWN: 'down', PAUSED: 'paused' }
const REDUCED_QUERY = '(prefers-reduced-motion: reduce)'
const RADIUS = 56
const STROKE = 18
const GAP = 1.5

function prefersReducedMotion() {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return true
  return window.matchMedia(REDUCED_QUERY).matches
}

function plural(count, word) {
  return `${count} ${word}${count === 1 ? '' : 's'}`
}

/* Counts up only when the total genuinely changes and motion is allowed.
   Initial render (and jsdom/reduced motion) shows the exact value. */
function AnimatedTotal({ value }) {
  const [display, setDisplay] = useState(value)
  const previous = useRef(value)
  useEffect(() => {
    const from = previous.current
    previous.current = value
    if (from === value || typeof value !== 'number') {
      setDisplay(value)
      return undefined
    }
    const motionOk =
      typeof window !== 'undefined' &&
      typeof window.matchMedia === 'function' &&
      !window.matchMedia(REDUCED_QUERY).matches &&
      typeof requestAnimationFrame === 'function'
    if (!motionOk) {
      setDisplay(value)
      return undefined
    }
    const start = performance.now()
    const duration = 520
    let raf = 0
    const tick = (now) => {
      const k = Math.min(1, (now - start) / duration)
      setDisplay(Math.round(from + (value - from) * (1 - Math.pow(1 - k, 3))))
      if (k < 1) raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [value])
  return <>{typeof display === 'number' && Number.isFinite(display) ? Math.round(display) : display}</>
}

export default function StatusDonut({ entries = [], total = 0, denominator = total }) {
  const [activeKey, setActiveKey] = useState(null)
  const [entered, setEntered] = useState(() => prefersReducedMotion())

  useEffect(() => {
    if (entered) return undefined
    if (typeof requestAnimationFrame !== 'function') {
      setEntered(true)
      return undefined
    }
    // Two frames guarantee the zero-length arcs are painted before the
    // transition to the real proportions starts.
    let raf2 = 0
    const raf1 = requestAnimationFrame(() => {
      raf2 = requestAnimationFrame(() => setEntered(true))
    })
    return () => {
      cancelAnimationFrame(raf1)
      cancelAnimationFrame(raf2)
    }
  }, [entered])

  const knownEntries = entries.filter((entry) => entry.known)
  const positiveCount = knownEntries.filter((entry) => entry.value > 0).length
  const gap = positiveCount > 1 ? GAP : 0
  let cursor = 0
  const arcs = knownEntries.map((entry) => {
    const percentage = denominator > 0 ? (entry.value / denominator) * 100 : 0
    const start = cursor
    cursor += percentage
    const length = entry.value > 0 ? Math.max(0, percentage - gap) : 0
    return {
      key: entry.key,
      name: entry.name,
      value: entry.value,
      percentage,
      tone: TONES[entry.key] || 'paused',
      start,
      length,
    }
  })

  const summary = entries
    .map((entry) => {
      if (!entry.known) return `${entry.name}: unknown`
      const pct = denominator > 0 && typeof entry.percentage === 'number' ? ` (${entry.percentage.toFixed(1)}%)` : ''
      return `${entry.name}: ${entry.value}${pct}`
    })
    .join(', ')

  const setActive = (key) => setActiveKey((current) => (current === key ? current : key))
  const clearActive = (key) => setActiveKey((current) => (current === key ? null : current))

  return (
    <div className="pg-donut-layout">
      <div className="pg-donut-chart">
        <svg
          viewBox="0 0 160 160"
          className="pg-donut-svg"
          role="img"
          aria-label={`Monitor status distribution chart. Total ${plural(total, 'monitor')}. ${summary}.`}
        >
          <circle className="pg-donut-track" cx="80" cy="80" r={RADIUS} fill="none" strokeWidth={STROKE} />
          <g transform="rotate(-90 80 80)">
            {arcs.map((arc) => {
              const drawn = entered ? arc.length : 0
              const active = activeKey === arc.key
              const dimmed = Boolean(activeKey) && !active
              return (
                <circle
                  key={arc.key}
                  cx="80"
                  cy="80"
                  r={RADIUS}
                  fill="none"
                  pathLength="100"
                  strokeWidth={STROKE}
                  strokeLinecap="butt"
                  className={`pg-donut-segment pg-donut-seg-${arc.tone}${active ? ' is-active' : ''}${dimmed ? ' is-dimmed' : ''}`}
                  strokeDasharray={`${drawn} ${100 - drawn}`}
                  strokeDashoffset={-arc.start}
                  onMouseEnter={() => setActive(arc.key)}
                  onMouseLeave={() => clearActive(arc.key)}
                />
              )
            })}
          </g>
        </svg>
        <div className="pg-donut-center">
          <span className="pg-donut-total pg-tabular">
            <AnimatedTotal value={total} />
          </span>
          <span className="pg-donut-total-label">monitors</span>
        </div>
      </div>

      <ul className="pg-donut-legend" aria-label="Monitor status legend">
        {entries.map((entry) => {
          const tone = TONES[entry.key] || 'paused'
          const active = activeKey === entry.key
          const pct = entry.known && denominator > 0 && typeof entry.percentage === 'number' ? entry.percentage.toFixed(1) : null
          const countText = entry.known ? plural(entry.value, 'monitor') : 'count unknown'
          return (
            <li key={entry.key}>
              <button
                type="button"
                className={`pg-donut-legend-item${active ? ' is-active' : ''}`}
                aria-label={`${entry.name}: ${countText}${pct != null ? `, ${pct}%` : ''}`}
                onMouseEnter={() => setActive(entry.key)}
                onMouseLeave={() => clearActive(entry.key)}
                onFocus={() => setActive(entry.key)}
                onBlur={() => clearActive(entry.key)}
              >
                <span className={`pg-donut-legend-dot pg-donut-dot-${tone}`} aria-hidden="true" />
                <span className="pg-donut-legend-name">{entry.name}</span>
                <span className="pg-donut-legend-value pg-tabular">
                  <span className="pg-donut-legend-count">{entry.known ? entry.value : 'Unknown'}</span>
                  {pct != null ? <span className="pg-donut-legend-pct">({pct}%)</span> : null}
                </span>
              </button>
            </li>
          )
        })}
      </ul>
    </div>
  )
}
