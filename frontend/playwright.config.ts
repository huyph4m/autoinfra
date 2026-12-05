import fs from 'node:fs'
import { defineConfig } from '@playwright/test'

const MAC_CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
const LOCAL_VENV_PYTHON = '/Users/berniepham/Code/techdatalab/autoinfra/autoinfraenv/bin/python'

const executablePath =
  process.env.CHROMIUM_PATH ||
  (!process.env.PLAYWRIGHT_BROWSERS_PATH && fs.existsSync(MAC_CHROME) ? MAC_CHROME : undefined)

const pythonBin =
  process.env.PYTHON || (fs.existsSync(LOCAL_VENV_PYTHON) ? LOCAL_VENV_PYTHON : 'python')

export default defineConfig({
  testDir: 'e2e',
  timeout: 60_000,
  workers: 1,
  retries: 0,
  reporter: 'list',
  use: {
    trace: 'off',
    viewport: { width: 1440, height: 900 },
    launchOptions: executablePath ? { executablePath } : {},
  },
  projects: [
    {
      name: 'app',
      testDir: 'e2e',
      testMatch: ['**/*.spec.ts'],
      testIgnore: ['designer.spec.ts', 'screenshots.spec.ts'],
      use: {
        baseURL: 'http://127.0.0.1:8766',
      },
    },
    {
      name: 'designer',
      testDir: 'e2e',
      testMatch: ['designer.spec.ts', 'screenshots.spec.ts'],
      use: {
        baseURL: 'http://127.0.0.1:8765',
      },
    },
  ],
  webServer: [
    {
      command: `${pythonBin} e2e/serve.py --mode test-headers --port 8765`,
      url: 'http://127.0.0.1:8765/designer/',
      reuseExistingServer: false,
      timeout: 60_000,
      env: { PYTHONPATH: '../src' },
    },
    {
      command: `${pythonBin} e2e/serve.py --mode session --port 8766`,
      url: 'http://127.0.0.1:8766/api/v1/health',
      reuseExistingServer: false,
      timeout: 60_000,
      env: { PYTHONPATH: '../src' },
    },
  ],
})
