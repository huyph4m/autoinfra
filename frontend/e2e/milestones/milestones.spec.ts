import AxeBuilder from '@axe-core/playwright'
import { type APIRequestContext, type Page, expect, test } from '@playwright/test'
import { connectPorts, dragFromCreatorToCanvas, node } from '../helpers'

const ADMIN_LOGIN = 'admin'
const ADMIN_PASS = 'Correct-Horse-9-Battery'
const AUTHOR_LOGIN = 'author'
const OPERATOR_LOGIN = 'operator'
const USER_PASS = 'Another-Strong-Pass-7'

const PLANTED_V1_MARKER = 'e2e-fake-vcenter-v1-marker'
const PLANTED_V2_MARKER = 'e2e-fake-vcenter-v2-marker'

/** Deterministic 977-byte 64x64 1.2s VP8 WebM video with Cues seek index (zero external tool dependency). */
const VALID_WEBM_BASE64 =
  'GkXfo59ChoEBQveBAULygQRC84EIQoKEd2VibUKHgQJChYECGFOAZwH/////////EU2bdKtNu4tTq4QVSalmU6yBoU27i1OrhBZUrmtTrIHLTbuMU6uEElTDZ1OsggEY7AEAAAAAAABoAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAVSalmpSrXsYMPQkBNgIxMYXZmNjMuMS4xMDJXQYxMYXZmNjMuMS4xMDIWVK5ryK4BAAAAAAAAP9eBAXPFiAa9mJyafUranIEAIrWcg3VuZIiBAIaFVl9WUDiDgQEj44OEBfXhAOCQsIFAuoFAmoECVbCEVbmBARJUw2fWc3OfY8CAZ8iZRaOHRU5DT0RFUkSHjExhdmY2My4xLjEwMnNzsWPAi2PFiAa9mJyafUraZ8igRaOHRU5DT0RFUkSHk0xhdmM2My4xLjEwMiBsaWJ2cHgfQ7Z1QgfngQCjwIEAAIBQAwCdASpAAEAAAEcIhYWIhYSIAgICdaoCBsZG/VBakJgCmAD+/43k//20D/9tA//bQP/toH+N5vNasQCjloEAZADRAQABEBAAGAAYWC/0AAiOgACjwIEAyIBQAwCdASpAAEAAAEcIhYWIhYSIAgICdaoCBsZG/VBakJgCmAD+/43k//20D/9tA//bQP/toH+N5vNasQCjloEBLADRAQABEBAAGAAYWC/0AAiOgACjwIEBkIBQAwCdASpAAEAAAEcIhYWIhYSIAgICdaoCBsZG/VBakJgCmAD+/43k//20D/9tA//bQP/toH+N5vNasQCjloEB9ADRAQABEBAAGAAYWC/0AAiOgACjwIECWIBQAwCdASpAAEAAAEcIhYWIhYSIAgICdaoCBsZG/VBakJgCmAD+/43k//20D/9tA//bQP/toH+N5vNasQCjloECvADRAQABEBAAGAAYWC/0AAiOgACjwIEDIIBQAwCdASpAAEAAAEcIhYWIhYSIAgICdaoCBsZG/VBakJgCmAD+/43k//20D/9tA//bQP/toH+N5vNasQCjloEDhADRAQABEBAAGAAYWC/0AAiOgACjwIED6IBQAwCdASpAAEAAAEcIhYWIhYSIAgICdaoCBsZG/VBakJgCmAD+/43k//20D/9tA//bQP/toH+N5vNasQAfQ7Z1nOeCBEyjloEAAADRAQABEBAAGAAYWC/0AAiOgAA='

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

async function assertNoSecretMarkers(page: Page) {
  const html = await page.content()
  expect(html).not.toContain(PLANTED_V1_MARKER)
  expect(html).not.toContain(PLANTED_V2_MARKER)
}

async function signInViaUi(page: Page, login: string, password = USER_PASS) {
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
  password = USER_PASS,
): Promise<string> {
  const res = await request.post('/api/v1/auth/sign-in', {
    data: { login, password, delivery: 'bearer' },
  })
  expect(res.ok()).toBeTruthy()
  return (await res.json()).token as string
}

