import { useRef } from 'react'

const LENGTH = 6

/* Six-box OTP input: numeric only, auto-advance, backspace navigation,
   paste support, per-box accessible labels. Value is controlled by the
   parent as a 6-character string ('' padded slots internally). */
export default function OtpInput({ value = '', onChange, disabled = false, invalid = false, autoFocus = true }) {
  const refs = useRef([])
  const digits = Array.from({ length: LENGTH }, (_, i) => value[i] || '')

  const setDigit = (index, digit) => {
    const next = digits.slice()
    next[index] = digit
    onChange(next.join(''))
    return next.join('')
  }

  const focus = (index) => refs.current[index]?.focus()

  const handleChange = (index, raw) => {
    const cleaned = String(raw).replace(/\D/g, '')
    if (!cleaned) { setDigit(index, ''); return }
    if (cleaned.length > 1) {
      // Typed/pasted run: fill forward from this box.
      const next = digits.slice()
      for (let i = 0; i < cleaned.length && index + i < LENGTH; i += 1) next[index + i] = cleaned[i]
      const joined = next.join('')
      onChange(joined)
      focus(Math.min(index + cleaned.length, LENGTH - 1))
      return
    }
    setDigit(index, cleaned)
    if (index < LENGTH - 1) focus(index + 1)
  }

  const handleKeyDown = (index, event) => {
    if (event.key === 'Backspace' && !digits[index] && index > 0) {
      event.preventDefault()
      focus(index - 1)
      setDigit(index - 1, '')
    } else if (event.key === 'ArrowLeft' && index > 0) {
      event.preventDefault(); focus(index - 1)
    } else if (event.key === 'ArrowRight' && index < LENGTH - 1) {
      event.preventDefault(); focus(index + 1)
    }
  }

  const handlePaste = (index, event) => {
    const text = (event.clipboardData?.getData('text') || '').replace(/\D/g, '')
    if (!text) return
    event.preventDefault()
    const next = digits.slice()
    for (let i = 0; i < text.length && index + i < LENGTH; i += 1) next[index + i] = text[i]
    onChange(next.join(''))
    focus(Math.min(index + text.length, LENGTH - 1))
  }

  return (
    <div className="flex justify-center gap-2" role="group" aria-label="One-time verification code">
      {digits.map((digit, index) => (
        <input
          key={index}
          ref={(el) => { refs.current[index] = el }}
          type="text"
          inputMode="numeric"
          autoComplete={index === 0 ? 'one-time-code' : 'off'}
          autoFocus={autoFocus && index === 0}
          aria-label={`Digit ${index + 1} of ${LENGTH}`}
          aria-invalid={invalid || undefined}
          value={digit}
          disabled={disabled}
          maxLength={1}
          onChange={(e) => handleChange(index, e.target.value)}
          onKeyDown={(e) => handleKeyDown(index, e)}
          onPaste={(e) => handlePaste(index, e)}
          className={`pg-tabular h-12 w-11 rounded-xl border bg-pg-elevated text-center text-lg font-semibold text-pg-text shadow-sm transition focus:outline-none focus:ring-2 focus:ring-pg-focus sm:h-14 sm:w-12 ${
            invalid ? 'border-rose-400 dark:border-rose-500/60' : 'border-pg-border focus:border-pg-focus'
          }`}
        />
      ))}
    </div>
  )
}
