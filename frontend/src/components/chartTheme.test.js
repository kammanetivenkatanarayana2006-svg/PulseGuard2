import { describe, expect, it } from 'vitest'
import { CHART_PALETTE_DARK, CHART_PALETTE_LIGHT, chartThemeFor } from './chartTheme'

describe('chartThemeFor', () => {
  it('returns the dark palette for dark theme', () => {
    expect(chartThemeFor('dark')).toBe(CHART_PALETTE_DARK)
    expect(CHART_PALETTE_DARK.series).toHaveLength(5)
    expect(new Set(CHART_PALETTE_DARK.series).size).toBe(5)
  })

  it('returns the light palette for light theme', () => {
    expect(chartThemeFor('light')).toBe(CHART_PALETTE_LIGHT)
    expect(CHART_PALETTE_LIGHT.series).toHaveLength(5)
  })

  it('defaults to light for unknown values and keeps palettes distinct', () => {
    expect(chartThemeFor(undefined)).toBe(CHART_PALETTE_LIGHT)
    expect(chartThemeFor('dark').grid).not.toBe(chartThemeFor('light').grid)
    expect(chartThemeFor('dark').tooltipBg).not.toBe(chartThemeFor('light').tooltipBg)
  })
})
