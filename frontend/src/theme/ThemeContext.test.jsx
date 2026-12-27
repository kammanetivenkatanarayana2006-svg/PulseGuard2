import { beforeEach, describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { ThemeProvider, useTheme } from './ThemeContext'

function Probe() {
  const { theme, toggleTheme } = useTheme()
  return <button type="button" onClick={toggleTheme}>theme:{theme}</button>
}

describe('ThemeContext', () => {
  beforeEach(() => { localStorage.clear(); document.documentElement.className = '' })

  it('defaults to dark (Dark Obsidian) with no persisted preference', () => {
    render(<ThemeProvider><Probe /></ThemeProvider>)
    expect(screen.getByRole('button')).toHaveTextContent('theme:dark')
    expect(document.documentElement).toHaveClass('dark')
  })

  it('restores persisted light theme and switches with persistence', async () => {
    localStorage.setItem('pulseguard.theme', 'light')
    const user = userEvent.setup()
    render(<ThemeProvider><Probe /></ThemeProvider>)
    expect(screen.getByRole('button')).toHaveTextContent('theme:light')
    await user.click(screen.getByRole('button'))
    expect(screen.getByRole('button')).toHaveTextContent('theme:dark')
    expect(localStorage.getItem('pulseguard.theme')).toBe('dark')
    expect(document.documentElement).toHaveClass('dark')
  })
})
