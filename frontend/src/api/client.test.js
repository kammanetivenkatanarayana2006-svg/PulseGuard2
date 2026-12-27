import { describe, expect, it, vi } from 'vitest'
import { api, getApiError, isCanceledError } from './client'

describe('getApiError', () => {
  it('extracts the backend error envelope and Retry-After', () => {
    const error = {
      response: {
        status: 429,
        data: { error: { code: 'rate_limit_exceeded', message: 'Too many requests.' } },
        headers: { 'retry-after': '30' },
      },
    }
    expect(getApiError(error)).toEqual({
      status: 429,
      code: 'rate_limit_exceeded',
      message: 'Too many requests.',
      retryAfter: '30',
    })
  })

  it('reports network failures without an HTTP response', () => {
    expect(getApiError(new Error('offline'))).toEqual({
      status: 0,
      code: 'network_error',
      message: 'Unable to reach the PulseGuard API. Check your connection and try again.',
      retryAfter: null,
    })
  })
})

describe('isCanceledError', () => {
  it('recognizes axios and DOM cancellation shapes', () => {
    expect(isCanceledError({ code: 'ERR_CANCELED', name: 'CanceledError' })).toBe(true)
    expect(isCanceledError({ name: 'AbortError' })).toBe(true)
  })

  it('does not classify HTTP errors (429 included) or empty values as cancellations', () => {
    expect(isCanceledError({ response: { status: 429 } })).toBe(false)
    expect(isCanceledError({ response: { status: 401 } })).toBe(false)
    expect(isCanceledError(null)).toBe(false)
    expect(isCanceledError(undefined)).toBe(false)
  })
})

describe('response interceptor session handling', () => {
  const rejectedHandler = api.interceptors.response.handlers[0].rejected

  it('dispatches unauthorized only for 401 on non-auth requests, never for 429', async () => {
    const onUnauthorized = vi.fn()
    window.addEventListener('pulseguard:unauthorized', onUnauthorized)
    try {
      const rateLimited = { response: { status: 429 }, config: { url: '/api/monitors' } }
      await expect(rejectedHandler(rateLimited)).rejects.toBe(rateLimited)
      expect(onUnauthorized).not.toHaveBeenCalled()

      const expired = { response: { status: 401 }, config: { url: '/api/monitors' } }
      await expect(rejectedHandler(expired)).rejects.toBe(expired)
      expect(onUnauthorized).toHaveBeenCalledTimes(1)

      const badLogin = { response: { status: 401 }, config: { url: '/api/auth/login' } }
      await expect(rejectedHandler(badLogin)).rejects.toBe(badLogin)
      expect(onUnauthorized).toHaveBeenCalledTimes(1)
    } finally {
      window.removeEventListener('pulseguard:unauthorized', onUnauthorized)
    }
  })

  it('keeps the session for wrong-password and invalid-email-code reauthentication failures', async () => {
    const onUnauthorized = vi.fn()
    window.addEventListener('pulseguard:unauthorized', onUnauthorized)
    try {
      for (const [url, code] of [
        ['/api/me/change-password', 'invalid_credentials'],
        ['/api/me/delete', 'invalid_credentials'],
        ['/api/me/email-change/verify', 'invalid_code'],
      ]) {
        const error = {
          response: { status: 401, data: { error: { code, message: 'Rejected.' } } },
          config: { url },
        }
        await expect(rejectedHandler(error)).rejects.toBe(error)
      }
      expect(onUnauthorized).not.toHaveBeenCalled()

      // A genuinely invalid token from the same endpoint still logs out.
      const expired = {
        response: { status: 401, data: { error: { code: 'invalid_token', message: 'Invalid.' } } },
        config: { url: '/api/me/change-password' },
      }
      await expect(rejectedHandler(expired)).rejects.toBe(expired)
      expect(onUnauthorized).toHaveBeenCalledTimes(1)
    } finally {
      window.removeEventListener('pulseguard:unauthorized', onUnauthorized)
    }
  })
})
