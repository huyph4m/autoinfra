import fs from 'node:fs/promises'
import AxeBuilder from '@axe-core/playwright'
import { type APIRequestContext, type Page, expect, test } from '@playwright/test'

const ADMIN_LOGIN = 'admin'
const ADMIN_PASS = 'Correct-Horse-9-Battery'
const OPERATOR_LOGIN = 'operator'
const OUTSIDER_LOGIN = 'outsider'
const RESTRICTED_LOGIN = 'restricted'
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
  await expect(page.getByTestId('sign-in-view')).toBeVisible()
  await page.getByTestId('sign-in-login').fill(login)
  await page.getByTestId('sign-in-password').fill(password)
  await page.getByTestId('sign-in-submit').click()
}

async function bearerSignIn(
  request: APIRequestContext,
  login: string,
  password: string,
): Promise<{ token: string; userId: string }> {
  const resp = await request.post('/api/v1/auth/sign-in', {
    data: { login, password, delivery: 'bearer' },
  })
  expect(resp.ok(), await resp.text()).toBeTruthy()
  const body = await resp.json()
  return { token: body.token as string, userId: body.user.id as string }
}

function authHeaders(token: string, tenant?: string): Record<string, string> {
  return {
    Authorization: `Bearer ${token}`,
    ...(tenant ? { 'X-Cyberrange-Tenant': tenant } : {}),
  }
}

async function launchApprovedInstance(
  request: APIRequestContext,
  token: string,
  tenant: string,
  scenarioTitle: string,
  instanceTitle: string,
): Promise<{ instanceId: string; reservationId: string }> {
  const createResp = await request.post('/api/v1/scenarios', {
    headers: authHeaders(token, tenant),
    data: {
      title: scenarioTitle,
      template_id: 'single-vm-sandbox',
      variables: {},
    },
  })
  expect(createResp.status(), await createResp.text()).toBe(201)
  const scn = await createResp.json()

  const submitResp = await request.post(`/api/v1/scenarios/${scn.id}/submit`, {
    headers: authHeaders(token, tenant),
    data: {},
  })
  expect(submitResp.ok(), await submitResp.text()).toBeTruthy()

  const approveResp = await request.post(`/api/v1/scenarios/${scn.id}/approve`, {
    headers: authHeaders(token, tenant),
    data: {},
  })
  expect(approveResp.ok(), await approveResp.text()).toBeTruthy()

  const start = new Date(Date.now() + 1_500)
  const end = new Date(start.getTime() + 4 * 3600 * 1000)
  const launchResp = await request.post('/api/v1/instances', {
    headers: authHeaders(token, tenant),
    data: {
      scenario_id: scn.id,
      title: instanceTitle,
      window: {
        start: start.toISOString(),
        end: end.toISOString(),
      },
      variables: {},
    },
  })
  expect(launchResp.status(), await launchResp.text()).toBe(202)
  const launched = (await launchResp.json()).instance as {
    id: string
    reservation_id: string
  }
  return { instanceId: launched.id, reservationId: launched.reservation_id }
}

