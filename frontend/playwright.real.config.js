import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: './e2e-real',
  timeout: 90_000,
  fullyParallel: false,
  workers: 1,
  reporter: [['list']],
  use: {
    baseURL: 'http://127.0.0.1:5173',
    channel: 'chrome',
    headless: true,
    screenshot: 'only-on-failure',
    trace: 'retain-on-failure',
  },
  webServer: [
    {
      command: 'python ../tests/run_e2e_backend.py',
      url: 'http://127.0.0.1:8001/health',
      reuseExistingServer: false,
      timeout: 120_000,
    },
    {
      // Never reuse an already-running dev server: it may have been started
      // without VITE_API_BASE_URL (defaulting to the main backend/database)
      // while these tests create users and monitors. Failing fast on a busy
      // port is safer than silently writing test data to the wrong database.
      command: 'npm run dev -- --host 127.0.0.1',
      url: 'http://127.0.0.1:5173',
      reuseExistingServer: false,
      timeout: 120_000,
      env: {
        VITE_API_BASE_URL: 'http://127.0.0.1:8001',
      },
    },
  ],
})
