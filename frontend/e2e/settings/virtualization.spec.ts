import { type ChildProcess, spawn } from 'node:child_process'
import fs from 'node:fs'
import net from 'node:net'
import AxeBuilder from '@axe-core/playwright'
import {
  type APIRequestContext,
  type Page,
  expect,
  request as playwrightRequest,
  test,
} from '@playwright/test'

const ADMIN_LOGIN = 'admin'
const ADMIN_PASS = 'Correct-Horse-9-Battery'
const OPERATOR_LOGIN = 'operator'
const USER_PASS = 'Another-Strong-Pass-7'

const PLANTED_SECRETS = [
  ADMIN_PASS,
  'e2e-fake-vcenter-v1-marker',
  'e2e-fake-vcenter-v2-marker',
  'e2e-platform-vcenter-east-marker',
  'e2e-platform-vcenter-west-marker',
]

const LOCAL_VENV_PYTHON = '/Users/berniepham/Code/techdatalab/autoinfra/autoinfraenv/bin/python'

async function getFreePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const srv = net.createServer()
    srv.listen(0, '127.0.0.1', () => {
      const addr = srv.address()
      const port = typeof addr === 'object' && addr ? addr.port : 0
      srv.close((err) => (err ? reject(err) : resolve(port)))
    })
    srv.on('error', reject)
  })
}

async function waitForHealth(baseUrl: string, timeoutMs = 25_000): Promise<void> {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    try {
      const res = await fetch(`${baseUrl}/api/v1/health`)
      if (res.ok) return
    } catch {
      /* server still starting */
    }
    await new Promise((r) => setTimeout(r, 150))
  }
  throw new Error(`Timed out waiting for E2E server at ${baseUrl}`)
}

function resolvePythonBin(): string {
  return process.env.PYTHON || (fs.existsSync(LOCAL_VENV_PYTHON) ? LOCAL_VENV_PYTHON : 'python')
}

function trackExternalRequests(page: Page): string[] {
  const external: string[] = []
  page.on('request', (req) => {
    const url = new URL(req.url())
    if (url.protocol === 'data:' || url.protocol === 'blob:') return
    if (url.hostname !== '127.0.0.1' && url.hostname !== 'localhost') {
      external.push(req.url())
    }
  })
  return external
}

async function assertAccessible(page: Page) {
  const results = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa'])
    .analyze()
  expect(
    results.violations,
    results.violations.map((v) => `${v.id}: ${v.help} (${v.nodes.length} nodes)`).join('\n'),
  ).toEqual([])
}

async function assertAccessibleInBothThemes(page: Page) {
  await assertAccessible(page)
  await page.getByTestId('shell-user-menu').click()
  await page.getByTestId('theme-toggle').click()
  await assertAccessible(page)
  await page.getByTestId('shell-user-menu').click()
  await page.getByTestId('theme-toggle').click()
}

async function assertEveryFormControlLabeled(page: Page) {
  const unlabeled = await page.evaluate(() => {
    const controls = Array.from(
      document.querySelectorAll<HTMLElement>(
        'input:not([type="hidden"]), select, textarea, button[role="switch"]',
      ),
    )
    const bad: string[] = []
    for (const el of controls) {
      if (el.getAttribute('aria-hidden') === 'true') continue
      const style = window.getComputedStyle(el)
      if (style.display === 'none' || style.visibility === 'hidden') continue
      const asInput = el as HTMLInputElement
      const hasHtmlLabel = Boolean(
        asInput.labels && asInput.labels.length > 0 && asInput.labels[0]?.textContent?.trim(),
      )
      const ariaLabel = el.getAttribute('aria-label')?.trim()
      const ariaLabelledBy = el.getAttribute('aria-labelledby')?.trim()
      const hasAriaLabelledBy = Boolean(
        ariaLabelledBy &&
          ariaLabelledBy
            .split(/\s+/)
            .some((id) => Boolean(document.getElementById(id)?.textContent?.trim())),
      )
      if (!hasHtmlLabel && !ariaLabel && !hasAriaLabelledBy) {
        bad.push(
          `${el.tagName.toLowerCase()}#${el.id || '(no-id)'}[data-testid="${el.dataset.testid ?? ''}"]`,
        )
      }
    }
    return bad
  })
  expect(unlabeled, `Unlabeled controls: ${unlabeled.join(', ')}`).toEqual([])
}