test.describe('T79 Virtualization Dashboard Screen', () => {
  test('enforces RBAC, matches seeded API figures across all panels, labels Simulated on every panel, persists tree selection & range in URL with Browser Back, exposes chart table alternatives, operates by keyboard, and passes WCAG A/AA in light & dark themes (c1, c2, c3, c5, c7)', async ({
    page,
    request,
  }) => {
    const external = trackExternalRequests(page)

    // 1. User lacking `virtualization.view` (`restricted`) sees no nav entry and gets `/forbidden`
    await page.goto('/sign-in')
    await signInViaUi(page, RESTRICTED_LOGIN, USER_PASS)
    await expect(page).toHaveURL(/\/welcome\/?$/)
    await expect(page.getByTestId('nav-item-virtualization')).toHaveCount(0)

    await page.goto('/virtualization')
    await expect(page).toHaveURL(/\/forbidden/)
    await expect(page.getByTestId('forbidden-permissions')).toContainText('virtualization.view')
    await assertAccessible(page)

    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('shell-sign-out').click()
    await expect(page).toHaveURL(/\/sign-in$/)

    // 2. Platform administrator signs in and opens `/virtualization` from Overview navigation rail
    const adminAuth = await bearerSignIn(request, ADMIN_LOGIN, ADMIN_PASS)
    await signInViaUi(page, ADMIN_LOGIN, ADMIN_PASS)
    await expect(page).toHaveURL(/\/dashboard\/?$/)

    const navItem = page.getByTestId('nav-item-virtualization')
    await expect(navItem).toBeVisible()
    await navItem.click()
    await expect(page).toHaveURL(/\/virtualization\/?$/)
    await expect(page.getByTestId('virtualization-view')).toBeVisible()

    // Fetch authoritative API snapshots to verify 1-to-1 UI parity (Criterion 1)
    const [apiSummary, apiTree, apiPlatforms, apiIssues, apiEvents, apiVms] = await Promise.all([
      request
        .get('/api/v1/virtualization/summary', { headers: authHeaders(adminAuth.token) })
        .then((r) => r.json()),
      request
        .get('/api/v1/virtualization/tree', { headers: authHeaders(adminAuth.token) })
        .then((r) => r.json()),
      request
        .get('/api/v1/virtualization/platforms', { headers: authHeaders(adminAuth.token) })
        .then((r) => r.json()),
      request
        .get('/api/v1/virtualization/issues', { headers: authHeaders(adminAuth.token) })
        .then((r) => r.json()),
      request
        .get('/api/v1/virtualization/events', { headers: authHeaders(adminAuth.token) })
        .then((r) => r.json()),
      request
        .get('/api/v1/virtualization/vms?power_state=powered_on', {
          headers: authHeaders(adminAuth.token),
        })
        .then((r) => r.json()),
    ])

    const eastPlatform = (apiPlatforms.items as Array<{ id: string; name: string }>).find((p) =>
      p.name.includes('lab-east'),
    )!
    expect(eastPlatform).toBeTruthy()

    // Criterion 3: Every panel carries a `Simulated` badge when backed by simulated/fake platforms
    await expect(page.getByTestId('virt-tree-simulated-badge')).toBeVisible()
    await expect(page.getByTestId('virt-summary-simulated-badge')).toBeVisible()
    await expect(page.getByTestId('virt-capacity-simulated-badge')).toBeVisible()
    await expect(page.getByTestId('virt-utilization-simulated-badge')).toBeVisible()
    await expect(page.getByTestId('virt-events-simulated-badge')).toBeVisible()
    await expect(page.getByTestId('virt-issues-simulated-badge')).toBeVisible()
    await expect(page.getByTestId('virt-vms-simulated-badge')).toBeVisible()

    // Criterion 1: Asset summary overall & per platform type match API figures
    await expect(page.getByTestId('overall-platforms')).toHaveText(
      String(apiSummary.overall.platform_count),
    )
    await expect(page.getByTestId('overall-vcenters')).toHaveText(
      String(apiSummary.overall.vcenter_count),
    )
    await expect(page.getByTestId('overall-clusters')).toHaveText(
      String(apiSummary.overall.cluster_count),
    )
    await expect(page.getByTestId('overall-resource-pools')).toHaveText(
      String(apiSummary.overall.resource_pool_count),
    )
    await expect(page.getByTestId('overall-hosts')).toContainText(
      String(apiSummary.overall.host_count),
    )
    await expect(page.getByTestId('overall-vms')).toContainText(
      `${apiSummary.overall.running_vm_count} running / ${apiSummary.overall.vm_count}`,
    )
    await expect(page.getByTestId('overall-cores')).toHaveText(
      String(apiSummary.overall.physical_cores),
    )
    await expect(page.getByTestId('overall-datastores')).toHaveText(
      String(apiSummary.overall.datastore_count),
    )

    for (const group of apiSummary.by_platform_type as Array<{
      kind: string
      summary: { cluster_count: number; host_count: number; physical_cores: number }
    }>) {
      await expect(page.getByTestId(`asset-summary-type-${group.kind}`)).toBeVisible()
      await expect(page.getByTestId(`type-${group.kind}-clusters`)).toHaveText(
        String(group.summary.cluster_count),
      )
      await expect(page.getByTestId(`type-${group.kind}-cores`)).toHaveText(
        String(group.summary.physical_cores),
      )
    }

    // Criterion 1: Tree nodes match API
    expect(apiTree.nodes.length).toBeGreaterThanOrEqual(2)
    await expect(page.getByTestId('tree-node-kind:vcenter')).toBeVisible()
    await expect(page.getByTestId(`tree-node-platform:${eastPlatform.id}`)).toBeVisible()
    await expect(
      page.getByTestId(`tree-node-cluster:${eastPlatform.id}:dc-east:range-cluster-a`),
    ).toBeVisible()

    // Criterion 1: Capacity panel + expandable ESXi hosts table
    const eastCapCard = page.getByTestId(`capacity-platform-${eastPlatform.id}`)
    await expect(eastCapCard).toBeVisible()
    await expect(eastCapCard.getByTestId('meter-bar')).toHaveCount(3)
    await page.getByTestId(`capacity-hosts-toggle-${eastPlatform.id}`).click()
    const eastHostsTable = page.getByTestId(`capacity-hosts-table-${eastPlatform.id}`)
    await expect(eastHostsTable).toBeVisible()
    await expect(eastHostsTable).toContainText('esx-01.lab.internal')
    await expect(eastHostsTable).toContainText('esx-03.lab.internal')
    await expect(eastHostsTable).toContainText(/maintenance/i)

    // Criterion 1 & 7: Utilization ranges (`1h`, `24h`, `7d`, `30d`) + accessible table alternatives
    for (const r of ['1h', '24h', '7d', '30d'] as const) {
      await page.getByTestId(`virt-range-${r}`).click()
      const apiUtil = await request
        .get(`/api/v1/virtualization/utilization?range=${r}`, {
          headers: authHeaders(adminAuth.token),
        })
        .then((res) => res.json())
      await expect(page.getByTestId('virt-utilization-meta')).toContainText(`Range ${r}`)
      if (apiUtil.cpu_series.length > 0 && apiUtil.cpu_series[0].latest_value !== null) {
        await expect(
          page.getByTestId('utilization-cpu-chart').getByTestId('chart-legend'),
        ).toContainText(String(apiUtil.cpu_series[0].latest_value))
      }
    }

    // Open both chart table alternatives via keyboard
    const cpuDetailsSummary = page.getByTestId('utilization-cpu-chart').locator('summary')
    await cpuDetailsSummary.focus()
    await page.keyboard.press('Enter')
    await expect(page.getByTestId('utilization-cpu-chart').getByTestId('chart-table')).toBeVisible()

    const memDetailsSummary = page.getByTestId('utilization-memory-chart').locator('summary')
    await memDetailsSummary.focus()
    await page.keyboard.press('Enter')
    await expect(
      page.getByTestId('utilization-memory-chart').getByTestId('chart-table'),
    ).toBeVisible()

    // Criterion 1: Events & alarms counters, triggered alarm, and search
    await expect(page.getByTestId('events-counter-info')).toContainText(
      String(apiEvents.counters.info),
    )
    await expect(page.getByTestId('virt-alarms-list')).toContainText(
      'Host maintenance schedule active',
    )
    await page.getByTestId('events-search-input').fill('DRS load check')
    await expect(page.getByTestId('virt-events-list')).toContainText(
      'DRS load check completed on range-cluster-a',
    )
    await page.getByTestId('events-search-input').fill('')

    // Criterion 1 & 7: Potential issues count matches API; keyboard Enter expands affected subjects
    await expect(page.getByTestId('virt-issues-total-badge')).toContainText(
      `${apiIssues.total_issues} total`,
    )
    const maintIssueBtn = page.getByTestId('issue-rule-toggle-host_in_maintenance')
    await maintIssueBtn.focus()
    await page.keyboard.press('Enter')
    await expect(page.getByTestId('issue-rule-items-host_in_maintenance')).toContainText(
      'esx-03.lab.internal',
    )

    // Criterion 1: Initial running VMs match API
    expect(apiVms.total).toBeGreaterThanOrEqual(2)
    await expect(page.getByTestId('vm-row-vcenter-appliance')).toBeVisible()
    await expect(page.getByTestId('vm-row-nsx-manager-01')).toBeVisible()

    // Criterion 7: Accessibility in both Light and Dark themes
    await assertAccessible(page)
    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('theme-toggle').click()
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
    await assertAccessible(page)
    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('theme-toggle').click()
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'light')

    // Criterion 2 & 7: Keyboard tree navigation + URL persistence + reload + Browser Back restoration
    // Currently range is `30d` (`/virtualization?range=30d`). Switch to `7d`, select platform filter, then select cluster node by keyboard!
    await page.getByTestId('virt-range-7d').click()
    await expect(page).toHaveURL(/range=7d/)

    await page.getByTestId('virt-platform-filter').selectOption(eastPlatform.id)
    await expect(page).toHaveURL(new RegExp(`platform=${eastPlatform.id}`))

    const clusterNodeId = `cluster:${eastPlatform.id}:dc-east:range-cluster-a`
    const clusterNode = page.getByTestId(`tree-node-${clusterNodeId}`)
    await clusterNode.focus()
    await page.keyboard.press('Enter')

    await expect(page).toHaveURL(/node=cluster(?::|%3A)/)
    await expect(page.getByTestId('virt-active-scope-bar')).toContainText('range-cluster-a')
    // Scoped to `range-cluster-a` -> `nsx-manager-01` is in `range-cluster-a`, while `vcenter-appliance` is in `mgmt-cluster-b`!
    await expect(page.getByTestId('vm-row-nsx-manager-01')).toBeVisible()
    await expect(page.getByTestId('vm-row-vcenter-appliance')).toHaveCount(0)
    // `esx-03` is in `mgmt-cluster-b`, so `host_in_maintenance` clears to 0 issues in `range-cluster-a`!
    await expect(page.getByTestId('virt-issues-total-badge')).toContainText('0 total')

    // Expand `range-cluster-a` via WAI-ARIA ArrowRight and select host `esx-02.lab.internal` -> loads VMs on demand under that host in the tree
    await page.getByTestId(`tree-node-${clusterNodeId}`).focus()
    await page.keyboard.press('ArrowRight')
    const hostNodeId = `host:${eastPlatform.id}:dc-east:range-cluster-a:esx-02.lab.internal`
    await expect(page.getByTestId(`tree-node-${hostNodeId}`)).toBeVisible()
    await page.getByTestId(`tree-node-${hostNodeId}`).focus()
    await page.keyboard.press('Enter')
    await expect(page).toHaveURL(/esx-02\.lab\.internal/)
    await expect(page.getByTestId('virt-assets-tree-panel')).toContainText('nsx-manager-01')

    // Reload restores host selection, platform filter, and `7d` range from URL!
    await page.reload()
    await expect(page.getByTestId('virt-active-scope-bar')).toContainText('esx-02.lab.internal')
    await expect(page.getByTestId('virt-platform-filter')).toHaveValue(eastPlatform.id)
    await expect(page.getByTestId('virt-range-7d')).toHaveAttribute('aria-pressed', 'true')

    // Browser Back restores previous cluster selection (`range-cluster-a`), then previous unscoped platform view!
    await page.goBack()
    await expect(page.getByTestId('virt-active-scope-bar')).toContainText('range-cluster-a')
    await expect(page.getByTestId('virt-active-scope-bar')).not.toContainText('esx-02.lab.internal')

    await page.goBack()
    await expect(page.getByTestId('virt-active-scope-bar')).toHaveCount(0)
    await expect(page.getByTestId('vm-row-vcenter-appliance')).toBeVisible()

    // Toolbar Settings link visible for admin and targets `/settings/virtualization`
    await expect(page.getByTestId('virt-settings-link')).toHaveAttribute(
      'href',
      '/settings/virtualization',
    )

    expect(external).toEqual([])
  })

  test('streams live SSE updates on completed poll without reload, supports VM sorting/filtering/CSV export/instance links/unmanaged markers, and restricts tenant users strictly to their own Provisioned VMs panel (c3, c4, c5)', async ({
    page,
    request,
  }) => {
    const external = trackExternalRequests(page)

    const adminAuth = await bearerSignIn(request, ADMIN_LOGIN, ADMIN_PASS)
    const operatorAuth = await bearerSignIn(request, OPERATOR_LOGIN, USER_PASS)
    const outsiderAuth = await bearerSignIn(request, OUTSIDER_LOGIN, USER_PASS)

    // Grant `virtualization.view` via a platform-wide custom role to `outsider` in `globex`
    // so we can verify zero cross-tenant leakage between `acme` and `globex` (c5, invariant 16)
    const roleResp = await request.post('/api/v1/rbac/roles?scope=platform', {
      headers: authHeaders(adminAuth.token),
      data: {
        id: 'globex_virt_viewer',
        description: 'Read-only tenant virtualization viewer',
        permissions: ['virtualization.view', 'dashboard.view'],
      },
    })
    expect([201, 409], await roleResp.text()).toContain(roleResp.status())
    const assignResp = await request.post('/api/v1/rbac/assignments?scope=platform', {
      headers: authHeaders(adminAuth.token),
      data: {
        user_id: outsiderAuth.userId,
        role: 'globex_virt_viewer',
        scope: 'tenant',
        tenant: 'globex',
      },
    })
    expect([201, 409], await assignResp.text()).toContain(assignResp.status())

    const platResp = await request.get('/api/v1/virtualization/platforms', {
      headers: authHeaders(adminAuth.token),
    })
    const platforms = ((await platResp.json()).items ?? []) as Array<{
      id: string
      kind: string
      name: string
    }>
    const mockPlatform = platforms.find((p) => p.kind === 'simulated')!
    expect(mockPlatform).toBeTruthy()

    // Open `/virtualization` as Platform Admin BEFORE any instances exist
    await page.goto('/sign-in')
    await signInViaUi(page, ADMIN_LOGIN, ADMIN_PASS)
    await page.goto('/virtualization')
    await expect(page.getByTestId('virtualization-view')).toBeVisible()
    await expect(page.getByTestId('vms-rollup-running')).toContainText('0 running provisioned VMs')

    // Launch two instances in `acme` via API, then trigger a backend poll (NO page reload!)
    const acmeLaunchA = await launchApprovedInstance(
      request,
      operatorAuth.token,
      'acme',
      'ACME Virt Scenario A',
      'ACME Provisioned Lab 01',
    )
    const acmeLaunchB = await launchApprovedInstance(
      request,
      operatorAuth.token,
      'acme',
      'ACME Virt Scenario B',
      'ACME Provisioned Lab 02',
    )

    try {
      const pollResp = await request.post(
        `/api/v1/virtualization/platforms/${mockPlatform.id}/poll`,
        {
          headers: authHeaders(adminAuth.token),
          data: {},
        },
      )
      expect(pollResp.ok(), await pollResp.text()).toBeTruthy()

      // Criterion 3: SSE stream updates `/virtualization` live without reloading!
      await expect(page.getByTestId('vms-rollup-running')).toContainText(
        '2 running provisioned VMs',
        { timeout: 12_000 },
      )
      await expect(page.getByTestId('virt-vms-panel')).toContainText('ACME Provisioned Lab 01')
      await expect(page.getByTestId('virt-vms-panel')).toContainText('ACME Provisioned Lab 02')

      // Criterion 4: Unmanaged rows are clearly marked for platform admin, and provisioned rows link to `/instances/:id`
      await expect(page.getByTestId('vm-unmanaged-badge-vcenter-appliance')).toBeVisible()
      await expect(page.getByTestId('vm-unmanaged-badge-nsx-manager-01')).toBeVisible()
      await expect(
        page.locator(`a[href="/instances/${acmeLaunchA.instanceId}"]`),
      ).toContainText('ACME Provisioned Lab 01')
      await expect(
        page.locator(`a[href="/instances/${acmeLaunchB.instanceId}"]`),
      ).toContainText('ACME Provisioned Lab 02')

      // Criterion 4: Ownership filter (`Provisioned only` vs `Unmanaged only`), Sorting, Search, and CSV Export
      await page.getByTestId('vms-managed-filter').selectOption('managed')
      await expect(page.getByTestId('vm-row-vcenter-appliance')).toHaveCount(0)
      await expect(page.getByTestId('virt-vms-panel')).toContainText('ACME Provisioned Lab 01')
      await expect(page.getByTestId('virt-vms-panel')).toContainText('ACME Provisioned Lab 02')

      // Sort by VM name ascending
      await page.getByTestId('vms-sort-name').click()
      await expect(page.locator('[data-testid="vms-table"] thead th').first()).toHaveAttribute(
        'aria-sort',
        'ascending',
      )

      // Export filtered provisioned VMs as CSV and verify downloaded content
      const downloadPromise = page.waitForEvent('download')
      await page.getByTestId('vms-export-csv-btn').click()
      const download = await downloadPromise
      expect(download.suggestedFilename()).toBe('virtualization-vms.csv')
      const downloadPath = await download.path()
      expect(downloadPath).toBeTruthy()
      const csvText = await fs.readFile(downloadPath!, 'utf-8')
      expect(csvText).toContain('ACME Provisioned Lab 01')
      expect(csvText).toContain('ACME Provisioned Lab 02')
      expect(csvText).not.toContain('vcenter-appliance')

      // Pre-scoped T80 deep link (`?tenant=globex&managed=managed&include_inactive=1`) scopes strictly to `globex` (0 VMs)!
      await page.goto('/virtualization?tenant=globex&managed=managed&include_inactive=1')
      await expect(page.getByTestId('virt-scope-badge')).toContainText('Tenant: globex')
      await expect(page.getByTestId('vms-include-inactive-toggle')).toHaveAttribute(
        'aria-checked',
        'true',
      )
      await expect(page.getByTestId('virt-vms-panel')).not.toContainText(
        'ACME Provisioned Lab 01',
      )
      await page.goto('/virtualization?tenant=acme&managed=managed&include_inactive=1')
      await expect(page.getByTestId('virt-scope-badge')).toContainText('Tenant: acme')
      await expect(page.getByTestId('virt-vms-panel')).toContainText('ACME Provisioned Lab 01')

      // Criterion 5 (Invariant 16): Sign in as non-admin tenant user `operator` (`acme`)
      await page.getByTestId('shell-user-menu').click()
      await page.getByTestId('shell-sign-out').click()
      await expect(page).toHaveURL(/\/sign-in$/)
      await signInViaUi(page, OPERATOR_LOGIN, USER_PASS)
      await page.goto('/virtualization')
      await expect(page.getByTestId('virtualization-view')).toBeVisible()

      // Sees ONLY the Provisioned VMs panel for `acme` — zero admin panels, zero unmanaged VMs!
      await expect(page.getByTestId('virt-vms-panel')).toBeVisible()
      await expect(page.getByTestId('virt-vms-panel')).toContainText('ACME Provisioned Lab 01')
      await expect(page.getByTestId('virt-vms-panel')).toContainText('ACME Provisioned Lab 02')
      await expect(page.getByTestId('virt-vms-panel')).not.toContainText('vcenter-appliance')
      await expect(page.getByTestId('virt-assets-tree-panel')).toHaveCount(0)
      await expect(page.getByTestId('virt-asset-summary-panel')).toHaveCount(0)
      await expect(page.getByTestId('virt-capacity-panel')).toHaveCount(0)
      await expect(page.getByTestId('virt-utilization-panel')).toHaveCount(0)
      await expect(page.getByTestId('virt-events-panel')).toHaveCount(0)
      await expect(page.getByTestId('virt-issues-panel')).toHaveCount(0)
      await expect(page.getByTestId('virt-poll-now-btn')).toHaveCount(0)
      await expect(page.getByTestId('virt-settings-link')).toHaveCount(0)
      await expect(page.getByTestId('vms-managed-filter')).toHaveCount(0)

      // Accessibility check in both themes on tenant restricted view
      await assertAccessible(page)
      await page.getByTestId('shell-user-menu').click()
      await page.getByTestId('theme-toggle').click()
      await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
      await assertAccessible(page)
      await page.getByTestId('shell-user-menu').click()
      await page.getByTestId('theme-toggle').click()

      // Cross-tenant check: `outsider` in `globex` with `virtualization.view` sees 0 VMs and zero `acme` data!
      await page.getByTestId('shell-user-menu').click()
      await page.getByTestId('shell-sign-out').click()
      await expect(page).toHaveURL(/\/sign-in$/)
      await signInViaUi(page, OUTSIDER_LOGIN, USER_PASS)
      await page.goto('/virtualization')
      await expect(page.getByTestId('virtualization-view')).toBeVisible()
      await expect(page.getByTestId('vms-rollup-running')).toContainText(
        '0 running provisioned VMs',
      )
      await expect(page.getByTestId('virt-vms-panel')).not.toContainText(
        'ACME Provisioned Lab 01',
      )
      await expect(page.getByTestId('virt-vms-panel')).not.toContainText('vcenter-appliance')
      await expect(page.getByTestId('virt-capacity-panel')).toHaveCount(0)
    } finally {
      await request.post(`/api/v1/instances/${acmeLaunchA.instanceId}/teardown`, {
        headers: authHeaders(operatorAuth.token, 'acme'),
        data: { reason: 'T79 e2e cleanup' },
      })
      await request.post(`/api/v1/instances/${acmeLaunchB.instanceId}/teardown`, {
        headers: authHeaders(operatorAuth.token, 'acme'),
        data: { reason: 'T79 e2e cleanup' },
      })
      await request.post(`/api/v1/virtualization/platforms/${mockPlatform.id}/poll`, {
        headers: authHeaders(adminAuth.token),
        data: {},
      })
    }

    expect(external).toEqual([])
  })

  test('renders explicit edge states (no_platforms, monitoring_off, no_data, stale/unreachable with last good poll) and stays responsive & paginated at 500 ESXi hosts and 10,000 VMs (c3, c6, c7)', async ({
    page,
  }) => {
    await page.goto('/sign-in')
    await signInViaUi(page, ADMIN_LOGIN, ADMIN_PASS)
    await expect(page).toHaveURL(/\/dashboard\/?$/)

    type MockScenarioMode = 'no_platforms' | 'monitoring_off' | 'no_data' | 'scale_and_stale'
    let currentMode: MockScenarioMode = 'no_platforms'

    const fiveHundredHosts = Array.from({ length: 500 }, (_, i) => ({
      platform_id: 'vpl_mega',
      platform_name: 'mega-vcenter',
      platform_kind: 'vcenter',
      simulated: false,
      name: `esx-${String(i + 1).padStart(3, '0')}.corp.internal`,
      datacenter: 'dc-mega',
      cluster: 'cluster-mega',
      standalone: false,
      connection_state: 'connected',
      power_state: 'powered_on',
      maintenance_mode: false,
      esxi_version: '8.0.2',
      cpu_model: 'AMD EPYC 9654',
      cpu_sockets: 2,
      physical_cores: 32,
      logical_threads: 64,
      cpu_capacity_mhz: 96_000,
      cpu_used_mhz: 48_000,
      cpu_usage_percent: 50.0,
      memory_total_mb: 262_144,
      memory_used_mb: 131_072,
      memory_usage_percent: 50.0,
      uptime_seconds: 86_400 * 45,
      running_vms: 20,
      total_vms: 20,
    }))

    await page.route('**/api/v1/virtualization/**', async (route) => {
      const url = new URL(route.request().url())
      const path = url.pathname

      if (path.endsWith('/stream')) {
        await route.fulfill({
          status: 200,
          contentType: 'text/event-stream',
          body: 'retry: 5000\n\n',
        })
        return
      }

      if (currentMode === 'no_platforms') {
        if (path.endsWith('/summary')) {
          await route.fulfill({
            status: 200,
            contentType: 'application/json',
            body: JSON.stringify({
              scope: 'platform',
              tenant: null,
              monitoring_enabled: false,
              has_platforms: false,
              has_data: false,
              simulated: false,
              status: 'no_platforms',
              last_seq: 0,
              overall: null,
              by_platform_type: [],
              by_platform: [],
              provisioned_vms: {
                vm_count: 0,
                running_vm_count: 0,
                powered_off_vm_count: 0,
                suspended_vm_count: 0,
                running_vcpu: 0,
                running_memory_mb: 0,
                running_storage_used_bytes: 0,
                running_storage_provisioned_bytes: 0,
              },
            }),
          })
          return
        }
        if (path.endsWith('/tree')) {
          await route.fulfill({
            status: 200,
            contentType: 'application/json',
            body: JSON.stringify({ monitoring_enabled: false, has_platforms: false, nodes: [] }),
          })
          return
        }
        if (path.endsWith('/platforms') || path.endsWith('/vms') || path.endsWith('/hosts')) {
          await route.fulfill({
            status: 200,
            contentType: 'application/json',
            body: JSON.stringify({
              items: [],
              count: 0,
              total: 0,
              limit: 25,
              offset: 0,
              next_offset: null,
            }),
          })
          return
        }
      }

      if (currentMode === 'monitoring_off' || currentMode === 'no_data') {
        const monOn = currentMode === 'no_data'
        if (path.endsWith('/summary')) {
          await route.fulfill({
            status: 200,
            contentType: 'application/json',
            body: JSON.stringify({
              scope: 'platform',
              tenant: null,
              monitoring_enabled: monOn,
              has_platforms: true,
              has_data: false,
              simulated: false,
              status: monOn ? 'no_data' : 'monitoring_off',
              last_seq: 1,
              overall: null,
              by_platform_type: [],
              by_platform: [
                {
                  platform_id: 'vpl_pending',
                  name: 'pending-vcenter',
                  kind: 'vcenter',
                  simulated: false,
                  status: 'no_data',
                  has_data: false,
                  reserved_vcpu: 0,
                  reserved_memory_mb: 0,
                  reserved_storage_gb: 0,
                  summary: {
                    platform_count: 1,
                    vcenter_count: 1,
                    simulated_count: 0,
                    datacenter_count: 0,
                    cluster_count: 0,
                    resource_pool_count: 0,
                    host_count: 0,
                    clustered_host_count: 0,
                    standalone_host_count: 0,
                    connected_host_count: 0,
                    datastore_count: 0,
                    vm_count: 0,
                    running_vm_count: 0,
                    physical_cores: 0,
                    cpu_capacity_mhz: 0,
                    cpu_used_mhz: 0,
                    cpu_usage_percent: 0,
                    memory_capacity_mb: 0,
                    memory_used_mb: 0,
                    memory_usage_percent: 0,
                    storage_capacity_bytes: 0,
                    storage_used_bytes: 0,
                    storage_free_bytes: 0,
                    storage_used_percent: 0,
                    last_poll_at: null,
                    last_good_poll_at: null,
                  },
                },
              ],
              provisioned_vms: {
                vm_count: 0,
                running_vm_count: 0,
                powered_off_vm_count: 0,
                suspended_vm_count: 0,
                running_vcpu: 0,
                running_memory_mb: 0,
                running_storage_used_bytes: 0,
                running_storage_provisioned_bytes: 0,
              },
            }),
          })
          return
        }
        if (path.endsWith('/tree')) {
          await route.fulfill({
            status: 200,
            contentType: 'application/json',
            body: JSON.stringify({
              monitoring_enabled: monOn,
              has_platforms: true,
              nodes: [
                {
                  id: 'kind:vcenter',
                  label: 'vCenter',
                  node_type: 'platform_type',
                  status: 'neutral',
                  status_label: 'no_data',
                  simulated: false,
                  kind: 'vcenter',
                  platform_id: null,
                  datacenter: null,
                  cluster: null,
                  host: null,
                  host_count: 0,
                  vm_count: 0,
                  running_vm_count: 0,
                  children: [],
                },
              ],
            }),
          })
          return
        }
        if (path.endsWith('/platforms')) {
          await route.fulfill({
            status: 200,
            contentType: 'application/json',
            body: JSON.stringify({
              items: [
                {
                  id: 'vpl_pending',
                  name: 'pending-vcenter',
                  kind: 'vcenter',
                  source: 'connection',
                  connection_id: 'con_p',
                  linked_site: null,
                  endpoint: 'vc-pending.internal',
                  visibility: 'platform_admins',
                  shared_with: [],
                  polling_interval_seconds: 300,
                  uses_default_interval: true,
                  metric_groups: {
                    capacity: true,
                    vm_inventory: true,
                    utilization_history: true,
                    alarms_and_events: true,
                  },
                  enabled: true,
                  real_vcenter_opted_in: true,
                  simulated: false,
                  status: 'no_data',
                  last_poll_at: null,
                  last_poll_duration_ms: null,
                  last_good_poll_at: null,
                  missed_polls: 0,
                  last_error_code: null,
                  product_version: null,
                  last_probe: null,
                  has_data: false,
                  cluster_count: 0,
                  host_count: 0,
                  connected_host_count: 0,
                  datastore_count: 0,
                  vm_count: 0,
                  running_vm_count: 0,
                  deletable: true,
                  revision: 1,
                  created_at: '2026-12-07T10:00:00Z',
                  updated_at: '2026-12-07T10:00:00Z',
                  created_by: 'usr_admin',
                },
              ],
              count: 1,
              total: 1,
              limit: 200,
              offset: 0,
              next_offset: null,
            }),
          })
          return
        }
      }

      if (currentMode === 'scale_and_stale') {
        const megaRollup = {
          platform_count: 1,
          vcenter_count: 1,
          simulated_count: 0,
          datacenter_count: 1,
          cluster_count: 1,
          resource_pool_count: 10,
          host_count: 500,
          clustered_host_count: 500,
          standalone_host_count: 0,
          connected_host_count: 500,
          datastore_count: 24,
          vm_count: 10_000,
          running_vm_count: 10_000,
          physical_cores: 16_000,
          cpu_capacity_mhz: 48_000_000,
          cpu_used_mhz: 24_000_000,
          cpu_usage_percent: 50.0,
          memory_capacity_mb: 131_072_000,
          memory_used_mb: 65_536_000,
          memory_usage_percent: 50.0,
          storage_capacity_bytes: 900 * 1024 ** 4,
          storage_used_bytes: 450 * 1024 ** 4,
          storage_free_bytes: 450 * 1024 ** 4,
          storage_used_percent: 50.0,
          last_poll_at: '2026-12-07T12:15:00Z',
          last_good_poll_at: '2026-12-07T11:45:00Z',
        }
        if (path.endsWith('/summary')) {
          await route.fulfill({
            status: 200,
            contentType: 'application/json',
            body: JSON.stringify({
              scope: 'platform',
              tenant: null,
              monitoring_enabled: true,
              has_platforms: true,
              has_data: true,
              simulated: false,
              status: 'unreachable',
              last_seq: 10,
              overall: megaRollup,
              by_platform_type: [
                {
                  kind: 'vcenter',
                  label: 'vCenter',
                  simulated: false,
                  summary: megaRollup,
                },
              ],
              by_platform: [
                {
                  platform_id: 'vpl_mega',
                  name: 'mega-vcenter',
                  kind: 'vcenter',
                  simulated: false,
                  status: 'unreachable',
                  has_data: true,
                  reserved_vcpu: 4000,
                  reserved_memory_mb: 16_384_000,
                  reserved_storage_gb: 80_000,
                  summary: megaRollup,
                },
              ],
              provisioned_vms: {
                vm_count: 10_000,
                running_vm_count: 10_000,
                powered_off_vm_count: 0,
                suspended_vm_count: 0,
                running_vcpu: 40_000,
                running_memory_mb: 81_920_000,
                running_storage_used_bytes: 180_000 * 1024 ** 3,
                running_storage_provisioned_bytes: 400_000 * 1024 ** 3,
              },
            }),
          })
          return
        }
        if (path.endsWith('/platforms')) {
          await route.fulfill({
            status: 200,
            contentType: 'application/json',
            body: JSON.stringify({
              items: [
                {
                  id: 'vpl_mega',
                  name: 'mega-vcenter',
                  kind: 'vcenter',
                  source: 'connection',
                  connection_id: 'con_mega',
                  linked_site: null,
                  endpoint: 'mega-vc.corp.internal',
                  visibility: 'all_tenants',
                  shared_with: ['acme'],
                  polling_interval_seconds: 300,
                  uses_default_interval: true,
                  metric_groups: {
                    capacity: true,
                    vm_inventory: true,
                    utilization_history: true,
                    alarms_and_events: true,
                  },
                  enabled: true,
                  real_vcenter_opted_in: true,
                  simulated: false,
                  status: 'unreachable',
                  last_poll_at: '2026-12-07T12:15:00Z',
                  last_poll_duration_ms: 5000,
                  last_good_poll_at: '2026-12-07T11:45:00Z',
                  missed_polls: 3,
                  last_error_code: 'connection_refused',
                  product_version: '8.0.2',
                  last_probe: null,
                  has_data: true,
                  cluster_count: 1,
                  host_count: 500,
                  connected_host_count: 500,
                  datastore_count: 24,
                  vm_count: 10_000,
                  running_vm_count: 10_000,
                  deletable: true,
                  revision: 4,
                  created_at: '2026-12-07T00:00:00Z',
                  updated_at: '2026-12-07T12:15:00Z',
                  created_by: 'usr_admin',
                },
              ],
              count: 1,
              total: 1,
              limit: 200,
              offset: 0,
              next_offset: null,
            }),
          })
          return
        }
        if (path.endsWith('/tree')) {
          await route.fulfill({
            status: 200,
            contentType: 'application/json',
            body: JSON.stringify({
              monitoring_enabled: true,
              has_platforms: true,
              nodes: [
                {
                  id: 'kind:vcenter',
                  label: 'vCenter',
                  node_type: 'platform_type',
                  status: 'danger',
                  status_label: 'unreachable',
                  simulated: false,
                  kind: 'vcenter',
                  platform_id: null,
                  datacenter: null,
                  cluster: null,
                  host: null,
                  host_count: 500,
                  vm_count: 10_000,
                  running_vm_count: 10_000,
                  children: [
                    {
                      id: 'platform:vpl_mega',
                      label: 'mega-vcenter',
                      node_type: 'platform',
                      status: 'danger',
                      status_label: 'unreachable',
                      simulated: false,
                      kind: 'vcenter',
                      platform_id: 'vpl_mega',
                      datacenter: null,
                      cluster: null,
                      host: null,
                      host_count: 500,
                      vm_count: 10_000,
                      running_vm_count: 10_000,
                      children: [
                        {
                          id: 'datacenter:vpl_mega:dc-mega',
                          label: 'dc-mega',
                          node_type: 'datacenter',
                          status: 'ok',
                          status_label: 'ok',
                          simulated: false,
                          kind: 'vcenter',
                          platform_id: 'vpl_mega',
                          datacenter: 'dc-mega',
                          cluster: null,
                          host: null,
                          host_count: 500,
                          vm_count: 10_000,
                          running_vm_count: 10_000,
                          children: [
                            {
                              id: 'cluster:vpl_mega:dc-mega:cluster-mega',
                              label: 'cluster-mega',
                              node_type: 'cluster',
                              status: 'ok',
                              status_label: 'ok',
                              simulated: false,
                              kind: 'vcenter',
                              platform_id: 'vpl_mega',
                              datacenter: 'dc-mega',
                              cluster: 'cluster-mega',
                              host: null,
                              host_count: 500,
                              vm_count: 10_000,
                              running_vm_count: 10_000,
                              children: fiveHundredHosts.map((h) => ({
                                id: `host:vpl_mega:dc-mega:cluster-mega:${h.name}`,
                                label: h.name,
                                node_type: 'host',
                                status: 'ok',
                                status_label: 'connected',
                                simulated: false,
                                kind: 'vcenter',
                                platform_id: 'vpl_mega',
                                datacenter: 'dc-mega',
                                cluster: 'cluster-mega',
                                host: h.name,
                                host_count: 1,
                                vm_count: 20,
                                running_vm_count: 20,
                                children: [],
                              })),
                            },
                          ],
                        },
                      ],
                    },
                  ],
                },
              ],
            }),
          })
          return
        }
        if (path.endsWith('/hosts')) {
          const limit = Number(url.searchParams.get('limit') || 10)
          const offset = Number(url.searchParams.get('offset') || 0)
          const slice = fiveHundredHosts.slice(offset, offset + limit)
          await route.fulfill({
            status: 200,
            contentType: 'application/json',
            body: JSON.stringify({
              items: slice,
              count: slice.length,
              total: 500,
              limit,
              offset,
              next_offset: offset + slice.length < 500 ? offset + slice.length : null,
            }),
          })
          return
        }
        if (path.endsWith('/vms')) {
          const limit = Number(url.searchParams.get('limit') || 25)
          const offset = Number(url.searchParams.get('offset') || 0)
          const items = Array.from(
            { length: Math.min(limit, Math.max(0, 10_000 - offset)) },
            (_, idx) => {
              const num = offset + idx + 1
              return {
                moid: `vm-${num}`,
                name: `mega-vm-${String(num).padStart(5, '0')}`,
                power_state: 'powered_on',
                folder_path: '/dc-mega/vm/cyber-range/res_mega',
                datacenter: 'dc-mega',
                cluster: 'cluster-mega',
                host: `esx-${String(((num - 1) % 500) + 1).padStart(3, '0')}.corp.internal`,
                resource_pool: 'rp-mega',
                vcpu: 4,
                memory_mb: 8192,
                storage_provisioned_bytes: 40 * 1024 ** 3,
                storage_used_bytes: 20 * 1024 ** 3,
                powered_on_since: '2026-12-07T08:00:00Z',
                running_seconds: 14_400,
                guest_os_family: 'linuxGuest',
                tools_status: 'running',
                managed: true,
                platform_id: 'vpl_mega',
                platform_name: 'mega-vcenter',
                platform_kind: 'vcenter',
                simulated: false,
                instance_id: 'ins_mega01',
                instance_title: 'Mega Scale Range',
                instance_state: 'active',
                tenant: 'acme',
                owner: 'operator',
                scenario_id: 'scn_mega01',
                scenario_title: 'Mega Topology',
              }
            },
          )
          await route.fulfill({
            status: 200,
            contentType: 'application/json',
            body: JSON.stringify({
              items,
              count: items.length,
              total: 10_000,
              limit,
              offset,
              next_offset: offset + items.length < 10_000 ? offset + items.length : null,
            }),
          })
          return
        }
      }

      if (path.endsWith('/utilization')) {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            range: '24h',
            granularity: 'raw',
            history_days: 30,
            window_start: '2026-12-06T12:00:00Z',
            window_end: '2026-12-07T12:00:00Z',
            subject_kind: 'cluster',
            cpu_series: [],
            memory_series: [],
            datastore_series: [],
          }),
        })
        return
      }
      if (path.endsWith('/issues')) {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            thresholds: {
              host_cpu_percent: 90,
              host_memory_percent: 90,
              datastore_used_percent: 85,
            },
            total_issues: 0,
            counts_by_severity: { error: 0, warning: 0, info: 0 },
            rules: [],
            items: [],
          }),
        })
        return
      }
      if (path.endsWith('/events')) {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            items: [],
            counters: { error: 0, warning: 0, info: 0, total: 0 },
            alarms: [],
            alarm_counters: { error: 0, warning: 0, total: 0 },
            count: 0,
            total: 0,
            limit: 10,
            offset: 0,
            next_offset: null,
          }),
        })
        return
      }
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ items: [], count: 0, total: 0, limit: 25, offset: 0, next_offset: null }),
      })
    })

    // (a) No platforms state
    currentMode = 'no_platforms'
    await page.goto('/virtualization')
    await expect(page.getByTestId('virt-state-no-platforms')).toBeVisible()
    await expect(page.getByTestId('virt-add-platform-link')).toHaveAttribute(
      'href',
      '/settings/virtualization/new',
    )
    await assertAccessible(page)

    // (b) Monitoring switched off state (links to `/settings/monitoring-polling`)
    currentMode = 'monitoring_off'
    await page.reload()
    await expect(page.getByTestId('virt-state-monitoring-off')).toBeVisible()
    await expect(page.getByTestId('virt-monitoring-settings-link')).toHaveAttribute(
      'href',
      '/settings/monitoring-polling',
    )
    await assertAccessible(page)

    // (c) Before first poll (`no_data`) — zeros are never presented as measurements
    currentMode = 'no_data'
    await page.reload()
    await expect(page.getByTestId('virt-state-no-data')).toBeVisible()
    await expect(page.getByTestId('capacity-no-data-vpl_pending')).toBeVisible()
    await assertAccessible(page)

    // (d) Unreachable/stale platform showing Last good poll + 500 ESXi hosts + 10,000 VMs paginated usability!
    currentMode = 'scale_and_stale'
    await page.reload()
    await expect(page.getByTestId('virt-state-degraded')).toContainText(
      'Last good poll: 2026-12-07 11:45:00 UTC',
    )
    await expect(page.getByTestId('capacity-last-good-poll-vpl_mega')).toContainText(
      'Last good poll: 2026-12-07 11:45:00 UTC',
    )
    await expect(page.getByTestId('capacity-last-good-poll-vpl_mega')).toContainText(
      'connection_refused',
    )
    // Non-simulated real platform must NOT carry Simulated badges
    await expect(page.getByTestId('virt-capacity-simulated-badge')).toHaveCount(0)

    // Expand 500-host table -> paginated cleanly at 10 rows per page!
    await page.getByTestId('capacity-hosts-toggle-vpl_mega').click()
    await expect(page.getByTestId('capacity-hosts-summary-vpl_mega')).toContainText(
      'Showing 1–10 of 500 hosts',
    )
    await expect(
      page.locator('[data-testid="capacity-hosts-table-vpl_mega"] tbody tr'),
    ).toHaveCount(10)
    await page.getByTestId('capacity-hosts-next-vpl_mega').click()
    await expect(page.getByTestId('capacity-hosts-summary-vpl_mega')).toContainText(
      'Showing 11–20 of 500 hosts',
    )
    await expect(page.getByTestId('capacity-host-row-esx-011.corp.internal')).toBeVisible()

    // 10,000-VM table -> paginated cleanly at 25 rows per page!
    await expect(page.getByTestId('vms-showing-summary')).toContainText(
      'Showing 1–25 of 10,000 VMs',
    )
    await expect(page.locator('[data-testid="vms-table"] tbody tr')).toHaveCount(25)
    await page.getByTestId('vms-next-page').click()
    await expect(page.getByTestId('vms-showing-summary')).toContainText(
      'Showing 26–50 of 10,000 VMs',
    )
    await expect(page.getByTestId('vm-row-mega-vm-00026')).toBeVisible()

    await assertAccessible(page)
  })
})
