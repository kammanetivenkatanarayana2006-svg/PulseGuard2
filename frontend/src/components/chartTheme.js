import { useMemo } from 'react'
import { useTheme } from '../theme/ThemeContext'

/* Centralized chart palette (Phase 2). Values mirror the --pg-chart-*
   CSS tokens in index.css so JS-driven Recharts colours and CSS-driven
   colours cannot drift. Existing pages keep their local chart logic
   until their redesign phase; new/migrated charts should consume this
   helper instead of hardcoding hex series colours. */
export const CHART_PALETTE_DARK = {
  series: ['#3b82f6', '#10b981', '#f59e0b', '#f43f5e', '#22d3ee'],
  grid: 'rgba(148, 163, 184, 0.16)',
  tick: '#94a3b8',
  cursor: 'rgba(148, 163, 184, 0.14)',
  tooltipBg: '#0d1626',
  tooltipBorder: 'rgba(148, 163, 184, 0.25)',
  tooltipText: '#e2e8f0',
}

export const CHART_PALETTE_LIGHT = {
  series: ['#2563eb', '#059669', '#d97706', '#e11d48', '#0891b2'],
  grid: '#e2e8f0',
  tick: '#64748b',
  cursor: 'rgba(15, 23, 42, 0.06)',
  tooltipBg: '#ffffff',
  tooltipBorder: '#e2e8f0',
  tooltipText: '#0f172a',
}

export function chartThemeFor(theme) {
  return theme === 'dark' ? CHART_PALETTE_DARK : CHART_PALETTE_LIGHT
}

export function useChartTheme() {
  const { theme } = useTheme()
  return useMemo(() => chartThemeFor(theme), [theme])
}
