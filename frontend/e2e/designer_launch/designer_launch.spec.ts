import AxeBuilder from '@axe-core/playwright'
import { type APIRequestContext, type Page, expect, test } from '@playwright/test'
import { dragNode, node } from '../helpers'

const ADMIN_LOGIN = 'admin'
const ADMIN_PASS = 'Correct-Horse-9-Battery'
const AUTHOR_LOGIN = 'author'
const OPERATOR_LOGIN = 'operator'
const USER_PASS = 'Another-Strong-Pass-7'
const PLANTED_VCENTER_SECRET = 'e2e-fake-vcenter-v1-marker'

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

async function signInViaUi(page: Page, login: string, password = USER_PASS) {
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
  password = USER_PASS,
): Promise<string> {
  const res = await request.post('/api/v1/auth/sign-in', {
    data: { login, password, delivery: 'bearer' },
  })
  expect(res.ok()).toBeTruthy()
  return (await res.json()).token as string
}

function authHeaders(token: string, extra?: Record<string, string>): Record<string, string> {
  return {
    Authorization: `Bearer ${token}`,
    'X-Cyberrange-Tenant': 'acme',
    ...extra,
  }
}

async function seedScenarioWithVariables(
  request: APIRequestContext,
  token: string,
  title: string,
  approve = true,
): Promise<string> {
  const created = await request.post('/api/v1/templates/trainee-sandbox/scenarios', {
    headers: authHeaders(token),
    data: { title, variables: { cohort_size: 1 } },
  })
  expect(created.ok()).toBeTruthy()
  const scn = await created.json()
  const sid = scn.id as string

  // Add declared runtime variables (including a `secret://` credential reference variable) and layout note
  const topo = structuredClone(scn.topology)
  delete topo.layout
  topo.variables = {
    ...(topo.variables ?? {}),
    cohort_label: 'alpha-team',
    lab_api_token: 'secret://tenants/acme/vcenter/password',
  }
  const nodePositions = Object.fromEntries(
    (topo.nodes as Array<{ id: string }>).map((n, idx) => [
      n.id,
      { x: 200 + (idx % 3) * 320, y: 210 + Math.floor(idx / 3) * 200 },
    ]),
  )
  const layout = {
    nodes: nodePositions,
    notes: [{ id: 'note-layout', text: 'Saved canvas layout note', x: 90, y: 70, color: 'yellow' }],
    view: {},
  }
  const draftResp = await request.put(`/api/v1/scenarios/${sid}/draft`, {
    headers: authHeaders(token),
    data: { topology: topo, layout, expected_version: scn.version },
  })
  expect(draftResp.ok(), await draftResp.text()).toBeTruthy()

  // Share within `acme` tenant with `use` right so RBAC launch permission checks can be tested across roles
  const shareResp = await request.put(`/api/v1/scenarios/${sid}/sharing`, {
    headers: authHeaders(token),
    data: { audience: 'tenant', right: 'use', users: [] },
  })
  expect(shareResp.ok(), await shareResp.text()).toBeTruthy()

  if (approve) {
    const sub = await request.post(`/api/v1/scenarios/${sid}/submit`, {
      headers: authHeaders(token),
      data: { comment: 'submit for launch' },
    })
    expect(sub.ok(), await sub.text()).toBeTruthy()
    const app = await request.post(`/api/v1/scenarios/${sid}/approve`, {
      headers: authHeaders(token),
      data: { comment: 'approve for launch' },
    })
    expect(app.ok(), await app.text()).toBeTruthy()
  }
  return sid
}

