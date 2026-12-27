import { api, TOKEN_KEY } from './client'

/* Shared GET dedupe + short-TTL cache (Prompt 15).
 *
 * Why: every page/component previously issued its own axios GET with no
 * sharing, so React StrictMode's dev double-effect, rapid navigation,
 * and repeated list fetches (e.g. GET /api/monitors on four pages)
 * multiplied traffic against the ~100 req/min authenticated limit.
 *
 * Guarantees:
 * - Identical concurrent GETs (same URL + params + auth token) share ONE
 *   in-flight network request, including across component remounts.
 * - Successful responses are reused for a short TTL (15s; the static
 *   remediation catalog 60s) so back/forward navigation within the
 *   window issues no request. Explicit refreshes pass { force: true }.
 * - Errors (including 429) are NEVER cached: a retry always refetches.
 * - Cache keys embed the session token, so one account can never be
 *   served another account's cached response; clearRequestCache() on
 *   logout / account switch additionally aborts in-flight requests and
 *   drops every entry (defense in depth).
 * - A caller passing an AbortSignal detaches silently when aborted;
 *   the shared underlying request is aborted only once its last waiter
 *   leaves (after a short grace window so a StrictMode remount in the
 *   same tick can still join it instead of firing a second request).
 * - Mutations invalidate settled entries (see endpoints.js), so data
 *   shown after a write is always refetched fresh.
 */

const DEFAULT_TTL_MS = 15_000
const CATALOG_TTL_MS = 60_000
const ABORT_GRACE_MS = 25

function ttlFor(url, override) {
  if (typeof override === 'number') return override
  return url.includes('/api/remediation-catalog') ? CATALOG_TTL_MS : DEFAULT_TTL_MS
}

function stableParams(params) {
  if (!params) return ''
  const parts = []
  for (const key of Object.keys(params).sort()) {
    const value = params[key]
    if (value === undefined) continue
    // JSON encoding keeps scalars, arrays and objects collision-free
    // (e.g. "a&b" can never alias key "a" + value "b").
    parts.push(`${encodeURIComponent(key)}=${encodeURIComponent(JSON.stringify(value))}`)
  }
  return parts.join('&')
}

function cacheKey(url, params) {
  // Token-scoped: different accounts (or anon vs signed-in) never share.
  const token = sessionStorage.getItem(TOKEN_KEY) || 'anon'
  return `${token}|GET|${url}|${stableParams(params)}`
}

function canceledError() {
  const error = new Error('canceled')
  error.code = 'ERR_CANCELED'
  error.name = 'CanceledError'
  return error
}

/** key -> { promise, controller, waiters:Set, settled, value, expiresAt, abortTimer, generation } */
const entries = new Map()

/* Bumped on every mutation invalidation and full clear. An entry created
 * under an older generation started before a write completed, so its
 * response may predate that write: it must neither be joined by new
 * callers nor populate the cache when it eventually completes. Without
 * this, a slow pre-mutation GET would cache stale data for the whole
 * TTL after the mutation handler already invalidated settled entries. */
let generation = 0

function scheduleUnderlyingAbort(entry) {
  if (entry.settled || entry.controller.signal.aborted) return
  if (entry.abortTimer) clearTimeout(entry.abortTimer)
  entry.abortTimer = setTimeout(() => {
    entry.abortTimer = null
    if (entry.waiters.size === 0 && !entry.settled) {
      entry.controller.abort()
    }
  }, ABORT_GRACE_MS)
}

