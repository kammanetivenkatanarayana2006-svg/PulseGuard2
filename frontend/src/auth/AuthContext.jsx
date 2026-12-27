import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { calls } from '../api/endpoints'
import { TOKEN_KEY, getApiError, isCanceledError } from '../api/client'
import { clearRequestCache } from '../api/requestCache'

const AuthContext = createContext(null)

export function AuthProvider({ children }) {
  const [token, setToken] = useState(() => sessionStorage.getItem(TOKEN_KEY))
  const [user, setUser] = useState(null)
  const [loading, setLoading] = useState(Boolean(token))
  const [authError, setAuthError] = useState(null)
  const initialized = useRef(false)
  // Incremented on every session change (clear/login). Async completions
  // captured under an older generation must not write identity state
  // into a newer session.
  const sessionGeneration = useRef(0)

  const clearSession = useCallback(() => {
    sessionGeneration.current += 1
    // Drop all cached authenticated responses and abort in-flight GETs
    // so no user-specific data can survive into another session/account.
    clearRequestCache()
    sessionStorage.removeItem(TOKEN_KEY)
    setToken(null)
    setUser(null)
    setAuthError(null)
    setLoading(false)
  }, [])

  const loadUser = useCallback(async (opts) => {
    const generation = sessionGeneration.current
    setLoading(true)
    setAuthError(null)
    const superseded = () => {
      const error = new Error('Superseded by a session change.')
      error.code = 'ERR_CANCELED'
      return error
    }
    try {
      const response = await calls.me(opts)
      if (sessionGeneration.current !== generation) throw superseded()
      setUser(response.data)
      return response.data
    } catch (error) {
      // An aborted/superseded /me load is not an auth failure; never
      // surface it as a session error screen. A session change during
      // the request (logout/login as another account) makes this load
      // stale even when the HTTP call itself succeeded or failed 401.
      if (isCanceledError(error)) throw error
      if (sessionGeneration.current !== generation) throw superseded()
      if (error.response?.status === 401) {
        clearSession()
        throw error
      }
      setAuthError(getApiError(error))
      throw error
    } finally {
      if (sessionGeneration.current === generation) {
        setLoading(false)
      }
    }
  }, [clearSession])

  useEffect(() => {
    if (initialized.current) return
    initialized.current = true
    if (token) {
      loadUser().catch(() => {})
    } else {
      setLoading(false)
    }
  }, [token, loadUser])

  useEffect(() => {
    const handler = (event) => {
      // Ignore 401s produced by a previous session's token: they must
      // not destroy the current (possibly different account's) session.
      const eventToken = event?.detail?.token
      if (eventToken && eventToken !== sessionStorage.getItem(TOKEN_KEY)) {
        return
      }
      clearSession()
    }
    window.addEventListener('pulseguard:unauthorized', handler)
    return () => window.removeEventListener('pulseguard:unauthorized', handler)
  }, [clearSession])

  // Single token-storage path shared by password login and OTP login,
  // so there is never a second authentication storage mechanism.
  const applyTokenResponse = useCallback(
    async (tokenData) => {
      // Contract guard: never persist a missing token (which would be
      // stored as the literal string "undefined" and strand the user).
      if (!tokenData?.access_token || typeof tokenData.access_token !== 'string') {
        throw new Error('Sign-in response did not include an access token.')
      }
      // Account switch/login: purge any previous account's cached data
      // (and abort its in-flight GETs) before resolving the new user,
      // and invalidate any async completion from the old session.
      sessionGeneration.current += 1
      clearRequestCache()
      sessionStorage.setItem(TOKEN_KEY, tokenData.access_token)
      setToken(tokenData.access_token)
      setAuthError(null)
      setLoading(true)
      // The initialization effect only runs once, so resolve the user here.
      return loadUser({ force: true })
    },
    [loadUser],
  )

  const login = useCallback(
    async (credentials) => {
      const response = await calls.login(credentials)
      return applyTokenResponse(response.data)
    },
    [applyTokenResponse],
  )

  // Administrator sign-in: authenticate first WITHOUT persisting the
  // token, verify the authoritative role from GET /api/me, and only
  // then establish a session. A non-admin credential therefore never
  // creates a session (and is revoked best-effort); it rejects with
  // code "admin_required" so the page can show an access-denied notice
  // without PublicOnlyRoute remount races.
  const loginAdmin = useCallback(
    async (credentials) => {
      const response = await calls.login(credentials)
      const tokenData = response.data
      if (!tokenData?.access_token || typeof tokenData.access_token !== 'string') {
        throw new Error('Sign-in response did not include an access token.')
      }
      const me = await calls.meWithToken(tokenData.access_token)
      if (me.data?.role !== 'admin') {
        calls.logout(tokenData.access_token).catch(() => {})
        const deniedError = new Error('Access denied: administrator role required.')
        deniedError.code = 'admin_required'
        throw deniedError
      }
      return applyTokenResponse(tokenData)
    },
    [applyTokenResponse],
  )

  const sendOtp = useCallback(async (email) => {
    const response = await calls.sendOtp({ email })
    return response.data
  }, [])

  const loginWithOtp = useCallback(
    async ({ email, code }) => {
      const response = await calls.verifyOtp({ email, code })
      return applyTokenResponse(response.data)
    },
    [applyTokenResponse],
  )

  const register = useCallback(async (payload) => {
    const response = await calls.register(payload)
    return response.data
  }, [])

  const logout = useCallback(async () => {
    // Clear local state immediately (token, identity, cache, in-flight
    // GETs) so the session is unusable from this moment, then revoke
    // the captured credential server-side. Revoke failures still
    // propagate to the caller, but cannot resurrect the local session.
    const capturedToken = sessionStorage.getItem(TOKEN_KEY)
    clearSession()
    if (capturedToken) {
      await calls.logout(capturedToken)
    }
  }, [clearSession])

  const value = useMemo(
    () => ({
      token,
      user,
      loading,
      authError,
      login,
      loginAdmin,
      sendOtp,
      loginWithOtp,
      register,
      logout,
      clearSession,
      // Direct profile-state update for flows that already received the
      // authoritative user payload (e.g. PATCH /api/me): avoids a
      // full /me reload whose loading flag would unmount the page
      // (ProtectedRoute spinner) and drop transient UI state.
      setUser,
      // Explicit user actions always bypass the short-TTL GET cache.
      refreshUser: () => loadUser({ force: true }),
      retryAuth: () => loadUser({ force: true }),
    }),
    [token, user, loading, authError, login, loginAdmin, sendOtp, loginWithOtp, register, logout, clearSession, loadUser],
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

// eslint-disable-next-line react-refresh/only-export-components
export function useAuth() {
  const context = useContext(AuthContext)
  if (!context) {
    throw new Error('useAuth must be used inside AuthProvider')
  }
  return context
}