async function assertNoPlantedSecrets(page: Page, capturedPayloads: string[]) {
  const html = await page.content()
  for (const marker of PLANTED_SECRETS) {
    expect(html).not.toContain(marker)
    for (const body of capturedPayloads) {
      expect(body).not.toContain(marker)
    }
  }
}

async function signInViaUi(page: Page, baseUrl: string, login: string, password: string) {
  await page.goto(`${baseUrl}/sign-in`)
  await expect(page.getByTestId('sign-in-view')).toBeVisible()
  await page.getByTestId('sign-in-login').fill(login)
  await page.getByTestId('sign-in-password').fill(password)
  await page.getByTestId('sign-in-submit').click()
  await expect(page.getByTestId('shell-layout')).toBeVisible()
}

async function bearerToken(
  request: APIRequestContext,
  login: string,
  password: string,
): Promise<string> {
  const res = await request.post('/api/v1/auth/sign-in', {
    data: { login, password, delivery: 'bearer' },
  })
  expect(res.ok()).toBeTruthy()
  return (await res.json()).token as string
}

async function apiCounts(
  request: APIRequestContext,
  token: string,
): Promise<{ connections: number; platforms: number }> {
  const [cRes, pRes] = await Promise.all([
    request.get('/api/v1/connections?limit=200', {
      headers: { Authorization: `Bearer ${token}` },
    }),
    request.get('/api/v1/virtualization/platforms?limit=200', {
      headers: { Authorization: `Bearer ${token}` },
    }),
  ])
  expect(cRes.ok()).toBeTruthy()
  expect(pRes.ok()).toBeTruthy()
  const cJson = (await cRes.json()) as { total: number }
  const pJson = (await pRes.json()) as { total: number }
  return { connections: cJson.total, platforms: pJson.total }
}

