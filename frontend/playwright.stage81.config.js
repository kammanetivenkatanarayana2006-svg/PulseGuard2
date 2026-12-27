import { defineConfig } from '@playwright/test'

// Stage 8.1 real E2E. Servers are started separately (isolated WSL backend on
// 127.0.0.1:8001 via the local relay on 8002, and a dedicated Vite dev server
// on 127.0.0.1:5174 pointing at it); this config never starts or stops servers.
export default defineConfig({
  testDir: './e2e-real',
  testMatch: /stage8[0-9]-.*\.spec\.js/,
  timeout: 300_000,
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
