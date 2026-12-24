import AxeBuilder from '@axe-core/playwright'
import { type APIRequestContext, type Page, expect, test } from '@playwright/test'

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

async function assertNoPlantedSecrets(page: Page, capturedPayloads: string[]) {
  const html = await page.content()
  for (const marker of PLANTED_SECRETS) {
    expect(html).not.toContain(marker)
    for (const body of capturedPayloads) {
      expect(body).not.toContain(marker)
    }
  }
}

async function signInViaUi(page: Page, login: string, password: string) {
  await page.goto('/sign-in')
  await expect(page.getByTestId('sign-in-view')).toBeVisible()
  await page.getByTestId('sign-in-login').fill(login)
  await page.getByTestId('sign-in-password').fill(password)
  await page.getByTestId('sign-in-submit').click()
  await expect(page.getByTestId('shell-layout')).toBeVisible()
}

async function signOutViaUi(page: Page) {
  await page.getByTestId('shell-user-menu').click()
  await page.getByTestId('shell-sign-out').click()
  await expect(page.getByTestId('sign-in-view')).toBeVisible()
}

async function bearerToken(
  request: APIRequestContext,
  login: string,
  password: string,
): Promise<string> {
  const res = await request.post('/api/v1/auth/sign-in', {
    data: { login, password, delivery: 'bearer' },
  })
  expect(res.ok(), await res.text()).toBeTruthy()
  return (await res.json()).token as string
}

async function launchMonitoredInstance(
  request: APIRequestContext,
  token: string,
  tenant: string,
  scenarioTitle: string,
  instanceTitle: string,
): Promise<string> {
  const headers = { Authorization: `Bearer ${token}`, 'X-Cyberrange-Tenant': tenant }
  const scnRes = await request.post('/api/v1/scenarios', {
    headers,
    data: {
      title: scenarioTitle,
      template_id: 'single-vm-sandbox',
      variables: {},
    },
  })
  expect(scnRes.status(), await scnRes.text()).toBe(201)
  const scn = (await scnRes.json()) as { id: string }

  const subRes = await request.post(`/api/v1/scenarios/${scn.id}/submit`, { headers, data: {} })
  expect(subRes.ok(), await subRes.text()).toBeTruthy()
  const appRes = await request.post(`/api/v1/scenarios/${scn.id}/approve`, { headers, data: {} })
  expect(appRes.ok(), await appRes.text()).toBeTruthy()

  const start = new Date(Date.now() + 1_000)
  const end = new Date(start.getTime() + 4 * 3600 * 1000)
  const launchRes = await request.post('/api/v1/instances', {
    headers,
    data: {
      scenario_id: scn.id,
      title: instanceTitle,
      window: { start: start.toISOString(), end: end.toISOString() },
      variables: {},
    },
  })
  expect(launchRes.status(), await launchRes.text()).toBe(202)
  const body = (await launchRes.json()) as { instance: { id: string } }
  return body.instance.id
}

