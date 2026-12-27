import { useEffect, useState } from 'react'

export function parseRetryAfter(value, now = Date.now()) {
  if (value === null || value === undefined || value === '') return null
  if (typeof value === 'number') {
    return Number.isFinite(value) && value >= 0 ? value * 1000 : null
  }
  const text = String(value).trim()
  if (/^\d+$/.test(text)) return Number(text) * 1000
  if (/^[+-]\d+$/.test(text)) return null
  const date = Date.parse(text)
  if (Number.isNaN(date)) return null
  return Math.max(0, date - now)
}

export function useRetryAfter(value, resetKey) {
  const [remaining, setRemaining] = useState(() => {
    const milliseconds = parseRetryAfter(value)
    return milliseconds === null ? null : Math.ceil(milliseconds / 1000)
  })

  useEffect(() => {
    const milliseconds = parseRetryAfter(value)
    if (milliseconds === null || milliseconds <= 0) {
      setRemaining(milliseconds === null ? null : 0)
      return undefined
    }
    const deadline = Date.now() + milliseconds
    setRemaining(Math.ceil(milliseconds / 1000))
    const timer = setInterval(() => {
      const left = deadline - Date.now()
      if (left <= 0) {
        setRemaining(0)
        clearInterval(timer)
      } else {
        setRemaining(Math.ceil(left / 1000))
      }
    }, 1000)
    return () => clearInterval(timer)
  }, [value, resetKey])

  return remaining
}

export function retryMessage(remaining) {
  if (remaining === null || remaining === undefined) return ''
  if (remaining <= 0) return ' You can retry now.'
  return ` Retry in ${remaining}s.`
}
