const hourFormatter = new Intl.DateTimeFormat(undefined, { hour: '2-digit' })

/* Missing latency values stay null through every step: a bucket without
   measured checks is a discontinuity, never a zero-latency observation. */
export function latencyChartPoints(buckets = []) {
  return (Array.isArray(buckets) ? buckets : []).map((bucket) => ({
    ...bucket,
    label: bucket?.bucket ? hourFormatter.format(new Date(bucket.bucket)) : '',
    avg_latency_ms: typeof bucket?.avg_latency_ms === 'number' ? bucket.avg_latency_ms : null,
    p95_latency_ms: typeof bucket?.p95_latency_ms === 'number' ? bucket.p95_latency_ms : null,
  }))
}

/* Splits the status counts into known entries, chart segments and the
   denominator used for percentages. Unknown (undefined/non-numeric)
   counts are reported as unknown, never silently treated as zero. */
export function donutSegments({ operational, down, paused } = {}) {
  const baseEntries = [
    { key: 'UP', name: 'Operational', value: operational, tone: 'bg-emerald-500' },
    { key: 'DOWN', name: 'Down', value: down, tone: 'bg-rose-500' },
    { key: 'PAUSED', name: 'Paused', value: paused, tone: 'bg-slate-400' },
  ].map((entry) => ({
    ...entry,
    known: typeof entry.value === 'number' && Number.isFinite(entry.value),
    value: typeof entry.value === 'number' && Number.isFinite(entry.value) ? Math.max(0, entry.value) : 0,
  }))
  const total = baseEntries.reduce((sum, entry) => (entry.known ? sum + entry.value : sum), 0)
  // Percentages are derived from the sum of the known status counts (never
  // from a caller-supplied total). Unknown counts stay null; genuine zeros
  // stay 0, so zero-count categories can render "0 (0.0%)" honestly.
  const entries = baseEntries.map((entry) => ({
    ...entry,
    percentage: entry.known ? (total > 0 ? (entry.value / total) * 100 : 0) : null,
  }))
  const segments = entries.filter((entry) => entry.known && entry.value > 0)
  return { entries, segments, total }
}

/* Fewer X-axis labels as the chart narrows; width 0 (unmeasured/jsdom)
   keeps the desktop default. */
export function tickIntervalForWidth(width) {
  if (!width) return 1
  if (width < 480) return 5
  if (width < 768) return 3
  return 1
}
