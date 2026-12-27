import { useState } from 'react'
import { LatencyTooltip } from './LatencyTooltip'
import { formatMs } from './format'

/* Series presentation metadata: which data key each legend key maps to,
   and the display name used in tooltips. */
const SERIES = [
  { key: 'average', dataKey: 'avg_latency_ms', name: 'Average' },
  { key: 'p95', dataKey: 'p95_latency_ms', name: 'P95' },
]

/* Smooth path through points using the Catmull-Rom spline converted to
   cubic Béziers. Keeps monotone-ish flow without flattening real
   discontinuities. */
function smoothPath(points) {
  if (points.length === 0) return ''
  if (points.length === 1) return `M ${points[0][0]},${points[0][1]}`
  let d = `M ${points[0][0]},${points[0][1]}`
  for (let i = 0; i < points.length - 1; i++) {
    const p0 = points[i - 1] || points[i]
    const p1 = points[i]
    const p2 = points[i + 1]
    const p3 = points[i + 2] || points[i + 1]
    const c1x = p1[0] + (p2[0] - p0[0]) / 6
    const c1y = p1[1] + (p2[1] - p0[1]) / 6
    const c2x = p2[0] - (p3[0] - p1[0]) / 6
    const c2y = p2[1] - (p3[1] - p1[1]) / 6
    d += ` C ${c1x.toFixed(2)},${c1y.toFixed(2)} ${c2x.toFixed(2)},${c2y.toFixed(2)} ${p2[0].toFixed(2)},${p2[1].toFixed(2)}`
  }
  return d
}

/* Simple "nice" tick selection between min and max. */
function niceTicks(min, max, count = 4) {
  const span = max - min
  if (span <= 0) return [min]
  const step0 = span / count
  const mag = Math.pow(10, Math.floor(Math.log10(step0)))
  const norm = step0 / mag
  const step = (norm >= 5 ? 10 : norm >= 2 ? 5 : norm >= 1 ? 2 : 1) * mag
  const start = Math.ceil(min / step) * step
  const ticks = []
  for (let v = start; v <= max + step * 1e-6; v += step) ticks.push(Number(v.toFixed(6)))
  return ticks
}

/**
 * Custom SVG latency chart for the Dashboard "24-Hour Latency Distribution".
 * Design language (Reference 2): dark plot surface, subtle horizontal and
 * vertical grid lines, smooth teal/cyan lines with an elegant glow,
 * gradient-filled area below each line, readable Y-axis latency values,
 * small X-axis time labels, hover tooltip with real values only (null
 * series are omitted, never zeroed), and gaps where no measurements exist.
 *
 * Missing buckets (null avg/p95) are never bridged: each run of consecutive
 * measured buckets forms its own segment.
 */
