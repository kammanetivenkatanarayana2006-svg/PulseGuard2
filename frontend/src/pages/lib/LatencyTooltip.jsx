import { formatDateTime } from './format'

/* Accessible tooltip: exact bucket timestamp and only the values that
   genuinely exist for that hour (null series are omitted, never zeroed). */
export function LatencyTooltip({ active, payload, theme }) {
  if (!active || !payload?.length) return null
  const bucket = payload[0]?.payload
  if (!bucket) return null
  const rows = payload.filter((item) => typeof item.value === 'number' && Number.isFinite(item.value))
  return (
    <div className="rounded-xl border px-3 py-2 text-xs shadow-lg" style={{ backgroundColor: theme.tooltipBg, borderColor: theme.tooltipBorder, color: theme.tooltipText }}>
      <p className="pg-tabular font-semibold">{formatDateTime(bucket.bucket)}</p>
      {rows.length === 0 ? (
        <p className="mt-1 opacity-70">No measured checks this hour.</p>
      ) : rows.map((item) => (
        <p key={item.dataKey} className="pg-tabular mt-1 flex items-center gap-1.5">
          <span className="h-1.5 w-1.5 rounded-full" style={{ backgroundColor: item.color }} aria-hidden="true" />
          {item.name}: {Number(item.value).toFixed(1)} ms
        </p>
      ))}
    </div>
  )
}
