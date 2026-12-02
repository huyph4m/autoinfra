import { defineConfig } from '@playwright/test'

// Chromium is preinstalled in this environment (PLAYWRIGHT_BROWSERS_PATH); never download.
// The e2e server is the real FastAPI app (test-header identity, in-memory stores) serving the
// built designer, started by e2e/serve.py.
export default defineConfig({
  testDir: 'e2e',
  timeout: 60_000,
  workers: 1,
  retries: 0,
  reporter: 'list',
  use: {
    baseURL: 'http://127.0.0.1:8765',
    trace: 'off',
    viewport: { width: 1440, height: 900 },
    launchOptions: process.env.CHROMIUM_PATH ? { executablePath: process.env.CHROMIUM_PATH } : {},
  },
  webServer: {
    command: 'python e2e/serve.py',
    url: 'http://127.0.0.1:8765/designer/',
    reuseExistingServer: false,
    timeout: 60_000,
    env: { PYTHONPATH: '../src' },
  },
})