test.describe('T86 — Revision 3 (M6, M7, M8) end-to-end demonstration walkthrough', () => {
  test('walks sign-in, Settings hub & live/restart edits, the Add-a-virtualization-platform wizard, Virtualization dashboard, Operations Dashboard widgets, creating & publishing a Blog, and sign-out (c6)', async ({
    page,
    request,
  }) => {
    const external = trackExternalRequests(page)
    const capturedApiPayloads: string[] = []
    page.on('response', async (res) => {
      if (res.url().includes('/api/v1/')) {
        try {
          capturedApiPayloads.push(await res.text())
        } catch {
          /* ignore aborted response */
        }
      }
    })

    const suffix = Date.now().toString(36)
    const wizardPlatformName = `R3 West vCenter ${suffix}`
    const wizardEndpoint = `vcenter-r3-${suffix}.lab.internal:443`
    const instanceTitle = `R3 Monitored Instance ${suffix}`
    const blogTitle = `R3 Virtualization & Sensor Tuning ${suffix}`

    const adminToken = await bearerToken(request, ADMIN_LOGIN, ADMIN_PASS)
    const opToken = await bearerToken(request, OPERATOR_LOGIN, USER_PASS)
    let createdPlatformId = ''
    let launchedInstanceId = ''

    try {
      // =========================================================================
      // STEP 1 — Sign in -> Settings hub (`/settings`) + live & restart setting changes
      // =========================================================================
      await signInViaUi(page, ADMIN_LOGIN, ADMIN_PASS)

      await page.getByTestId('nav-item-settings').click()
      await expect(page).toHaveURL(/\/settings$/)
      await expect(
        page.getByRole('heading', { level: 1, name: 'Settings & Administration' }),
      ).toBeVisible()
      await expect(
        page.getByTestId('settings-sections-list').locator('.cr-kit-sd-title'),
      ).toHaveText([
        'GETTING STARTED',
        'PLATFORM CONFIGURATION',
        'VIRTUALIZATION & INFRASTRUCTURE',
        'USERS, TENANTS & ACCESS',
        'KNOWLEDGE CENTER',
        'SECURITY, SECRETS & AUDIT',
      ])
      await assertAccessible(page)

      // Change a LIVE setting (`knowledge_max_uploads_per_tenant` -> 25) -> applies immediately
      await page.goto('/settings/knowledge-storage-limits')
      const liveInput = page.getByTestId('setting-control-knowledge_max_uploads_per_tenant')
      await expect(liveInput).toBeVisible()
      await liveInput.fill('25')
      await page.getByTestId('settings-save').click()
      await expect(
        page.getByTestId('confirm-diff-row-knowledge_max_uploads_per_tenant'),
      ).toContainText('Live')
      await page.getByTestId('settings-confirm-accept').click()
      await expect(page.getByTestId('settings-live-banner')).toContainText('Applied live')
      await expect(
        page.getByTestId('restart-banner-item-knowledge_max_uploads_per_tenant'),
      ).toHaveCount(0)

      // Change a RESTART setting (`job_workers` -> 10) -> surfaces in restart banner
      await page.goto('/settings/api-jobs')
      const workersInput = page.getByTestId('setting-control-job_workers')
      await expect(workersInput).toBeVisible()
      await workersInput.fill('10')
      await page.getByTestId('settings-save').click()
      await expect(page.getByTestId('confirm-diff-row-job_workers')).toContainText(
        'Restart required',
      )
      await page.getByTestId('settings-confirm-accept').click()
      await expect(page.getByTestId('settings-restart-banner')).toBeVisible()
      await expect(page.getByTestId('restart-banner-item-job_workers')).toContainText('10')
      await expect(page.getByTestId('setting-effective-job_workers')).toContainText('Effective: 4')

      // Reset both changed settings so shared deployment state stays clean
      await page.getByTestId('setting-reset-job_workers').click()
      await page.getByTestId('confirm-accept').click()
      await expect(page.getByTestId('restart-banner-item-job_workers')).toHaveCount(0)

      await page.goto('/settings/knowledge-storage-limits')
      await page.getByTestId('setting-reset-knowledge_max_uploads_per_tenant').click()
      await page.getByTestId('confirm-accept').click()

      // =========================================================================
      // STEP 2 — Add-a-virtualization-platform 3-step wizard (`/settings/virtualization/new`)
      // =========================================================================
      await page.goto('/settings')
      await page.getByTestId('settings-link-gs-add-virtualization').click()
      await expect(page).toHaveURL(/\/settings\/virtualization\/new$/)
      await expect(page.getByTestId('wizard-type-radio-vcenter')).toBeChecked()
      await page.getByTestId('wizard-next').click()

      await page.getByTestId('wizard-name-input').fill(wizardPlatformName)
      await page.getByTestId('wizard-endpoint-input').fill(wizardEndpoint)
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
      await page.getByTestId('wizard-next').click()

      await page.getByTestId('wizard-poll-interval').fill('180')
      await page.getByTestId('wizard-visibility').selectOption('shared')
      const shareTagInput = page.getByTestId('tag-input-field')
      await shareTagInput.fill('acme')
      await shareTagInput.press('Enter')
      await page.getByTestId('wizard-next').click()

      await expect(page.getByTestId('wizard-finish-confirm-modal')).toBeVisible()
      await expect(page.getByTestId('wizard-confirm-endpoint')).toHaveText(wizardEndpoint)
      await expect(page.getByTestId('wizard-readonly-statement')).toHaveText(
        'The platform will read from this vCenter. It never changes it.',
      )
      await page.getByTestId('wizard-finish-accept').click()

      await expect(page.getByTestId('wizard-discovery-modal')).toBeVisible()
      await expect(page.getByTestId('wizard-discovery-summary')).toContainText(wizardPlatformName)
      await page.getByTestId('wizard-discovery-done').click()
      await expect(page).toHaveURL(/\/settings\/virtualization$/)

      const createdRow = page.locator(`tr[data-platform-name="${wizardPlatformName}"]`)
      await expect(createdRow).toBeVisible()
      const createdRowTestId = (await createdRow.getAttribute('data-testid')) ?? ''
      createdPlatformId = createdRowTestId.replace(/^virt-row-/, '')
      expect(createdPlatformId).toMatch(/^vpl_/)

      // =========================================================================
      // STEP 3 — Virtualization dashboard (`/virtualization`) with live provisioned VM
      // =========================================================================
      launchedInstanceId = await launchMonitoredInstance(
        request,
        opToken,
        'acme',
        `R3 Monitored Scenario ${suffix}`,
        instanceTitle,
      )
      const platsResp = await request.get('/api/v1/virtualization/platforms', {
        headers: { Authorization: `Bearer ${adminToken}` },
      })
      const platsBody = (await platsResp.json()) as {
        items: Array<{ id: string; name: string; kind: string }>
      }
      const simPlatform = platsBody.items.find((p) => p.kind === 'simulated')!
      const eastPlatform = platsBody.items.find((p) => p.name.includes('lab-east'))!
      expect(simPlatform).toBeTruthy()
      expect(eastPlatform).toBeTruthy()

      const pollSim = await request.post(
        `/api/v1/virtualization/platforms/${simPlatform.id}/poll`,
        {
          headers: { Authorization: `Bearer ${adminToken}` },
          data: {},
        },
      )
      expect(pollSim.ok(), await pollSim.text()).toBeTruthy()

      await page.getByTestId('nav-item-virtualization').click()
      await expect(page).toHaveURL(/\/virtualization\/?$/)
      await expect(page.getByTestId('virtualization-view')).toBeVisible()
      await expect(page.getByTestId(`tree-node-platform:${eastPlatform.id}`)).toBeVisible()
      await expect(page.getByTestId(`tree-node-platform:${createdPlatformId}`)).toBeVisible()
      await expect(page.getByTestId(`capacity-platform-${eastPlatform.id}`)).toBeVisible()
      await expect(page.getByTestId('virt-vms-panel')).toContainText(instanceTitle)
      await assertAccessible(page)

      // =========================================================================
      // STEP 4 — Operations Dashboard widgets (`/dashboard` capacity & provisioned VMs)
      // =========================================================================
      await page.getByTestId('nav-item-dashboard').click()
      await expect(page).toHaveURL(/\/dashboard\/?$/)
      await expect(page.getByTestId('dashboard-view')).toBeVisible()

      const capWidget = page.getByTestId('virt-capacity-widget')
      await expect(capWidget).toBeVisible()
      await expect(page.getByTestId(`virt-platform-card-${eastPlatform.id}`)).toBeVisible()
      await expect(page.getByTestId(`virt-platform-card-${createdPlatformId}`)).toContainText(
        wizardPlatformName,
      )
      // Decision D21: capacity widget never calls a vCenter a "tenant"
      expect(((await capWidget.textContent()) ?? '').toLowerCase()).not.toContain('tenant')

      await page.getByTestId(`virt-hosts-toggle-${eastPlatform.id}`).click()
      await expect(page.getByTestId(`virt-hosts-table-${eastPlatform.id}`)).toContainText(
        'esx-01.lab.internal',
      )

      await expect(page.getByTestId('prov-vms-table')).toContainText(instanceTitle)
      await expect(
        page.getByTestId(`virt-meter-cpu-${simPlatform.id}`).getByTestId('meter-marker'),
      ).toHaveCount(1)
      await assertAccessible(page)

      // =========================================================================
      // STEP 5 — Knowledge Center (`/knowledge`): Create & publish a Blog -> Sign out
      // =========================================================================
      await page.getByTestId('nav-item-knowledge').click()
      await expect(page).toHaveURL(/\/knowledge$/)
      await expect(page.getByTestId('knowledge-library-view')).toBeVisible()

      await page.getByTestId('split-toggle').click()
      await page.getByTestId('split-item-blog').click()
      await expect(page).toHaveURL(/\/knowledge\/(lib_[A-Za-z0-9]+)\/edit$/)
      const blogEntryId = /\/knowledge\/(lib_[A-Za-z0-9]+)\/edit$/.exec(page.url())![1]!
      await expect(page.getByTestId('blog-block-editor')).toBeVisible()

      await page.getByTestId('blog-add-text-btn').click()
      await page
        .getByTestId('blog-text-input-blk_1')
        .fill(
          '## Revision 3 Operational Notes\n\nRead-only virtualization monitoring paired with curated **Knowledge Center** articles.',
        )

      await page.getByTestId('blog-add-video-btn').click()
      await page.getByTestId('blog-video-mode-link-blk_2').click()
      await page
        .getByTestId('blog-video-url-input-blk_2')
        .fill('https://videos.example.org/r3-virtualization-demo')
      await page.getByTestId('blog-video-caption-input-blk_2').fill('Recorded R3 walkthrough')

      await page.getByTestId('workspace-title-input').fill(blogTitle)
      await page
        .getByTestId('workspace-summary-input')
        .fill('Revision 3 walkthrough article covering Settings, Virtualization, and Knowledge.')
      await page.getByTestId('workspace-change-note-input').fill('Initial R3 v1 publication')

      await page.getByTestId('workspace-audience-select').selectOption('tenant')
      await page.getByTestId('workspace-right-select').selectOption('view')
      await page.getByTestId('workspace-save-sharing-btn').click()

      await page.getByTestId('workspace-save-draft-btn').click()
      await expect(page.getByTestId('entry-dirty-indicator')).toHaveCount(0)

      await page.getByTestId('workspace-preview-btn').click()
      await expect(page.getByTestId('blog-article-reader')).toBeVisible()

      await page.getByTestId('workspace-publish-btn').click()
      await expect(page).toHaveURL(new RegExp(`/knowledge/${blogEntryId}$`))
      await expect(page.getByTestId('entry-status-badge')).toContainText('Published')
      await expect(page.getByTestId('entry-version-badge')).toContainText('v1')
      await expect(page.getByTestId('blog-article-reader')).toContainText(
        'Revision 3 Operational Notes',
      )
      await assertAccessible(page)

      // Verify blog appears under the Blogs tab in Knowledge Center library
      await page.getByTestId('nav-item-knowledge').click()
      await page.getByTestId('tab-blog').click()
      await expect(page.getByTestId(`kc-card-${blogEntryId}`)).toBeVisible()

      await assertNoPlantedSecrets(page, capturedApiPayloads)
      await signOutViaUi(page)
      expect(external).toEqual([])
    } finally {
      if (launchedInstanceId) {
        await request.post(`/api/v1/instances/${launchedInstanceId}/teardown`, {
          headers: { Authorization: `Bearer ${opToken}`, 'X-Cyberrange-Tenant': 'acme' },
          data: {},
        })
      }
      if (createdPlatformId) {
        await request.delete(`/api/v1/virtualization/platforms/${createdPlatformId}`, {
          headers: { Authorization: `Bearer ${adminToken}` },
        })
      }
    }
  })
})