function joinEntry(entry, signal) {
  if (signal?.aborted) return Promise.reject(canceledError())
  if (entry.abortTimer) {
    clearTimeout(entry.abortTimer)
    entry.abortTimer = null
  }
  return new Promise((resolve, reject) => {
    const waiter = { settled: false }
    const detach = () => {
      entry.waiters.delete(waiter)
      if (signal && waiter.onAbort) signal.removeEventListener('abort', waiter.onAbort)
      entry.controller.signal.removeEventListener('abort', waiter.onUnderlyingAbort)
    }
    waiter.onAbort = () => {
      if (waiter.settled) return
      waiter.settled = true
      detach()
      reject(canceledError())
      if (entry.waiters.size === 0) scheduleUnderlyingAbort(entry)
    }
    // Logout/account-switch aborts the underlying controller directly;
    // settle waiters even if the transport ignores the signal.
    waiter.onUnderlyingAbort = () => {
      if (waiter.settled) return
      waiter.settled = true
      detach()
      reject(canceledError())
    }
    entry.waiters.add(waiter)
    if (signal) signal.addEventListener('abort', waiter.onAbort, { once: true })
    entry.controller.signal.addEventListener('abort', waiter.onUnderlyingAbort, { once: true })
    entry.promise.then(
      (value) => {
        if (waiter.settled) return
        waiter.settled = true
        detach()
        resolve(value)
      },
      (error) => {
        if (waiter.settled) return
        waiter.settled = true
        detach()
        reject(error)
      },
    )
  })
}

/**
 * GET with in-flight dedupe + short-TTL cache.
 * opts: { signal?: AbortSignal, force?: boolean, ttl?: number }
 * Resolves with the full axios response (same shape as api.get).
 */
export function cachedGet(url, params, opts = {}) {
  const { signal, force = false, ttl } = opts || {}
  const key = cacheKey(url, params)
  const existing = entries.get(key)

  if (!force && existing && existing.generation === generation) {
    if (existing.settled && existing.value && existing.expiresAt > Date.now()) {
      if (signal?.aborted) return Promise.reject(canceledError())
      return Promise.resolve(existing.value)
    }
    if (!existing.settled) return joinEntry(existing, signal)
    // settled but expired (or failed): fall through and refetch
  }
  // An existing entry from an older generation predates a completed
  // mutation (or a session clear): never join it and never serve it.
  // Fall through and start a fresh request, superseding it in the map.
  // Waiters that joined before the invalidation still settle from the
  // original promise; mutation handlers reload afterwards, which now
  // always refetches instead of reusing that stale response.

  if (signal?.aborted) return Promise.reject(canceledError())

  const controller = new AbortController()
  const config = { signal: controller.signal }
  if (params !== undefined) config.params = params
  const promise = api.get(url, config)
  // Permanent noop branch so an all-waiters-aborted rejection is never
  // reported as unhandled; waiters still observe it via joinEntry.
  promise.catch(() => {})

  const entry = {
    promise,
    controller,
    waiters: new Set(),
    settled: false,
    value: null,
    expiresAt: 0,
    abortTimer: null,
    generation,
  }
  entries.set(key, entry)

  promise.then(
    (response) => {
      entry.settled = true
      if (entry.generation !== generation) {
        // A mutation completed while this request was in flight; the
        // payload may predate that write. Drop it instead of caching
        // stale data. (Waiters already attached still resolve from the
        // promise itself; only cache reuse is prevented.)
        entry.value = null
        if (entries.get(key) === entry) entries.delete(key)
      } else {
        entry.value = response
        entry.expiresAt = Date.now() + ttlFor(url, ttl)
      }
      if (entry.abortTimer) {
        clearTimeout(entry.abortTimer)
        entry.abortTimer = null
      }
    },
    () => {
      entry.settled = true
      entry.value = null
      // Errors are never cached; drop the slot (unless superseded).
      if (entries.get(key) === entry) entries.delete(key)
    },
  )

  return joinEntry(entry, signal)
}

/** Drop settled (cached) entries after a successful mutation and mark
 *  every in-flight request as pre-mutation: new callers must not join
 *  it, and its late completion must not repopulate the cache with
 *  stale data. Concurrent post-mutation callers still dedupe onto the
 *  fresh request started by the first of them. */
export function invalidateSettled() {
  generation += 1
  for (const [key, entry] of entries) {
    if (entry.settled) entries.delete(key)
  }
}

/** Logout / account-switch: aborts every in-flight request and drops
 *  all cached authenticated data so nothing can leak across accounts. */
export function clearRequestCache() {
  generation += 1
  for (const entry of entries.values()) {
    if (entry.abortTimer) clearTimeout(entry.abortTimer)
    if (!entry.settled) entry.controller.abort()
  }
  entries.clear()
}