test.describe('T78 Add-a-Virtualization-Platform Wizard & Platform Management Screens (A4.3)', () => {
  let serverProc: ChildProcess | null = null
  let baseUrl = ''
  let apiRequest: APIRequestContext
  let adminBearer = ''
  let settingsViewOnlyLogin = ''

  test.beforeAll(async () => {
    const port = await getFreePort()
    baseUrl = `http://127.0.0.1:${port}`
    serverProc = spawn(
      resolvePythonBin(),
      ['e2e/serve.py', '--mode', 'session', '--port', String(port)],
      {
        env: { ...process.env, PYTHONPATH: '../src' },
        stdio: 'ignore',
      },
    )
    await waitForHealth(baseUrl)
    apiRequest = await playwrightRequest.newContext({ baseURL: baseUrl })
    adminBearer = await bearerToken(apiRequest, ADMIN_LOGIN, ADMIN_PASS)

    // Create a custom role holding `settings.view` + `virtualization.view` WITHOUT `virtualization.manage`
    const roleRes = await apiRequest.post('/api/v1/rbac/roles', {
      headers: { Authorization: `Bearer ${adminBearer}`, 'X-Cyberrange-Tenant': 'acme' },
      data: {
        id: 'settings_virt_viewer',
        description: 'Holds settings.view and virtualization.view without virtualization.manage',
        permissions: ['settings.view', 'virtualization.view'],
      },
    })
    expect(roleRes.ok()).toBeTruthy()

    settingsViewOnlyLogin = `virtviewer_${Date.now().toString(36)}`
    const inviteRes = await apiRequest.post('/api/v1/users', {
      headers: { Authorization: `Bearer ${adminBearer}`, 'X-Cyberrange-Tenant': 'acme' },
      data: {
        login: settingsViewOnlyLogin,
        display_name: 'Settings Virt Viewer',
        email: `${settingsViewOnlyLogin}@acme.invalid`,
        tenants: ['acme'],
        platform_admin: false,
      },
    })
    expect(inviteRes.ok()).toBeTruthy()
    const invited = (await inviteRes.json()) as {
      user: { id: string }
      invitation: { token: string }
    }

    const acceptRes = await apiRequest.post('/api/v1/auth/accept-invitation', {
      data: { token: invited.invitation.token, password: USER_PASS },
    })
    expect(acceptRes.ok()).toBeTruthy()

    const assignRes = await apiRequest.post('/api/v1/rbac/assignments', {
      headers: { Authorization: `Bearer ${adminBearer}`, 'X-Cyberrange-Tenant': 'acme' },
      data: {
        user_id: invited.user.id,
        role: 'settings_virt_viewer',
        scope: 'tenant',
        tenant: 'acme',
      },
    })
    expect(assignRes.ok()).toBeTruthy()
  })

  test.afterAll(async () => {
    await apiRequest?.dispose()
    if (serverProc && !serverProc.killed) {
      serverProc.kill('SIGTERM')
      serverProc = null
    }
  })

  test('c2, c3 & c5: dynamic platform-types API rendering & preselection, endpoint browser validation, probe gate + dirty-clears-probe + failed-probe code, and Cancel-creates-nothing API proof', async ({
    page,
  }) => {
    const external = trackExternalRequests(page)
    await signInViaUi(page, baseUrl, ADMIN_LOGIN, ADMIN_PASS)

    const beforeCounts = await apiCounts(apiRequest, adminBearer)

    // 1. Dynamic multi-type API proof (D22): when API offers 2 types, both render and neither is preselected
    await page.route('**/api/v1/virtualization/platform-types', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          types: [
            {
              kind: 'vcenter',
              name: 'VMware vCenter',
              description: 'Monitor a vCenter with clusters, hosts, datastores and VMs.',
              connection_type: 'vcenter',
              icon: 'virtualization',
              supports_tls: true,
              requires_credential: true,
            },
            {
              kind: 'simulated',
              name: 'Dynamic Lab Hypervisor',
              description: 'Synthetic API-provided platform type for D22 dynamic tile test.',
              connection_type: 'simulated',
              icon: 'host',
              supports_tls: false,
              requires_credential: false,
            },
          ],
        }),
      })
    })

    await page.goto(`${baseUrl}/settings/virtualization/new`)
    await expect(page.getByTestId('settings-virtualization-wizard-view')).toBeVisible()
    await expect(page.getByTestId('wizard-type-tile-vcenter')).toBeVisible()
    await expect(page.getByTestId('wizard-type-tile-simulated')).toContainText(
      'Dynamic Lab Hypervisor',
    )
    await expect(page.getByTestId('wizard-type-selected-badge')).toHaveCount(0)
    await expect(page.getByTestId('wizard-next')).toBeDisabled()

    await page.unroute('**/api/v1/virtualization/platform-types')

    // 2. Real API returns 1 type (`vcenter`) -> preselected automatically (c2), Cancel on Step 1 creates nothing
    await page.goto(`${baseUrl}/settings/virtualization/new`)
    await expect(page.getByTestId('wizard-type-tile-vcenter')).toBeVisible()
    await expect(page.getByTestId('wizard-type-radio-vcenter')).toBeChecked()
    await expect(page.getByTestId('wizard-type-selected-badge')).toHaveText('Selected')
    await expect(page.getByTestId('wizard-next')).toBeEnabled()

    await assertEveryFormControlLabeled(page)
    await assertAccessibleInBothThemes(page)

    // Advance to Step 2 — Next immediately disabled until probe passes (c3)
    await page.getByTestId('wizard-next').click()
    await expect(page.getByTestId('wizard-heading')).toContainText(
      'Step 2 of 3: Connection & credentials',
    )
    await expect(page.getByTestId('wizard-next')).toBeDisabled()

    await assertEveryFormControlLabeled(page)
    await assertAccessibleInBothThemes(page)

    // Endpoint refuses scheme, path, and user information in the browser (c3)
    const epInput = page.getByTestId('wizard-endpoint-input')
    for (const invalidEp of [
      'https://vcenter-west.lab.internal',
      'vcenter-west.lab.internal/sdk',
      'admin@vcenter-west.lab.internal',
    ]) {
      await epInput.fill(invalidEp)
      await expect(page.getByTestId('form-field-error-code').first()).toHaveText('invalid_endpoint')
      await expect(page.getByTestId('wizard-test-connection')).toBeDisabled()
      await expect(page.getByTestId('wizard-next')).toBeDisabled()
    }

    // Valid endpoint + unresolved secret reference -> failed probe displays status and stable error code (c3)
    await page.getByTestId('wizard-name-input').fill('Cancel Check vCenter')
    await epInput.fill('vc-cancel-check.lab.internal')
    await page.getByTestId('wizard-credential-ref').fill('secret://vcenter/lab/missing')

    await expect(page.getByTestId('wizard-test-connection')).toBeEnabled()
    await page.getByTestId('wizard-test-connection').click()

    const failedBanner = page.getByTestId('wizard-probe-result')
    await expect(failedBanner).toHaveAttribute('data-probe-ok', 'false')
    await expect(page.getByTestId('wizard-probe-status')).toHaveText('down')
    await expect(page.getByTestId('wizard-probe-error-code')).toHaveText('credential_unresolved')
    await expect(page.getByTestId('wizard-next')).toBeDisabled()

    // Switch to valid seeded reference -> Test connection passes -> Next unlocks (c3)
    await page.getByTestId('wizard-credential-ref').fill('secret://vcenter/lab/west')
    await expect(page.getByTestId('wizard-probe-result')).toHaveCount(0)
    await page.getByTestId('wizard-test-connection').click()

    await expect(page.getByTestId('wizard-probe-result')).toHaveAttribute('data-probe-ok', 'true')
    await expect(page.getByTestId('wizard-next')).toBeEnabled()

    // Changing endpoint, TLS, CA ref, or credential clears probe result and re-disables Next (c3)
    await page.getByTestId('wizard-tls-verify').uncheck()
    await expect(page.getByTestId('wizard-probe-result')).toHaveCount(0)
    await expect(page.getByTestId('wizard-next')).toBeDisabled()

    // Re-check TLS and pass probe again, advance to Step 3, open Finish modal, cancel modal, then Cancel wizard (c5)
    await page.getByTestId('wizard-tls-verify').check()
    await page.getByTestId('wizard-test-connection').click()
    await expect(page.getByTestId('wizard-probe-result')).toHaveAttribute('data-probe-ok', 'true')
    await page.getByTestId('wizard-next').click()

    await expect(page.getByTestId('wizard-heading')).toContainText(
      'Step 3 of 3: Metrics & polling',
    )
    await page.getByTestId('wizard-next').click()
    await expect(page.getByTestId('wizard-finish-confirm-modal')).toBeVisible()
    await page.getByTestId('wizard-finish-cancel').click()
    await expect(page.getByTestId('wizard-finish-confirm-modal')).toHaveCount(0)

    await page.getByTestId('wizard-cancel').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-accept').click()
    await expect(page).toHaveURL(/\/settings\/virtualization$/)

    // Verify via API that ZERO connection and ZERO platform were created!
    const afterCancelCounts = await apiCounts(apiRequest, adminBearer)
    expect(afterCancelCounts).toEqual(beforeCounts)
    expect(external).toEqual([])
  })

  test('c4: reference mode shows supplying env vars & resolution status; New credential mode appears ONLY when encrypted_secret_store_available === true, masks passwords, blocks mismatch in browser, and leaks zero secrets', async ({
    page,
  }) => {
    const capturedResponses: string[] = []
    page.on('response', async (res) => {
      if (res.url().includes('/api/v1/')) {
        try {
          capturedResponses.push(await res.text())
        } catch {
          /* ignore aborted response */
        }
      }
    })

    await signInViaUi(page, baseUrl, ADMIN_LOGIN, ADMIN_PASS)
    await page.goto(`${baseUrl}/settings/virtualization/new`)
    await page.getByTestId('wizard-next').click()

    // 1. Default deployment (`encrypted_secret_store_available: false`): New credential mode is ABSENT
    await expect(page.getByTestId('wizard-credential-mode')).toHaveCount(0)
    await expect(page.getByTestId('wizard-new-cred-password')).toHaveCount(0)

    // Pick known resolved reference `secret://vcenter/lab/east`
    const knownSelect = page.getByTestId('wizard-known-ref-select')
    await expect(knownSelect).toBeVisible()
    await knownSelect.selectOption('secret://vcenter/lab/east')
    await expect(page.getByTestId('wizard-ref-username-var')).toHaveText(
      'CR_SECRET_VCENTER_LAB_EAST_USERNAME',
    )
    await expect(page.getByTestId('wizard-ref-password-var')).toHaveText(
      'CR_SECRET_VCENTER_LAB_EAST_PASSWORD',
    )
    await expect(page.getByTestId('wizard-ref-resolution')).toContainText('Resolved')

    // Pick known unresolved reference `secret://runs/api/manifest-signing`
    await knownSelect.selectOption('secret://runs/api/manifest-signing')
    await expect(page.getByTestId('wizard-ref-username-var')).toHaveText(
      'CR_SECRET_RUNS_API_MANIFEST_SIGNING_USERNAME',
    )
    await expect(page.getByTestId('wizard-ref-password-var')).toHaveText(
      'CR_SECRET_RUNS_API_MANIFEST_SIGNING_PASSWORD',
    )
    await expect(page.getByTestId('wizard-ref-resolution')).toContainText('Unresolved')

    await assertNoPlantedSecrets(page, capturedResponses)

    // 2. Mock `encrypted_secret_store_available: true` (D18 / T72 readiness)
    let secretPutCount = 0
    let probeCount = 0
    await page.route('**/api/v1/settings/status', async (route) => {
      const resp = await route.fetch()
      const json = (await resp.json()) as Record<string, unknown>
      await route.fulfill({
        response: resp,
        json: {
          ...json,
          encrypted_secret_store_available: true,
        },
      })
    })
    await page.route('**/api/v1/secrets', async (route) => {
      secretPutCount += 1
      const reqJson = (await route.request().postDataJSON()) as { ref: string }
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          ref: reqJson.ref,
          version: 1,
          resolved: true,
          store: 'encrypted',
        }),
      })
    })
    await page.route('**/api/v1/virtualization/probe', async (route) => {
      probeCount += 1
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          ok: true,
          status: 'healthy',
          reason: 'ok',
          latency_ms: 9,
          product_version: '8.0.3',
          api_type: 'VirtualCenter',
          simulated: true,
          observed_at: new Date().toISOString(),
        }),
      })
    })

    await page.goto(`${baseUrl}/settings/virtualization/new`)
    await page.getByTestId('wizard-next').click()

    const modeSelect = page.getByTestId('wizard-credential-mode')
    await expect(modeSelect).toBeVisible()
    await modeSelect.selectOption('new')

    const pwInput = page.getByTestId('wizard-new-cred-password')
    const confirmInput = page.getByTestId('wizard-new-cred-confirm')
    await expect(pwInput).toHaveAttribute('type', 'password')
    await expect(confirmInput).toHaveAttribute('type', 'password')
    await expect(pwInput).toHaveValue('')
    await expect(confirmInput).toHaveValue('')

    await assertEveryFormControlLabeled(page)
    await assertAccessibleInBothThemes(page)

    await page.getByTestId('wizard-name-input').fill('Encrypted Store vCenter')
    await page.getByTestId('wizard-endpoint-input').fill('vc-encrypted.lab.internal')
    await page.getByTestId('wizard-new-cred-name').fill('lab-enc-cred')
    await page.getByTestId('wizard-new-cred-username').fill('svc-enc@vsphere.local')
    await pwInput.fill('WriteOnly-Secret-77!')
    await confirmInput.fill('Mismatch-Secret-88!')

    // Mismatch is stopped immediately in browser with `password_mismatch` — zero requests sent
    await expect(page.getByTestId('form-field-error-code')).toHaveText('password_mismatch')
    await expect(page.getByTestId('wizard-test-connection')).toBeDisabled()
    await expect(page.getByTestId('wizard-next')).toBeDisabled()
    expect(secretPutCount).toBe(0)
    expect(probeCount).toBe(0)

    // Matching confirm password unlocks Test connection -> writes PUT /secrets + probes cleanly
    await confirmInput.fill('WriteOnly-Secret-77!')
    await expect(page.getByTestId('form-field-error-code')).toHaveCount(0)
    await expect(page.getByTestId('wizard-test-connection')).toBeEnabled()
    await page.getByTestId('wizard-test-connection').click()

    await expect(page.getByTestId('wizard-probe-result')).toHaveAttribute('data-probe-ok', 'true')
    await expect(page.getByTestId('wizard-next')).toBeEnabled()
    expect(secretPutCount).toBe(1)
    expect(probeCount).toBe(1)

    // Clean up without creating platform
    await page.unrouteAll({ behavior: 'ignoreErrors' })
    await page.getByTestId('wizard-cancel').click()
    await page.getByTestId('confirm-accept').click()
    await expect(page).toHaveURL(/\/settings\/virtualization$/)
  })

  test('c1, c5 & c6: end-to-end 3-step wizard registration with first-poll discovery, followed by Poll now, Edit, Disable, Enable, and confirmed Delete on the platforms list', async ({
    page,
  }) => {
    await signInViaUi(page, baseUrl, ADMIN_LOGIN, ADMIN_PASS)

    // Open `/settings/virtualization`, verify seeded platforms & inventory-site undeletable explanation
    await page.goto(`${baseUrl}/settings/virtualization`)
    await expect(page.getByTestId('settings-virtualization-list-view')).toBeVisible()
    await expect(page.getByTestId('virt-platforms-table')).toContainText('lab-east vCenter')

    // Inventory-site platform (`mock`) has disabled Delete button + clear visible explanation
    const undeletableNote = page.locator('[data-testid^="virt-undeletable-reason-"]').first()
    await expect(undeletableNote).toBeVisible()
    await expect(undeletableNote).toContainText('inventory site')

    await assertEveryFormControlLabeled(page)
    await assertAccessibleInBothThemes(page)

    // Click `+ Add a virtualization platform`
    await page.getByTestId('virt-add-platform-btn').click()
    await expect(page).toHaveURL(/\/settings\/virtualization\/new$/)

    // Step 1: Type (`vcenter` preselected) -> Next
    await expect(page.getByTestId('wizard-type-radio-vcenter')).toBeChecked()
    await page.getByTestId('wizard-next').click()

    // Step 2: Enter Name, Endpoint, and seeded `secret://vcenter/lab/west` reference -> Test connection
    const newPlatformName = 'lab-west vCenter'
    const newEndpoint = 'vcenter-west.lab.internal:443'
    await page.getByTestId('wizard-name-input').fill(newPlatformName)
    await page.getByTestId('wizard-endpoint-input').fill(newEndpoint)
    await page.getByTestId('wizard-credential-ref').fill('secret://vcenter/lab/west')
    await page.getByTestId('wizard-ref-username').fill('svc-wizard@vsphere.local')

    await expect(page.getByTestId('wizard-ref-username-var')).toHaveText(
      'CR_SECRET_VCENTER_LAB_WEST_USERNAME',
    )
    await expect(page.getByTestId('wizard-ref-password-var')).toHaveText(
      'CR_SECRET_VCENTER_LAB_WEST_PASSWORD',
    )

    await page.getByTestId('wizard-test-connection').click()
    await expect(page.getByTestId('wizard-probe-result')).toHaveAttribute('data-probe-ok', 'true')
    await expect(page.getByTestId('wizard-probe-result')).toContainText('OK — vCenter 8.0.2')
    await expect(page.getByTestId('wizard-ref-resolution')).toContainText('Resolved')

    await page.getByTestId('wizard-next').click()

    // Step 3: Metrics & polling — verify capacity is always on, customize metrics/interval/visibility
    await expect(page.getByTestId('wizard-heading')).toContainText(
      'Step 3 of 3: Metrics & polling',
    )
    await expect(page.getByTestId('wizard-metric-capacity')).toBeChecked()
    await expect(page.getByTestId('wizard-metric-capacity')).toBeDisabled()
    await page.getByTestId('wizard-metric-alarms').uncheck()

    const pollInput = page.getByTestId('wizard-poll-interval')
    await expect(pollInput).toHaveValue('300')
    await pollInput.fill('30')
    await expect(page.getByTestId('form-field-error-code')).toHaveText('out_of_bounds')
    await expect(page.getByTestId('wizard-next')).toBeDisabled()

    await pollInput.fill('180')
    await page.getByTestId('wizard-visibility').selectOption('shared')
    await expect(page.getByTestId('wizard-next')).toBeDisabled()

    const tagField = page.getByTestId('tag-input-field')
    await tagField.fill('acme')
    await tagField.press('Enter')
    await expect(page.getByTestId('tag-chip')).toContainText('acme')
    await expect(page.getByTestId('wizard-next')).toBeEnabled()

    await assertEveryFormControlLabeled(page)
    await assertAccessibleInBothThemes(page)

    // Click Finish -> Confirmation modal names exact endpoint and A4.3 read-only statement (c5)
    await page.getByTestId('wizard-next').click()
    const finishModal = page.getByTestId('wizard-finish-confirm-modal')
    await expect(finishModal).toBeVisible()
    await expect(page.getByTestId('wizard-confirm-endpoint')).toHaveText(newEndpoint)
    await expect(page.getByTestId('wizard-readonly-statement')).toHaveText(
      'The platform will read from this vCenter. It never changes it.',
    )
    await assertAccessible(page)

    await page.getByTestId('wizard-finish-accept').click()

    // First-poll discovery summary modal shows discovered clusters, hosts, datastores, VMs (c1)
    await expect(page.getByTestId('wizard-discovery-modal')).toBeVisible()
    await expect(page.getByTestId('wizard-discovery-summary')).toContainText(newPlatformName)
    await expect(page.getByTestId('wizard-discovered-clusters')).toHaveText('0')
    await expect(page.getByTestId('wizard-discovered-hosts')).toHaveText('0')
    await expect(page.getByTestId('wizard-discovered-datastores')).toHaveText('0')
    await expect(page.getByTestId('wizard-discovered-vms')).toHaveText('0')
    await assertAccessible(page)

    await page.getByTestId('wizard-discovery-done').click()
    await expect(page).toHaveURL(/\/settings\/virtualization$/)

    // Platform now appears in `/settings/virtualization` list with first-poll results (c1)
    const createdRow = page.locator(`tr[data-platform-name="${newPlatformName}"]`)
    await expect(createdRow).toBeVisible()
    await expect(createdRow).toContainText('VMware vCenter')
    await expect(createdRow).toContainText(newEndpoint)
    await expect(createdRow).toContainText('Simulated')
    await expect(createdRow).toContainText('OK')
    await expect(createdRow).toContainText('180 s')
    await expect(createdRow).toContainText('0 / 0')

    const rowTestId = await createdRow.getAttribute('data-testid')
    expect(rowTestId).toBeTruthy()
    const createdId = (rowTestId ?? '').replace(/^virt-row-/, '')

    // c6: Poll now
    await page.getByTestId(`virt-poll-${createdId}`).click()
    await expect(page.getByTestId('virt-action-banner')).toContainText(
      `Polled ${newPlatformName}`,
    )

    // c6: Edit (rename + interval 240 s + visibility platform_admins)
    await page.getByTestId(`virt-edit-${createdId}`).click()
    await expect(page.getByTestId('virt-edit-modal')).toBeVisible()
    await assertEveryFormControlLabeled(page)
    await assertAccessible(page)

    const renamedName = 'lab-west vCenter Renamed'
    await page.getByTestId('virt-edit-name').fill(renamedName)
    await page.getByTestId('virt-edit-interval').fill('240')
    await page.getByTestId('virt-edit-visibility').selectOption('platform_admins')
    await page.getByTestId('virt-edit-save').click()
    await expect(page.getByTestId('virt-edit-modal')).toHaveCount(0)

    await expect(page.getByTestId(`virt-row-name-${createdId}`)).toHaveText(renamedName)
    await expect(page.getByTestId(`virt-row-interval-${createdId}`)).toContainText('240 s')

    // c6: Disable -> status Disabled & Poll now disabled -> Enable -> status OK & Poll now enabled
    await page.getByTestId(`virt-toggle-enable-${createdId}`).click()
    await expect(page.getByTestId(`virt-row-status-${createdId}`)).toContainText('Disabled')
    await expect(page.getByTestId(`virt-poll-${createdId}`)).toBeDisabled()

    await page.getByTestId(`virt-toggle-enable-${createdId}`).click()
    await expect(page.getByTestId(`virt-row-status-${createdId}`)).toContainText('OK')
    await expect(page.getByTestId(`virt-poll-${createdId}`)).toBeEnabled()

    // c6: Delete -> confirmation modal states plainly that vCenter is NOT touched -> removes record
    await page.getByTestId(`virt-delete-${createdId}`).click()
    const deleteModal = page.getByTestId('virt-delete-modal')
    await expect(deleteModal).toBeVisible()
    await expect(page.getByTestId('virt-delete-readonly-statement')).toContainText(
      'The vCenter is not touched.',
    )
    await assertAccessible(page)

    await page.getByTestId('virt-delete-confirm').click()
    await expect(deleteModal).toHaveCount(0)
    await expect(page.getByTestId(`virt-row-${createdId}`)).toHaveCount(0)

    const listAfterDelete = await apiRequest.get('/api/v1/virtualization/platforms?limit=200', {
      headers: { Authorization: `Bearer ${adminBearer}` },
    })
    const itemsAfterDelete = ((await listAfterDelete.json()) as { items: Array<{ id: string }> })
      .items
    expect(itemsAfterDelete.some((i) => i.id === createdId)).toBe(false)
  })

  test('c7: enforces virtualization.manage RBAC gating and supports full keyboard-only wizard navigation with focus management', async ({
    page,
  }) => {
    // 1. Users without `virtualization.manage` (even when holding `virtualization.view` or `settings.view`) are blocked
    for (const login of [OPERATOR_LOGIN, settingsViewOnlyLogin]) {
      await signInViaUi(page, baseUrl, login, USER_PASS)

      for (const restrictedPath of ['/settings/virtualization', '/settings/virtualization/new']) {
        await page.goto(`${baseUrl}${restrictedPath}`)
        await expect(page).toHaveURL(/\/forbidden/)
      }

      await page.getByTestId('shell-user-menu').click()
      await page.getByTestId('shell-sign-out').click()
      await expect(page).toHaveURL(/\/sign-in/)
    }

    // 2. Keyboard-only traversal through list -> wizard Step 1 -> Step 2 (focus moves to step heading) -> Cancel
    await signInViaUi(page, baseUrl, ADMIN_LOGIN, ADMIN_PASS)
    await page.goto(`${baseUrl}/settings/virtualization`)
    await expect(page.getByTestId('settings-virtualization-list-view')).toBeVisible()

    const addBtn = page.getByTestId('virt-add-platform-btn')
    await addBtn.focus()
    await page.keyboard.press('Enter')
    await expect(page).toHaveURL(/\/settings\/virtualization\/new$/)
    await expect(page.getByTestId('wizard-type-radio-vcenter')).toBeChecked()

    // Activate Next via keyboard -> verify Step 2 opens and focus moves to wizard-heading (T69 c3)
    const nextBtn = page.getByTestId('wizard-next')
    await nextBtn.focus()
    await page.keyboard.press('Enter')
    await expect(page.getByTestId('wizard-heading')).toContainText(
      'Step 2 of 3: Connection & credentials',
    )
    await expect(page.getByTestId('wizard-heading')).toBeFocused()

    // Back via keyboard returns to Step 1 and moves focus to wizard-heading
    const backBtn = page.getByTestId('wizard-back')
    await backBtn.focus()
    await page.keyboard.press('Enter')
    await expect(page.getByTestId('wizard-heading')).toContainText('Step 1 of 3: Type')
    await expect(page.getByTestId('wizard-heading')).toBeFocused()

    // Cancel via keyboard returns cleanly to `/settings/virtualization`
    const cancelBtn = page.getByTestId('wizard-cancel')
    await cancelBtn.focus()
    await page.keyboard.press('Enter')
    await expect(page).toHaveURL(/\/settings\/virtualization$/)
  })
})
