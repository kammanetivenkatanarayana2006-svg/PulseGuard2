import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { ErrorState } from './States'

describe('ErrorState (Prompt 16)', () => {
  it('preserves synthetic { message } errors instead of the generic network text', () => {
    render(<ErrorState error={{ message: 'Enter the six-digit code from your email.' }} />)
    expect(screen.getByText('Enter the six-digit code from your email.')).toBeInTheDocument()
    expect(screen.queryByText(/Unable to reach the PulseGuard API/)).toBeNull()
  })

  it('still renders normalized API errors with their code', () => {
    render(
      <ErrorState
        error={{ status: 429, code: 'rate_limit_exceeded', message: 'Too many requests.' }}
      />,
    )
    expect(screen.getByText('Too many requests.')).toBeInTheDocument()
    expect(screen.getByText('rate_limit_exceeded')).toBeInTheDocument()
  })
})
