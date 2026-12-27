import { describe, expect, it } from 'vitest'
import { donutSegments, latencyChartPoints, tickIntervalForWidth } from './dashboardChart'

describe('latencyChartPoints', () => {
  it('keeps missing values as null gaps and never converts them to zero', () => {
    const points = latencyChartPoints([
      { bucket: '2026-01-01T00:00:00Z', avg_latency_ms: 100, p95_latency_ms: 180 },
      { bucket: '2026-01-01T01:00:00Z', avg_latency_ms: null, p95_latency_ms: null },
      { bucket: '2026-01-01T02:00:00Z' },
      { bucket: '2026-01-01T03:00:00Z', avg_latency_ms: 0, p95_latency_ms: 0 },
    ])
    expect(points[0].avg_latency_ms).toBe(100)
    expect(points[1].avg_latency_ms).toBeNull()
    expect(points[1].p95_latency_ms).toBeNull()
    expect(points[2].avg_latency_ms).toBeNull()
    expect(points[2].p95_latency_ms).toBeNull()
    // A genuine measured zero is preserved as a number, not a gap.
    expect(points[3].avg_latency_ms).toBe(0)
    expect(points.every((p) => !('avg_latency_ms' in p) || p.avg_latency_ms === null || typeof p.avg_latency_ms === 'number')).toBe(true)
  })

  it('handles empty and non-array input safely', () => {
    expect(latencyChartPoints()).toEqual([])
    expect(latencyChartPoints(null)).toEqual([])
  })
})

describe('donutSegments', () => {
  it('computes counts and percentages from the correct total', () => {
    const result = donutSegments({ operational: 2, down: 1, paused: 0 })
    expect(result.total).toBe(3)
    expect(result.segments).toHaveLength(2)
    expect(result.segments.find((s) => s.key === 'UP').percentage).toBeCloseTo(66.67, 2)
    expect(result.segments.find((s) => s.key === 'DOWN').percentage).toBeCloseTo(33.33, 2)
  })

  it('never divides by zero', () => {
    const result = donutSegments({ operational: 0, down: 0, paused: 0 })
    expect(result.total).toBe(0)
    expect(result.segments).toEqual([])
    expect(result.entries.every((e) => Number.isFinite(e.value))).toBe(true)
  })

  it('treats unknown counts as unknown instead of zero', () => {
    const result = donutSegments({ operational: 1, down: undefined, paused: 1 })
    const down = result.entries.find((e) => e.key === 'DOWN')
    expect(down.known).toBe(false)
    expect(result.total).toBe(2)
    expect(result.segments.map((s) => s.key)).toEqual(['UP', 'PAUSED'])
  })

  it('handles absent input and clamps negative counts', () => {
    expect(donutSegments().total).toBe(0)
    const result = donutSegments({ operational: -1, down: 2, paused: 0 })
    expect(result.total).toBe(2)
    expect(result.segments).toHaveLength(1)
  })

  it('puts finite percentages on every known entry, including zero-count ones', () => {
    const result = donutSegments({ operational: 3, down: 2, paused: 1 })
    expect(result.total).toBe(6)
    expect(result.entries.map((e) => [e.key, e.percentage])).toEqual([
      ['UP', 50],
      ['DOWN', (2 / 6) * 100],
      ['PAUSED', (1 / 6) * 100],
    ])
    const withZero = donutSegments({ operational: 2, down: 0, paused: 0 })
    expect(withZero.entries.find((e) => e.key === 'DOWN').percentage).toBe(0)
    expect(withZero.entries.find((e) => e.key === 'PAUSED').percentage).toBe(0)
    expect(withZero.entries.every((e) => e.percentage === null || Number.isFinite(e.percentage))).toBe(true)
  })

  it('zero total yields finite zero percentages and null percentages for unknown counts', () => {
    const empty = donutSegments({ operational: 0, down: 0, paused: 0 })
    expect(empty.entries.every((e) => e.percentage === 0)).toBe(true)
    const unknown = donutSegments({ operational: 1, down: undefined, paused: 0 })
    expect(unknown.entries.find((e) => e.key === 'DOWN').percentage).toBeNull()
    expect(unknown.entries.filter((e) => e.known).every((e) => Number.isFinite(e.percentage))).toBe(true)
  })
})

describe('tickIntervalForWidth', () => {
  it('returns fewer labels on narrower charts and a desktop default when unmeasured', () => {
    expect(tickIntervalForWidth(0)).toBe(1)
    expect(tickIntervalForWidth(360)).toBe(5)
    expect(tickIntervalForWidth(479)).toBe(5)
    expect(tickIntervalForWidth(480)).toBe(3)
    expect(tickIntervalForWidth(767)).toBe(3)
    expect(tickIntervalForWidth(1440)).toBe(1)
  })
})
