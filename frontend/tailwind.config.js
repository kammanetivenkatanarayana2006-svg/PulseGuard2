/** @type {import('tailwindcss').Config} */
export default {
  darkMode: 'class',
  content: ['./index.html', './src/**/*.{js,jsx}'],
  theme: {
    extend: {
      colors: {
        brand: {
          50: '#eef4ff', 100: '#dbe7ff', 200: '#bfd3ff', 300: '#93b5ff', 400: '#608cff',
          500: '#3b82f6', 600: '#2563eb', 700: '#1d4ed8', 800: '#1e40af', 900: '#1e3a8a',
        },
        obsidian: {
          950: '#04060a', 900: '#070b12', 850: '#0d1422', 800: '#111b2c', 700: '#1b2942',
        },
        accent: { cyan: 'var(--pg-accent)', blue: 'var(--pg-accent-2)' },
        /* Semantic tokens (Phase 2): consume the --pg-* CSS variables so
           components stay theme-correct without per-component hex. Note:
           Tailwind opacity modifiers (bg-pg-card/50) do not work on CSS
           variable colours; use the tokens as-is. */
        pg: {
          bg: 'var(--pg-bg)',
          'bg-secondary': 'var(--pg-bg-secondary)',
          card: 'var(--pg-card)',
          elevated: 'var(--pg-elevated)',
          border: 'var(--pg-border)',
          'border-subtle': 'var(--pg-border-subtle)',
          text: 'var(--pg-text)',
          'text-secondary': 'var(--pg-text-secondary)',
          muted: 'var(--pg-text-muted)',
          accent: 'var(--pg-accent)',
          'accent-2': 'var(--pg-accent-2)',
          success: 'var(--pg-success)',
          warning: 'var(--pg-warning)',
          danger: 'var(--pg-danger)',
          info: 'var(--pg-info)',
          focus: 'var(--pg-focus)',
          'chart-1': 'var(--pg-chart-1)',
          'chart-2': 'var(--pg-chart-2)',
          'chart-3': 'var(--pg-chart-3)',
          'chart-4': 'var(--pg-chart-4)',
          'chart-5': 'var(--pg-chart-5)',
        },
      },
      fontFamily: {
        sans: ['Inter', 'ui-sans-system', 'system-ui', '-apple-system', 'Segoe UI', 'Roboto', 'Helvetica', 'Arial', 'sans-serif'],
        mono: ['ui-monospace', 'SFMono-Regular', 'Menlo', 'Consolas', 'monospace'],
      },
      boxShadow: {
        card: 'var(--pg-shadow-card)',
        elevated: 'var(--pg-shadow-elevated)',
        glow: 'var(--pg-glow)',
      },
      borderRadius: { xl2: '1rem' },
    },
  },
  plugins: [],
}
