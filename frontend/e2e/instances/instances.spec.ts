import AxeBuilder from '@axe-core/playwright'
import { type APIRequestContext, type Page, expect, test } from '@playwright/test'

const OPERATOR_LOGIN = 'operator'
const EVALUATOR_LOGIN = 'evaluator'
const USER_PASS = 'Another-Strong-Pass-7'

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

async function signInViaUi(page: Page, login: string, password: string) {
  await page.goto('/sign-in')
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

async function seedApprovedScenario(
  request: APIRequestContext,
  opToken: string,
  title: string,
  templateId = 'trainee-sandbox',
  variables: Record<string, unknown> = { cohort_size: 1 },
): Promise<string> {
  const headers = { Authorization: `Bearer ${opToken}`, 'X-Cyberrange-Tenant': 'acme' }
  const created = await request.post(`/api/v1/templates/${templateId}/scenarios`, {
    headers,
    data: { title, variables },
  })
  expect(created.ok()).toBeTruthy()
  const sid = (await created.json()).id as string

  const sub = await request.post(`/api/v1/scenarios/${sid}/submit`, {
    headers,
    data: { comment: 'submit' },
  })
  expect(sub.ok()).toBeTruthy()

  const app = await request.post(`/api/v1/scenarios/${sid}/approve`, {
    headers,
    data: { comment: 'approve' },
  })
  expect(app.ok()).toBeTruthy()
  return sid
}

test.describe('T60 Scenario Instances Fleet, Live Countdown, Access/VPN & Confirmed Lifecycle Ops', () => {
  test('launch from scenario page reaches Active without reload, filters work, and expiry countdown warns before threshold (Criteria 3, 6, 7)', async ({
    page,
    request,
  }) => {
    const external = trackExternalRequests(page)
    const suffix = Date.now().toString(36)
    const scenarioTitle = `Launchable Sandbox ${suffix}`
    const instanceTitle = `Live Fleet Run ${suffix}`

    const opToken = await bearerToken(request, OPERATOR_LOGIN, USER_PASS)
    const scenarioId = await seedApprovedScenario(request, opToken, scenarioTitle)

    await signInViaUi(page, OPERATOR_LOGIN, USER_PASS)
    await page.goto(`/scenarios/${scenarioId}`)
    await expect(page.getByTestId('scenario-launch-btn')).toBeVisible()
    await assertAccessible(page)

    // Launch instance from Scenario Detail page
    await page.getByTestId('scenario-launch-btn').click()
    await expect(page.getByTestId('launch-instance-dialog')).toBeVisible()
    await assertAccessible(page)

    await page.getByTestId('launch-title-input').fill(instanceTitle)
    await page.getByTestId('launch-after-select').selectOption('instances')
    await page.getByTestId('launch-submit-btn').click()

    // Launch requires confirmation dialog
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await assertAccessible(page)
    await page.getByTestId('confirm-accept').click()

    // Criterion 3: Redirects to `/instances` and shows Active state via live polling without reload
    await expect(page).toHaveURL(/\/instances$/)
    await expect(page.getByTestId('instances-list-view')).toBeVisible()
    const instanceLink = page.getByRole('link', { name: instanceTitle, exact: true })
    await expect(instanceLink).toBeVisible()
    const href = await instanceLink.getAttribute('href')
    const instanceId = href!.split('/instances/')[1]

    await expect(page.getByTestId(`instance-state-${instanceId}`)).toContainText('Active')
    await assertAccessible(page)

    // Criterion 6: Expiry countdown + threshold warning state
    // Default window is ~2 hours: at 15m threshold no warning badge; at 4h threshold warning badge appears!
    const row = page.locator('tr', { hasText: instanceTitle })
    await expect(row.getByTestId('expiry-countdown')).toContainText(/\dh|\dm/)

    await page.getByTestId('instances-warning-threshold').selectOption('15')
    await expect(row.getByTestId('expiry-warning-badge')).toHaveCount(0)

    await page.getByTestId('instances-warning-threshold').selectOption('240')
    await expect(row.getByTestId('expiry-warning-badge')).toBeVisible()
    await expect(row.getByTestId('expiry-warning-badge')).toContainText('Expiring soon')

    // Filters: state, owner, scenario, expiring within
    await page.getByTestId('instances-state-filter').selectOption('suspended')
    await expect(page.getByRole('link', { name: instanceTitle, exact: true })).toHaveCount(0)
    await page.getByTestId('instances-state-filter').selectOption('active')
    await expect(page.getByRole('link', { name: instanceTitle, exact: true })).toBeVisible()

    await page.getByTestId('instances-expiring-filter').selectOption('240')
    await expect(page.getByRole('link', { name: instanceTitle, exact: true })).toBeVisible()

    await assertAccessible(page)
    expect(external).toEqual([])
  })

  test('instance detail shows node states, timeline, access & VPN config (no secrets), confirmed extend/suspend/resume/reset/redeploy/teardown, and visibility isolation (Criteria 4, 5, 7)', async ({
    page,
    request,
  }) => {
    const external = trackExternalRequests(page)
    const suffix = Date.now().toString(36)
    const scenarioTitle = `Ops Sandbox ${suffix}`
    const instanceTitle = `Ops Instance ${suffix}`

    const opToken = await bearerToken(request, OPERATOR_LOGIN, USER_PASS)
    const scenarioId = await seedApprovedScenario(request, opToken, scenarioTitle)

    // Launch instance starting 400ms in the future so reservation window is immediately open
    const startIso = new Date(Date.now() + 400).toISOString()
    const endIso = new Date(Date.now() + 2 * 3600_000).toISOString()
    const launchRes = await request.post('/api/v1/instances', {
      headers: { Authorization: `Bearer ${opToken}`, 'X-Cyberrange-Tenant': 'acme' },
      data: {
        scenario_id: scenarioId,
        title: instanceTitle,
        window: { start: startIso, end: endIso },
      },
    })
    expect(launchRes.status()).toBe(202)
    const instanceId = (await launchRes.json()).instance.id as string

    await page.waitForTimeout(600)

    await signInViaUi(page, OPERATOR_LOGIN, USER_PASS)
    await page.goto(`/instances/${instanceId}`)
    await expect(page.getByTestId('instance-detail-view')).toBeVisible()
    await expect(page.getByTestId('instance-detail-title')).toHaveText(instanceTitle)
    await expect(page.getByTestId('instance-detail-state')).toContainText('Active')
    await assertAccessible(page)

    // Verify Dark Mode WCAG accessibility on rich Instance Detail screen too
    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('theme-toggle').click()
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
    await assertAccessible(page)
    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('theme-toggle').click()

    // 1. Per-node states & step execution timeline (Range page tabs, UX-AUDIT §6.3)
    await page.getByTestId('tab-nodes').click()
    await expect(page.getByTestId('instance-nodes-section')).toBeVisible()
    await expect(page.getByTestId('instance-node-state-ws-1')).toContainText('Succeeded')
    await expect(page.getByTestId('instance-node-state-jump-1')).toContainText('Succeeded')
    await page.getByTestId('tab-activity').click()
    await expect(page.getByTestId('instance-timeline-table')).toContainText('compute.vm.clone')
    await expect(page.getByTestId('instance-executions-table')).toContainText('provision')

    // 2. Access details (copy buttons, WireGuard grant & VPN configuration download, ZERO secrets)
    await page.getByTestId('tab-access').click()
    await expect(page.getByTestId('copy-jump-jump-1')).toBeVisible()
    await page.getByTestId('copy-jump-jump-1').click()
    await expect(page.getByTestId('copy-console-ws-1')).toBeVisible()
    await expect(page.getByTestId('copy-address-0')).toBeVisible()

    await page.getByTestId('instance-vpn-protocol').selectOption('wireguard')
    await page.getByTestId('instance-vpn-target').selectOption('jump-1')
    await page.getByTestId('instance-issue-vpn-btn').click()

    const grantDownloadBtn = page.locator('[data-testid^="grant-download-config-"]').first()
    await expect(grantDownloadBtn).toBeVisible()
    await grantDownloadBtn.click()

    await expect(page.getByTestId('vpn-config-dialog')).toBeVisible()
    await assertAccessible(page)
    const vpnText = await page.getByTestId('vpn-config-textarea').inputValue()
    expect(vpnText).toContain('[Interface]')
    expect(vpnText).toContain('[Peer]')
    expect(vpnText).not.toContain('BEGIN PRIVATE KEY')
    expect(vpnText).not.toContain('BEGIN OPENSSH PRIVATE KEY')

    const downloadPromise = page.waitForEvent('download')
    await page.getByTestId('vpn-config-download-btn').click()
    const downloaded = await downloadPromise
    expect(downloaded.suggestedFilename()).toMatch(/\.(conf|ovpn)$/)
    await page.keyboard.press('Escape')
    await expect(page.getByTestId('vpn-config-dialog')).toHaveCount(0)

    const bodyText = await page.locator('body').innerText()
    expect(bodyText).not.toContain('BEGIN PRIVATE KEY')

    // 3. Confirmed Lifecycle Operations: Extend -> Suspend -> Resume -> Reset -> Redeploy -> Teardown
    // Extend
    await page.getByTestId('instance-extend-btn').click()
    await expect(page.getByTestId('extend-instance-dialog')).toBeVisible()
    await page.getByTestId('extend-preset-2h').click()
    await page.getByTestId('extend-submit-btn').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-accept').click()
    await expect(page.getByTestId('instance-extensions-count')).toContainText('Extended ×1')

    // Suspend (cancel confirmation first -> stays Active; accept -> Suspended)
    await page.getByTestId('instance-suspend-btn').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-cancel').click()
    await expect(page.getByTestId('instance-detail-state')).toContainText('Active')

    await page.getByTestId('instance-suspend-btn').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-accept').click()
    await expect(page.getByTestId('instance-detail-state')).toContainText('Suspended')

    // Resume
    await page.getByTestId('instance-resume-btn').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-accept').click()
    await expect(page.getByTestId('instance-detail-state')).toContainText('Active')

    // Reset
    await page.getByTestId('instance-reset-btn').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-accept').click()
    await page.getByTestId('tab-activity').click()
    await expect(page.getByTestId('execution-row-reset')).toBeVisible()

    // Redeploy compute node `ws-1`
    await page.getByTestId('tab-nodes').click()
    await page.getByTestId('instance-redeploy-ws-1').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-accept').click()
    await page.getByTestId('tab-activity').click()
    await expect(page.getByTestId('execution-row-redeploy')).toBeVisible()
    await page.getByTestId('tab-nodes').click()
    await expect(page.getByTestId('instance-node-state-ws-1')).toContainText('Succeeded')

    // Criterion 5: Visibility isolation — `evaluator` in `acme` holds `range.view` (`evaluator` role)
    // but neither owns nor is shared on `operator`'s instance, so it must be invisible in list and 404 by address
    const evalToken = await bearerToken(request, EVALUATOR_LOGIN, USER_PASS)
    const evalMe = await (
      await request.get('/api/v1/auth/me', {
        headers: { Authorization: `Bearer ${evalToken}`, 'X-Cyberrange-Tenant': 'acme' },
      })
    ).json()
    const evaluatorUserId = evalMe.user.id as string

    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('shell-sign-out').click()
    await signInViaUi(page, EVALUATOR_LOGIN, USER_PASS)

    // Unshared evaluator sees 0 unshared instances and gets 404 Not Found by direct address (Invariant 16)
    await page.goto('/instances')
    await expect(page.locator('body')).not.toContainText(instanceTitle)

    await page.goto(`/instances/${instanceId}`)
    await expect(page.getByTestId('instance-not-found')).toBeVisible()
    await expect(page.locator('body')).not.toContainText(instanceTitle)
    await assertAccessible(page)

    // Operator shares the instance with `evaluator`, verifies sharing works, then tears down after confirmation
    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('shell-sign-out').click()
    await signInViaUi(page, OPERATOR_LOGIN, USER_PASS)
    await page.goto(`/instances/${instanceId}`)

    await page.getByTestId('tab-access').click()
    await page.getByTestId('instance-share-input').fill(evaluatorUserId)
    await page.getByTestId('instance-share-add-btn').click()
    await expect(page.getByTestId(`shared-user-${evaluatorUserId}`)).toBeVisible()

    // Destructive verbs live under the command bar's More menu (G9)
    await page.getByTestId('range-more').click()
    await page.getByTestId('instance-teardown-btn').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-accept').click()
    await expect(page.getByTestId('instance-detail-state')).toContainText('Archived')

    expect(external).toEqual([])
  })

  test('instance monitoring displays ordered provisioning stages, every topology component, stage filtering, and component stage inspector drawer', async ({
    page,
    request,
  }) => {
    const external = trackExternalRequests(page)
    const suffix = Date.now().toString(36)
    const opToken = await bearerToken(request, OPERATOR_LOGIN, USER_PASS)
    const scenarioId = await seedApprovedScenario(request, opToken, `Stage Monitor ${suffix}`)

    // Launch via API to land directly on Instance Detail monitoring view
    const headers = { Authorization: `Bearer ${opToken}`, 'X-Cyberrange-Tenant': 'acme' }
    const start = new Date(Date.now() + 60_000).toISOString()
    const end = new Date(Date.now() + 3 * 3600_000).toISOString()
    const launchRes = await request.post('/api/v1/instances', {
      headers: { ...headers, 'Idempotency-Key': `e2e-stage-mon-${suffix}` },
      data: {
        scenario_id: scenarioId,
        title: `Topology Monitor Run ${suffix}`,
        window: { start, end },
        variables: {},
      },
    })
    expect(launchRes.ok()).toBeTruthy()
    const instanceId = (await launchRes.json()).instance.id as string

    await signInViaUi(page, OPERATOR_LOGIN, USER_PASS)
    await page.goto(`/instances/${instanceId}`)

    await expect(page.getByTestId('instance-detail-state')).toContainText('Active', {
      timeout: 20_000,
    })

    // Overall stage pipeline and ordered stage pills (Nodes tab)
    await page.getByTestId('tab-nodes').click()
    await expect(page.getByTestId('instance-stage-pipeline')).toBeVisible()
    await expect(page.getByTestId('instance-overall-progress-text')).toContainText('100%')
    await expect(page.getByTestId('stage-pill-segments')).toBeVisible()
    await expect(page.getByTestId('stage-pill-compute')).toBeVisible()
    await expect(page.getByTestId('stage-pill-bootstrap')).toBeVisible()
    await expect(page.getByTestId('stage-pill-readiness')).toBeVisible()

    // Every topology node shows its current stage & stage strip
    await expect(page.getByTestId('instance-node-card-ws-1')).toBeVisible()
    await expect(page.getByTestId('component-current-stage-ws-1')).toBeVisible()
    await expect(page.getByTestId('component-stage-strip-ws-1')).toBeVisible()

    // Category filter shows non-node platform/readiness components too
    await page.getByTestId('component-filter-network_platform').click()
    await expect(page.locator('[data-testid^="instance-component-card-"]').first()).toBeVisible()
    await page.getByTestId('component-filter-all').click()

    // Stage pill click filters both components and timeline, then clears
    await page.getByTestId('stage-pill-compute').click()
    await expect(page.getByTestId('stage-filter-clear')).toBeVisible()
    await expect(page.getByTestId('instance-node-card-ws-1')).toBeVisible()
    await page.getByTestId('stage-filter-clear').click()

    // Inspect Stages opens Component Stage Inspector Drawer with detailed stage-by-stage steps
    await page.getByTestId('instance-inspect-ws-1').click()
    await expect(page.getByTestId('component-stage-drawer')).toBeVisible()
    await expect(page.getByTestId('inspector-component-state')).toContainText('Succeeded')
    await expect(page.getByTestId('component-stages-list')).toBeVisible()
    await expect(page.getByTestId('inspector-stage-compute')).toBeVisible()
    await expect(page.getByTestId('inspector-stage-bootstrap')).toBeVisible()
    await expect(page.locator('[data-testid^="component-step-"]').first()).toBeVisible()

    // Accessibility check while drawer is open (light mode)
    await assertAccessible(page)

    // Close drawer via Escape and verify dark mode accessibility too
    await page.keyboard.press('Escape')
    await expect(page.getByTestId('component-stage-drawer')).toHaveCount(0)

    await page.evaluate(() => {
      document.documentElement.setAttribute('data-theme', 'dark')
    })
    await assertAccessible(page)

    expect(external).toEqual([])
  })
})
