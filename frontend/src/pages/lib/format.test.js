import { describe, expect, it } from 'vitest'
import {
  DISPLAY_TIME_ZONE,
  formatDate,
  formatDateTime,
  formatDuration,
  formatHour,
  formatMs,
  formatPercent,
  formatTime,
  parseTimestamp,
} from './format'

const instant = (value) => parseTimestamp(value)?.toISOString()

describe('metric formatting', () => {
  it('never renders null metrics as zero', () => {
    expect(formatMs(null)).toBe('—')
    expect(formatPercent(undefined)).toBe('—')
    expect(formatDuration(null)).toBe('—')
  })

  it('formats real values', () => {
    expect(formatMs(132.45)).toBe('132.5 ms')
    expect(formatPercent(66.666)).toBe('66.7%')
    expect(formatDuration(3661)).toBe('1h 1m')
  })
})

describe('timestamp parsing', () => {
  it('treats legacy naive ISO timestamps as UTC', () => {
    expect(instant('2026-01-01T00:00:00')).toBe('2026-01-01T00:00:00.000Z')
    expect(instant('2026-01-01 00:00:00')).toBe('2026-01-01T00:00:00.000Z')
    expect(instant('2026-01-01T00:00:00.123456')).toBe('2026-01-01T00:00:00.123Z')
  })

  it('accepts Z suffixes and explicit offsets without shifting the instant', () => {
    const expected = '2026-01-01T00:00:00.000Z'
    expect(instant('2026-01-01T00:00:00Z')).toBe(expected)
    expect(instant('2026-01-01T00:00:00+00:00')).toBe(expected)
    expect(instant('2026-01-01T05:30:00+05:30')).toBe(expected)
    expect(instant('2025-12-31T19:00:00-05:00')).toBe(expected)
  })

  it('rejects empty, missing, and malformed values', () => {
    expect(parseTimestamp(null)).toBeNull()
    expect(parseTimestamp(undefined)).toBeNull()
    expect(parseTimestamp('')).toBeNull()
    expect(parseTimestamp('not-a-date')).toBeNull()
    expect(formatDateTime('not-a-date')).toBe('—')
  })
})

describe('IST display', () => {
  it('uses Asia/Kolkata as the display timezone', () => {
    expect(DISPLAY_TIME_ZONE).toBe('Asia/Kolkata')
  })

  it('renders midnight UTC as 05:30 IST on the same date', () => {
    const value = '2026-01-01T00:00:00Z'
    expect(formatTime(value)).toMatch(/(^|\D)0?5:30(\D|$)/)
    expect(formatDateTime(value)).toContain(formatDate(value))
  })

  it('rolls the date at the IST boundary', () => {
    const lateUtc = '2026-01-01T20:00:00Z' // 2026-01-02 01:30 IST
    expect(formatDateTime(lateUtc)).toBe(formatDateTime('2026-01-02T01:30:00+05:30'))
    expect(formatDate(lateUtc)).not.toBe(formatDate('2026-01-01T20:00:00+05:30'))
  })

  it('never double-converts an already localized timestamp', () => {
    expect(formatDateTime('2026-01-01T05:30:00+05:30')).toBe(formatDateTime('2026-01-01T00:00:00Z'))
    expect(formatDateTime('2026-01-01T00:00:00Z')).toBe(formatDateTime('2026-01-01T00:00:00+00:00'))
    expect(formatDateTime('2026-01-01T00:00:00')).toBe(formatDateTime('2026-01-01T00:00:00Z'))
  })

  it('formats chart labels in IST', () => {
    expect(formatTime('2026-01-01T00:00:00Z')).toBe(formatTime('2026-01-01T05:30:00+05:30'))
    expect(formatHour('2026-01-01T00:00:00Z')).toBe(formatHour('2026-01-01T05:30:00+05:30'))
  })
})