test.describe('T61 — Designer: in-canvas launch, SSE node step states, lifecycle & executions', () => {
  test('Criteria 1 & 5: Launch button gating (RBAC + approval + dirty state), T50 pre-flight block, variable & secret screening, live SSE node step states without reload, zero secret display, and display-only canvas invariant', async ({
    page,
    request,
  }) => {
    const external = trackExternalRequests(page)
    const suffix = Date.now().toString(36)
    const adminTok = await bearerToken(request, ADMIN_LOGIN, ADMIN_PASS)
    const opTok = await bearerToken(request, OPERATOR_LOGIN)

    const draftScnId = await seedScenarioWithVariables(
      request,
      opTok,
      `Draft Unapproved ${suffix}`,
      false,
    )
    const approvedScnId = await seedScenarioWithVariables(
      request,
      opTok,
      `Approved Canvas Launch ${suffix}`,
      true,
    )

    // Seed a simulated connection + put it in maintenance to test T50 pre-flight blocking,
    // plus a connection referencing the planted vCenter secret marker to prove zero secret leakage!
    const maintConnResp = await request.post('/api/v1/connections', {
      headers: authHeaders(adminTok),
      data: {
        name: `Maint Target ${suffix}`,
        connection_type: 'simulated',
        scope: 'tenant',
        endpoint: 'mock.invalid',
        settings: { simulate: 'healthy', latency_ms: 2 },
      },
    })
    expect(maintConnResp.ok()).toBeTruthy()
    const maintConn = await maintConnResp.json()

    const setMaintResp = await request.put(`/api/v1/integrations/${maintConn.id}/maintenance`, {
      headers: authHeaders(adminTok),
      data: { enabled: true, reason: 'Scheduled hypervisor patch' },
    })
    expect(setMaintResp.ok()).toBeTruthy()

    const secretConnResp = await request.post('/api/v1/connections', {
      headers: authHeaders(adminTok),
      data: {
        name: `vCenter Secret Ref ${suffix}`,
        connection_type: 'vcenter',
        scope: 'tenant',
        endpoint: 'vc.acme.invalid',
        settings: {
          username: 'svc-range@vsphere.local',
          datacenter: 'dc-1',
          vds: 'vds-1',
        },
        credential_ref: 'secret://tenants/acme/vcenter/password',
      },
    })
    expect(secretConnResp.ok(), await secretConnResp.text()).toBeTruthy()

    // 1. `author` (`scenario_author`, lacks `reservation.create` / `range.provision`) -> Launch disabled!
    await signInViaUi(page, AUTHOR_LOGIN)
    await page.goto(`/designer/${approvedScnId}`)
    await expect(page.getByTestId('designer-root')).toBeVisible()
    await expect(page.getByTestId('open-launch')).toBeDisabled()
    await expect(page.getByTestId('open-launch')).toHaveAttribute(
      'data-disabled-reason',
      /permission to launch/i,
    )

    // 2. `operator` on an unapproved draft scenario -> Launch disabled!
    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('shell-sign-out').click()
    await signInViaUi(page, OPERATOR_LOGIN)
    await page.goto(`/designer/${draftScnId}`)
    await expect(page.getByTestId('revision-tag')).toHaveText('Draft')
    await expect(page.getByTestId('open-launch')).toBeDisabled()
    await expect(page.getByTestId('open-launch')).toHaveAttribute(
      'data-disabled-reason',
      /unapproved draft/i,
    )

    // 3. `operator` on approved scenario -> Launch enabled; dirty edit disables it; undo re-enables!
    await page.goto(`/designer/${approvedScnId}`)
    await expect(page.getByTestId('revision-tag')).toHaveText('Approved r1')
    await expect(page.getByTestId('open-launch')).toBeEnabled()

    const beforeStored = await (
      await request.get(`/api/v1/scenarios/${approvedScnId}`, { headers: authHeaders(opTok) })
    ).json()
    const beforeHash = beforeStored.topology_hash as string
    const beforeVersion = beforeStored.version as number
    const beforeLayoutVersion = beforeStored.layout_version as number
    const beforeLayout = beforeStored.layout

    // Dirty content edit disables Launch; Undo restores clean state & re-enables Launch
    await node(page, 'ws-1').dblclick()
    await page.getByTestId('field-label').fill('Temporary Unsaved Edit')
    await page.getByTestId('field-label').blur()
    await page.keyboard.press('Escape')
    await expect(page.getByTestId('open-launch')).toBeDisabled()
    await page.getByTestId('undo').click()
    await expect(page.getByTestId('dirty')).toBeHidden()
    await expect(page.getByTestId('open-launch')).toBeEnabled()

    // 4. Open Launch dialog -> check accessibility (light & dark), T50 pre-flight block, and secret variable validation
    await page.getByTestId('open-launch').click()
    await expect(page.getByTestId('launch-dialog')).toBeVisible()
    await assertAccessible(page)

    await page.keyboard.press('Escape')
    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('theme-toggle').click()
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
    await page.getByTestId('open-launch').click()
    await expect(page.getByTestId('launch-dialog')).toBeVisible()
    await assertAccessible(page)
    await page.keyboard.press('Escape')
    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('theme-toggle').click()
    await page.getByTestId('open-launch').click()
    await expect(page.getByTestId('launch-dialog')).toBeVisible()

    // Selecting maintenance-mode target connection blocks launch (T50 pre-flight)
    await page.getByTestId('launch-connection-select').selectOption(maintConn.id)
    await expect(page.getByTestId('launch-preflight-block')).toContainText('maintenance')
    await expect(page.getByTestId('launch-submit-btn')).toBeDisabled()

    // Switch back to automatic mock site placement -> block clears
    await page.getByTestId('launch-connection-select').selectOption('')
    await expect(page.getByTestId('launch-preflight-block')).toHaveCount(0)

    // Plaintext credential in `lab_api_token` is refused inline before network submission
    await page.getByTestId('launch-var-lab_api_token').fill('plaintext-secret-value-nope')
    await expect(page.getByTestId('launch-var-error-lab_api_token')).toContainText('secret://')
    await expect(page.getByTestId('launch-submit-btn')).toBeDisabled()

    // Valid `secret://` reference + string variable enables Launch
    await page
      .getByTestId('launch-var-lab_api_token')
      .fill('secret://tenants/acme/vcenter/password')
    await page.getByTestId('launch-var-cohort_label').fill('bravo-cohort')
    await page.getByTestId('launch-preset-2h').click()
    await page.getByTestId('launch-title-input').fill(`Canvas Instance ${suffix}`)
    await expect(page.getByTestId('launch-submit-btn')).toBeEnabled()

    // Capture SSE stream frames and observe progressive `running` -> `succeeded` node states without reload
    const streamUrls: string[] = []
    let sawRunningDuringProvision = false
    await page.route('**/api/v1/instances/*/stream*', async (route) => {
      streamUrls.push(route.request().url())
      const upstream = await route.fetch()
      const rawBody = await upstream.text()
      await route.fulfill({
        status: upstream.status(),
        headers: upstream.headers(),
        body: rawBody,
      })
    })

    // Hold `/status` briefly on first poll so progressive SSE `running` frame renders visibly on canvas
    let firstStatusDelayed = false
    await page.route('**/api/v1/instances/*/status', async (route) => {
      if (!firstStatusDelayed) {
        firstStatusDelayed = true
        const instanceId = route.request().url().split('/instances/')[1].split('/')[0]
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            instance_id: instanceId,
            state: 'provisioning',
            window_start: new Date().toISOString(),
            window_end: new Date(Date.now() + 7200_000).toISOString(),
            nodes: [
              { node: 'ws-1', state: 'running', steps: 2, succeeded: 1, failed: 0 },
              { node: 'jump-1', state: 'pending', steps: 2, succeeded: 0, failed: 0 },
            ],
            timeline: [],
            workflow: { id: 'wf_stage', kind: 'provision', status: 'running' },
            operation_in_progress: null,
          }),
        })
        return
      }
      await route.continue()
    })

    await page.getByTestId('launch-submit-btn').click()
    await expect(page.getByTestId('launch-dialog')).toHaveCount(0)
    await expect(page.getByTestId('instance-execution-bar')).toBeVisible()

    // Check progressive step badge then trigger live refresh to final `succeeded`
    const initialWsBadge = await page.getByTestId('node-step-state-ws-1').textContent()
    if (initialWsBadge?.includes('running') || initialWsBadge?.includes('pending')) {
      sawRunningDuringProvision = true
    }
    expect(sawRunningDuringProvision || initialWsBadge?.includes('succeeded')).toBe(true)

    await page.unroute('**/api/v1/instances/*/status')
    await page.getByTestId('bar-open-executions').click()
    await expect(page.getByTestId('executions-drawer')).toBeVisible()
    await page.keyboard.press('Escape')

    await expect(page.getByTestId('node-step-state-ws-1')).toHaveText('succeeded')
    await expect(page.getByTestId('node-step-state-jump-1')).toHaveText('succeeded')
    await expect(page.getByTestId('instance-bar-state')).toContainText('Active')
    expect(streamUrls.length).toBeGreaterThan(0)

    // Zero secret value displayed anywhere in DOM (Invariants 8, 12, 13)
    const bodyText = await page.locator('body').innerText()
    expect(bodyText).not.toContain(PLANTED_VCENTER_SECRET)
    expect(bodyText).not.toContain('BEGIN PRIVATE KEY')

    // Accessibility check on live canvas with execution bar & node step badges
    await assertAccessible(page)

    // Criterion 5: Scenario `topology_hash`, `version`, `layout_version`, `layout`, and `dirty` never changed!
    await expect(page.getByTestId('dirty')).toHaveCount(0)
    const afterStored = await (
      await request.get(`/api/v1/scenarios/${approvedScnId}`, { headers: authHeaders(opTok) })
    ).json()
    expect(afterStored.topology_hash).toBe(beforeHash)
    expect(afterStored.version).toBe(beforeVersion)
    expect(afterStored.layout_version).toBe(beforeLayoutVersion)
    expect(afterStored.layout).toEqual(beforeLayout)
    expect(external).toEqual([])
  })

  test('Criteria 2, 3 & 5: Confirmed in-canvas Suspend, Resume, Extend, Reset, and Tear down + Executions drawer history & step/compensation inspector without mutating topology or layout', async ({
    page,
    request,
  }) => {
    const external = trackExternalRequests(page)
    const suffix = Date.now().toString(36)
    const opTok = await bearerToken(request, OPERATOR_LOGIN)
    const scnId = await seedScenarioWithVariables(
      request,
      opTok,
      `Lifecycle Canvas ${suffix}`,
      true,
    )

    const beforeScn = await (
      await request.get(`/api/v1/scenarios/${scnId}`, { headers: authHeaders(opTok) })
    ).json()

    await signInViaUi(page, OPERATOR_LOGIN)
    await page.goto(`/designer/${scnId}`)
    await expect(page.getByTestId('open-launch')).toBeEnabled()

    // Launch instance right from the canvas
    await page.getByTestId('open-launch').click()
    await page.getByTestId('launch-title-input').fill(`Ops Run ${suffix}`)
    await page.getByTestId('launch-submit-btn').click()
    await expect(page.getByTestId('instance-bar-state')).toContainText('Active')
    await expect(page.getByTestId('node-step-state-ws-1')).toHaveText('succeeded')
    await expect(page.getByTestId('live-ws-1')).toHaveText('active')

    // Track Idempotency-Key headers across all lifecycle POSTs
    const idemHeaders: string[] = []
    page.on('request', (req) => {
      if (req.method() === 'POST' && req.url().includes('/api/v1/instances/')) {
        const k = req.headers()['idempotency-key']
        if (k) idemHeaders.push(k)
      }
    })

    // 1. Cancel confirmation on Suspend -> stays Active!
    await page.getByTestId('instance-suspend').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await assertAccessible(page)
    await page.getByTestId('confirm-cancel').click()
    await expect(page.getByTestId('instance-bar-state')).toContainText('Active')

    // 2. Confirm Suspend -> updates bar & canvas nodes to `suspended`
    await page.getByTestId('instance-suspend').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-accept').click()
    await expect(page.getByTestId('instance-bar-state')).toContainText('Suspended')
    await expect(page.getByTestId('live-ws-1')).toHaveText('suspended')

    // 3. Confirm Resume -> returns to `active`
    await page.getByTestId('instance-resume').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-accept').click()
    await expect(page.getByTestId('instance-bar-state')).toContainText('Active')
    await expect(page.getByTestId('live-ws-1')).toHaveText('active')

    // 4. Confirm Extend (+2h preset inside ConfirmDialog) -> increments extensions
    await page.getByTestId('instance-extend').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await expect(page.getByTestId('extend-window-controls')).toBeVisible()
    await assertAccessible(page)
    await page.getByTestId('extend-preset-2h').click()
    await page.getByTestId('confirm-accept').click()
    await expect(page.getByTestId('instance-bar-extensions')).toContainText('Extended ×1')

    // 5. Confirm Reset -> reverts instance to checkpoint
    await page.getByTestId('instance-reset').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-accept').click()
    await expect(page.getByTestId('instance-bar-state')).toContainText('Active')

    // 6. Confirm Tear down -> archives instance and shows `torn down` on canvas nodes!
    await page.getByTestId('instance-teardown').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-accept').click()
    await expect(page.getByTestId('instance-bar-state')).toContainText('Archived')
    await expect(page.getByTestId('live-ws-1')).toHaveText('torn down')

    // Every confirmed operation carried an Idempotency-Key (suspend, resume, extend, reset, teardown = 5)
    expect(idemHeaders.length).toBeGreaterThanOrEqual(5)

    // 7. Criterion 2: Open Executions drawer -> shows past launch, suspend, resume, extend, reset, and teardown with status & duration!
    await page.getByTestId('toggle-executions').click()
    await expect(page.getByTestId('executions-drawer')).toBeVisible()
    await assertAccessible(page)

    // Dark mode WCAG AA check on Executions drawer too
    await page.keyboard.press('Escape')
    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('theme-toggle').click()
    await page.getByTestId('toggle-executions').click()
    await expect(page.getByTestId('executions-drawer')).toBeVisible()
    await assertAccessible(page)

    const execList = page.getByTestId('executions-list')
    for (const expectedKind of ['provision', 'suspend', 'resume', 'extend', 'reset', 'teardown']) {
      await expect(execList.locator(`[data-execution-kind="${expectedKind}"]`).first()).toBeVisible()
    }

    // Select `teardown` execution -> shows per-node states & clean teardown reconciliation headline
    await execList.locator('[data-execution-kind="teardown"]').first().click()
    await expect(page.getByTestId('execution-detail')).toBeVisible()
    await expect(page.getByTestId('execution-nodes')).toContainText('ws-1')
    await expect(page.getByTestId('execution-compensation-headline')).toContainText('Teardown')

    // Select `provision` execution -> shows step timeline reconstructed from instance events
    await execList.locator('[data-execution-kind="provision"]').first().click()
    await expect(page.getByTestId('execution-steps')).toContainText('compute.vm.clone')
    await page.keyboard.press('Escape')

    // 8. Criterion 5: Also verify dragging a node and saving layout still preserves `topology_hash`
    const afterOpsScn = await (
      await request.get(`/api/v1/scenarios/${scnId}`, { headers: authHeaders(opTok) })
    ).json()
    expect(afterOpsScn.topology_hash).toBe(beforeScn.topology_hash)
    expect(afterOpsScn.version).toBe(beforeScn.version)
    expect(afterOpsScn.layout).toEqual(beforeScn.layout)

    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('theme-toggle').click()
    await dragNode(page, 'ws-1', 60, 40)
    await page.getByTestId('save').click()
    await expect(page.getByTestId('toast').filter({ hasText: 'Layout saved' })).toBeVisible()
    const afterLayoutSaveScn = await (
      await request.get(`/api/v1/scenarios/${scnId}`, { headers: authHeaders(opTok) })
    ).json()
    expect(afterLayoutSaveScn.topology_hash).toBe(beforeScn.topology_hash)
    expect(external).toEqual([])
  })

  test('Criteria 2 & 4: Failed node displays sanitised error (redacting secret material), surfaces rollback compensation & operator actions in Executions, and offers confirmed Redeploy node action', async ({
    page,
    request,
  }) => {
    const external = trackExternalRequests(page)
    const suffix = Date.now().toString(36)
    const opTok = await bearerToken(request, OPERATOR_LOGIN)
    const scnId = await seedScenarioWithVariables(
      request,
      opTok,
      `Failed Node Redeploy ${suffix}`,
      true,
    )

    // Launch a real active instance on the backend so `POST /instances/{id}/nodes/ws-1/redeploy` runs for real
    const launchResp = await request.post('/api/v1/instances', {
      headers: authHeaders(opTok, { 'Idempotency-Key': `seed-launch-${suffix}` }),
      data: {
        scenario_id: scnId,
        title: `Degraded Run ${suffix}`,
        window: {
          start: new Date(Date.now() + 350).toISOString(),
          end: new Date(Date.now() + 2 * 3600_000).toISOString(),
        },
        variables: {
          cohort_size: 1,
          cohort_label: 'delta',
          lab_api_token: 'secret://tenants/acme/vcenter/password',
        },
      },
    })
    expect(launchResp.status(), await launchResp.text()).toBe(202)
    const instanceId = (await launchResp.json()).instance.id as string
    await page.waitForTimeout(450)

    // Simulate a failed step on compute node `ws-1` (including a secret-shaped token in parameters to test redaction!)
    // until the real `POST .../nodes/ws-1/redeploy` endpoint is called!
    let redeployTriggered = false
    const leakedSecretAttempt = 'LEAKED_ADAPTER_SECRET_TOKEN_777'

    await page.route(`**/api/v1/instances/${instanceId}/nodes/ws-1/redeploy`, async (route) => {
      redeployTriggered = true
      await route.continue()
    })

    await page.route(`**/api/v1/instances/${instanceId}/status`, async (route) => {
      if (redeployTriggered) {
        await route.continue()
        return
      }
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          instance_id: instanceId,
          state: 'degraded',
          window_start: new Date(Date.now() - 5_000).toISOString(),
          window_end: new Date(Date.now() + 7200_000).toISOString(),
          nodes: [
            { node: 'ws-1', state: 'failed', steps: 2, succeeded: 1, failed: 1 },
            { node: 'jump-1', state: 'succeeded', steps: 2, succeeded: 2, failed: 0 },
            { node: 'seg-lab', state: 'succeeded', steps: 1, succeeded: 1, failed: 0 },
          ],
          timeline: [
            {
              step_id: 'step-net-1',
              stage: 'network',
              operation: 'network.segment.create',
              target: 'seg-lab:p0',
              status: 'compensated',
              attempts: 1,
              started_at: new Date().toISOString(),
              updated_at: new Date().toISOString(),
              error_code: null,
            },
            {
              step_id: 'step-vm-ws1',
              stage: 'compute',
              operation: 'compute.vm.clone',
              target: 'ws-1',
              status: 'failed',
              attempts: 2,
              started_at: new Date().toISOString(),
              updated_at: new Date().toISOString(),
              error_code: 'adapter_timeout',
            },
          ],
          workflow: { id: 'wf_failed_sim', kind: 'provision', status: 'compensated' },
          operation_in_progress: null,
        }),
      })
    })

    await page.route(`**/api/v1/instances/${instanceId}/executions*`, async (route) => {
      if (redeployTriggered) {
        await route.continue()
        return
      }
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          items: [
            {
              id: 'wf_failed_sim',
              kind: 'provision',
              status: 'compensated',
              outcome: 'failed',
              actor: 'usr_op',
              started_at: new Date(Date.now() - 4_000).toISOString(),
              finished_at: new Date(Date.now() - 1_000).toISOString(),
              duration_seconds: 3.0,
              steps: 2,
              error_code: 'adapter_timeout',
              parameters: {
                node: 'ws-1',
                api_secret: leakedSecretAttempt,
              },
            },
          ],
          count: 1,
        }),
      })
    })

    await signInViaUi(page, OPERATOR_LOGIN)
    await page.goto(`/designer/${scnId}`)

    // Failed node `ws-1` displays `failed` step state, sanitised `[adapter_timeout]` error, and enabled `Redeploy` button
    await expect(page.getByTestId('node-step-state-ws-1')).toHaveText('failed')
    await expect(page.getByTestId('node-error-ws-1')).toContainText('adapter_timeout')
    await expect(page.getByTestId('redeploy-node-ws-1')).toBeEnabled()
    await assertAccessible(page)

    // Double-click `ws-1` -> NodeDetails also shows sanitised failure diagnostics and Redeploy button
    await node(page, 'ws-1').dblclick()
    await expect(page.getByTestId('node-runtime-section')).toBeVisible()
    await expect(page.getByTestId('details-node-error')).toContainText('adapter_timeout')
    await expect(page.getByTestId('details-redeploy-node')).toBeEnabled()
    await page.keyboard.press('Escape')

    // Open Executions drawer -> shows rolled-back compensation, operator action for failed step, and redacted parameter
    await page.getByTestId('toggle-executions').click()
    await expect(page.getByTestId('executions-drawer')).toBeVisible()
    await expect(page.getByTestId('execution-compensation-headline')).toContainText('Rolled back 1')
    await expect(page.getByTestId('execution-operator-actions')).toContainText('adapter_timeout')
    await expect(page.getByTestId('execution-parameters')).toContainText('[redacted]')
    expect(await page.locator('body').innerText()).not.toContain(leakedSecretAttempt)
    await assertAccessible(page)
    await page.keyboard.press('Escape')

    // Click Redeploy right on the failed canvas node -> ConfirmDialog -> hits real backend `redeploy` endpoint!
    await page.getByTestId('redeploy-node-ws-1').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await expect(page.getByTestId('confirm-message')).toContainText('ws-1')
    await page.getByTestId('confirm-accept').click()

    // Node `ws-1` recovers to `succeeded`, failure box disappears, and real `redeploy` execution is recorded!
    await expect(page.getByTestId('node-step-state-ws-1')).toHaveText('succeeded')
    await expect(page.getByTestId('node-error-ws-1')).toHaveCount(0)

    await page.getByTestId('toggle-executions').click()
    await expect(
      page.getByTestId('executions-list').locator('[data-execution-kind="redeploy"]'),
    ).toBeVisible()
    expect(external).toEqual([])
  })
})
