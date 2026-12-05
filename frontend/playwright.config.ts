import crypto from 'node:crypto'
import fs from 'node:fs'
import { defineConfig } from '@playwright/test'

const MAC_CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
const LOCAL_VENV_PYTHON = '/Users/berniepham/Code/techdatalab/autoinfra/autoinfraenv/bin/python'

const executablePath =
  process.env.CHROMIUM_PATH ||
  (!process.env.PLAYWRIGHT_BROWSERS_PATH && fs.existsSync(MAC_CHROME) ? MAC_CHROME : undefined)

const pythonBin =
  process.env.PYTHON || (fs.existsSync(LOCAL_VENV_PYTHON) ? LOCAL_VENV_PYTHON : 'python')

function worktreePortPair(): [number, number] {
  const cwd = process.cwd()
  if (!cwd.includes('worktrees')) return [8765, 8766]
  const digest = crypto.createHash('sha256').update(cwd).digest()
  const slot = digest.readUInt16BE(0) % 400
  const base = 9000 + slot * 2
  return [base, base + 1]
}

const [defaultLegacyPort, defaultSessionPort] = worktreePortPair()
const legacyPort = Number(process.env.E2E_LEGACY_PORT || defaultLegacyPort)
const sessionPort = Number(process.env.E2E_PORT || defaultSessionPort)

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
        baseURL: `http://127.0.0.1:${sessionPort}`,
      },
    },
    {
      name: 'designer',
      testDir: 'e2e',
      testMatch: ['designer.spec.ts', 'screenshots.spec.ts'],
      use: {
        baseURL: `http://127.0.0.1:${legacyPort}`,
      },
    },
  ],
  webServer: [
    {
      command: `${pythonBin} e2e/serve.py --mode test-headers --port ${legacyPort}`,
      url: `http://127.0.0.1:${legacyPort}/designer/`,
      reuseExistingServer: false,
      timeout: 60_000,
      env: { PYTHONPATH: '../src' },
    },
    {
      command: `${pythonBin} e2e/serve.py --mode session --port ${sessionPort}`,
      url: `http://127.0.0.1:${sessionPort}/api/v1/health`,
      reuseExistingServer: false,
      timeout: 60_000,
      env: { PYTHONPATH: '../src' },
    },
  ],
})
