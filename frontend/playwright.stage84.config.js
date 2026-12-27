import { defineConfig } from '@playwright/test'

// Stage 8.4 real E2E - agent telemetry and AIOps consumption.
// Servers are started separately (isolated WSL backend on 127.0.0.1:8001 via the
// loopback relay on 8002, dedicated Vite dev server on 127.0.0.1:5174).
// testMatch is explicit so the stateful Stage 8.1/8.2/8.3 specs never run here.
export default defineConfig({
  testDir: './e2e-real',
  testMatch: /stage84-.*\.spec\.js/,
  timeout: 180_000,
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
