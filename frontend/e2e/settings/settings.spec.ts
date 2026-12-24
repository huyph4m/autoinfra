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
const AUTHOR_LOGIN = 'author'
const RESTRICTED_LOGIN = 'restricted'
const USER_PASS = 'Another-Strong-Pass-7'

const PLANTED_V1_MARKER = 'e2e-fake-vcenter-v1-marker'
const PLANTED_V2_MARKER = 'e2e-fake-vcenter-v2-marker'
const LOCAL_VENV_PYTHON = '/Users/berniepham/Code/techdatalab/autoinfra/autoinfraenv/bin/python'

interface CatalogEntryApi {
  key: string
  section: string
  page: string
  page_id: string
  label: string
  description: string
  value_type: string
  source_variables: string[]
  apply: 'live' | 'restart' | 'deployment'
  editable: boolean
  sensitive: boolean
  effective_value: unknown
  source: 'default' | 'environment' | 'settings'
  revision: number
}

interface CatalogListApi {
  items: CatalogEntryApi[]
  pages: Array<{
    section: string
    page: string
    page_id: string
    items: CatalogEntryApi[]
  }>
  total: number
}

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

async function assertNoPlantedSecrets(page: Page, capturedApiPayloads: string[]) {
  const html = await page.content()
  for (const secret of [ADMIN_PASS, PLANTED_V1_MARKER, PLANTED_V2_MARKER]) {
    expect(html).not.toContain(secret)
    for (const body of capturedApiPayloads) {
      expect(body).not.toContain(secret)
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

test.describe('T73 Settings & Administration Hub, Catalog Pages, Checklist & Status (A4.1, A4.2)', () => {
  let serverProc: ChildProcess | null = null
  let baseUrl = ''
  let apiRequest: APIRequestContext
  let adminBearer = ''
  let viewerOnlyLogin = ''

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

    // Seed a saved vCenter connection using `secret://tenants/acme/vcenter` (planted markers in serve.py)
    const connRes = await apiRequest.post('/api/v1/connections', {
      headers: { Authorization: `Bearer ${adminBearer}`, 'X-Cyberrange-Tenant': 'acme' },
      data: {
        name: 'acme-vcenter-e2e',
        connection_type: 'vcenter',
        scope: 'tenant',
        endpoint: 'vc01.acme.internal:443',
        settings: { username: 'svc-cyberrange@vsphere.local' },
        credential_ref: 'secret://tenants/acme/vcenter',
      },
    })
    expect(connRes.ok()).toBeTruthy()

    // Seed a custom role `settings_viewer_only` holding ONLY `settings.view` (no `settings.manage` or `admin.*`)
    const roleRes = await apiRequest.post('/api/v1/rbac/roles', {
      headers: { Authorization: `Bearer ${adminBearer}`, 'X-Cyberrange-Tenant': 'acme' },
      data: {
        id: 'settings_viewer_only',
        description: 'Read-only Settings viewer for T73 c1 and c7',
        permissions: ['settings.view'],
      },
    })
    expect(roleRes.ok()).toBeTruthy()

    viewerOnlyLogin = `sviewer_${Date.now().toString(36)}`
    const inviteRes = await apiRequest.post('/api/v1/users', {
      headers: { Authorization: `Bearer ${adminBearer}`, 'X-Cyberrange-Tenant': 'acme' },
      data: {
        login: viewerOnlyLogin,
        display_name: 'Settings Viewer',
        email: `${viewerOnlyLogin}@acme.invalid`,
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
      data: {
        token: invited.invitation.token,
        password: USER_PASS,
      },
    })
    expect(acceptRes.ok()).toBeTruthy()

    const assignRes = await apiRequest.post('/api/v1/rbac/assignments', {
      headers: { Authorization: `Bearer ${adminBearer}`, 'X-Cyberrange-Tenant': 'acme' },
      data: {
        user_id: invited.user.id,
        role: 'settings_viewer_only',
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

  test('c1 & c8: Settings is first in Administration rail, shows 6 A4.1 sections, filters links, opens Admin screens, hides unpermitted links, and blocks callers lacking settings.view', async ({
    page,
  }) => {
    const external = trackExternalRequests(page)

    // 1. Caller without `settings.view` (`author` and `restricted`) neither sees menu entry nor opens `/settings*`
    for (const unauthorizedLogin of [AUTHOR_LOGIN, RESTRICTED_LOGIN]) {
      await signInViaUi(page, baseUrl, unauthorizedLogin, USER_PASS)
      await expect(page.getByTestId('nav-item-settings')).toHaveCount(0)

      for (const blockedPath of [
        '/settings',
        '/settings/schedulers',
        '/settings/setup-checklist',
        '/settings/environment-status',
        '/settings/virtualization/new',
      ]) {
        await page.goto(`${baseUrl}${blockedPath}`)
        await expect(page).toHaveURL(/\/forbidden/)
      }
      await page.getByTestId('shell-user-menu').click()
      await page.getByTestId('shell-sign-out').click()
      await expect(page).toHaveURL(/\/sign-in/)
    }

    // 2. Platform administrator sees Settings in the Administration rail group. Rail v2
    //    (UX-AUDIT §6.2, owner decision Q1) orders it after "Users & roles".
    await signInViaUi(page, baseUrl, ADMIN_LOGIN, ADMIN_PASS)
    const adminGroupLinks = page.getByTestId('nav-group-admin').locator('a.cr-nav-link')
    await expect(adminGroupLinks.last()).toHaveAttribute('data-testid', 'nav-item-settings')

    await page.getByTestId('nav-group-admin').getByTestId('nav-item-settings').click()
    await expect(page).toHaveURL(/\/settings$/)
    await expect(page.getByRole('heading', { level: 1, name: 'Settings & Administration' })).toBeVisible()

    // Exact 6 A4.1 section titles in order (auto-retrying locator assertion)
    const sectionsList = page.getByTestId('settings-sections-list')
    await expect(sectionsList).toBeVisible()
    await expect(sectionsList.locator('.cr-kit-sd-title')).toHaveText([
      'GETTING STARTED',
      'PLATFORM CONFIGURATION',
      'VIRTUALIZATION & INFRASTRUCTURE',
      'USERS, TENANTS & ACCESS',
      'KNOWLEDGE CENTER',
      'SECURITY, SECRETS & AUDIT',
    ])

    await assertEveryFormControlLabeled(page)
    await assertAccessibleInBothThemes(page)

    // Filter narrows links across cards
    const filterInput = page.getByTestId('settings-filter-input')
    await filterInput.fill('Audit paging')
    await expect(page.getByTestId('settings-directory')).toHaveCount(1)
    await expect(page.getByTestId('settings-link-ssa-audit-paging')).toBeVisible()

    await filterInput.fill('zzz-no-such-setting')
    await expect(page.getByTestId('settings-filter-empty')).toBeVisible()
    await page.getByTestId('settings-filter-clear').click()
    await expect(page.getByTestId('settings-directory')).toHaveCount(6)

    // Links marked ↗ open existing T63 Administration screens
    await page.getByTestId('settings-link-gs-add-connection').click()
    await expect(page).toHaveURL(/\/admin\/connections$/)

    // Virtualization route hooks open cleanly
    await page.goto(`${baseUrl}/settings`)
    await page.getByTestId('settings-link-vi-virtualization-platforms').click()
    await expect(page).toHaveURL(/\/settings\/virtualization$/)
    await expect(
      page.getByRole('heading', { level: 1, name: 'Virtualization platforms' }),
    ).toBeVisible()

    await page.goto(`${baseUrl}/settings`)
    await page.getByTestId('settings-link-gs-add-virtualization').click()
    await expect(page).toHaveURL(/\/settings\/virtualization\/new$/)
    await expect(
      page.getByRole('heading', { level: 1, name: 'Add a virtualization platform' }),
    ).toBeVisible()

    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('shell-sign-out').click()

    // 3. Viewer holding ONLY `settings.view` sees Settings hub, while unpermitted Admin/Virtualization links are absent
    await signInViaUi(page, baseUrl, viewerOnlyLogin, USER_PASS)
    await expect(page.getByTestId('nav-item-settings')).toBeVisible()
    await page.getByTestId('nav-item-settings').click()
    await expect(page.getByTestId('settings-home-view')).toBeVisible()
    await expect(page.getByTestId('settings-sections-list')).toBeVisible()

    await expect(page.getByTestId('settings-link-gs-setup-checklist')).toBeVisible()
    await expect(page.getByTestId('settings-link-pc-storage-data')).toBeVisible()
    await expect(page.getByTestId('settings-link-gs-add-connection')).toHaveCount(0)
    await expect(page.getByTestId('settings-link-gs-invite-user')).toHaveCount(0)
    await expect(page.getByTestId('settings-link-uta-users')).toHaveCount(0)
    await expect(page.getByTestId('settings-link-uta-roles')).toHaveCount(0)
    await expect(page.getByTestId('settings-link-ssa-audit-log')).toHaveCount(0)
    await expect(page.getByTestId('settings-link-vi-virtualization-platforms')).toHaveCount(0)
    await expect(page.getByTestId('settings-link-gs-add-virtualization')).toHaveCount(0)

    expect(external).toEqual([])
  })

  test('c2 & c4: walks the entire API settings catalog asserting every A4.2 item appears on ONE AND ONLY ONE page with required metadata, deployment read-only explanations, and zero leaked secrets', async ({
    page,
  }) => {
    const capturedSettingsResponses: string[] = []
    page.on('response', async (res) => {
      if (res.url().includes('/api/v1/settings')) {
        try {
          capturedSettingsResponses.push(await res.text())
        } catch {
          /* ignore aborted response */
        }
      }
    })

    const catRes = await apiRequest.get('/api/v1/settings?limit=500', {
      headers: { Authorization: `Bearer ${adminBearer}` },
    })
    expect(catRes.ok()).toBeTruthy()
    const catalog = (await catRes.json()) as CatalogListApi
    expect(catalog.items.length).toBeGreaterThanOrEqual(34)

    await signInViaUi(page, baseUrl, ADMIN_LOGIN, ADMIN_PASS)

    const expectedSourceLabel: Record<CatalogEntryApi['source'], string> = {
      default: 'Default',
      environment: 'Environment',
      settings: 'Settings',
    }
    const expectedApplyLabel: Record<CatalogEntryApi['apply'], string> = {
      live: 'Live',
      restart: 'Restart required',
      deployment: 'Deployment only',
    }

    // Collect every distinct Settings route to check uniqueness across the entire Settings area
    const pagePaths = new Set<string>([
      '/settings',
      '/settings/setup-checklist',
      '/settings/allowed-file-types',
      '/settings/environment-status',
      ...catalog.pages.map((p) => `/settings/${p.page_id}`),
    ])

    const appearances = new Map<string, string[]>()
    const itemsByPagePath = new Map<string, CatalogEntryApi[]>()
    for (const item of catalog.items) {
      itemsByPagePath.set(`/settings/${item.page_id}`, [
        ...(itemsByPagePath.get(`/settings/${item.page_id}`) ?? []),
        item,
      ])
    }

    for (const path of pagePaths) {
      await page.goto(`${baseUrl}${path}`)
      // Wait for lazy route view to mount AND async catalog/status load to complete
      await expect(
        page.locator('[data-testid$="-view"], [data-testid^="settings-page-"]').first(),
      ).toBeVisible()
      await expect(page.locator('.cr-loading-state')).toHaveCount(0)

      const expectedItems = itemsByPagePath.get(path) ?? []
      for (const item of expectedItems) {
        const row = page.getByTestId(`setting-row-${item.key}`)
        await expect(row).toBeVisible()
        await expect(page.getByTestId(`setting-label-${item.key}`)).toHaveText(item.label)
        await expect(page.getByTestId(`setting-description-${item.key}`)).toContainText(
          item.description,
        )

        const varsEl = page.getByTestId(`setting-vars-${item.key}`)
        if (item.source_variables.length > 0) {
          for (const envVar of item.source_variables) {
            await expect(varsEl).toContainText(envVar)
          }
        } else {
          await expect(varsEl).toContainText('Launcher only')
        }

        await expect(page.getByTestId(`setting-effective-${item.key}`)).toContainText('Effective:')
        await expect(page.getByTestId(`setting-source-${item.key}`)).toContainText(
          expectedSourceLabel[item.source],
        )
        await expect(page.getByTestId(`setting-apply-${item.key}`)).toContainText(
          expectedApplyLabel[item.apply],
        )

        // c4: Deployment-class and read-only items state why and how to change them
        if (item.apply === 'deployment' || !item.editable) {
          const reasonEl = page.getByTestId(`setting-readonly-reason-${item.key}`)
          await expect(reasonEl).toBeVisible()
          for (const envVar of item.source_variables) {
            await expect(reasonEl).toContainText(envVar)
          }
        }
      }

      const renderedKeys = await page
        .locator('[data-setting-key]')
        .evaluateAll((els) => els.map((e) => e.getAttribute('data-setting-key') || ''))

      for (const k of renderedKeys) {
        appearances.set(k, [...(appearances.get(k) ?? []), path])
      }

      // Check secret references & absence of planted marker secrets on every page
      await assertNoPlantedSecrets(page, capturedSettingsResponses)
    }

    // Assert every single catalog item appeared on ONE AND ONLY ONE page
    for (const item of catalog.items) {
      expect(
        appearances.get(item.key),
        `Catalog setting "${item.key}" should appear on exactly one page`,
      ).toEqual([`/settings/${item.page_id}`])
    }

    // c4: Secret references page explicitly shows secret:// references, supplying variables, and resolution status
    await page.goto(`${baseUrl}/settings/secret-references`)
    await expect(page.getByTestId('secret-references-status')).toBeVisible()
    await expect(
      page.getByTestId('secret-ref-row-secret://bootstrap/e2e-platform-admin'),
    ).toContainText('CR_SECRET_BOOTSTRAP_E2E_PLATFORM_ADMIN_PASSWORD')
    await expect(
      page.getByTestId('secret-ref-row-secret://tenants/acme/vcenter'),
    ).toContainText('CR_SECRET_TENANTS_ACME_VCENTER_PASSWORD')
    await assertNoPlantedSecrets(page, capturedSettingsResponses)

    // Inventory sites page also lists parsed inventory sites read-only (A4.2)
    await page.goto(`${baseUrl}/settings/inventory-sites`)
    await expect(page.getByTestId('inventory-parsed-sites')).toBeVisible()
    await expect(page.getByTestId('inventory-parsed-sites')).toContainText('mock')
  })

  test('c3 & c5: validates bounds in browser, displays server stable error code on refusal, confirms before/after diff, handles live vs restart banner, and resets with confirmation', async ({
    page,
  }) => {
    await signInViaUi(page, baseUrl, ADMIN_LOGIN, ADMIN_PASS)

    // 1. Browser bounds validation on `/settings/api-jobs` (`job_workers` 1..64)
    await page.goto(`${baseUrl}/settings/api-jobs`)
    const workersInput = page.getByTestId('setting-control-job_workers')
    await expect(workersInput).toBeVisible()

    await workersInput.fill('0')
    await expect(page.getByTestId('setting-error-code-job_workers')).toHaveText('out_of_bounds')
    await expect(page.getByTestId('settings-save')).toBeDisabled()

    await workersInput.fill('999')
    await expect(page.getByTestId('setting-error-code-job_workers')).toHaveText('out_of_bounds')
    await expect(page.getByTestId('settings-save')).toBeDisabled()

    // 2. Valid restart-class edit -> Before-and-after confirmation -> Persistent restart banner
    await workersInput.fill('12')
    await expect(page.getByTestId('setting-error-job_workers')).toHaveCount(0)
    await expect(page.getByTestId('settings-save')).toBeEnabled()

    await page.getByTestId('settings-save').click()
    const confirmModal = page.getByTestId('settings-confirm-modal')
    await expect(confirmModal).toBeVisible()
    await expect(page.getByTestId('confirm-before-job_workers')).toHaveText('4')
    await expect(page.getByTestId('confirm-after-job_workers')).toHaveText('12')
    await expect(page.getByTestId('confirm-diff-row-job_workers')).toContainText('Restart required')

    await page.getByTestId('settings-confirm-accept').click()
    await expect(confirmModal).toHaveCount(0)

    // Restart banner appears on current page AND persists across other Settings pages
    await expect(page.getByTestId('settings-restart-banner')).toBeVisible()
    await expect(page.getByTestId('restart-banner-item-job_workers')).toContainText('12')
    await expect(page.getByTestId('setting-pending-job_workers')).toContainText('Pending restart: 12')
    await expect(page.getByTestId('setting-effective-job_workers')).toContainText('Effective: 4')
    await expect(page.getByTestId('setting-source-job_workers')).toContainText('Default')

    await page.goto(`${baseUrl}/settings`)
    await expect(page.getByTestId('settings-restart-banner')).toBeVisible()
    await expect(page.getByTestId('restart-banner-item-job_workers')).toBeVisible()

    // 3. Reset asks for confirmation and restores default value, clearing the restart banner
    await page.goto(`${baseUrl}/settings/api-jobs`)
    const resetBtn = page.getByTestId('setting-reset-job_workers')
    await expect(resetBtn).toBeEnabled()
    await resetBtn.click()

    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-accept').click()
    await expect(page.getByTestId('confirm-dialog')).toHaveCount(0)
    await expect(page.getByTestId('setting-reset-job_workers')).toBeDisabled()
    await expect(page.getByTestId('restart-banner-item-job_workers')).toHaveCount(0)

    // 4. Server refusal surfaces stable error `code` (`inventory_path_outside_data_dir`)
    await page.goto(`${baseUrl}/settings/inventory-sites`)
    const invInput = page.getByTestId('setting-control-inventory_file')
    await invInput.fill('../outside-data-dir.yaml')
    await page.getByTestId('settings-save').click()
    await expect(page.getByTestId('settings-confirm-modal')).toBeVisible()
    await page.getByTestId('settings-confirm-accept').click()

    await expect(page.getByTestId('error-banner')).toBeVisible()
    await expect(page.getByTestId('error-code')).toHaveText('inventory_path_outside_data_dir')
    await expect(page.getByTestId('setting-error-code-inventory_file')).toHaveText(
      'inventory_path_outside_data_dir',
    )
    await page.getByTestId('settings-discard').click()

    // 5. Live-class edit on `/settings/knowledge-storage-limits` (`knowledge_max_uploads_per_tenant`)
    await page.goto(`${baseUrl}/settings/knowledge-storage-limits`)
    const uploadsInput = page.getByTestId('setting-control-knowledge_max_uploads_per_tenant')
    await expect(uploadsInput).toBeVisible()
    await uploadsInput.fill('25')
    await page.getByTestId('settings-save').click()
    await expect(page.getByTestId('confirm-diff-row-knowledge_max_uploads_per_tenant')).toContainText(
      'Live',
    )

    const [putResp] = await Promise.all([
      page.waitForResponse(
        (r) =>
          r.url().includes('/api/v1/settings/knowledge_max_uploads_per_tenant') &&
          r.request().method() === 'PUT',
      ),
      page.getByTestId('settings-confirm-accept').click(),
    ])
    expect(putResp.ok()).toBeTruthy()
    const putBody = (await putResp.json()) as { pending_restart: boolean }
    if (!putBody.pending_restart) {
      // Live notifier active (T71): reported applied live and absent from restart banner
      await expect(page.getByTestId('settings-live-banner')).toContainText('Applied live')
      await expect(
        page.getByTestId('restart-banner-item-knowledge_max_uploads_per_tenant'),
      ).toHaveCount(0)
    } else {
      // Pre-T71 store-only mode: server marks pending_restart=true and banner reflects server truth
      await expect(
        page.getByTestId('restart-banner-item-knowledge_max_uploads_per_tenant'),
      ).toBeVisible()
    }

    // Reset back to default
    await page.getByTestId('setting-reset-knowledge_max_uploads_per_tenant').click()
    await page.getByTestId('confirm-accept').click()
    await expect(
      page.getByTestId('setting-reset-knowledge_max_uploads_per_tenant'),
    ).toBeDisabled()

    // 6. Verify live-applied banner (`pending_restart: false`) when a live setting applies without restart
    let simulatedLivePut = false
    await page.route('**/api/v1/settings/health_scheduler', async (route) => {
      if (route.request().method() === 'PUT' && !simulatedLivePut) {
        simulatedLivePut = true
        const resp = await route.fetch()
        const json = (await resp.json()) as Record<string, unknown>
        await route.fulfill({
          response: resp,
          json: {
            ...json,
            effective_value: true,
            pending_value: null,
            pending_restart: false,
          },
        })
        return
      }
      await route.continue()
    })
    await page.route('**/api/v1/settings/status', async (route) => {
      if (simulatedLivePut) {
        const resp = await route.fetch()
        const json = (await resp.json()) as {
          pending_restarts: Array<{ key: string }>
          [k: string]: unknown
        }
        await route.fulfill({
          response: resp,
          json: {
            ...json,
            pending_restarts: json.pending_restarts.filter((p) => p.key !== 'health_scheduler'),
          },
        })
        return
      }
      await route.continue()
    })

    await page.goto(`${baseUrl}/settings/schedulers`)
    await page.getByTestId('setting-control-health_scheduler').click()
    await page.getByTestId('settings-save').click()
    await page.getByTestId('settings-confirm-accept').click()
    await expect(page.getByTestId('settings-live-banner')).toContainText('Applied live')
    await expect(page.getByTestId('restart-banner-item-health_scheduler')).toHaveCount(0)

    await page.unrouteAll({ behavior: 'ignoreErrors' })
    await apiRequest.delete('/api/v1/settings/health_scheduler', {
      headers: { Authorization: `Bearer ${adminBearer}` },
    })
  })

  test('c6: Setup checklist shows all 7 A4.1 statuses with fix links; Environment & restart status shows memory warning, pending restarts, redundant defaults, and overridden env vars', async ({
    page,
  }) => {
    await signInViaUi(page, baseUrl, ADMIN_LOGIN, ADMIN_PASS)

    // 1. Setup checklist shows all 7 A4.1 items and links to the fixing page
    await page.goto(`${baseUrl}/settings/setup-checklist`)
    await expect(page.getByTestId('setup-checklist-view')).toBeVisible()

    const expectedChecklistIds = [
      'platform_admin_exists',
      'durable_storage',
      'tenant_quota_configured',
      'virtualization_platform_polled',
      'health_scheduler_enabled',
      'instance_sweeper_enabled',
      'all_secrets_resolved',
    ]
    for (const id of expectedChecklistIds) {
      await expect(page.getByTestId(`checklist-item-${id}`)).toBeVisible()
      await expect(page.getByTestId(`checklist-fix-${id}`)).toBeVisible()
    }

    await assertAccessibleInBothThemes(page)

    // Clicking fix link for `health_scheduler_enabled` opens `/settings/schedulers`
    await page.getByTestId('checklist-fix-health_scheduler_enabled').click()
    await expect(page).toHaveURL(/\/settings\/schedulers$/)

    // 2. Seed a pending restart (`job_workers = 10`) and a redundant stored default (`audit_page_max = 500`)
    const putRestart = await apiRequest.put('/api/v1/settings/job_workers', {
      headers: { Authorization: `Bearer ${adminBearer}` },
      data: { value: 10 },
    })
    expect(putRestart.ok()).toBeTruthy()

    const putRedundant = await apiRequest.put('/api/v1/settings/audit_page_max', {
      headers: { Authorization: `Bearer ${adminBearer}` },
      data: { value: 500 },
    })
    expect(putRedundant.ok()).toBeTruthy()

    await page.goto(`${baseUrl}/settings/environment-status`)
    await expect(page.getByTestId('environment-status-view')).toBeVisible()
    await expect(page.getByTestId('env-storage-warning')).toContainText('CYBERRANGE_STORAGE=sqlite')
    await expect(page.getByTestId('env-pending-row-job_workers')).toContainText('10')
    await expect(page.getByTestId('env-redundant-item-audit_page_max')).toBeVisible()

    await assertAccessibleInBothThemes(page)

    // Clean up overrides on shared session server
    await apiRequest.delete('/api/v1/settings/job_workers', {
      headers: { Authorization: `Bearer ${adminBearer}` },
    })
    await apiRequest.delete('/api/v1/settings/audit_page_max', {
      headers: { Authorization: `Bearer ${adminBearer}` },
    })

    // 3. Spin up a short-lived sqlite-backed API instance where stored `max_request_bytes` overrides `CYBERRANGE_MAX_REQUEST_BYTES` at startup (D19)
    const overridePort = await getFreePort()
    const overrideUrl = `http://127.0.0.1:${overridePort}`
    const inlineScript = `
import tempfile
from pathlib import Path
import uvicorn
from cyberrange.api import create_app
from cyberrange.api.settings import Settings
from cyberrange.domain import SettingChangeId, SystemClock
from cyberrange.identity import ScryptParams
from cyberrange.platform_settings.store import SqliteSettingsStore

tmp = Path(tempfile.mkdtemp(prefix="cr_t73_ov_"))
env = {
    "CYBERRANGE_STORAGE": "sqlite",
    "CYBERRANGE_DATA_DIR": str(tmp),
    "CYBERRANGE_MAX_REQUEST_BYTES": "4194304",
    "CYBERRANGE_BOOTSTRAP_ADMIN_LOGIN": "admin",
    "CYBERRANGE_BOOTSTRAP_ADMIN_TENANT": "acme",
    "CYBERRANGE_BOOTSTRAP_ADMIN_PASSWORD_REF": "secret://bootstrap/e2e-platform-admin",
    "CR_SECRET_BOOTSTRAP_E2E_PLATFORM_ADMIN_PASSWORD": "${ADMIN_PASS}",
}
store = SqliteSettingsStore(tmp / "settings.db")
clock = SystemClock()
store.put(
    key="max_request_bytes",
    value=8388608,
    expected_revision=None,
    change_id=SettingChangeId("stg_000001"),
    updated_at=clock.now(),
    updated_by="usr_bootstrap",
    idempotency_key=None,
    payload_hash="seed",
)
store.close()
base = Settings.from_env(env)
prov = base.env_variables_by_field
base = base.model_copy(update={"identity_config": base.identity_config.model_copy(update={"scrypt": ScryptParams(n=16, r=1, p=1)})}).with_env_provenance(prov)
app = create_app(base, environ=env)
uvicorn.run(app, host="127.0.0.1", port=${overridePort}, log_level="warning")
`
    const overrideProc = spawn(resolvePythonBin(), ['-c', inlineScript], {
      env: { ...process.env, PYTHONPATH: '../src' },
      stdio: 'ignore',
    })
    try {
      await waitForHealth(overrideUrl)
      await signInViaUi(page, overrideUrl, ADMIN_LOGIN, ADMIN_PASS)
      await page.goto(`${overrideUrl}/settings/environment-status`)
      await expect(page.getByTestId('env-storage-warning')).toHaveCount(0)
      await expect(
        page.getByTestId('env-override-row-CYBERRANGE_MAX_REQUEST_BYTES'),
      ).toContainText('4194304')
      await expect(
        page.getByTestId('env-override-row-CYBERRANGE_MAX_REQUEST_BYTES'),
      ).toContainText('8388608')
    } finally {
      if (!overrideProc.killed) overrideProc.kill('SIGTERM')
    }
  })

  test('c7 & c8: enforces read-only controls for settings.view-only users, prompts on unsaved changes before leaving, supports keyboard-only operation, and passes WCAG A/AA in light & dark themes', async ({
    page,
  }) => {
    // 1. Read-only viewer (`settings.view` without `settings.manage`)
    await signInViaUi(page, baseUrl, viewerOnlyLogin, USER_PASS)
    for (const roPath of [
      '/settings/api-jobs',
      '/settings/schedulers',
      '/settings/tenant-quotas',
      '/settings/signin-session-policy',
      '/settings/manifest-signing',
    ]) {
      await page.goto(`${baseUrl}${roPath}`)
      await expect(page.getByTestId('settings-readonly-viewer-banner')).toBeVisible()
      await expect(page.getByTestId('settings-catalog-form')).toBeVisible()
      await expect(page.getByTestId('settings-form-actions')).toHaveCount(0)

      // Every input/select/switch inside the form card is disabled
      await expect(
        page
          .getByTestId('settings-catalog-form')
          .locator('input:not(:disabled), select:not(:disabled), button[role="switch"]:not(:disabled)'),
      ).toHaveCount(0)
    }
    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('shell-sign-out').click()

    // 2. Unsaved-changes leave guard as `admin`
    await signInViaUi(page, baseUrl, ADMIN_LOGIN, ADMIN_PASS)
    await page.goto(`${baseUrl}/settings/api-jobs`)
    await page.getByTestId('setting-control-job_workers').fill('16')

    // Attempt to leave via breadcrumb -> prompt appears -> Stay on page preserves draft
    await page.getByTestId('settings-back-home').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-cancel').click()
    await expect(page).toHaveURL(/\/settings\/api-jobs$/)
    await expect(page.getByTestId('setting-control-job_workers')).toHaveValue('16')

    // Attempt to leave again -> confirm discard -> navigates to `/settings`
    await page.getByTestId('settings-back-home').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-accept').click()
    await expect(page).toHaveURL(/\/settings$/)

    // 3. Keyboard-only navigation & toggling + WCAG A/AA across complex pages in light and dark themes
    const filterInput = page.getByTestId('settings-filter-input')
    await filterInput.focus()
    await page.keyboard.type('Schedulers')
    const schedulersLink = page.getByTestId('settings-link-pc-schedulers')
    await schedulersLink.focus()
    await page.keyboard.press('Enter')
    await expect(page).toHaveURL(/\/settings\/schedulers$/)

    await assertEveryFormControlLabeled(page)
    await assertAccessibleInBothThemes(page)

    const healthSwitch = page.getByTestId('setting-control-health_scheduler')
    await healthSwitch.focus()
    await expect(healthSwitch).toHaveAttribute('aria-checked', 'false')
    await page.keyboard.press('Space')
    await expect(healthSwitch).toHaveAttribute('aria-checked', 'true')

    const saveBtn = page.getByTestId('settings-save')
    await saveBtn.focus()
    await page.keyboard.press('Enter')
    await expect(page.getByTestId('settings-confirm-modal')).toBeVisible()
    await assertAccessible(page)

    // Escape closes modal without saving
    await page.keyboard.press('Escape')
    await expect(page.getByTestId('settings-confirm-modal')).toHaveCount(0)

    // Discard via keyboard
    await page.getByTestId('settings-discard').focus()
    await page.keyboard.press('Enter')
    await expect(healthSwitch).toHaveAttribute('aria-checked', 'false')

    // WCAG A/AA & label checks across Tenant Quotas, Sign-in Policy, Secret References, and Allowed File Types in both themes
    for (const a11yPath of [
      '/settings/tenant-quotas',
      '/settings/signin-session-policy',
      '/settings/secret-references',
      '/settings/allowed-file-types',
    ]) {
      await page.goto(`${baseUrl}${a11yPath}`)
      await expect(
        page.locator('[data-testid$="-view"], [data-testid^="settings-page-"]').first(),
      ).toBeVisible()
      await expect(page.locator('.cr-loading-state')).toHaveCount(0)
      if (a11yPath !== '/settings/allowed-file-types') {
        await expect(page.getByTestId('settings-catalog-form')).toBeVisible()
      }
      await assertEveryFormControlLabeled(page)
      await assertAccessibleInBothThemes(page)
    }
  })
})
