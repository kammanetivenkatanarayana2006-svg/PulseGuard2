import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { parseRetryAfter, useRetryAfter } from './retryAfter'

describe('Retry-After handling', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-01-01T00:00:00Z'))
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('parses numeric seconds', () => {
    expect(parseRetryAfter('30')).toBe(30_000)
    expect(parseRetryAfter(5)).toBe(5_000)
  })

  it('parses HTTP-date values', () => {
    const now = Date.now()
    const date = new Date(now + 12_000).toUTCString()
    expect(parseRetryAfter(date, now)).toBe(12_000)
  })

  it('returns null for missing or invalid values', () => {
    expect(parseRetryAfter(null)).toBeNull()
    expect(parseRetryAfter('')).toBeNull()
    expect(parseRetryAfter('not-a-date')).toBeNull()
    expect(parseRetryAfter('-5')).toBeNull()
  })

  it('counts down and reaches zero', () => {
    const { result } = renderHook(() => useRetryAfter('2', 'first'))

    expect(result.current).toBe(2)
    act(() => vi.advanceTimersByTime(1000))
    expect(result.current).toBe(1)
    act(() => vi.advanceTimersByTime(1000))
    expect(result.current).toBe(0)
  })

  it('cleans up its interval on unmount', () => {
    const clearSpy = vi.spyOn(globalThis, 'clearInterval')
    const { unmount } = renderHook(() => useRetryAfter('30', 'second'))

    unmount()

    expect(clearSpy).toHaveBeenCalled()
  })
})
