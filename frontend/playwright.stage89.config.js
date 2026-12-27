import { defineConfig } from '@playwright/test'

// Stage 8.9 real E2E - AIOps overview & incident intelligence (read-only).
// Servers are started separately (isolated WSL backend on 127.0.0.1:8001 via
// the loopback relay on 8002, dedicated Vite dev server on 127.0.0.1:5174).
// testMatch is explicit so the stateful earlier Stage 8 specs never run here.
export default defineConfig({
  testDir: './e2e-real',
  testMatch: /stage89-.*\.spec\.js/,
  timeout: 600_000,
  expect: { timeout: 30_000 },
  fullyParallel: false,
  workers: 1,
  reporter: [['list']],
  use: {
    baseURL: 'http://127.0.0.1:5174',
    channel: 'chrome',
    headless: true,
    screenshot: 'only-on-failure',
    trace: 'retain-on-failure',
  },
})