export default function LatencyChartSvg({ data, visibleSeries, theme, colors, width, height = 288, interval = 1 }) {
  const [hoverIndex, setHoverIndex] = useState(null)

  const margin = { top: 14, right: 14, bottom: 26, left: 56 }
  const plotWidth = Math.max(0, width - margin.left - margin.right)
  const plotHeight = Math.max(0, height - margin.top - margin.bottom)
  const n = data.length

  if (!width || width <= 0 || n === 0) return null

  const xAt = (i) => (n > 1 ? margin.left + (i / (n - 1)) * plotWidth : margin.left + plotWidth / 2)
  const bottomY = margin.top + plotHeight

  // Collect the values of the visible series to derive the Y scale.
  const values = []
  for (const s of SERIES) {
    if (!visibleSeries[s.key]) continue
    for (const b of data) {
      const v = b[s.dataKey]
      if (typeof v === 'number' && Number.isFinite(v)) values.push(v)
    }
  }
  if (values.length === 0) return null

  let yMin = Math.min(...values)
  let yMax = Math.max(...values)
  if (yMax - yMin < 1e-9) { yMin -= 1; yMax += 1 }
  const span = yMax - yMin
  yMin -= span * 0.15
  yMax += span * 0.15
  const yAt = (v) => margin.top + plotHeight - ((v - yMin) / (yMax - yMin)) * plotHeight
  const ticks = niceTicks(yMin, yMax, 4)

  // Build one line path + area path per visible series, split into runs
  // at null buckets so missing hours stay gaps.
  const seriesPaths = []
  for (const s of SERIES) {
    if (!visibleSeries[s.key]) continue
    const color = colors && colors[s.key] ? colors[s.key] : theme.series[4]
    const runs = []
    let current = []
    for (let i = 0; i < n; i++) {
      const v = data[i][s.dataKey]
      if (typeof v === 'number' && Number.isFinite(v)) {
        current.push([xAt(i), yAt(v)])
      } else if (current.length) {
        runs.push(current)
        current = []
      }
    }
    if (current.length) runs.push(current)
    if (runs.length === 0) continue
    const linePath = runs.map((r) => smoothPath(r)).join(' ')
    const areaPath = runs
      .map((r) => {
        const line = smoothPath(r)
        return `${line} L ${r[r.length - 1][0]},${bottomY} L ${r[0][0]},${bottomY} Z`
      })
      .join(' ')
    const areaId = `pgLatArea_${s.key}`
    const lineId = `pgLatLine_${s.key}`
    seriesPaths.push({ key: s.key, name: s.name, color, linePath, areaPath, areaId, lineId })
  }

  // X-axis label thinning via the tickIntervalForWidth semantics: the
  // caller passes the interval; labels appear every `interval` buckets.
  const labelEvery = Math.max(1, interval || 1)

  // Hover handling: nearest bucket index from the pointer x position.
  const handleMouseMove = (event) => {
    const rect = event.currentTarget.getBoundingClientRect()
    if (rect.width === 0) return
    const ratio = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width))
    const index = Math.round(ratio * (n - 1))
    setHoverIndex(Math.max(0, Math.min(n - 1, index)))
  }

  // Tooltip payload for the hovered bucket: one entry per visible series
  // (value may be null); LatencyTooltip keeps only genuine numeric values
  // and shows "No measured checks this hour." when the bucket has none.
  const hoveredPayload = []
  if (hoverIndex !== null && data[hoverIndex]) {
    for (const s of SERIES) {
      if (!visibleSeries[s.key]) continue
      const v = data[hoverIndex][s.dataKey]
      hoveredPayload.push({
        dataKey: s.key,
        name: s.name,
        value: v,
        color: seriesPaths.find((p) => p.key === s.key)?.color || '#22d3ee',
        payload: { bucket: data[hoverIndex].bucket },
      })
    }
  }

  const tooltipLeft = hoverIndex !== null && data[hoverIndex] ? Math.min(Math.max(xAt(hoverIndex) - 90, 4), Math.max(4, width - 200)) : 0

  return (
    <div className="relative w-full" style={{ height }} onMouseMove={handleMouseMove} onMouseLeave={() => setHoverIndex(null)}>
      <svg
        width={width}
        height={height}
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label="24-Hour Latency Distribution chart"
        style={{ display: 'block', overflow: 'visible' }}
      >
        <defs>
          <filter id="pgLatGlow" x="-20%" y="-20%" width="140%" height="140%">
            <feGaussianBlur stdDeviation="2.5" result="blur" />
            <feMerge>
              <feMergeNode in="blur" />
              <feMergeNode in="SourceGraphic" />
            </feMerge>
          </filter>
          {seriesPaths.map((p) => (
            <linearGradient key={p.areaId} id={p.areaId} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor={p.color} stopOpacity={0.26} />
              <stop offset="100%" stopColor={p.color} stopOpacity={0.02} />
            </linearGradient>
          ))}
        </defs>

        {/* Dark plot surface */}
        <rect x={margin.left} y={margin.top} width={plotWidth} height={plotHeight} rx={10} fill="rgba(2, 6, 23, 0.55)" />

        {/* Horizontal grid lines at each Y tick */}
        {ticks.map((t) => {
          const y = yAt(t)
          return (
            <line key={`gh-${t}`} x1={margin.left} y1={y} x2={margin.left + plotWidth} y2={y} stroke={theme.grid} strokeDasharray="4 4" strokeWidth={1} />
          )
        })}
        {/* Vertical grid lines, thinned for wide charts */}
        {Array.from({ length: n }, (_, i) => i).filter((i) => i % labelEvery === 0).map((i) => (
          <line key={`gv-${i}`} x1={xAt(i)} y1={margin.top} x2={xAt(i)} y2={margin.top + plotHeight} stroke={theme.grid} strokeDasharray="4 4" strokeWidth={1} />
        ))}

        {/* Y axis: readable latency values */}
        {ticks.map((t) => (
          <g key={`gy-${t}`}>
            <text x={margin.left - 8} y={yAt(t) + 4} textAnchor="end" dominantBaseline="middle" fontSize={11} fill={theme.tick}>
              {formatMs(t)}
            </text>
          </g>
        ))}
        {/* X axis: small time labels */}
        {Array.from({ length: n }, (_, i) => i).filter((i) => i % labelEvery === 0).map((i) => (
          <text key={`gx-${i}`} x={xAt(i)} y={height - 8} textAnchor="middle" fontSize={11} fill={theme.tick}>
            {data[i]?.label || ''}
          </text>
        ))}

        {/* Area fills (gradient below each line) */}
        {seriesPaths.map((p) => (
          <path key={p.areaId} d={p.areaPath} fill={`url(#${p.areaId})`} />
        ))}

        {/* Lines with glow; gaps preserved at null buckets */}
        {seriesPaths.map((p) => (
          <path key={p.lineId} d={p.linePath} fill="none" stroke={p.color} strokeWidth={p.key === 'average' ? 2.5 : 1.75} strokeLinecap="round" strokeLinejoin="round" filter="url(#pgLatGlow)" />
        ))}

        {/* Hover guide + point markers */}
        {hoverIndex !== null && (
          <g>
            <line x1={xAt(hoverIndex)} y1={margin.top} x2={xAt(hoverIndex)} y2={margin.top + plotHeight} stroke={theme.cursor} strokeWidth={1} strokeDasharray="3 3" />
            {seriesPaths.map((p) => {
              const v = data[hoverIndex] ? data[hoverIndex][SERIES.find((s) => s.key === p.key).dataKey] : null
              if (typeof v !== 'number' || !Number.isFinite(v)) return null
              const y = yAt(v)
              return <circle key={`pt-${p.key}`} cx={xAt(hoverIndex)} cy={y} r={4} fill={p.color} stroke="#0b1220" strokeWidth={2} />
            })}
          </g>
        )}
      </svg>
      {hoverIndex !== null ? (
        <div
          style={{
            position: 'absolute',
            left: tooltipLeft,
            top: margin.top + 8,
            pointerEvents: 'none',
          }}
        >
          <LatencyTooltip active payload={hoveredPayload} theme={theme} />
        </div>
      ) : null}
    </div>
  )
}
