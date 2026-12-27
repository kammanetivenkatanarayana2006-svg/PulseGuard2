// Timestamps are stored and transported in UTC. They are displayed in the
// application's intended timezone (Asia/Kolkata, IST) regardless of the
// browser/OS timezone, so every formatter must go through this module.
export const DISPLAY_TIME_ZONE = 'Asia/Kolkata'

const dateFormatter = new Intl.DateTimeFormat(undefined, {
  timeZone: DISPLAY_TIME_ZONE,
  year: 'numeric',
  month: 'short',
  day: 'numeric',
})

const dateTimeFormatter = new Intl.DateTimeFormat(undefined, {
  timeZone: DISPLAY_TIME_ZONE,
  year: 'numeric',
  month: 'short',
  day: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
})

const timeFormatter = new Intl.DateTimeFormat(undefined, {
  timeZone: DISPLAY_TIME_ZONE,
  hour: '2-digit',
  minute: '2-digit',
})

const hourFormatter = new Intl.DateTimeFormat(undefined, {
  timeZone: DISPLAY_TIME_ZONE,
  hour: '2-digit',
})

// ISO date-times without a timezone suffix are legacy naive values. The
// backend has always written UTC datetimes, so a missing suffix means UTC
// (never the browser's local time).
const NAIVE_ISO_PATTERN = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?$/

/**
 * Parse an API timestamp into a Date without guessing away its instant.
 *
 * Handles `Z` suffixes, explicit offsets, Date/number inputs, and legacy
 * naive ISO strings (interpreted as UTC). Returns null for invalid input.
 */
export function parseTimestamp(value) {
  if (value instanceof Date) {
    return Number.isNaN(value.getTime()) ? null : value
  }
  if (typeof value === 'number') {
    const date = new Date(value)
    return Number.isNaN(date.getTime()) ? null : date
  }
  if (typeof value !== 'string') return null
  const trimmed = value.trim()
  if (!trimmed) return null
  const normalized = NAIVE_ISO_PATTERN.test(trimmed)
    ? `${trimmed.replace(' ', 'T')}Z`
    : trimmed
  const date = new Date(normalized)
  return Number.isNaN(date.getTime()) ? null : date
}

export function formatDate(value) {
  const date = parseTimestamp(value)
  return date ? dateFormatter.format(date) : '—'
}

export function formatDateTime(value) {
  const date = parseTimestamp(value)
  return date ? dateTimeFormatter.format(date) : '—'
}

export function formatTime(value) {
  const date = parseTimestamp(value)
  return date ? timeFormatter.format(date) : '—'
}

export function formatHour(value) {
  const date = parseTimestamp(value)
  return date ? hourFormatter.format(date) : '—'
}

export function formatMs(value) {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '—'
  return `${(Math.round(value * 10) / 10).toFixed(1)} ms`
}

export function formatPercent(value) {
  return typeof value === 'number' && Number.isFinite(value) ? `${value.toFixed(1)}%` : '—'
}

export function formatDuration(seconds) {
  if (typeof seconds !== 'number' || !Number.isFinite(seconds)) return '—'
  if (seconds < 60) return `${Math.round(seconds)}s`
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ${Math.round(seconds % 60)}s`
  const hours = Math.floor(seconds / 3600)
  const minutes = Math.floor((seconds % 3600) / 60)
  return `${hours}h ${minutes}m`
}

export function toIsoOrUndefined(value) {
  // `value` comes from a <input type="datetime-local"> filter: it is a wall
  // clock value in the user's own timezone, not an API timestamp. Keep the
  // browser's local interpretation here; display formatting above is
  // separate and always uses Asia/Kolkata.
  if (!value) return undefined
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? undefined : date.toISOString()
}
