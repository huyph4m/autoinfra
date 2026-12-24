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
const EVALUATOR_LOGIN = 'evaluator'
const OPERATOR_LOGIN = 'operator'
const OUTSIDER_LOGIN = 'outsider'
const USER_PASS = 'Another-Strong-Pass-7'

const PLANTED_V1_MARKER = 'e2e-fake-vcenter-v1-marker'
const PLANTED_V2_MARKER = 'e2e-fake-vcenter-v2-marker'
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

async function waitForHealth(baseUrl: string, timeoutMs = 20_000): Promise<void> {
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
  throw new Error(`Timed out waiting for E2E session server at ${baseUrl}`)
}

let serverProc: ChildProcess | null = null
let adminBaseUrl = ''
let apiRequest: APIRequestContext

function appUrl(path: string): string {
  return `${adminBaseUrl}${path.startsWith('/') ? path : `/${path}`}`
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

async function assertNoSecretMarkersInPage(page: Page, extraMarkers: string[] = []) {
  const html = await page.content()
  for (const marker of [PLANTED_V1_MARKER, PLANTED_V2_MARKER, ...extraMarkers]) {
    expect(html).not.toContain(marker)
  }
}

async function signInViaUi(page: Page, login: string, password: string) {
  await page.goto(appUrl('/sign-in'))
  await expect(page.getByTestId('sign-in-view')).toBeVisible()
  await page.getByTestId('sign-in-login').fill(login)
  await page.getByTestId('sign-in-password').fill(password)
  await page.getByTestId('sign-in-submit').click()
  await expect(page.getByTestId('shell-layout')).toBeVisible()
}

async function signOutViaUi(page: Page) {
  await page.getByTestId('shell-user-menu').click()
  await page.getByTestId('shell-sign-out').click()
  await expect(page).toHaveURL(/\/sign-in$/)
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

test.describe('T63 Administration Suite (Users, Roles, Connections, Health, Definitions/Templates, VPN, Audit)', () => {
  test.beforeAll(async () => {
    const port = await getFreePort()
    adminBaseUrl = `http://127.0.0.1:${port}`
    const pythonBin =
      process.env.PYTHON || (fs.existsSync(LOCAL_VENV_PYTHON) ? LOCAL_VENV_PYTHON : 'python')
    serverProc = spawn(pythonBin, ['e2e/serve.py', '--mode', 'session', '--port', String(port)], {
      env: { ...process.env, PYTHONPATH: '../src' },
      stdio: 'ignore',
    })
    await waitForHealth(adminBaseUrl)
    apiRequest = await playwrightRequest.newContext({ baseURL: adminBaseUrl })
  })

  test.afterAll(async () => {
    await apiRequest?.dispose()
    if (serverProc && !serverProc.killed) {
      serverProc.kill('SIGTERM')
      serverProc = null
    }
  })

  test('invites a user, assigns a role, blocks unheld permissions & last-admin removal, activates & signs in seeing only permitted menu (Criteria 1, 2, 8)', async ({
    page,
  }) => {
    const external = trackExternalRequests(page)
    const suffix = Date.now().toString(36)
    const invitedLogin = `invitee_${suffix}`
    const invitedPass = 'Invited-Strong-Pass-9!'
    const roleMgrLogin = `rolemgr_${suffix}`
    const roleMgrRole = `limited_role_mgr_${suffix}`

    await signInViaUi(page, ADMIN_LOGIN, ADMIN_PASS)
    await page.goto(appUrl('/admin/users'))
    await expect(page.getByTestId('admin-users-view')).toBeVisible()
    await assertAccessible(page)

    // Dark-mode WCAG check on Users screen
    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('theme-toggle').click()
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
    await assertAccessible(page)
    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('theme-toggle').click()

    // 1. Disabling the sole platform administrator is confirmed then blocked with clear reason
    await expect(page.getByTestId('sole-admin-note-admin')).toContainText(
      'sole active platform administrator',
    )
    await page.getByTestId('user-toggle-status-btn-admin').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await assertAccessible(page)
    await page.getByTestId('confirm-accept').click()
    await expect(page.getByTestId('error-banner')).toBeVisible()
    await expect(page.getByTestId('error-code')).toHaveText('last_platform_admin')

    // 2. Invite `invitedLogin` via Invite User modal and capture one-time token
    await page.getByTestId('users-invite-open-btn').click()
    await expect(page.getByTestId('invite-user-dialog')).toBeVisible()
    await assertAccessible(page)

    await page.getByTestId('invite-login-input').fill(invitedLogin)
    await page.getByTestId('invite-display-name-input').fill('Taylor Invitee')
    await page.getByTestId('invite-email-input').fill(`${invitedLogin}@acme.invalid`)
    await page.getByTestId('invite-tenants-input').fill('acme')
    await page.getByTestId('invite-submit-btn').click()

    await expect(page.getByTestId('issued-token-dialog')).toBeVisible()
    await assertAccessible(page)
    const inviteToken = (await page.getByTestId('issued-one-time-token').textContent())?.trim() ?? ''
    expect(inviteToken.length).toBeGreaterThan(10)
    await page.getByTestId('issued-token-done-btn').click()

    // Also invite a limited role-manager user to test Invariant 15 unheld-permission guard
    await page.getByTestId('users-invite-open-btn').click()
    await page.getByTestId('invite-login-input').fill(roleMgrLogin)
    await page.getByTestId('invite-display-name-input').fill('Riley RoleMgr')
    await page.getByTestId('invite-tenants-input').fill('acme')
    await page.getByTestId('invite-submit-btn').click()
    const roleMgrToken = (await page.getByTestId('issued-one-time-token').textContent())?.trim() ?? ''
    await page.getByTestId('issued-token-done-btn').click()

    // Edit user and inspect sessions drawer
    await page.getByTestId(`user-edit-btn-${invitedLogin}`).click()
    await expect(page.getByTestId('edit-user-dialog')).toBeVisible()
    await page.getByTestId('edit-user-display-name').fill('Taylor Invitee Updated')
    await page.getByTestId('edit-user-submit-btn').click()
    await expect(page.getByTestId('edit-user-dialog')).toHaveCount(0)

    await page.getByTestId(`user-sessions-btn-${ADMIN_LOGIN}`).click()
    await expect(page.getByTestId('user-sessions-drawer')).toBeVisible()
    await assertAccessible(page)
    await page.getByTestId('drawer-close').click()

    // 3. Open `/admin/roles`, create custom role `roleMgrRole` (`role.view` + `role.manage`), and assign roles
    await page.goto(appUrl('/admin/roles'))
    await expect(page.getByTestId('admin-roles-view')).toBeVisible()
    await assertAccessible(page)

    // Built-in roles are read-only (no edit/delete buttons)
    await expect(page.getByTestId('role-edit-btn-viewer')).toHaveCount(0)
    await expect(page.getByTestId('role-delete-btn-viewer')).toHaveCount(0)

    await page.getByTestId('roles-open-create-btn').click()
    await expect(page.getByTestId('custom-role-editor-dialog')).toBeVisible()
    await assertAccessible(page)

    // Approver-grade restricted permission is disabled even for platform_admin with clear reason
    await expect(page.getByTestId('role-perm-checkbox-definition.approve')).toBeDisabled()
    await expect(page.getByTestId('role-perm-reason-definition.approve')).toContainText(
      'Approver-grade permission reserved to built-in roles',
    )

    await page.getByTestId('role-editor-id-input').fill(roleMgrRole)
    await page.getByTestId('role-editor-desc-input').fill('Limited custom role manager')
    await page.getByTestId('role-perm-checkbox-role.view').check()
    await page.getByTestId('role-perm-checkbox-role.manage').check()
    await page.getByTestId('role-editor-submit-btn').click()
    await expect(page.getByTestId('custom-role-editor-dialog')).toHaveCount(0)
    await expect(page.getByTestId(`role-row-id-${roleMgrRole}`)).toBeVisible()

    // Assign `audit_only` to `invitedLogin` and `roleMgrRole` to `roleMgrLogin`
    await page.getByTestId('roles-open-assign-btn').click()
    await expect(page.getByTestId('assign-role-dialog')).toBeVisible()
    const invitedOptionVal = await page
      .getByTestId('assign-user-select')
      .locator('option', { hasText: invitedLogin })
      .getAttribute('value')
    await page.getByTestId('assign-user-select').selectOption(invitedOptionVal!)
    await page.getByTestId('assign-role-select').selectOption('audit_only')
    await page.getByTestId('assign-submit-btn').click()
    await expect(page.getByTestId('assign-role-dialog')).toHaveCount(0)

    await page.getByTestId('roles-open-assign-btn').click()
    const mgrOptionVal = await page
      .getByTestId('assign-user-select')
      .locator('option', { hasText: roleMgrLogin })
      .getAttribute('value')
    await page.getByTestId('assign-user-select').selectOption(mgrOptionVal!)
    await page.getByTestId('assign-role-select').selectOption(roleMgrRole)
    await page.getByTestId('assign-submit-btn').click()
    await expect(page.getByTestId('assign-role-dialog')).toHaveCount(0)

    // Removing the last platform administrator from Scoped Assignments tab is blocked with reason (Criterion 2)
    await page.getByTestId('roles-section-assignments').click()
    await expect(page.getByTestId('platform-admins-card')).toBeVisible()
    await expect(page.getByTestId('last-platform-admin-reason-admin')).toContainText(
      'Last active platform administrator',
    )
    await page.getByTestId('remove-platform-admin-btn-admin').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-accept').click()
    await expect(page.getByTestId('error-banner')).toBeVisible()
    await expect(page.getByTestId('error-code')).toHaveText('last_platform_admin')

    // Effective permissions inspector shows assignment-by-assignment explanations
    await page.getByTestId('roles-section-effective').click()
    await page.getByTestId('effective-user-select').selectOption(mgrOptionVal!)
    await expect(page.getByTestId('effective-perm-role.manage')).toBeVisible()
    await expect(page.getByTestId('effective-grant-role.manage-0')).toContainText(
      `role=${roleMgrRole}`,
    )
    await assertAccessible(page)

    await signOutViaUi(page)

    // 4. Redeem both invitations via public `/accept-invitation` UI
    await page.goto(appUrl('/accept-invitation'))
    await expect(page.getByTestId('accept-invitation-view')).toBeVisible()
    await assertAccessible(page)
    await page.getByTestId('redeem-token-input').fill(inviteToken)
    await page.getByTestId('redeem-password-input').fill(invitedPass)
    await page.getByTestId('redeem-submit-btn').click()
    await expect(page).toHaveURL(/\/sign-in$/)

    await page.goto(appUrl('/accept-invitation'))
    await page.getByTestId('redeem-token-input').fill(roleMgrToken)
    await page.getByTestId('redeem-password-input').fill(invitedPass)
    await page.getByTestId('redeem-submit-btn').click()
    await expect(page).toHaveURL(/\/sign-in$/)

    // 5. Criterion 1: Sign in as `invitedLogin` (`audit_only`) -> sees ONLY Audit Log!
    await signInViaUi(page, invitedLogin, invitedPass)
    await expect(page.getByTestId('nav-item-admin-audit')).toBeVisible()
    await expect(page.getByTestId('nav-item-admin-users')).toHaveCount(0)
    await expect(page.getByTestId('nav-item-admin-roles')).toHaveCount(0)
    await expect(page.getByTestId('nav-item-admin-connections')).toHaveCount(0)
    await expect(page.getByTestId('nav-item-admin-health')).toHaveCount(0)
    await expect(page.getByTestId('nav-item-admin-definitions')).toHaveCount(0)
    await expect(page.getByTestId('nav-item-admin-vpn')).toHaveCount(0)
    // Rail v2 consolidated items (UX-AUDIT §6.2) stay hidden without their permissions too.
    await expect(page.getByTestId('nav-item-users-roles')).toHaveCount(0)
    await expect(page.getByTestId('nav-item-integrations')).toHaveCount(0)
    await expect(page.getByTestId('nav-item-catalog')).toHaveCount(0)
    await expect(page.getByTestId('nav-item-designer')).toHaveCount(0)
    await expect(page.getByTestId('nav-item-dashboard')).toHaveCount(0)

    await page.goto(appUrl('/admin/users'))
    await expect(page).toHaveURL(/\/forbidden/)
    await expect(page.getByTestId('forbidden-view')).toBeVisible()

    await signOutViaUi(page)

    // 6. Criterion 2: Sign in as `roleMgrLogin` (`role.view` + `role.manage` ONLY) -> unheld permissions disabled with reason!
    await signInViaUi(page, roleMgrLogin, invitedPass)
    await page.goto(appUrl('/admin/roles'))
    await page.getByTestId('roles-open-create-btn').click()
    await expect(page.getByTestId('custom-role-editor-dialog')).toBeVisible()

    await expect(page.getByTestId('role-perm-checkbox-role.view')).toBeEnabled()
    await expect(page.getByTestId('role-perm-checkbox-user.manage')).toBeDisabled()
    await expect(page.getByTestId('role-perm-reason-user.manage')).toContainText(
      'your account does not hold this permission',
    )
    await assertAccessible(page)

    expect(external).toEqual([])
  })

  test('connections never display stored secrets, test connection & secret rotation work, delete lists dependencies, and health board updates live with check-now & maintenance (Criteria 3, 4, 8)', async ({
    page,
  }) => {
    const external = trackExternalRequests(page)
    const suffix = Date.now().toString(36)
    const vcName = `Primary vCenter ${suffix}`
    const simName = `Simulated Fabric ${suffix}`
    const instanceTitle = `Conn Bound Instance ${suffix}`

    await signInViaUi(page, ADMIN_LOGIN, ADMIN_PASS)
    await page.goto(appUrl('/admin/connections'))
    await expect(page.getByTestId('admin-connections-view')).toBeVisible()
    await assertAccessible(page)

    // 1. Create a vCenter connection with `secret://tenants/acme/vcenter` (V1 & V2 markers planted in env)
    await page.getByTestId('connections-create-open-btn').click()
    await expect(page.getByTestId('connection-form-dialog')).toBeVisible()
    await assertAccessible(page)

    await page.getByTestId('connection-name-input').fill(vcName)
    await page.getByTestId('connection-type-select').selectOption('vcenter')
    await page.getByTestId('connection-endpoint-input').fill('vc01.acme.internal:443')
    await page.getByTestId('schema-field-username').fill('svc-cyberrange@vsphere.local')
    await page.getByTestId('connection-credref-input').fill('secret://tenants/acme/vcenter')
    await page.getByTestId('connection-save-btn').click()
    await expect(page.getByTestId('connection-form-dialog')).toHaveCount(0)

    const vcRow = page.locator('tr', { hasText: vcName })
    await expect(vcRow).toBeVisible()
    await expect(vcRow).toContainText('secret://tenants/acme/vcenter')
    await expect(vcRow).toContainText('v1')
    await assertNoSecretMarkersInPage(page)

    // Open Edit modal -> verifies write-only credential_ref banner, zero secret leakage
    await vcRow.locator('[data-testid^="connection-edit-btn-"]').click()
    await expect(page.getByTestId('connection-edit-credref-readonly')).toContainText(
      'secret://tenants/acme/vcenter',
    )
    await assertNoSecretMarkersInPage(page)
    await page.getByTestId('modal-close').click()

    // Rotate secret -> ConfirmDialog -> advances from v1 to v2 with zero secret leakage
    await vcRow.locator('[data-testid^="connection-rotate-btn-"]').click()
    await expect(page.getByTestId('rotate-secret-dialog')).toBeVisible()
    await assertAccessible(page)
    await page.getByTestId('rotate-submit-btn').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-accept').click()
    await expect(vcRow).toContainText('v2')
    await assertNoSecretMarkersInPage(page)

    // 2. Create a simulated connection (`simulate: degraded`) and run Test Connection
    await page.getByTestId('connections-create-open-btn').click()
    await page.getByTestId('connection-name-input').fill(simName)
    await page.getByTestId('connection-type-select').selectOption('simulated')
    await page.getByTestId('connection-endpoint-input').fill('fabric01.acme.internal:8443')
    await page.getByTestId('schema-field-simulate').selectOption({ label: 'degraded' })
    await page.getByTestId('connection-save-btn').click()
    await expect(page.getByTestId('connection-form-dialog')).toHaveCount(0)

    const simRow = page.locator('tr', { hasText: simName })
    await expect(simRow).toBeVisible()
    const testBtn = simRow.locator('[data-testid^="connection-test-btn-"]')
    const testBtnAttr = await testBtn.getAttribute('data-testid')
    const simConnId = testBtnAttr!.replace('connection-test-btn-', '')

    await testBtn.click()
    await expect(page.getByTestId('connection-test-result-card')).toBeVisible()
    await expect(page.getByTestId('connection-test-reason')).toHaveText('degraded')
    await expect(page.getByTestId('connection-test-result-card')).toContainText('Degraded')

    // 3. Bind a live instance to `simConnId` and verify Delete Connection lists referencing instance
    const opToken = await bearerToken(apiRequest, OPERATOR_LOGIN, USER_PASS)
    const opHeaders = { Authorization: `Bearer ${opToken}`, 'X-Cyberrange-Tenant': 'acme' }
    const scnRes = await apiRequest.post('/api/v1/templates/single-vm-sandbox/scenarios', {
      headers: opHeaders,
      data: { title: `ConnRef Scenario ${suffix}`, variables: {} },
    })
    expect(scnRes.ok()).toBeTruthy()
    const scnId = (await scnRes.json()).id as string
    await apiRequest.post(`/api/v1/scenarios/${scnId}/submit`, {
      headers: opHeaders,
      data: { comment: 'submit' },
    })
    await apiRequest.post(`/api/v1/scenarios/${scnId}/approve`, {
      headers: opHeaders,
      data: { comment: 'approve' },
    })

    const launchRes = await apiRequest.post('/api/v1/instances', {
      headers: opHeaders,
      data: {
        scenario_id: scnId,
        title: instanceTitle,
        connection: simConnId,
        window: {
          start: new Date(Date.now() + 300).toISOString(),
          end: new Date(Date.now() + 3600_000).toISOString(),
        },
      },
    })
    expect(launchRes.status()).toBe(202)
    const launchedInstanceId = (await launchRes.json()).instance.id as string

    await page.getByTestId(`connection-delete-btn-${simConnId}`).click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-accept').click()

    await expect(page.getByTestId('error-code')).toHaveText('connection_in_use')
    await expect(page.getByTestId('connection-delete-refused-usages')).toBeVisible()
    await expect(page.getByTestId(`refusal-usage-item-${launchedInstanceId}`)).toContainText(
      instanceTitle,
    )
    await assertAccessible(page)

    // 4. Criterion 4: Integration Health Board (`/admin/health`) live status, Check Now, History & Maintenance Mode
    await page.goto(appUrl('/admin/health'))
    await expect(page.getByTestId('admin-health-view')).toBeVisible()
    await expect(page.getByTestId('health-live-indicator')).toContainText('Live polling')
    await assertAccessible(page)

    const healthRow = page.locator('tr', { hasText: simName })
    await expect(healthRow).toBeVisible()
    const checkBtn = healthRow.locator('[data-testid^="health-check-now-btn-"]')
    const integrationId = (await checkBtn.getAttribute('data-testid'))!.replace(
      'health-check-now-btn-',
      '',
    )

    await checkBtn.click()
    await expect(page.getByTestId(`health-reason-${integrationId}`)).toBeVisible()
    await expect(page.getByTestId(`health-last-check-${integrationId}`)).toContainText('UTC')

    await page.getByTestId(`health-history-btn-${integrationId}`).click()
    await expect(page.getByTestId('health-history-drawer')).toBeVisible()
    await expect(page.getByTestId('health-sample-1')).toBeVisible()
    await assertAccessible(page)
    await page.getByTestId('drawer-close').click()

    await page.getByTestId(`health-maintenance-btn-${integrationId}`).click()
    await expect(page.getByTestId('maintenance-mode-dialog')).toBeVisible()
    await assertAccessible(page)
    await page.getByTestId('maintenance-note-input').fill('Scheduled hypervisor patching')
    await page.getByTestId('maintenance-submit-btn').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-accept').click()

    await expect(page.getByTestId(`health-maintenance-badge-${integrationId}`)).toBeVisible()
    await expect(page.getByTestId(`health-maintenance-note-${integrationId}`)).toContainText(
      'Scheduled hypervisor patching',
    )

    await page.getByTestId(`health-maintenance-btn-${integrationId}`).click()
    await page.getByTestId('maintenance-submit-btn').click()
    await page.getByTestId('confirm-accept').click()
    await expect(page.getByTestId(`health-maintenance-badge-${integrationId}`)).toHaveCount(0)

    await assertNoSecretMarkersInPage(page)
    expect(external).toEqual([])
  })

  test('uploads & screens node definition packages, blocks self-approval with reason, approves as second user, and deprecates definitions & platform starter templates (Criteria 6, 8 & carried T51)', async ({
    page,
  }) => {
    const external = trackExternalRequests(page)
    const suffix = Date.now().toString(36).replace(/[^a-z0-9]/g, '')
    const defId = `custom-appliance-${suffix}`
    const plantedInlineSecret = 'ghp_99887766554433221100aabbccddeeff1122'

    await signInViaUi(page, AUTHOR_LOGIN, USER_PASS)
    await page.goto(appUrl('/admin/definitions'))
    await expect(page.getByTestId('admin-definitions-view')).toBeVisible()
    await assertAccessible(page)

    await page.getByTestId('definitions-upload-open-btn').click()
    await expect(page.getByTestId('definition-upload-dialog')).toBeVisible()
    await assertAccessible(page)

    const validManifest = `id: ${defId}
version: 1.0.0
display_name: Custom Appliance ${suffix}
category: security
kind: vm
description: Screened security appliance definition.
ports:
  - id: eth0
    type: data
    description: Data port
  - id: mgmt
    type: management
    description: Management port
parameter_schema:
  type: object
  properties:
    hostname:
      type: string
      format: hostname
      default: sec-01.range.internal
  additionalProperties: false
default_resources:
  vcpu: 2
  memory_mb: 2048
  storage_gb: 16
health_checks:
  - name: running
    kind: adapter
    interval_seconds: 30
    timeout_seconds: 5
engine:
  name: simulated
  entry_point: iac/main.sim.yaml
  inputs:
    - hostname
  outputs:
    - management_address
`

    await page.getByTestId('def-upload-manifest-input').fill(validManifest)
    await page
      .getByTestId('def-upload-iac-content-input')
      .fill(`engine: simulated\napi_token: "${plantedInlineSecret}"\n`)
    await page.getByTestId('def-upload-submit-btn').click()

    await expect(page.getByTestId('definition-screening-report')).toBeVisible()
    await expect(page.getByTestId('screening-status-label')).toContainText('Rejected by Screening')
    await assertNoSecretMarkersInPage(page, [plantedInlineSecret])

    await page.getByTestId('def-upload-iac-content-input').fill(`engine: simulated
node_kind: vm
creates:
  - resource: ${defId}
    ports:
      - mgmt
      - eth0
outputs:
  - management_address
`)
    await page.getByTestId('def-upload-submit-btn').click()
    await expect(page.getByTestId('screening-status-label')).toContainText('Screening Passed')
    await expect(page.getByTestId('screening-package-digest')).toContainText('sha256:')
    await page.getByTestId('modal-close').click()

    await page.getByTestId(`def-submit-btn-${defId}-1.0.0`).click()
    await expect(page.getByTestId(`def-status-${defId}-1.0.0`)).toContainText('In Review')

    const authorApproveBtn = page.getByTestId(`def-approve-btn-${defId}-1.0.0`)
    await expect(authorApproveBtn).toBeVisible()
    await expect(authorApproveBtn).toBeDisabled()
    await expect(page.getByTestId(`def-approve-reason-${defId}-1.0.0`)).toContainText(
      'cannot approve their own node definition version',
    )
    await assertAccessible(page)

    await signOutViaUi(page)

    await signInViaUi(page, EVALUATOR_LOGIN, USER_PASS)
    await page.goto(appUrl('/admin/definitions'))
    await expect(page.getByTestId('admin-definitions-view')).toBeVisible()

    const evalApproveBtn = page.getByTestId(`def-approve-btn-${defId}-1.0.0`)
    await expect(evalApproveBtn).toBeEnabled()
    await evalApproveBtn.click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-accept').click()
    await expect(page.getByTestId(`def-status-${defId}-1.0.0`)).toContainText('Approved')

    await signOutViaUi(page)

    await signInViaUi(page, ADMIN_LOGIN, ADMIN_PASS)
    await page.goto(appUrl('/admin/definitions'))

    await page.getByTestId(`def-deprecate-btn-${defId}-1.0.0`).click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-reason-input').fill('Superseded by 2.0.0 appliance baseline')
    await page.getByTestId('confirm-accept').click()
    await expect(page.getByTestId(`def-status-${defId}-1.0.0`)).toContainText('Deprecated')

    await page.getByTestId('definitions-tab-templates').click()
    await expect(page.getByTestId('definitions-panel-templates')).toBeVisible()
    await assertAccessible(page)

    await expect(page.getByTestId('tpl-status-web-app-waf-proxy')).toContainText('Approved')
    await page.getByTestId('tpl-deprecate-btn-web-app-waf-proxy').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-reason-input').fill('Retired starter in favor of segmented-network')
    await page.getByTestId('confirm-accept').click()

    await expect(page.getByTestId('tpl-status-web-app-waf-proxy')).toContainText('Deprecated')
    await expect(page.getByTestId('tpl-deprecation-reason-web-app-waf-proxy')).toContainText(
      'Retired starter in favor of segmented-network',
    )
    await assertAccessible(page)

    expect(external).toEqual([])
  })

  test('revokes live VPN sessions after confirmation and filters/exports tenant-scoped audit logs without foreign entries (Criteria 5, 7, 8)', async ({
    page,
  }) => {
    const external = trackExternalRequests(page)
    const suffix = Date.now().toString(36)

    const outsiderToken = await bearerToken(apiRequest, OUTSIDER_LOGIN, USER_PASS)
    const globexTitle = `Globex Secret Lab ${suffix}`
    const globexScn = await apiRequest.post('/api/v1/scenarios', {
      headers: { Authorization: `Bearer ${outsiderToken}`, 'X-Cyberrange-Tenant': 'globex' },
      data: { title: globexTitle, summary: 'Foreign tenant scenario' },
    })
    expect(globexScn.ok()).toBeTruthy()
    const globexScnId = (await globexScn.json()).id as string

    const opToken = await bearerToken(apiRequest, OPERATOR_LOGIN, USER_PASS)
    const opHeaders = { Authorization: `Bearer ${opToken}`, 'X-Cyberrange-Tenant': 'acme' }
    const createdScn = await apiRequest.post('/api/v1/templates/trainee-sandbox/scenarios', {
      headers: opHeaders,
      data: { title: `VPN Lab ${suffix}`, variables: { cohort_size: 1 } },
    })
    expect(createdScn.ok()).toBeTruthy()
    const vpnScnId = (await createdScn.json()).id as string
    await apiRequest.post(`/api/v1/scenarios/${vpnScnId}/submit`, {
      headers: opHeaders,
      data: { comment: 'submit' },
    })
    await apiRequest.post(`/api/v1/scenarios/${vpnScnId}/approve`, {
      headers: opHeaders,
      data: { comment: 'approve' },
    })

    const launchRes = await apiRequest.post('/api/v1/instances', {
      headers: opHeaders,
      data: {
        scenario_id: vpnScnId,
        title: `VPN Instance ${suffix}`,
        window: {
          start: new Date(Date.now() + 250).toISOString(),
          end: new Date(Date.now() + 3600_000).toISOString(),
        },
      },
    })
    expect(launchRes.status()).toBe(202)
    const launched = (await launchRes.json()).instance as { id: string; reservation_id: string }

    await page.waitForTimeout(450)

    const grantRes = await apiRequest.post(
      `/api/v1/reservations/${launched.reservation_id}/access-grants`,
      {
        headers: opHeaders,
        data: { protocol: 'wireguard', targets: ['jump-1'] },
      },
    )
    expect(grantRes.status()).toBe(201)
    const grantId = (await grantRes.json()).id as string

    await signInViaUi(page, ADMIN_LOGIN, ADMIN_PASS)
    await page.goto(appUrl('/admin/vpn'))
    await expect(page.getByTestId('admin-vpn-view')).toBeVisible()
    await expect(page.getByTestId(`vpn-revoke-btn-${grantId}`)).toBeVisible()
    await assertAccessible(page)

    await page.getByTestId(`vpn-revoke-btn-${grantId}`).click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await assertAccessible(page)
    await page.getByTestId('confirm-reason-input').fill('Session terminated by range administrator')
    await page.getByTestId('confirm-accept').click()

    await expect(page.getByTestId(`vpn-revoke-btn-${grantId}`)).toHaveCount(0)

    await page.goto(appUrl('/admin/audit'))
    await expect(page.getByTestId('admin-audit-view')).toBeVisible()
    await assertAccessible(page)

    await page.getByTestId('audit-filter-action').fill('vpn.session.revoke')
    await page.getByTestId('audit-filter-outcome').selectOption('success')
    await page.getByTestId('audit-apply-filters-btn').click()

    await expect(page.getByTestId('data-table')).toContainText('vpn.session.revoke')
    await expect(page.getByTestId('data-table')).not.toContainText(globexScnId)

    await page.getByTestId('audit-reset-filters-btn').click()
    await expect(page.getByTestId('data-table')).not.toContainText(globexScnId)

    const downloadPromise = page.waitForEvent('download')
    await page.getByTestId('audit-export-jsonl-btn').click()
    const download = await downloadPromise
    expect(download.suggestedFilename()).toBe('audit-acme.jsonl')
    const stream = await download.createReadStream()
    const chunks: Buffer[] = []
    for await (const chunk of stream) {
      chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk))
    }
    const exportedText = Buffer.concat(chunks).toString('utf-8')
    const lines = exportedText.trim().split('\n')
    expect(lines.length).toBeGreaterThan(0)
    const parsedRecords = lines.map(
      (line) => JSON.parse(line) as { event: { tenant: string | null; subject_id: string } },
    )
    expect(parsedRecords.some((r) => r.event.subject_id === globexScnId)).toBe(false)
    expect(parsedRecords.every((r) => r.event.tenant !== 'globex')).toBe(true)

    await assertNoSecretMarkersInPage(page)
    expect(external).toEqual([])
  })
})
