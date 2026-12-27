import { beforeEach, describe, expect, it, vi } from 'vitest'

const get = vi.fn()
const post = vi.fn()
vi.mock('./client', async (importOriginal) => {
  const actual = await importOriginal()
  return {
    ...actual,
    api: { get: (...a) => get(...a), post: (...a) => post(...a) },
  }
})

import { cachedGet, clearRequestCache, invalidateSettled } from './requestCache'
import { calls } from './endpoints'
import { TOKEN_KEY, isCanceledError } from './client'

function deferred() {
  let resolve
  let reject
  const promise = new Promise((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

const tick = (ms = 40) => new Promise((r) => setTimeout(r, ms))

beforeEach(() => {
  vi.clearAllMocks()
  clearRequestCache()
  sessionStorage.clear()
  get.mockReset()
  post.mockReset()
})

describe('cachedGet dedupe (Prompt 15)', () => {
  it('identical concurrent GETs share one network request', async () => {
    const d = deferred()
    get.mockReturnValue(d.promise)
    const p1 = cachedGet('/api/monitors/m1/analytics', { window: '24h' })
    const p2 = cachedGet('/api/monitors/m1/analytics', { window: '24h' })
    const p3 = cachedGet('/api/monitors/m1/analytics', { window: '24h' })
    expect(get).toHaveBeenCalledTimes(1)
    d.resolve({ data: { uptime_percentage: 99.5 }, status: 200 })
    const [r1, r2, r3] = await Promise.all([p1, p2, p3])
    expect(r1.data).toEqual({ uptime_percentage: 99.5 })
    expect(r2.data).toEqual(r1.data)
    expect(r3.data).toEqual(r1.data)
    expect(get).toHaveBeenCalledTimes(1)
  })

  it('different params are different requests (window correctness)', async () => {
    get.mockImplementation(async (url, config) => ({
      data: { window: config.params.window },
      status: 200,
    }))
    const a = await cachedGet('/api/monitors/m1/analytics', { window: '24h' })
    const b = await cachedGet('/api/monitors/m1/analytics', { window: '7d' })
    expect(get).toHaveBeenCalledTimes(2)
    expect(a.data.window).toBe('24h')
    expect(b.data.window).toBe('7d')
  })

  it('reuses settled responses within TTL (navigation without refetch)', async () => {
    get.mockResolvedValue({ data: [{ id: 'm1' }], status: 200 })
    const first = await cachedGet('/api/monitors', {})
    const second = await cachedGet('/api/monitors', {})
    expect(get).toHaveBeenCalledTimes(1)
    expect(second.data).toEqual(first.data)
  })

  it('force bypasses the TTL cache', async () => {
    get.mockResolvedValue({ data: { n: 1 }, status: 200 })
    await cachedGet('/api/me/dashboard', undefined)
    get.mockResolvedValue({ data: { n: 2 }, status: 200 })
    const forced = await cachedGet('/api/me/dashboard', undefined, { force: true })
    expect(get).toHaveBeenCalledTimes(2)
    expect(forced.data.n).toBe(2)
  })

  it('never caches errors: a 429 is surfaced and the retry refetches', async () => {
    const rateLimited = { response: { status: 429, data: { error: { code: 'rate_limit_exceeded', message: 'Too many requests.' } }, headers: {} } }
    get.mockRejectedValueOnce(rateLimited)
    await expect(cachedGet('/api/monitors', {})).rejects.toBe(rateLimited)
    get.mockResolvedValueOnce({ data: [], status: 200 })
    const retry = await cachedGet('/api/monitors', {})
    expect(retry.data).toEqual([])
    expect(get).toHaveBeenCalledTimes(2)
  })
})

describe('cachedGet cancellation', () => {
  it('aborting the sole waiter cancels the underlying request after the grace window', async () => {
    let underlyingSignal
    get.mockImplementation((url, config) => {
      underlyingSignal = config.signal
      return new Promise((_, reject) => {
        config.signal.addEventListener('abort', () => {
          const err = new Error('canceled')
          err.code = 'ERR_CANCELED'
          err.name = 'CanceledError'
          reject(err)
        })
      })
    })
    const controller = new AbortController()
    const pending = cachedGet('/api/monitors', {}, { signal: controller.signal })
    controller.abort()
    await expect(pending).rejects.toSatisfy((e) => isCanceledError(e))
    await tick()
    expect(underlyingSignal.aborted).toBe(true)
  })

  it('aborting one of two waiters keeps the shared request alive for the other', async () => {
    const d = deferred()
    let underlyingSignal
    get.mockImplementation((url, config) => {
      underlyingSignal = config.signal
      return d.promise
    })
    const c1 = new AbortController()
    const p1 = cachedGet('/api/monitors', {}, { signal: c1.signal })
    const p2 = cachedGet('/api/monitors', {})
    c1.abort()
    await expect(p1).rejects.toSatisfy((e) => isCanceledError(e))
    await tick()
    expect(underlyingSignal.aborted).toBe(false)
    d.resolve({ data: [{ id: 'm1' }], status: 200 })
    expect((await p2).data).toEqual([{ id: 'm1' }])
    expect(get).toHaveBeenCalledTimes(1)
  })

  it('an already-aborted signal rejects without joining or fetching', async () => {
    const controller = new AbortController()
    controller.abort()
    await expect(cachedGet('/api/monitors', {}, { signal: controller.signal }))
      .rejects.toSatisfy((e) => isCanceledError(e))
    expect(get).not.toHaveBeenCalled()
  })
})

describe('cache isolation and lifecycle', () => {
  it('keys embed the token: accounts never share cached responses', async () => {
    get.mockImplementation(async () => ({
      data: { owner: sessionStorage.getItem(TOKEN_KEY) },
      status: 200,
    }))
    sessionStorage.setItem(TOKEN_KEY, 'token-alice')
    const alice = await cachedGet('/api/monitors', {})
    sessionStorage.setItem(TOKEN_KEY, 'token-bob')
    const bob = await cachedGet('/api/monitors', {})
    expect(alice.data.owner).toBe('token-alice')
    expect(bob.data.owner).toBe('token-bob')
    expect(get).toHaveBeenCalledTimes(2)
    // Alice's entry is still intact under her own token scope.
    sessionStorage.setItem(TOKEN_KEY, 'token-alice')
    const aliceAgain = await cachedGet('/api/monitors', {})
    expect(aliceAgain.data.owner).toBe('token-alice')
    expect(get).toHaveBeenCalledTimes(2)
  })

  it('clearRequestCache (logout) drops cached data and aborts in-flight requests', async () => {
    get.mockResolvedValue({ data: { secret: 'alice-data' }, status: 200 })
    sessionStorage.setItem(TOKEN_KEY, 'token-alice')
    await cachedGet('/api/me', undefined)
    expect(get).toHaveBeenCalledTimes(1)

    clearRequestCache()
    sessionStorage.removeItem(TOKEN_KEY)
    sessionStorage.setItem(TOKEN_KEY, 'token-bob')
    get.mockResolvedValue({ data: { secret: 'bob-data' }, status: 200 })
    const after = await cachedGet('/api/me', undefined)
    expect(after.data.secret).toBe('bob-data')
    expect(get).toHaveBeenCalledTimes(2)

    // In-flight abort on logout.
    let underlyingSignal
    get.mockImplementation((url, config) => {
      underlyingSignal = config.signal
      return new Promise(() => {})
    })
    const pending = cachedGet('/api/monitors', {})
    clearRequestCache()
    expect(underlyingSignal.aborted).toBe(true)
    await expect(pending).rejects.toSatisfy((e) => isCanceledError(e))
  })

  it('invalidateSettled drops cached values; post-mutation callers never join a pre-mutation request', async () => {
    get.mockResolvedValue({ data: { v: 1 }, status: 200 })
    await cachedGet('/api/monitors', {})
    invalidateSettled()
    await cachedGet('/api/monitors', {})
    expect(get).toHaveBeenCalledTimes(2)

    // A request that STARTED before the mutation must not be joined by
    // callers arriving after it: they get a fresh network request.
    const d1 = deferred()
    const d2 = deferred()
    get.mockReturnValueOnce(d1.promise)
    get.mockReturnValueOnce(d2.promise)
    const p1 = cachedGet('/api/incidents', {})
    invalidateSettled()
    const p2 = cachedGet('/api/incidents', {})
    expect(get).toHaveBeenCalledTimes(4)
    d2.resolve({ data: { fresh: true }, status: 200 })
    expect((await p2).data).toEqual({ fresh: true })
    d1.resolve({ data: [], status: 200 })
    await p1
  })

  it('regression: a pre-mutation GET completing after invalidation must not repopulate the cache with stale data', async () => {
    // Deterministic reproduction of the stale-cache race:
    // 1) GET starts (server snapshot predates the mutation).
    // 2) Mutation succeeds -> invalidateSettled().
    // 3) The slow GET completes afterwards with pre-mutation data.
    // 4) The next read MUST refetch instead of serving that stale payload.
    const stale = deferred()
    get.mockReturnValueOnce(stale.promise)
    const inFlight = cachedGet('/api/monitors', {})
    invalidateSettled()
    stale.resolve({ data: [{ id: 'm1', status: 'DOWN' }], status: 200 })
    expect((await inFlight).data).toEqual([{ id: 'm1', status: 'DOWN' }])

    get.mockResolvedValueOnce({ data: [{ id: 'm1', status: 'UP' }], status: 200 })
    const after = await cachedGet('/api/monitors', {})
    expect(get).toHaveBeenCalledTimes(2)
    expect(after.data).toEqual([{ id: 'm1', status: 'UP' }])

    // And the fresh response is the one that gets cached.
    const again = await cachedGet('/api/monitors', {})
    expect(get).toHaveBeenCalledTimes(2)
    expect(again.data).toEqual([{ id: 'm1', status: 'UP' }])
  })

  it('post-mutation concurrent callers still dedupe onto one fresh request', async () => {
    const stale = deferred()
    get.mockReturnValueOnce(stale.promise)
    const before = cachedGet('/api/monitors', {})
    invalidateSettled()
    const fresh = deferred()
    get.mockReturnValueOnce(fresh.promise)
    const a = cachedGet('/api/monitors', {})
    const b = cachedGet('/api/monitors', {})
    expect(get).toHaveBeenCalledTimes(2)
    fresh.resolve({ data: [{ id: 'm1', status: 'UP' }], status: 200 })
    expect((await a).data[0].status).toBe('UP')
    expect((await b).data[0].status).toBe('UP')
    stale.resolve({ data: [{ id: 'm1', status: 'DOWN' }], status: 200 })
    await before
  })

  it('a successful mutation invalidates cached GETs (fresh data after writes)', async () => {
    get.mockResolvedValue({ data: [{ id: 'm1', status: 'UP' }], status: 200 })
    post.mockResolvedValue({ data: {}, status: 200 })
    await calls.listMonitors({})
    await calls.listMonitors({})
    expect(get).toHaveBeenCalledTimes(1)
    await calls.pauseMonitor('m1')
    await calls.listMonitors({})
    expect(get).toHaveBeenCalledTimes(2)
  })
})
