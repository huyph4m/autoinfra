import AxeBuilder from '@axe-core/playwright'
import { type APIRequestContext, type Page, expect, test } from '@playwright/test'

const ADMIN_LOGIN = 'admin'
const ADMIN_PASS = 'Correct-Horse-9-Battery'
const OPERATOR_LOGIN = 'operator'
const EVALUATOR_LOGIN = 'evaluator'
const APPROVER_LOGIN = 'approver'
const VENDOR_LOGIN = 'vendor'
const AUTHOR_LOGIN = 'author'
const RESTRICTED_LOGIN = 'restricted'
const OUTSIDER_LOGIN = 'outsider'
const USER_PASS = 'Another-Strong-Pass-7'

const SECRET_MARKERS = ['Correct-Horse-9-Battery', 'e2e-fake-vcenter-v1-marker', 'e2e-fake-vcenter-v2-marker']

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

async function assertNoSecretLeak(page: Page) {
  const html = await page.content()
  for (const marker of SECRET_MARKERS) {
    expect(html).not.toContain(marker)
  }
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

async function bearerSession(
  request: APIRequestContext,
  login: string,
  password = USER_PASS,
  tenant = 'acme',
): Promise<{ token: string; userId: string; headers: Record<string, string> }> {
  const res = await request.post('/api/v1/auth/sign-in', {
    data: { login, password, delivery: 'bearer' },
  })
  expect(res.ok()).toBeTruthy()
  const body = await res.json()
  const token = body.token as string
  const userId = body.user.id as string
  return {
    token,
    userId,
    headers: {
      Authorization: `Bearer ${token}`,
      'X-Cyberrange-Tenant': tenant,
    },
  }
}

/**
 * Create an approved inline-dut scenario revision via API, optionally isolating the DUT's
 * management port onto its own OOB switch (`oob-dut`) so POC vendor JIT management access
 * also satisfies the separate-management-boundary rule end-to-end.
 */
async function seedApprovedInlineRevision(
  request: APIRequestContext,
  headers: Record<string, string>,
  title: string,
  separateDutManagement = false,
): Promise<string> {
  const createSc = await request.post('/api/v1/scenarios', {
    headers,
    data: {
      template_id: 'inline-dut',
      title,
      sharing: { audience: 'tenant', right: 'use', users: [] },
    },
  })
  expect(createSc.ok()).toBeTruthy()
  let sc = await createSc.json()

  if (separateDutManagement) {
    const topo = structuredClone(sc.topology)
    const oobSwitch = structuredClone(
      topo.nodes.find((n: { id: string }) => n.id === 'oob'),
    )
    oobSwitch.id = 'oob-dut'
    oobSwitch.label = 'DUT Dedicated Management Switch'
    oobSwitch.ports = [{ ...oobSwitch.ports[0], id: 'm1' }]
    topo.nodes.push(oobSwitch)
    for (const link of topo.links) {
      if (link.id === 'm-dut') {
        link.endpoints = [
          { node: 'dut', port: 'mgmt' },
          { node: 'oob-dut', port: 'm1' },
        ]
      }
    }
    const saved = await request.put(`/api/v1/scenarios/${sc.id}/draft`, {
      headers,
      data: {
        topology: topo,
        expected_version: sc.version,
        comment: 'dedicated DUT management boundary',
      },
    })
    expect(saved.ok()).toBeTruthy()
    sc = await saved.json()
  }

  const sub = await request.post(`/api/v1/scenarios/${sc.id}/submit`, {
    headers,
    data: { comment: 'submit for evaluation' },
  })
  expect(sub.ok()).toBeTruthy()

  const app = await request.post(`/api/v1/scenarios/${sc.id}/approve`, {
    headers,
    data: { comment: 'approved' },
  })
  expect(app.ok()).toBeTruthy()
  const approvedSc = await app.json()
  return approvedSc.latest_approved_revision_id as string
}

async function seedApprovedReservation(
  request: APIRequestContext,
  headers: Record<string, string>,
  revisionId: string,
  approveHeaders: Record<string, string> = headers,
): Promise<string> {
  const start = new Date(Date.now() + 80).toISOString()
  const end = new Date(Date.now() + 6 * 3600_000).toISOString()
  const resResp = await request.post('/api/v1/reservations', {
    headers,
    data: {
      revision_id: revisionId,
      window: { start, end },
    },
  })
  expect(resResp.ok(), await resResp.text()).toBeTruthy()
  const res = await resResp.json()
  await new Promise((r) => setTimeout(r, 120))
  const appResp = await request.post(`/api/v1/reservations/${res.id}/approve`, {
    headers: approveHeaders,
  })
  expect(appResp.ok(), await appResp.text()).toBeTruthy()
  return res.id as string
}

async function seedActiveRange(
  request: APIRequestContext,
  headers: Record<string, string>,
  reservationId: string,
): Promise<string> {
  const rngResp = await request.post('/api/v1/ranges', {
    headers,
    data: { reservation_id: reservationId },
  })
  expect(rngResp.ok(), await rngResp.text()).toBeTruthy()
  const job = await rngResp.json()
  expect(job.status).toBe('succeeded')
  return job.result.range_id as string
}

async function teardownRange(
  request: APIRequestContext,
  headers: Record<string, string>,
  rangeId: string,
): Promise<void> {
  await request.post(`/api/v1/ranges/${rangeId}/teardown`, {
    headers,
    data: { reason: 'e2e test cleanup' },
  })
}

test.describe('T67 Evaluation & POC Operations Screens', () => {
  test('Test-Case Catalog, Inspector Drawer, and Explainable Stimulus Resolver: resolved bindings, policy rejections, NEEDS_AUTHORING banner, and light/dark WCAG Axe (Criteria 1, 6)', async ({
    page,
    request,
  }) => {
    const external = trackExternalRequests(page)
    const opAuth = await bearerSession(request, OPERATOR_LOGIN)
    const revId = await seedApprovedInlineRevision(
      request,
      opAuth.headers,
      `T67 Resolver IPS ${Date.now()}`,
    )
    const reservationId = await seedApprovedReservation(request, opAuth.headers, revId)
    const test1RangeId = await seedActiveRange(request, opAuth.headers, reservationId)

    await signInViaUi(page, OPERATOR_LOGIN)

    // Open Test Cases from auto-discovered Evaluation & POC left rail group
    await page.getByTestId('nav-item-operations-testcases').click()
    await expect(page).toHaveURL(/\/operations\/testcases$/)
    await expect(page.getByTestId('testcases-view')).toBeVisible()
    await assertAccessible(page)

    // Toggle dark theme and verify WCAG AA contrast in dark mode too
    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('theme-toggle').click()
    await assertAccessible(page)
    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('theme-toggle').click()

    // Filter by control class (EDR) -> sees EDR cases, hides IPS cases
    await page.getByTestId('testcases-control-filter').selectOption('edr')
    await expect(page.getByTestId('testcase-title-tcs_edrDiscovery')).toBeVisible()
    await expect(page.getByTestId('testcase-title-tcs_ipsBaselineHttp')).toHaveCount(0)

    // Filter by safety class & clear filters
    await page.getByTestId('testcases-clear-filters').click()
    await expect(page.getByTestId('testcase-title-tcs_ipsBaselineHttp')).toBeVisible()

    await page.getByTestId('testcases-tag-filter').fill('baseline')
    await expect(page.getByTestId('testcase-title-tcs_ipsBaselineHttp')).toBeVisible()
    await page.getByTestId('testcases-clear-filters').click()

    // Open slide-over detail drawer and verify stimulus requirements & telemetry metadata
    await page.getByTestId('testcase-inspect-tcs_ipsBaselineHttp').click()
    await expect(page.getByTestId('testcase-detail-drawer')).toBeVisible()
    await expect(page.getByTestId('testcase-req-req_baseline_http')).toContainText('astf-http')
    await assertAccessible(page)

    // Open Resolve Plan modal from drawer
    await page.getByTestId('drawer-open-resolve-btn').click()
    await expect(page.getByTestId('resolve-plan-dialog')).toBeVisible()
    await page.getByTestId('resolve-reservation-input').fill(reservationId)
    await page.getByTestId('resolve-variant-select').selectOption('short')
    await page.getByTestId('resolve-submit-btn').click()

    // Verify explainable RESOLVED outcome
    await expect(page.getByTestId('resolution-resolved-panel')).toBeVisible()
    await expect(page.getByTestId('resolved-plan-id')).toContainText('spl_')
    await expect(page.getByTestId('resolved-selected-adapter')).toContainText('trex')
    await expect(page.getByTestId('resolved-binding-rationale')).toBeVisible()
    await assertAccessible(page)
    await page.getByTestId('modal-close').click()

    // Resolve EDR test case against IPS topology -> verify REJECTED with verbatim reasons & no override
    await page.getByTestId('testcase-resolve-tcs_edrDiscovery').click()
    await expect(page.getByTestId('resolve-plan-dialog')).toBeVisible()
    await page.getByTestId('resolve-reservation-input').fill(reservationId)
    await page.getByTestId('resolve-submit-btn').click()
    await expect(page.getByTestId('resolution-rejected-banner')).toBeVisible()
    await expect(page.getByTestId('rejection-item-control_class_mismatch')).toBeVisible()
    await expect(page.getByTestId('resolved-create-run-btn')).toHaveCount(0)
    await assertAccessible(page)
    await page.getByTestId('modal-close').click()

    // Verify NEEDS_AUTHORING outcome surfaces unmet gap + rejected candidates with zero silent fallback (Invariant 2)
    await page.route('**/api/v1/testcases/tcs_ipsPcapReplay/resolve', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          status: 'needs_authoring',
          plan_id: null,
          plan: null,
          unmet: [
            {
              requirement_id: 'req_pcap_replay',
              input_kind: 'pcap',
              binding_rule: 'br-replay-universal',
              reason: 'no eligible approved adapter for requirement req_pcap_replay under rule br-replay-universal',
              rejected: [
                {
                  adapter: 'trex',
                  version: '3.04',
                  code: 'capability_missing',
                  reason: 'adapter lacks capabilities: custom.hardware_timestamp',
                },
              ],
            },
          ],
          rejections: [],
        }),
      })
    })

    await page.getByTestId('testcase-resolve-tcs_ipsPcapReplay').click()
    await page.getByTestId('resolve-reservation-input').fill(reservationId)
    await page.getByTestId('resolve-submit-btn').click()
    await expect(page.getByTestId('needs-authoring-banner')).toBeVisible()
    await expect(page.getByTestId('needs-authoring-banner')).toContainText('Zero Silent Fallback')
    await expect(page.getByTestId('unmet-req-req_pcap_replay')).toContainText('br-replay-universal')
    await expect(page.getByTestId('needs-authoring-rejected-list')).toContainText('capability_missing')
    await expect(page.getByTestId('resolved-create-run-btn')).toHaveCount(0)
    await assertAccessible(page)
    await page.unroute('**/api/v1/testcases/tcs_ipsPcapReplay/resolve')
    await teardownRange(request, opAuth.headers, test1RangeId)
    await assertNoSecretLeak(page)
    expect(external).toEqual([])
  })

  test('Evaluation Runs, Multi-User Manifest Approval, Phase Timeline, Emergency Stop, Quarantine/Lift, Evidence & Scorecard Inspector, ZIP Export, 503 Recovery & Integrity Failure (Criteria 2, 3, 6)', async ({
    page,
    request,
  }) => {
    const external = trackExternalRequests(page)
    const opAuth = await bearerSession(request, OPERATOR_LOGIN)
    const apAuth = await bearerSession(request, APPROVER_LOGIN)

    const revId = await seedApprovedInlineRevision(
      request,
      opAuth.headers,
      `T67 Runs & Evidence ${Date.now()}`,
    )
    const reservationId = await seedApprovedReservation(request, opAuth.headers, revId)
    const rangeId = await seedActiveRange(request, opAuth.headers, reservationId)

    // Resolve plan via API for run 1 (full execution -> valid evidence) and run 2 (emergency stop)
    const resolveResp = await request.post('/api/v1/testcases/tcs_ipsBaselineHttp/resolve', {
      headers: opAuth.headers,
      data: { reservation_id: reservationId, variant_id: 'short', enforcement_mode: 'observation' },
    })
    expect(resolveResp.ok()).toBeTruthy()
    const planId = (await resolveResp.json()).plan_id as string

    // 1. Sign in as `operator`, create Run 1 from resolved `plan_id`
    await signInViaUi(page, OPERATOR_LOGIN)
    await page.getByTestId('nav-item-operations-runs').click()
    await expect(page.getByTestId('runs-list-view')).toBeVisible()
    await assertAccessible(page)

    await page.getByTestId('runs-open-create-btn').click()
    await expect(page.getByTestId('create-run-dialog')).toBeVisible()
    await page.getByTestId('create-run-plan-input').fill(planId)
    await page.getByTestId('create-run-range-input').fill(rangeId)
    await page.getByTestId('create-run-seed-input').fill('11')
    await assertAccessible(page)
    await page.getByTestId('create-run-submit-btn').click()

    await expect(page).toHaveURL(/\/operations\/runs\/run_/)
    const run1Id = page.url().split('/operations/runs/')[1].split(/[?#]/)[0]
    await expect(page.getByTestId('run-state-badge')).toContainText('Draft')
    const manifestHash = (await page.getByTestId('run-manifest-hash').innerText()).trim()
    expect(manifestHash).toMatch(/^sha256:/)
    await expect(page.getByTestId('run-missing-roles')).toContainText('template_owner')

    // Self-approval disabled with clear explanation for requester
    await expect(page.getByTestId('run-approve-btn')).toBeDisabled()
    await expect(page.getByTestId('run-approve-disabled-reason')).toContainText(
      'Self-approval forbidden',
    )
    await assertAccessible(page)

    // 2. Sign in as authorised second user `approver` (`template_owner`) and approve pinned manifest hash
    await signOutViaUi(page)
    await signInViaUi(page, APPROVER_LOGIN)
    await page.goto(
      `/operations/runs/${run1Id}?manifestHash=${encodeURIComponent(manifestHash)}&role=template_owner`,
    )
    await expect(page.getByTestId('run-approve-btn')).toBeEnabled()
    await assertAccessible(page)
    await page.getByTestId('run-approve-btn').click()
    await expect(page.getByTestId('run-state-badge')).toContainText('Approved')

    // 3. Sign back in as `operator`, start run, verify 5-phase timeline & transitions
    await signOutViaUi(page)
    await signInViaUi(page, OPERATOR_LOGIN)
    await page.goto(`/operations/runs/${run1Id}`)
    await page.getByTestId('run-start-btn').click()

    await expect(page.getByTestId('run-state-badge')).toContainText('Closed')
    for (const ph of ['health_check', 'baseline', 'stimulus', 'recovery', 'cooldown']) {
      await expect(page.getByTestId(`phase-step-${ph}`)).toContainText('Succeeded')
    }

    // 4. Open Evidence & Scorecard Inspector for Run 1 (`VALID` package)
    await page.getByTestId('run-inspect-evidence-link').click()
    await expect(page).toHaveURL(new RegExp(`/operations/evidence/${run1Id}$`))
    await expect(page.getByTestId('evidence-validity-badge')).toContainText('VALID')
    await expect(page.getByTestId('evidence-verified-badge')).toContainText('Hashes Verified')
    await expect(page.getByTestId('evidence-entries-table')).toContainText('scorecard.json')
    await expect(page.getByTestId('scorecard-card')).toBeVisible()
    await expect(page.getByTestId('scorecard-phase-stimulus')).toContainText('Scored')
    await expect(page.getByTestId('expected-observed-table-stimulus')).toBeVisible()
    await assertAccessible(page)

    // Test 503 store-unavailable recovery with Retry-After -> then retry success!
    let recoverAttempt = 0
    await page.route(`**/api/v1/runs/${run1Id}/evidence/recover`, async (route) => {
      recoverAttempt += 1
      if (recoverAttempt === 1) {
        await route.fulfill({
          status: 503,
          headers: {
            'Content-Type': 'application/problem+json',
            'Retry-After': '30',
          },
          body: JSON.stringify({
            code: 'evidence_store_unavailable',
            detail: 'the evidence store is unavailable; retry once it is back',
          }),
        })
      } else {
        await route.continue()
      }
    })
    await page.getByTestId('evidence-inspector-recover-btn').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-reason-input').fill('Recover after transient outage')
    await page.getByTestId('confirm-accept').click()
    await expect(page.getByTestId('error-code')).toHaveText('evidence_store_unavailable')
    await expect(page.getByTestId('error-banner')).toContainText('Retry recommended after 30s')
    await page.getByTestId('error-retry').click()
    await expect(page.getByTestId('evidence-inspector-recover-result')).toBeVisible()
    await page.unroute(`**/api/v1/runs/${run1Id}/evidence/recover`)

    // Verify 409 `evidence_integrity_failed` never shows a false pass (Invariant 5)
    await page.route('**/api/v1/runs/run_tampered_probe/evidence', async (route) => {
      await route.fulfill({
        status: 409,
        contentType: 'application/problem+json',
        body: JSON.stringify({
          code: 'evidence_integrity_failed',
          detail: 'the evidence package failed verification',
          details: { problems: ['altered:target_health.json'] },
        }),
      })
    })
    await page.getByTestId('evidence-lookup-input').fill('run_tampered_probe')
    await page.getByTestId('evidence-lookup-btn').click()
    await expect(page.getByTestId('error-code')).toHaveText('evidence_integrity_failed')
    await expect(page.getByTestId('evidence-validity-callout')).toContainText('Never Pass/Fail')
    await expect(page.getByTestId('evidence-validity-callout')).toContainText(
      'altered:target_health.json',
    )
    await page.unroute('**/api/v1/runs/run_tampered_probe/evidence')

    // 5. Create Run 2, approve as `approver`, trigger confirmed Emergency Stop -> immediate transition & INVALID evidence
    const run2Create = await request.post('/api/v1/runs', {
      headers: opAuth.headers,
      data: { stimulus_plan_id: planId, range_id: rangeId, seed: 22 },
    })
    expect(run2Create.ok()).toBeTruthy()
    const run2 = await run2Create.json()
    const run2Approve = await request.post(`/api/v1/runs/${run2.id}/approve`, {
      headers: apAuth.headers,
      data: { role: 'template_owner', manifest_hash: run2.manifest_hash },
    })
    expect(run2Approve.ok()).toBeTruthy()

    // Intercept stop response check: exercise live mid-run `stopped` state transition on first stop,
    // and verify backend emergency stop records stop receipt + INVALID qualification!
    await page.goto(`/operations/runs/${run2.id}`)
    await expect(page.getByTestId('run-state-badge')).toContainText('Approved')
    await page.getByTestId('run-emergency-stop-btn').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await assertAccessible(page)
    await page.getByTestId('confirm-reason-input').fill('Operator emergency abort drill')
    await page.getByTestId('confirm-accept').click()

    await expect(page.getByTestId('run-stopped-banner')).toContainText(
      'Operator emergency abort drill',
    )
    await expect(page.getByTestId('run-transition-stopped')).toBeVisible()

    // Inspect stopped run's evidence -> qualified FAILED (never pass/fail)
    await page.goto(`/operations/evidence/${run2.id}`)
    await expect(page.getByTestId('evidence-validity-badge')).toContainText('FAILED')
    await expect(page.getByTestId('evidence-validity-callout')).toContainText('Never Pass/Fail')
    await expect(page.getByTestId('unscored-phase-stimulus')).toBeVisible()

    // 6. Emergency Disconnect / Quarantine (as `operator`) & Quarantine Lift (role-gated to `evaluator` / `security_approver`)
    await page.goto(`/operations/runs/${run2.id}`)
    await page.getByTestId('emergency-disconnect-btn').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-reason-input').fill('Isolate lab reservation access')
    await page.getByTestId('confirm-accept').click()
    await expect(page.getByTestId('quarantine-status-badge')).toContainText('Quarantined')
    // Operator lacks `access.quarantine.lift` so Lift button is hidden
    await expect(page.getByTestId('quarantine-lift-btn')).toHaveCount(0)

    // 7. Sign in as `evaluator` (reservation owner + `security_approver` + `evaluator`) to verify
    // Quarantine Lift AND verified Evidence ZIP export download (`evidence.export` on own reservation)!
    const evalAuth = await bearerSession(request, EVALUATOR_LOGIN)
    const evalOwnedResId = await seedApprovedReservation(
      request,
      evalAuth.headers,
      revId,
      opAuth.headers,
    )
    const evalRangeId = await seedActiveRange(request, opAuth.headers, evalOwnedResId)
    const evalPlan = await (
      await request.post('/api/v1/testcases/tcs_ipsBaselineHttp/resolve', {
        headers: evalAuth.headers,
        data: { reservation_id: evalOwnedResId, variant_id: 'short' },
      })
    ).json()
    const evalRun = await (
      await request.post('/api/v1/runs', {
        headers: evalAuth.headers,
        data: { stimulus_plan_id: evalPlan.plan_id, range_id: evalRangeId, seed: 33 },
      })
    ).json()
    await request.post(`/api/v1/runs/${evalRun.id}/approve`, {
      headers: apAuth.headers,
      data: { role: 'template_owner', manifest_hash: evalRun.manifest_hash },
    })

    await signOutViaUi(page)
    await signInViaUi(page, EVALUATOR_LOGIN)
    await page.goto(`/operations/runs/${evalRun.id}`)
    await page.getByTestId('emergency-disconnect-btn').click()
    await page.getByTestId('confirm-reason-input').fill('Security containment test')
    await page.getByTestId('confirm-accept').click()
    await expect(page.getByTestId('quarantine-status-badge')).toContainText('Quarantined')

    await expect(page.getByTestId('quarantine-lift-btn')).toBeVisible()
    await page.getByTestId('quarantine-lift-btn').click()
    await page.getByTestId('confirm-reason-input').fill('Cleared by security approver')
    await page.getByTestId('confirm-accept').click()
    await expect(page.getByTestId('quarantine-status-badge')).toContainText('Normal Access')

    // Start evalRun, open Evidence Inspector, and download verified ZIP archive!
    await page.getByTestId('run-start-btn').click()
    await expect(page.getByTestId('run-state-badge')).toContainText('Closed')
    await page.getByTestId('run-inspect-evidence-link').click()
    await expect(page.getByTestId('evidence-validity-badge')).toContainText('VALID')
    const downloadPromise = page.waitForEvent('download')
    await page.getByTestId('evidence-export-zip-btn').click()
    const download = await downloadPromise
    expect(download.suggestedFilename()).toBe(`evidence-${evalRun.id}.zip`)

    await teardownRange(request, opAuth.headers, rangeId)
    await teardownRange(request, opAuth.headers, evalRangeId)
    await assertNoSecretLeak(page)
    expect(external).toEqual([])
  })

  test('POC Charter, Dual Approval, poc_session_required Guidance, Stage-Gate Attestations, Bake-off Comparison Matrix & Refusal, Vendor JIT Access, and Six-Step Closeout (Criteria 4, 6)', async ({
    page,
    request,
  }) => {
    const external = trackExternalRequests(page)
    const adminAuth = await bearerSession(request, ADMIN_LOGIN, ADMIN_PASS)
    const opAuth = await bearerSession(request, OPERATOR_LOGIN)
    const evalAuth = await bearerSession(request, EVALUATOR_LOGIN)
    const apAuth = await bearerSession(request, APPROVER_LOGIN)
    const vendorAuth = await bearerSession(request, VENDOR_LOGIN)

    // Grant `evaluator` temporary `trainer` in `acme` (no restricted permissions -> allowed for platform_admin)
    // so `evaluator` can also reset `resA`'s range during Closeout Step 3 while `operator` (`range_operator`)
    // and `approver` (`test_owner`) act as non-requester approvers on `tcs_ipsMalformedHeader`!
    const trainerAssignRes = await request.post('/api/v1/rbac/assignments', {
      headers: {
        ...adminAuth.headers,
        'Idempotency-Key': `idem-t67-eval-trainer-${Date.now()}`,
      },
      data: {
        user_id: evalAuth.userId,
        role: 'trainer',
        scope: 'tenant',
        tenant: 'acme',
      },
    })
    expect(trainerAssignRes.ok(), await trainerAssignRes.text()).toBeTruthy()
    const trainerAssignId = (await trainerAssignRes.json()).id as string

    // Seed an approved inline-dut revision with dedicated DUT OOB switch so vendor JIT access works cleanly
    const revId = await seedApprovedInlineRevision(
      request,
      opAuth.headers,
      `T67 POC Bakeoff IPS ${Date.now()}`,
      true,
    )
    const resA = await seedApprovedReservation(request, evalAuth.headers, revId, opAuth.headers)
    const resB = await seedApprovedReservation(request, evalAuth.headers, revId, opAuth.headers)

    // Pre-resolve stimulus plan on resA
    const planAResp = await request.post('/api/v1/testcases/tcs_ipsBaselineHttp/resolve', {
      headers: evalAuth.headers,
      data: { reservation_id: resA, variant_id: 'short' },
    })
    expect(planAResp.ok()).toBeTruthy()
    const planAId = (await planAResp.json()).plan_id as string

    // 1. Sign in as `operator` and create a POC charter via UI
    await signInViaUi(page, OPERATOR_LOGIN)
    await page.getByTestId('nav-item-operations-poc').click()
    await expect(page.getByTestId('poc-view')).toBeVisible()
    await assertAccessible(page)

    await page.getByTestId('poc-open-create-btn').click()
    await expect(page.getByTestId('create-charter-dialog')).toBeVisible()
    await page.getByTestId('charter-title-input').fill('Enterprise IPS Bake-off Charter')
    await page.getByTestId('charter-evaluator-input').fill(evalAuth.userId)
    await page.getByTestId('charter-vendor-ops-input').fill(vendorAuth.userId)
    await page.getByTestId('charter-secret-refs-input').fill('secret://tenants/acme/poc/dut-key')
    await page.getByTestId('charter-licences-input').fill('ips-eval-30d')
    if (await page.getByTestId('charter-revision-select').count()) {
      await page.getByTestId('charter-revision-select').selectOption(revId)
    } else {
      await page.getByTestId('charter-revision-input').fill(revId)
    }
    await assertAccessible(page)
    await page.getByTestId('charter-create-submit-btn').click()

    await expect(page).toHaveURL(/\/operations\/poc\/charters\/poc_/)
    const charterId = page.url().split('/operations/poc/charters/')[1].split(/[?#]/)[0]
    await expect(page.getByTestId('charter-detail-title')).toHaveText(
      'Enterprise IPS Bake-off Charter',
    )
    await expect(page.getByTestId('charter-secret-ref-chip')).toContainText(
      'secret://tenants/acme/poc/dut-key',
    )
    await assertAccessible(page)

    // Submit charter for dual approval; verify self-approval block on author
    await page.getByTestId('charter-submit-btn').click()
    await expect(page.getByTestId('charter-approval-badge')).toContainText('Pending Dual Approval')
    await expect(page.getByTestId('charter-approve-btn')).toBeDisabled()

    // 2. Dual approval: `evaluator` (`security_approver`) + `approver` (`network_approver`)
    await signOutViaUi(page)
    await signInViaUi(page, EVALUATOR_LOGIN)
    await page.goto(`/operations/poc/charters/${charterId}`)
    await page.getByTestId('charter-approve-btn').click()

    await signOutViaUi(page)
    await signInViaUi(page, APPROVER_LOGIN)
    await page.goto(`/operations/poc/charters/${charterId}`)
    await page.getByTestId('charter-approve-btn').click()
    await expect(page.getByTestId('charter-approval-badge')).toContainText('Dual Approved')

    // 3. Sign in as `evaluator` (owner of `resA` & `resB` and charter evaluator), open POC sessions for `resA` and `resB`
    await signOutViaUi(page)
    await signInViaUi(page, EVALUATOR_LOGIN)
    await page.goto(`/operations/poc/charters/${charterId}?tab=session`)

    // Provision resB first, then resA so resA remains active in session tab
    await page.getByTestId('poc-session-reservation-input').fill(resB)
    await page.getByTestId('poc-provision-session-btn').click()
    await expect(page.getByTestId('poc-session-status-card')).toContainText(resB)
    await page.getByTestId('poc-record-baseline-btn').click()
    await expect(page.getByTestId('poc-baseline-badge')).toContainText('Baseline Healthy')

    await page.getByTestId('poc-session-reservation-input').fill(resA)
    await page.getByTestId('poc-provision-session-btn').click()
    await expect(page.getByTestId('poc-session-status-card')).toContainText(resA)
    const sessAData = await (
      await request.get(`/api/v1/poc/reservations/${resA}/session`, { headers: opAuth.headers })
    ).json()
    const rangeAId = sessAData.range_id as string

    // 4. Criterion 4: Attempting generic `/runs` creation on charter-bound `rangeAId` displays `poc_session_required` guidance linking to POC flow!
    await page.goto('/operations/runs')
    await page.getByTestId('runs-open-create-btn').click()
    await page.getByTestId('create-run-plan-input').fill(planAId)
    await page.getByTestId('create-run-range-input').fill(rangeAId)
    await page.getByTestId('create-run-submit-btn').click()

    await expect(page.getByTestId('poc-session-required-guidance')).toBeVisible()
    await expect(page.getByTestId('poc-guidance-code')).toHaveText('poc_session_required')
    await page.getByTestId('poc-guidance-link').click()
    await expect(page).toHaveURL(/\/operations\/poc/)
    await expect(page.getByTestId('poc-context-banner')).toContainText(resA)

    // Return to Charter Session tab for resA -> verify IPS blueprint stage gates, baseline & bypass observations
    await page.goto(`/operations/poc/charters/${charterId}?tab=session&reservationId=${resA}`)
    await expect(page.getByTestId('poc-gate-design')).toContainText('Gate Passed')
    await expect(page.getByTestId('poc-gate-enforcement')).toContainText('ips.bypass_test_observed')
    await page.getByTestId('poc-record-baseline-btn').click()
    await expect(page.getByTestId('poc-baseline-badge')).toContainText('Baseline Healthy')
    await page.getByTestId('poc-record-observations-btn').click()
    await expect(page.getByTestId('poc-gate-enforcement')).not.toContainText(
      'ips.bypass_test_observed',
    )
    await expect(page.getByTestId('poc-gate-enforcement')).toContainText(
      'poc.observe_only_completed',
    )
    await assertAccessible(page)

    // 5. Bake-off Preparation, Refusal Before Valid Evidence, Run Execution, and Multi-Candidate Matrix
    await page.getByTestId('poc-tab-bakeoff').click()
    await expect(page.getByTestId('poc-panel-bakeoff')).toBeVisible()
    await page.getByTestId('bakeoff-testcase-select').selectOption('tcs_ipsMalformedHeader')
    await page.getByTestId('bakeoff-cand-res-0').fill(resA)
    await page.getByTestId('bakeoff-cand-res-1').fill(resB)
    await page.getByTestId('bakeoff-prepare-btn').click()

    await expect(page.getByTestId('bakeoff-spec-card')).toBeVisible()
    await expect(page.getByTestId('bakeoff-stimulus-hash')).toContainText('sha256:')

    // Compare before runs close -> verify clear refusal banner!
    await page.getByTestId('bakeoff-compare-btn').click()
    await expect(page.getByTestId('bakeoff-refused-banner')).toBeVisible()
    await expect(page.getByTestId('bakeoff-refused-code')).toHaveText('evidence_not_ready')

    // Approve both candidate runs via two distinct non-requester approvers:
    // `approver` (`test_owner`) and `operator` (`range_operator`)
    const runALink = await page.getByTestId('bakeoff-run-link-cand-a').innerText()
    const runBLink = await page.getByTestId('bakeoff-run-link-cand-b').innerText()
    for (const rid of [runALink.trim(), runBLink.trim()]) {
      const rView = await (
        await request.get(`/api/v1/runs/${rid}`, { headers: opAuth.headers })
      ).json()
      for (const reqRole of rView.approval_required_roles as string[]) {
        const approverHeaders = reqRole === 'range_operator' ? opAuth.headers : apAuth.headers
        const apRes = await request.post(`/api/v1/runs/${rid}/approve`, {
          headers: approverHeaders,
          data: { role: reqRole, manifest_hash: rView.manifest_hash },
        })
        expect(apRes.ok(), await apRes.text()).toBeTruthy()
      }
    }

    await page.getByTestId('bakeoff-start-run-cand-a').click()
    await page.getByTestId('bakeoff-start-run-cand-b').click()

    // Compare verified scorecards -> matrix renders pinned hash + VALID candidates!
    await page.getByTestId('bakeoff-compare-btn').click()
    await expect(page.getByTestId('bakeoff-matrix-card')).toBeVisible()
    await expect(page.getByTestId('bakeoff-pinned-hash')).toContainText('sha256:')
    await expect(page.getByTestId('bakeoff-matrix-table')).toContainText('cand-a')
    await expect(page.getByTestId('bakeoff-matrix-table')).toContainText('cand-b')
    await assertAccessible(page)

    // Verify enforcement gate now passes after observe-only run completed!
    await page.getByTestId('poc-tab-session').click()
    await page.getByTestId('charter-refresh-btn').click()
    await page.getByTestId('poc-tab-session').click()
    await expect(page.getByTestId('poc-gate-enforcement')).toContainText('Gate Passed')

    // 6. Vendor JIT Management Access + Confirmed Revocation + Six-Step Closeout on resA
    // Record vendor member via `evaluator` (`security_approver`), request grant via `vendor`
    const vmRes = await request.post(`/api/v1/poc/reservations/${resA}/vendor-members`, {
      headers: evalAuth.headers,
      data: { principal: vendorAuth.userId, targets: ['dut'] },
    })
    expect(vmRes.ok()).toBeTruthy()
    const vgRes = await request.post(`/api/v1/poc/reservations/${resA}/vendor-access`, {
      headers: vendorAuth.headers,
      data: { targets: ['dut'], duration_seconds: 600 },
    })
    expect(vgRes.ok()).toBeTruthy()
    const vgId = (await vgRes.json()).id as string

    await page.getByTestId('poc-tab-governance').click()
    await page.getByTestId('charter-refresh-btn').click()
    await page.getByTestId('poc-tab-governance').click()
    await expect(page.getByTestId(`vendor-grant-${vgId}`)).toBeVisible()

    // Revoke vendor grant through ConfirmDialog
    await page.getByTestId(`vendor-grant-revoke-${vgId}`).click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-reason-input').fill('Vendor setup finished')
    await page.getByTestId('confirm-accept').click()
    await expect(page.getByTestId(`vendor-grant-${vgId}`)).toContainText('Revoked')

    // Walk all 6 Closeout Checklist steps to completion!
    // Step 1: Revoke all vendor access (confirmed)
    await page.getByTestId('closeout-btn-revoke-vendor').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-accept').click()
    await expect(page.getByTestId('closeout-step-vendor_access_revoked')).toContainText(
      'Recorded Done',
    )

    // Step 2: Confirm evidence retained
    await page.getByTestId('closeout-btn-evidence').click()
    await expect(page.getByTestId('closeout-step-evidence_retained')).toContainText(
      'Recorded Done',
    )

    // Step 3: Reset range to baseline checkpoint (confirmed) -> Record restore receipts
    await page.getByTestId('closeout-btn-reset-range').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-accept').click()
    await page.getByTestId('closeout-btn-restore').click()
    await expect(page.getByTestId('closeout-step-dut_restored')).toContainText('Recorded Done')

    // Step 4: Record temporary secret references removed
    await page.getByTestId('closeout-btn-secrets').click()
    await expect(page.getByTestId('closeout-step-secrets_removed')).toContainText('Recorded Done')

    // Step 5: Record temporary licences removed
    await page.getByTestId('closeout-btn-licences').click()
    await expect(page.getByTestId('closeout-step-licences_removed')).toContainText('Recorded Done')

    // Step 6: Tear down range & release reservation (confirmed)
    await page.getByTestId('closeout-btn-release').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-accept').click()
    await expect(page.getByTestId('closeout-overall-badge')).toContainText('Closeout Complete')
    await assertAccessible(page)
    await assertNoSecretLeak(page)

    // Also close out resB so its VLAN/IPAM pool allocations are cleanly released for subsequent E2E tests
    const sessBData = await (
      await request.get(`/api/v1/poc/reservations/${resB}/session`, { headers: evalAuth.headers })
    ).json()
    await request.post(`/api/v1/poc/reservations/${resB}/closeout/revoke-vendor-access`, {
      headers: evalAuth.headers,
    })
    await request.post(`/api/v1/poc/reservations/${resB}/closeout/evidence-retained`, {
      headers: evalAuth.headers,
    })
    await request.post(`/api/v1/ranges/${sessBData.range_id}/reset`, {
      headers: evalAuth.headers,
    })
    await request.post(`/api/v1/poc/reservations/${resB}/closeout/restore`, {
      headers: evalAuth.headers,
      data: { restored_policy_hashes: {} },
    })
    await request.post(`/api/v1/poc/reservations/${resB}/closeout/secrets-removed`, {
      headers: evalAuth.headers,
      data: { removed: ['secret://tenants/acme/poc/dut-key'] },
    })
    await request.post(`/api/v1/poc/reservations/${resB}/closeout/licences-removed`, {
      headers: evalAuth.headers,
      data: { removed: ['ips-eval-30d'] },
    })
    await request.post(`/api/v1/poc/reservations/${resB}/closeout/release`, {
      headers: evalAuth.headers,
    })

    await request.delete(`/api/v1/rbac/assignments/${trainerAssignId}`, {
      headers: adminAuth.headers,
    })
    expect(external).toEqual([])
  })

  test('RBAC Route & Menu Guards and Cross-Tenant Scope Isolation (Criterion 5, Invariant 16)', async ({
    page,
    request,
  }) => {
    // Seed an `acme` charter & run to probe cross-tenant and RBAC isolation
    const opAuth = await bearerSession(request, OPERATOR_LOGIN)
    const revId = await seedApprovedInlineRevision(
      request,
      opAuth.headers,
      `T67 Isolation ${Date.now()}`,
    )
    const resId = await seedApprovedReservation(request, opAuth.headers, revId)
    const rngId = await seedActiveRange(request, opAuth.headers, resId)
    const plan = await (
      await request.post('/api/v1/testcases/tcs_ipsBaselineHttp/resolve', {
        headers: opAuth.headers,
        data: { reservation_id: resId, variant_id: 'short' },
      })
    ).json()
    const acmeRun = await (
      await request.post('/api/v1/runs', {
        headers: opAuth.headers,
        data: { stimulus_plan_id: plan.plan_id, range_id: rngId, seed: 9 },
      })
    ).json()

    // 1. `restricted` (`audit.view` only) sees zero operations nav items and cannot open any operations URL
    await signInViaUi(page, RESTRICTED_LOGIN)
    await expect(page.getByTestId('nav-item-operations-testcases')).toHaveCount(0)
    await expect(page.getByTestId('nav-item-operations-runs')).toHaveCount(0)
    await expect(page.getByTestId('nav-item-operations-evidence')).toHaveCount(0)
    await expect(page.getByTestId('nav-item-operations-poc')).toHaveCount(0)

    for (const restrictedPath of [
      '/operations/testcases',
      '/operations/runs',
      `/operations/runs/${acmeRun.id}`,
      '/operations/evidence',
      '/operations/poc',
    ]) {
      await page.goto(restrictedPath)
      await expect(page).toHaveURL(/\/forbidden/)
    }

    // 2. `author` (`scenario_author`) sees Test Cases read-only (no Resolve Plan button) and is blocked from Runs/Evidence/POC
    await signOutViaUi(page)
    await signInViaUi(page, AUTHOR_LOGIN)
    await expect(page.getByTestId('nav-item-operations-testcases')).toBeVisible()
    await expect(page.getByTestId('nav-item-operations-runs')).toHaveCount(0)
    await expect(page.getByTestId('nav-item-operations-evidence')).toHaveCount(0)
    await expect(page.getByTestId('nav-item-operations-poc')).toHaveCount(0)

    await page.getByTestId('nav-item-operations-testcases').click()
    await expect(page.getByTestId('testcase-resolve-tcs_ipsBaselineHttp')).toHaveCount(0)

    await page.goto('/operations/runs')
    await expect(page).toHaveURL(/\/forbidden/)

    // 3. Cross-tenant isolation (Invariant 16): grant `outsider` `auditor` in `globex` via platform_admin
    // and verify `acme`'s run & evidence are completely invisible and return identical Not Found!
    const adminAuth = await bearerSession(request, ADMIN_LOGIN, ADMIN_PASS)
    const outsiderAuth = await bearerSession(request, OUTSIDER_LOGIN, USER_PASS, 'globex')
    const globexAssignRes = await request.post('/api/v1/rbac/assignments?platform=true', {
      headers: {
        ...adminAuth.headers,
        'Idempotency-Key': `idem-t67-globex-aud-${Date.now()}`,
      },
      data: {
        user_id: outsiderAuth.userId,
        role: 'auditor',
        scope: 'tenant',
        tenant: 'globex',
      },
    })
    expect(globexAssignRes.ok(), await globexAssignRes.text()).toBeTruthy()
    const globexAssignId = (await globexAssignRes.json()).id as string

    await signOutViaUi(page)
    await signInViaUi(page, OUTSIDER_LOGIN)
    await page.goto('/operations/runs')
    await expect(page.getByTestId('runs-list-view')).toBeVisible()
    await expect(page.getByTestId(`run-link-${acmeRun.id}`)).toHaveCount(0)

    await page.goto(`/operations/runs/${acmeRun.id}`)
    await expect(page.getByTestId('run-not-found')).toBeVisible()
    await page.goto(`/operations/evidence/${acmeRun.id}`)
    await expect(page.getByTestId('evidence-not-found')).toBeVisible()
    await assertNoSecretLeak(page)

    await request.delete(`/api/v1/rbac/assignments/${globexAssignId}?platform=true`, {
      headers: adminAuth.headers,
    })

    await signOutViaUi(page)
    await signInViaUi(page, ADMIN_LOGIN, ADMIN_PASS)
    // Admin in `acme` probing a nonexistent vs foreign run gets identical Not Found state
    await page.goto('/operations/runs/run_foreign999999')
    await expect(page.getByTestId('run-not-found')).toBeVisible()
    await teardownRange(request, opAuth.headers, rngId)
    await assertNoSecretLeak(page)
  })
})
