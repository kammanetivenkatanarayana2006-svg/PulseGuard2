import axios from 'axios'

export const TOKEN_KEY = 'pulseguard.access_token'

export const api = axios.create({
  baseURL: import.meta.env.VITE_API_BASE_URL || 'http://127.0.0.1:8000',
  headers: { 'Content-Type': 'application/json' },
  // Bound every request so a hung connection surfaces as an error
  // state instead of a perpetually blank/loading screen.
  timeout: 30_000,
})

api.interceptors.request.use((config) => {
  const token = sessionStorage.getItem(TOKEN_KEY)
  if (token) {
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
})

api.interceptors.response.use(
  (response) => response,
  (error) => {
    const status = error.response?.status
    const url = error.config?.url || ''
    const errorCode = error.response?.data?.error?.code
    // OTP failures (invalid_otp) and bad password logins must not be
    // treated as an expired session for an already signed-in user.
    const isAuthAttempt =
      url.includes('/api/auth/login') ||
      url.includes('/api/auth/send-otp') ||
      url.includes('/api/auth/verify-otp') ||
      url.includes('/api/auth/register')
    // Reauthentication failures on account-management forms are not
    // session expiry: a wrong current password / email code must keep
    // the valid session so the user can retry. A 401 invalid_token from
    // the same endpoints still clears the session.
    const isCredentialRejection =
      errorCode === 'invalid_credentials' &&
      (url.includes('/api/me/change-password') || url.includes('/api/me/delete'))
    const isEmailCodeRejection =
      errorCode === 'invalid_code' && url.includes('/api/me/email-change/verify')
    if (status === 401 && !isAuthAttempt && !isCredentialRejection && !isEmailCodeRejection) {
      // Scope the event to the token this request was sent with, so a
      // slow 401 from a previous session cannot destroy a newer one
      // (e.g. after logout + login as a different account).
      const authorization =
        error.config?.headers?.Authorization || error.config?.headers?.authorization || ''
      const bearer = typeof authorization === 'string' ? authorization.replace(/^Bearer\s+/i, '') : ''
      window.dispatchEvent(
        new CustomEvent('pulseguard:unauthorized', { detail: { token: bearer || null } }),
      )
    }
    return Promise.reject(error)
  },
)

/* True for axios cancellation (AbortSignal) rejections. Callers must
   treat these as "obsolete request, ignore silently" — never as a
   network/session failure. */
export function isCanceledError(error) {
  return (
    error?.code === 'ERR_CANCELED' ||
    error?.name === 'CanceledError' ||
    error?.name === 'AbortError'
  )
}

export function getApiError(error) {
  const response = error?.response
  const envelope = response?.data?.error
  const retryAfter = response?.headers?.['retry-after'] || null
  const baseMessage =
    envelope?.message ||
    (response
      ? 'The request could not be completed.'
      : 'Unable to reach the PulseGuard API. Check your connection and try again.')
  return {
    status: response?.status ?? 0,
    code: envelope?.code || (response ? 'request_failed' : 'network_error'),
    message: baseMessage,
    retryAfter,
  }
}