test.describe('T66 — Milestones M2 and M4 end-to-end demonstration walkthrough', () => {
  test('walks M2 (sign-in, drag nodes, connect, save, approve, launch, watch node states, suspend, resume, tear down) and M4 (publish with script & video, share, launch as another user, manage users/roles/connections, verify live dashboard, sign-out)', async ({
    page,
    request,
  }) => {
    const external = trackExternalRequests(page)
    const suffix = Date.now().toString(36)
    const scenarioTitle = `M2 Skeleton Scenario ${suffix}`
    const publishedTitle = `M4 Published Blueprint ${suffix}`
    let m4LaunchedInstanceId = ''
    const opToken = await bearerToken(request, OPERATOR_LOGIN)

    try {
      // =========================================================================
      // PART 1 — M2 Walking Skeleton: Sign in -> Drag & Connect -> Save -> Submit
      // =========================================================================
      await signInViaUi(page, AUTHOR_LOGIN, USER_PASS)
      await page.getByTestId('nav-item-designer').click()
      await expect(page).toHaveURL(/\/designer\/?$/)
      await expect(page.getByTestId('designer-root')).toBeVisible()

      await page.getByTestId('add-node').click()
      await expect(page.getByTestId('node-creator')).toBeVisible()
      await dragFromCreatorToCanvas(page, 'switch', { x: 280, y: 260 })
      await dragFromCreatorToCanvas(page, 'vm', { x: 650, y: 260 })
      await page.keyboard.press('Escape')

      await expect(node(page, 'switch')).toBeVisible()
      await expect(node(page, 'vm')).toBeVisible()

      await connectPorts(page, ['vm', 'eth0'], ['switch', 'eth0'])
      await expect(page.locator('.vue-flow__edge')).toHaveCount(1)

      await page.getByTestId('topology-name').fill(scenarioTitle)
      await page.getByTestId('topology-name').blur()
      await page.getByTestId('save').click()
      await expect(page.getByTestId('toast').filter({ hasText: 'Draft saved' })).toBeVisible()
      await expect(page).toHaveURL(/\/designer\/scn_/)

      const scnId = (await page.getByTestId('revision-tag').getAttribute('data-scenario-id'))!
      expect(scnId).toMatch(/^scn_/)

      // Share scenario within tenant (`view` right) so `operator` can approve & launch it
      const authorToken = await bearerToken(request, AUTHOR_LOGIN)
      const shareScnResp = await request.put(`/api/v1/scenarios/${scnId}/sharing`, {
        headers: { Authorization: `Bearer ${authorToken}`, 'X-Cyberrange-Tenant': 'acme' },
        data: { audience: 'tenant', right: 'use', users: [] },
      })
      expect(shareScnResp.ok(), await shareScnResp.text()).toBeTruthy()

      await page.getByTestId('submit').click()
      await expect(page.getByTestId('revision-tag')).toHaveText('In review')
      await signOutViaUi(page)

      // Operator approves, launches from canvas, watches node states, suspends, resumes, tears down
      await signInViaUi(page, OPERATOR_LOGIN, USER_PASS)
      await page.goto(`/designer/${scnId}`)
      await expect(page.getByTestId('revision-tag')).toHaveText('In review')

      await page.getByTestId('open-revisions').click()
      await expect(page.getByTestId('revisions-dialog')).toBeVisible()
      await page.getByTestId('approve').click()
      await expect(page.getByTestId('revision-tag')).toHaveText('Approved r1')
      await page.keyboard.press('Escape')

      await page.getByTestId('open-launch').click()
      await expect(page.getByTestId('launch-dialog')).toBeVisible()
      await page.getByTestId('launch-title-input').fill(`M2 Live Run ${suffix}`)
      await page.getByTestId('launch-submit-btn').click()

      await expect(page.getByTestId('instance-execution-bar')).toBeVisible()
      await expect(page.getByTestId('instance-bar-state')).toContainText('Active')
      await expect(page.getByTestId('node-step-state-vm')).toHaveText('succeeded')
      await expect(page.getByTestId('node-step-state-switch')).toHaveText('succeeded')
      await expect(page.getByTestId('live-vm')).toHaveText('active')

      await page.getByTestId('instance-suspend').click()
      await expect(page.getByTestId('confirm-dialog')).toBeVisible()
      await page.getByTestId('confirm-accept').click()
      await expect(page.getByTestId('instance-bar-state')).toContainText('Suspended')
      await expect(page.getByTestId('live-vm')).toHaveText('suspended')

      await page.getByTestId('instance-resume').click()
      await expect(page.getByTestId('confirm-dialog')).toBeVisible()
      await page.getByTestId('confirm-accept').click()
      await expect(page.getByTestId('instance-bar-state')).toContainText('Active')
      await expect(page.getByTestId('live-vm')).toHaveText('active')

      await page.getByTestId('instance-teardown').click()
      await expect(page.getByTestId('confirm-dialog')).toBeVisible()
      await page.getByTestId('confirm-accept').click()
      await expect(page.getByTestId('instance-bar-state')).toContainText('Archived')
      await expect(page.getByTestId('live-vm')).toHaveText('torn down')

      await signOutViaUi(page)

      // =========================================================================
      // PART 2 — M4 Knowledge Center: Publish with script & video -> Share -> Launch as another user
      // =========================================================================
      await signInViaUi(page, AUTHOR_LOGIN, USER_PASS)
      await page.getByTestId('nav-item-knowledge').click()
      await expect(page).toHaveURL(/\/knowledge$/)
      await expect(page.getByTestId('knowledge-library-view')).toBeVisible()

      await page.getByTestId('split-primary').click()
      await expect(page.getByTestId('publish-scenario-modal')).toBeVisible()
      await page.getByTestId('publish-scenario-search').fill(scenarioTitle)
      await page.getByTestId(`publish-scenario-radio-${scnId}`).check()
      await page.getByTestId('wizard-next').click()

      await page.getByTestId('publish-title-input').fill(publishedTitle)
      await page
        .getByTestId('publish-summary-input')
        .fill('End-to-end M2 & M4 milestone verification entry.')
      await page.getByTestId('publish-category-select').selectOption('detection')
      await page.getByTestId('publish-difficulty-select').selectOption('intermediate')
      const tagsField = page.getByTestId('publish-tags-field').getByTestId('tag-input-field')
      await tagsField.fill('milestone')
      await tagsField.press('Enter')
      await page.getByTestId('wizard-next').click()

      await page.getByTestId('publish-audience-select').selectOption('private')
      await page
        .getByTestId('publish-script-input')
        .fill('# Milestone Walkthrough\n\n1. Open console\n2. Inspect switch segment\n')
      await page.getByTestId('wizard-next').click()

      await expect(page).toHaveURL(/\/knowledge\/lib_[A-Za-z0-9]+$/)
      await expect(page.getByTestId('entry-status-badge')).toContainText('Published')
      const entryId = page.url().split('/').pop()!

      // Upload WebM demo video
      await page.getByTestId('tab-video').click()
      await page.getByTestId('video-file-input').setInputFiles({
        name: 'milestone-demo.webm',
        mimeType: 'video/webm',
        buffer: Buffer.from(VALID_WEBM_BASE64, 'base64'),
      })
      await page.getByTestId('video-upload-submit-btn').click()
      await expect(page.getByTestId('knowledge-video-player')).toBeVisible()

      // Share entry with tenant (`use` right)
      await page.getByTestId('entry-share-btn').click()
      await expect(page.getByTestId('share-entry-modal')).toBeVisible()
      await page.getByTestId('share-audience-select').selectOption('tenant')
      await page.getByTestId('share-right-select').selectOption('use')
      await page.getByTestId('share-save-btn').click()
      await expect(page.getByTestId('share-entry-modal')).toHaveCount(0)
      await signOutViaUi(page)

      // Second user (`operator`) finds shared entry, launches an instance, and uses it as a copy
      await signInViaUi(page, OPERATOR_LOGIN, USER_PASS)
      await page.getByTestId('nav-item-knowledge').click()
      await page.getByTestId('kc-search-input').fill(publishedTitle)
      await expect(page.getByTestId(`kc-card-${entryId}`)).toBeVisible()
      await page.getByTestId(`kc-card-${entryId}`).getByRole('link', { name: publishedTitle }).click()
      await expect(page).toHaveURL(new RegExp(`/knowledge/${entryId}$`))

      await page.getByTestId('entry-launch-btn').click()
      await expect(page.getByTestId('launch-entry-modal')).toBeVisible()
      await page.getByTestId('launch-title-input').fill(`M4 Shared Instance ${suffix}`)
      await page.getByTestId('launch-submit-btn').click()
      await expect(page.getByTestId('launched-instance-banner')).toBeVisible()
      const bannerText = (await page.getByTestId('launched-instance-banner').textContent()) ?? ''
      const insMatch = /ins_[A-Za-z0-9]+/.exec(bannerText)
      expect(insMatch).toBeTruthy()
      m4LaunchedInstanceId = insMatch![0]

      await page.getByTestId('entry-use-btn').click()
      await expect(page).toHaveURL(/\/designer\/scn_[A-Za-z0-9]+$/)
      await expect(page.getByTestId('canvas')).toBeVisible()
      await signOutViaUi(page)

      // =========================================================================
      // PART 3 — M4 Administration & Live Dashboard -> Sign out
      // =========================================================================
      await signInViaUi(page, ADMIN_LOGIN, ADMIN_PASS)

      // Manage Users: invite a new user
      const invitedLogin = `m4user_${suffix}`
      await page.goto('/admin/users')
      await expect(page.getByTestId('admin-users-view')).toBeVisible()
      await page.getByTestId('users-invite-open-btn').click()
      await page.getByTestId('invite-login-input').fill(invitedLogin)
      await page.getByTestId('invite-display-name-input').fill('M4 Milestone User')
      await page.getByTestId('invite-tenants-input').fill('acme')
      await page.getByTestId('invite-submit-btn').click()
      await expect(page.getByTestId('issued-token-dialog')).toBeVisible()
      await page.getByTestId('issued-token-done-btn').click()

      // Manage Roles: create custom role and assign it to the invited user
      const customRoleId = `m4_observer_${suffix}`
      await page.goto('/admin/roles')
      await expect(page.getByTestId('admin-roles-view')).toBeVisible()
      await page.getByTestId('roles-open-create-btn').click()
      await page.getByTestId('role-editor-id-input').fill(customRoleId)
      await page.getByTestId('role-editor-desc-input').fill('M4 milestone observer role')
      await page.getByTestId('role-perm-checkbox-topology.view').check()
      await page.getByTestId('role-perm-checkbox-dashboard.view').check()
      await page.getByTestId('role-editor-submit-btn').click()
      await expect(page.getByTestId(`role-row-id-${customRoleId}`)).toBeVisible()

      await page.getByTestId('roles-open-assign-btn').click()
      const userOptionValue = await page
        .getByTestId('assign-user-select')
        .locator('option', { hasText: invitedLogin })
        .getAttribute('value')
      await page.getByTestId('assign-user-select').selectOption(userOptionValue!)
      await page.getByTestId('assign-role-select').selectOption(customRoleId)
      await page.getByTestId('assign-submit-btn').click()
      await expect(page.getByTestId('assign-role-dialog')).toHaveCount(0)

      // Manage Connections: create credentialed vCenter ref + simulated connection & probe health
      const vcConnName = `M4 vCenter Ref ${suffix}`
      const simConnName = `M4 Sim Fabric ${suffix}`
      await page.goto('/admin/connections')
      await expect(page.getByTestId('admin-connections-view')).toBeVisible()
      await page.getByTestId('connections-create-open-btn').click()
      await page.getByTestId('connection-name-input').fill(vcConnName)
      await page.getByTestId('connection-type-select').selectOption('vcenter')
      await page.getByTestId('connection-endpoint-input').fill('vc-m4.acme.internal:443')
      await page.getByTestId('schema-field-username').fill('svc-m4@vsphere.local')
      await page.getByTestId('connection-credref-input').fill('secret://tenants/acme/vcenter')
      await page.getByTestId('connection-save-btn').click()
      await expect(page.locator('tr', { hasText: vcConnName })).toBeVisible()
      await assertNoSecretMarkers(page)

      await page.getByTestId('connections-create-open-btn').click()
      await page.getByTestId('connection-name-input').fill(simConnName)
      await page.getByTestId('connection-type-select').selectOption('simulated')
      await page.getByTestId('connection-endpoint-input').fill('sim-m4.acme.internal')
      await page.getByTestId('connection-save-btn').click()
      const simRow = page.locator('tr', { hasText: simConnName })
      await expect(simRow).toBeVisible()
      await simRow.locator('[data-testid^="connection-test-btn-"]').click()
      await expect(page.getByTestId('connection-test-result-card')).toBeVisible()

      // Live Operations Dashboard: verify scenarios, running instances, VPN tile, and active users
      await page.getByTestId('nav-item-dashboard').click()
      await expect(page).toHaveURL(/\/dashboard\/?$/)
      await expect(page.getByTestId('dashboard-view')).toBeVisible()

      const adminToken = await bearerToken(request, ADMIN_LOGIN, ADMIN_PASS)
      const dashApi = await (
        await request.get('/api/v1/dashboard', {
          headers: { Authorization: `Bearer ${adminToken}` },
        })
      ).json()
      expect(dashApi.scenarios.total).toBeGreaterThanOrEqual(2)
      expect(dashApi.instances.running).toBeGreaterThanOrEqual(1)
      expect(dashApi.active_users.total).toBeGreaterThanOrEqual(3)

      await expect(page.getByTestId('kpi-scenarios-total')).toContainText(
        String(dashApi.scenarios.total),
      )
      await expect(page.getByTestId('kpi-instances-running')).toContainText(
        String(dashApi.instances.running),
      )
      await expect(page.getByTestId('kpi-vpn')).toBeVisible()
      await expect(page.getByTestId('kpi-users-total')).toContainText(
        String(dashApi.active_users.total),
      )
      await assertNoSecretMarkers(page)
      await assertAccessible(page)

      await signOutViaUi(page)
      expect(external).toEqual([])
    } finally {
      if (m4LaunchedInstanceId) {
        await request.post(`/api/v1/instances/${m4LaunchedInstanceId}/teardown`, {
          headers: { Authorization: `Bearer ${opToken}`, 'X-Cyberrange-Tenant': 'acme' },
          data: {},
        })
      }
    }
  })
})
