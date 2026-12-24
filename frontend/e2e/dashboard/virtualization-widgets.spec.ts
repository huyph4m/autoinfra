import AxeBuilder from '@axe-core/playwright'
import { type APIRequestContext, type Page, expect, test } from '@playwright/test'

const ADMIN_LOGIN = 'admin'
const ADMIN_PASS = 'Correct-Horse-9-Battery'
const OPERATOR_LOGIN = 'operator'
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

async function createApprovedRangeScenario(
  request: APIRequestContext,
  token: string,
  tenant: string,
  title: string,
  cohortSize: number,
): Promise<string> {
  const createResp = await request.post('/api/v1/scenarios', {
    headers: authHeaders(token, tenant),
    data: {
      title,
      template_id: 'trainee-sandbox',
      variables: { cohort_size: cohortSize },
    },
  })
  expect(createResp.status(), await createResp.text()).toBe(201)
  const created = await createResp.json()
  const scenarioId = created.id as string

  const submitResp = await request.post(`/api/v1/scenarios/${scenarioId}/submit`, {
    headers: authHeaders(token, tenant),
    data: {},
  })
  expect(submitResp.ok(), await submitResp.text()).toBeTruthy()

  const approveResp = await request.post(`/api/v1/scenarios/${scenarioId}/approve`, {
    headers: authHeaders(token, tenant),
    data: {},
  })
  expect(approveResp.ok(), await approveResp.text()).toBeTruthy()
  return scenarioId
}

async function launchInstance(
  request: APIRequestContext,
  token: string,
  tenant: string,
  scenarioId: string,
  title: string,
): Promise<{ id: string; reservationId: string }> {
  const start = new Date(Date.now() + 1_000)
  const end = new Date(start.getTime() + 4 * 3600 * 1000)
  const resp = await request.post('/api/v1/instances', {
    headers: authHeaders(token, tenant),
    data: {
      scenario_id: scenarioId,
      title,
      window: {
        start: start.toISOString(),
        end: end.toISOString(),
      },
      variables: {},
    },
  })
  expect(resp.status(), await resp.text()).toBe(202)
  const inst = (await resp.json()).instance as { id: string; reservation_id: string }
  return { id: inst.id, reservationId: inst.reservation_id }
}

test.describe('T80 Operations Dashboard Virtualization Widgets (Amendment A4.5)', () => {
  test('matches API figures on seeded fixture, renders capacity meters + expandable hosts + VM toggle/sort/links, updates live on launch/poll/teardown without reload, enforces tenant isolation & admin filter, and passes WCAG A/AA in light & dark themes (Criteria 1–6)', async ({
    page,
    request,
  }) => {
    const external = trackExternalRequests(page)
    const adminAuth = await bearerSignIn(request, ADMIN_LOGIN, ADMIN_PASS)
    const operatorAuth = await bearerSignIn(request, OPERATOR_LOGIN, USER_PASS)

    const createdInstances: Array<{ id: string; token: string; tenant: string }> = []

    try {
      // Sign in via UI as platform administrator -> lands on `/dashboard`
      await page.goto('/sign-in')
      await signInViaUi(page, ADMIN_LOGIN, ADMIN_PASS)
      await expect(page).toHaveURL(/\/dashboard\/?$/)
      await expect(page.getByTestId('dashboard-view')).toBeVisible()

      // Criterion 1 & 2: Verify Widget 1 (`Virtualization capacity`) parity against `GET /api/v1/dashboard`
      const initialApi = await (
        await request.get('/api/v1/dashboard', { headers: authHeaders(adminAuth.token) })
      ).json()
      expect(initialApi.virtualization_capacity).toBeTruthy()
      const platforms = initialApi.virtualization_capacity.platforms as Array<{
        platform_id: string
        name: string
        kind: string
        simulated: boolean
        status: string
        hosts_connected: number
        hosts_total: number
        vms_running: number
        vms_total: number
        cpu_used_mhz: number
        cpu_capacity_mhz: number
        memory_used_mb: number
        memory_capacity_mb: number
        storage_used_bytes: number
        storage_capacity_bytes: number
        hosts: Array<{
          name: string
          state: string
          physical_cores: number
          cpu_usage_percent: number
          memory_usage_percent: number
          running_vms: number
          uptime_seconds: number
        }>
      }>

      const capWidget = page.getByTestId('virt-capacity-widget')
      await expect(capWidget).toBeVisible()
      await expect(page.getByTestId('virt-capacity-open-link')).toHaveAttribute(
        'href',
        '/virtualization',
      )

      const eastPlatform = platforms.find((p) => p.name === 'lab-east vCenter')!
      const mockPlatform = platforms.find((p) => p.kind === 'simulated')!
      expect(eastPlatform).toBeTruthy()
      expect(mockPlatform).toBeTruthy()

      for (const plat of [eastPlatform, mockPlatform]) {
        const card = page.getByTestId(`virt-platform-card-${plat.platform_id}`)
        await expect(card).toBeVisible()
        await expect(card).toContainText(plat.name)
        await expect(page.getByTestId(`virt-platform-status-${plat.platform_id}`)).toContainText(
          'OK',
        )
        await expect(page.getByTestId(`virt-platform-kind-${plat.platform_id}`)).toContainText(
          plat.kind === 'vcenter' ? 'vCenter' : 'Simulated',
        )
        if (plat.simulated) {
          await expect(
            page.getByTestId(`virt-platform-simulated-${plat.platform_id}`),
          ).toContainText('Simulated')
        }
        await expect(page.getByTestId(`virt-platform-link-${plat.platform_id}`)).toHaveAttribute(
          'href',
          `/virtualization?platform=${encodeURIComponent(plat.platform_id)}`,
        )
        await expect(page.getByTestId(`virt-meter-cpu-${plat.platform_id}`)).toContainText(
          `${plat.cpu_used_mhz} MHz of ${plat.cpu_capacity_mhz} MHz`,
        )
        await expect(page.getByTestId(`virt-meter-memory-${plat.platform_id}`)).toContainText(
          `${plat.memory_used_mb} MB of ${plat.memory_capacity_mb} MB`,
        )
        await expect(page.getByTestId(`virt-meter-storage-${plat.platform_id}`)).toContainText(
          `${plat.storage_used_bytes} B of ${plat.storage_capacity_bytes} B`,
        )
        await expect(
          page.getByTestId(`virt-platform-hosts-count-${plat.platform_id}`),
        ).toContainText(`Hosts ${plat.hosts_connected} of ${plat.hosts_total} connected`)
        await expect(
          page.getByTestId(`virt-platform-vms-count-${plat.platform_id}`),
        ).toContainText(`VMs ${plat.vms_running} running of ${plat.vms_total}`)
      }

      // Criterion 2 & 6: Expand `lab-east vCenter` host list via keyboard and verify every host column
      const eastHostsToggle = page.getByTestId(`virt-hosts-toggle-${eastPlatform.platform_id}`)
      await expect(eastHostsToggle).toHaveAttribute('aria-expanded', 'false')
      await eastHostsToggle.focus()
      await page.keyboard.press('Enter')
      await expect(eastHostsToggle).toHaveAttribute('aria-expanded', 'true')

      const eastHostsTable = page.getByTestId(`virt-hosts-table-${eastPlatform.platform_id}`)
      await expect(eastHostsTable).toBeVisible()
      await expect(
        page.getByTestId(`virt-host-row-${eastPlatform.platform_id}-esx-01.lab.internal`),
      ).toContainText('esx-01.lab.internal')
      await expect(
        page.getByTestId(`virt-host-row-${eastPlatform.platform_id}-esx-01.lab.internal`),
      ).toContainText('Connected')
      await expect(
        page.getByTestId(`virt-host-row-${eastPlatform.platform_id}-esx-01.lab.internal`),
      ).toContainText('32')
      await expect(
        page.getByTestId(`virt-host-row-${eastPlatform.platform_id}-esx-01.lab.internal`),
      ).toContainText('42%')
      await expect(
        page.getByTestId(`virt-host-row-${eastPlatform.platform_id}-esx-01.lab.internal`),
      ).toContainText('58%')
      await expect(
        page.getByTestId(`virt-host-row-${eastPlatform.platform_id}-esx-01.lab.internal`),
      ).toContainText('61d')
      await expect(
        page.getByTestId(`virt-host-row-${eastPlatform.platform_id}-esx-03.lab.internal`),
      ).toContainText('Maintenance')
      await expect(
        page.getByTestId(`virt-host-row-${eastPlatform.platform_id}-esx-03.lab.internal`),
      ).toContainText('20d')

      // Decision D21: vCenter platform card never calls a vCenter a "tenant"
      const capText = (await capWidget.textContent()) ?? ''
      expect(capText.toLowerCase()).not.toContain('tenant')

      // Criterion 4: Launch ACME instance WITHOUT reloading `/dashboard` -> live SSE updates both widgets!
      const acmeScenarioId = await createApprovedRangeScenario(
        request,
        operatorAuth.token,
        'acme',
        'ACME Virt Scenario',
        1,
      )
      const acmeRunInst = await launchInstance(
        request,
        operatorAuth.token,
        'acme',
        acmeScenarioId,
        'ACME Virt Running 01',
      )
      createdInstances.push({ id: acmeRunInst.id, token: operatorAuth.token, tenant: 'acme' })

      // Without reloading, Widget 2 updates live to running VMs and Widget 1 updates non-zero reservation marker!
      await expect(page.getByTestId('prov-vms-table')).toContainText('ACME Virt Running 01', {
        timeout: 10_000,
      })

      const afterFirstLaunchApi = await (
        await request.get('/api/v1/dashboard', { headers: authHeaders(adminAuth.token) })
      ).json()
      const acmeRunningVmCount = afterFirstLaunchApi.provisioned_vms.running as number
      expect(acmeRunningVmCount).toBeGreaterThan(0)
      await expect(page.getByTestId('prov-vms-running-count')).toContainText(
        `${acmeRunningVmCount} running`,
      )

      const targetPlatformId = afterFirstLaunchApi.provisioned_vms.items[0].platform_id as string
      const targetFirstPlat = (
        afterFirstLaunchApi.virtualization_capacity.platforms as Array<{
          platform_id: string
          reserved_vcpu: number
          reserved_cpu_mhz: number
        }>
      ).find((p) => p.platform_id === targetPlatformId)!
      expect(targetFirstPlat.reserved_vcpu).toBeGreaterThan(0)
      expect(targetFirstPlat.reserved_cpu_mhz).toBeGreaterThan(0)
      await expect(page.getByTestId(`virt-meter-cpu-${targetPlatformId}`)).toContainText(
        `Reserved ${targetFirstPlat.reserved_cpu_mhz} MHz`,
      )
      await expect(page.getByTestId(`virt-meter-cpu-${targetPlatformId}`)).toContainText(
        `Reserved ${targetFirstPlat.reserved_vcpu} vCPU`,
      )
      await expect(
        page.getByTestId(`virt-meter-cpu-${targetPlatformId}`).getByTestId('meter-marker'),
      ).toHaveCount(1)


      const acmeSuspInst = await launchInstance(
        request,
        operatorAuth.token,
        'acme',
        acmeScenarioId,
        'ACME Virt Suspended 02',
      )
      createdInstances.push({ id: acmeSuspInst.id, token: operatorAuth.token, tenant: 'acme' })

      // Reservation window starts 1s after launch; suspend is only allowed inside it
      await page.waitForTimeout(1_600)
      const suspendResp = await request.post(`/api/v1/instances/${acmeSuspInst.id}/suspend`, {
        headers: authHeaders(operatorAuth.token, 'acme'),
      })
      expect(suspendResp.status(), await suspendResp.text()).toBe(202)

      await page.waitForTimeout(500)

      // Criterion 4: Trigger an explicit platform poll (`POST /virtualization/platforms/{id}/poll`) ->
      // SSE `event: virtualization` updates Widget 1's observed CPU/Memory meters & host running VMs without reload!
      const pollResp = await request.post(
        `/api/v1/virtualization/platforms/${targetPlatformId}/poll`,
        {
          headers: authHeaders(adminAuth.token),
          data: {},
        },
      )
      expect(pollResp.ok(), await pollResp.text()).toBeTruthy()

      const afterPollApi = await (
        await request.get('/api/v1/dashboard', { headers: authHeaders(adminAuth.token) })
      ).json()
      const mockAfterPoll = (
        afterPollApi.virtualization_capacity.platforms as Array<{
          platform_id: string
          cpu_used_mhz: number
          cpu_capacity_mhz: number
          memory_used_mb: number
          memory_capacity_mb: number
          vms_running: number
          vms_total: number
        }>
      ).find((p) => p.platform_id === targetPlatformId)!
      expect(mockAfterPoll.cpu_used_mhz).toBeGreaterThan(0)

      await expect(page.getByTestId(`virt-meter-cpu-${targetPlatformId}`)).toContainText(
        `${mockAfterPoll.cpu_used_mhz} MHz of ${mockAfterPoll.cpu_capacity_mhz} MHz`,
        { timeout: 10_000 },
      )
      await expect(page.getByTestId('prov-vms-running-vcpu')).toContainText(
        `${afterPollApi.provisioned_vms.running_vcpu} vCPU`,
      )
      await expect(
        page.getByTestId(`virt-platform-vms-count-${targetPlatformId}`),
      ).toContainText(
        `VMs ${mockAfterPoll.vms_running} running of ${mockAfterPoll.vms_total}`,
      )

      // Criterion 3: Verify Widget 2 (`Provisioned VMs`) columns, default running-only toggle, running_seconds desc sort, and View all link
      const vmTable = page.getByTestId('prov-vms-table')
      await expect(page.getByTestId('prov-vms-col-tenant')).toBeVisible()
      await expect(vmTable).toContainText('ACME Virt Running 01')

      // Suspended instance's VMs are hidden by default while switch is OFF!
      await expect(vmTable).not.toContainText('ACME Virt Suspended 02')
      await expect(vmTable).toContainText(`/vm/cyber-range/${acmeRunInst.reservationId}`)
      await expect(vmTable).toContainText('Simulated')

      // Verify instance links and longest-running-first row ordering matches the API order
      const bodyRows = vmTable.locator('tbody tr')
      await expect(bodyRows).toHaveCount(acmeRunningVmCount)
      const apiRunningOrder = (
        afterPollApi.provisioned_vms.items as Array<{
          name: string
          power_state: string
          running_seconds: number | null
        }>
      ).filter((v) => v.power_state === 'powered_on')
      for (let i = 1; i < apiRunningOrder.length; i += 1) {
        expect(apiRunningOrder[i - 1].running_seconds ?? -1).toBeGreaterThanOrEqual(
          apiRunningOrder[i].running_seconds ?? -1,
        )
      }
      await expect(bodyRows.nth(0)).toContainText(apiRunningOrder[0].name)
      await expect(bodyRows.nth(0).locator('a')).toHaveAttribute(
        'href',
        `/instances/${acmeRunInst.id}`,
      )

      const viewAllLink = page.getByTestId('prov-vms-view-all')
      await expect(viewAllLink).toHaveAttribute('href', '/virtualization')

      // Toggle "Include powered-off / suspended VMs" ON via keyboard Space -> suspended VMs appear & View all link adds include_inactive=true
      const inactiveSwitch = page.getByTestId('prov-vms-include-inactive-switch')
      await expect(inactiveSwitch).toHaveAttribute('aria-checked', 'false')
      await inactiveSwitch.focus()
      await page.keyboard.press('Space')
      await expect(inactiveSwitch).toHaveAttribute('aria-checked', 'true')
      await expect(vmTable).toContainText('ACME Virt Suspended 02')
      await expect(vmTable).toContainText('Suspended')
      await expect(viewAllLink).toHaveAttribute('href', '/virtualization?include_inactive=true')

      // WCAG 2.0/2.1 A/AA check in both light and dark themes with both widgets & host table expanded
      await assertAccessible(page)
      await page.getByTestId('shell-user-menu').click()
      await page.getByTestId('theme-toggle').click()
      await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
      await assertAccessible(page)
      await page.getByTestId('shell-user-menu').click()
      await page.getByTestId('theme-toggle').click()
      await expect(page.locator('html')).toHaveAttribute('data-theme', 'light')

      // Criterion 5: Platform administrator's tenant filter scopes BOTH widgets & View all link
      const tenantFilter = page.getByTestId('dashboard-tenant-filter')
      await tenantFilter.selectOption('acme')
      await expect(page).toHaveURL(/\/dashboard\?tenant=acme$/)
      await expect(capWidget).toBeVisible()
      const acmeFilteredApi = await (
        await request.get('/api/v1/dashboard?tenant=acme', {
          headers: authHeaders(adminAuth.token),
        })
      ).json()
      const acmePlat = (
        acmeFilteredApi.virtualization_capacity.platforms as Array<{
          platform_id: string
          reserved_vcpu: number
        }>
      ).find((p) => p.platform_id === targetPlatformId)!
      expect(acmePlat.reserved_vcpu).toBeGreaterThan(0)
      await expect(page.getByTestId(`virt-meter-cpu-${targetPlatformId}`)).toContainText(
        `Reserved ${acmePlat.reserved_vcpu} vCPU`,
      )
      await expect(page.getByTestId('prov-vms-running-count')).toContainText(
        `${acmeFilteredApi.provisioned_vms.running} running`,
      )
      await expect(viewAllLink).toHaveAttribute(
        'href',
        '/virtualization?tenant=acme&include_inactive=true',
      )

      // Toggle switch OFF while filtered -> View all link is `/virtualization?tenant=acme`
      await inactiveSwitch.click()
      await expect(viewAllLink).toHaveAttribute('href', '/virtualization?tenant=acme')

      // A tenant without provisioned VMs: both widgets scope to nothing from acme
      await tenantFilter.selectOption('globex')
      await expect(page).toHaveURL(/\/dashboard\?tenant=globex$/)
      await expect(page.getByTestId('prov-vms-empty')).toBeVisible()
      await expect(page.getByTestId('prov-vms-table')).toHaveCount(0)
      await expect(page.getByTestId(`virt-meter-cpu-${targetPlatformId}`)).toContainText(
        'Reserved 0 vCPU',
      )

      // Reset admin filter back to All tenants
      await tenantFilter.selectOption('')
      await expect(page).toHaveURL(/\/dashboard\/?$/)
      await expect(page.getByTestId('prov-vms-running-count')).toContainText(
        `${acmeRunningVmCount} running`,
      )

      // Criterion 5: Sign out admin and sign in as tenant user `operator` (`acme`) ->
      // NO capacity widget, NO Tenant column, and strictly `acme` VMs only!
      await page.getByTestId('shell-user-menu').click()
      await page.getByTestId('shell-sign-out').click()
      await expect(page).toHaveURL(/\/sign-in$/)
      await signInViaUi(page, OPERATOR_LOGIN, USER_PASS)
      await expect(page).toHaveURL(/\/dashboard\/?$/)

      await expect(page.getByTestId('virt-capacity-widget')).toHaveCount(0)
      await expect(page.getByTestId('provisioned-vms-widget')).toBeVisible()
      await expect(page.getByTestId('prov-vms-col-tenant')).toHaveCount(0)
      await expect(page.getByTestId('prov-vms-running-count')).toContainText(
        `${acmeRunningVmCount} running`,
      )
      await expect(page.getByTestId('prov-vms-table')).toContainText('ACME Virt Running 01')
      await expect(page.getByTestId('prov-vms-table')).not.toContainText('Globex Virt Running 01')
      await assertAccessible(page)

      // Criterion 4: Tear down ACME instances via API while `/dashboard` is open -> live SSE removes VMs without reload!
      for (const instId of [acmeRunInst.id, acmeSuspInst.id]) {
        const tdResp = await request.post(`/api/v1/instances/${instId}/teardown`, {
          headers: authHeaders(operatorAuth.token, 'acme'),
          data: { reason: 'T80 live teardown check' },
        })
        expect(tdResp.status(), await tdResp.text()).toBe(202)
      }
      createdInstances.splice(
        0,
        createdInstances.length,
        ...createdInstances.filter((x) => x.tenant !== 'acme'),
      )

      await expect(page.getByTestId('prov-vms-running-count')).toContainText('0 running', {
        timeout: 10_000,
      })
      await expect(page.getByTestId('prov-vms-empty')).toBeVisible()

      expect(external).toEqual([])
    } finally {
      for (const item of createdInstances) {
        await request
          .post(`/api/v1/instances/${item.id}/teardown`, {
            headers: authHeaders(item.token, item.tenant),
            data: { reason: 'T80 cleanup' },
          })
          .catch(() => {})
      }
    }
  })

  test('renders explicit monitoring_off (with /settings/monitoring-polling link), no_data, no_platforms, and stale states without presenting zeros as measurements, passing WCAG A/AA in light & dark themes (Criterion 6)', async ({
    page,
    request,
  }) => {
    const external = trackExternalRequests(page)
    const adminAuth = await bearerSignIn(request, ADMIN_LOGIN, ADMIN_PASS)

    const platformsResp = await request.get('/api/v1/virtualization/platforms', {
      headers: authHeaders(adminAuth.token),
    })
    expect(platformsResp.ok()).toBeTruthy()
    const platformItems = ((await platformsResp.json()).items ?? []) as Array<{
      id: string
      enabled: boolean
    }>
    const enabledPlatformIds = platformItems.filter((p) => p.enabled).map((p) => p.id)

    try {
      // 1. Real backend `monitoring_off` state: disable platforms via API and verify live banner + `/settings/monitoring-polling` link
      for (const pid of enabledPlatformIds) {
        const disResp = await request.post(`/api/v1/virtualization/platforms/${pid}/disable`, {
          headers: authHeaders(adminAuth.token),
          data: {},
        })
        expect(disResp.ok(), await disResp.text()).toBeTruthy()
      }

      await page.goto('/sign-in')
      await signInViaUi(page, ADMIN_LOGIN, ADMIN_PASS)
      await expect(page).toHaveURL(/\/dashboard\/?$/)

      await expect(page.getByTestId('virt-capacity-status')).toContainText('Monitoring off')
      await expect(page.getByTestId('virt-capacity-monitoring-off')).toBeVisible()
      await expect(page.getByTestId('virt-capacity-monitoring-settings-link')).toHaveAttribute(
        'href',
        '/settings/monitoring-polling',
      )
      await expect(page.getByTestId('prov-vms-status')).toContainText('Monitoring off')
      await expect(page.getByTestId('prov-vms-monitoring-off')).toBeVisible()
      await expect(page.getByTestId('prov-vms-monitoring-settings-link')).toHaveAttribute(
        'href',
        '/settings/monitoring-polling',
      )
      await assertAccessible(page)
    } finally {
      // Restore all platforms and poll them back to `ok`
      for (const pid of enabledPlatformIds) {
        await request.post(`/api/v1/virtualization/platforms/${pid}/enable`, {
          headers: authHeaders(adminAuth.token),
          data: {},
        })
        await request.post(`/api/v1/virtualization/platforms/${pid}/poll`, {
          headers: authHeaders(adminAuth.token),
          data: {},
        })
      }
    }

    // 2. Verify `no_data`, `no_platforms`, and `stale` explicit states in the browser (never displaying zeros as measurements)
    const baselineDash = await (
      await request.get('/api/v1/dashboard', { headers: authHeaders(adminAuth.token) })
    ).json()

    type Mode = 'no_data' | 'no_platforms' | 'stale'
    let mode: Mode = 'no_data'

    await page.route('**/api/v1/dashboard*', async (route) => {
      if (route.request().url().includes('/dashboard/stream')) {
        await route.fulfill({
          status: 200,
          contentType: 'text/event-stream',
          body: 'retry: 2000\n\n',
        })
        return
      }

      const payload = structuredClone(baselineDash)
      if (mode === 'no_data') {
        payload.virtualization_capacity = {
          status: 'no_data',
          monitoring_enabled: true,
          has_platforms: true,
          has_data: false,
          platforms: [
            {
              platform_id: 'vpl_unpolled',
              name: 'lab-unpolled vCenter',
              kind: 'vcenter',
              simulated: true,
              enabled: true,
              status: 'no_data',
              has_data: false,
              linked_site: null,
              last_poll_at: null,
              last_good_poll_at: null,
              last_error_code: null,
              hosts_connected: null,
              hosts_total: null,
              physical_cores: null,
              vms_running: null,
              vms_total: null,
              cpu_used_mhz: null,
              cpu_capacity_mhz: null,
              cpu_usage_percent: null,
              memory_used_mb: null,
              memory_capacity_mb: null,
              memory_usage_percent: null,
              storage_used_bytes: null,
              storage_capacity_bytes: null,
              storage_free_bytes: null,
              storage_used_percent: null,
              reserved_vcpu: null,
              reserved_cpu_mhz: null,
              reserved_memory_mb: null,
              reserved_storage_gb: null,
              reserved_storage_bytes: null,
              hosts: [],
            },
          ],
        }
        payload.provisioned_vms = {
          may_view: true,
          status: 'no_data',
          monitoring_enabled: true,
          has_platforms: true,
          has_data: false,
          running: null,
          powered_off: null,
          suspended: null,
          total: null,
          counts_by_power_state: null,
          running_vcpu: null,
          running_memory_mb: null,
          running_storage_used_bytes: null,
          running_storage_provisioned_bytes: null,
          items: [],
        }
      } else if (mode === 'no_platforms') {
        payload.virtualization_capacity = {
          status: 'no_platforms',
          monitoring_enabled: false,
          has_platforms: false,
          has_data: false,
          platforms: [],
        }
        payload.provisioned_vms = {
          may_view: true,
          status: 'no_platforms',
          monitoring_enabled: false,
          has_platforms: false,
          has_data: false,
          running: null,
          powered_off: null,
          suspended: null,
          total: null,
          counts_by_power_state: null,
          running_vcpu: null,
          running_memory_mb: null,
          running_storage_used_bytes: null,
          running_storage_provisioned_bytes: null,
          items: [],
        }
      } else {
        const firstPlat = structuredClone(baselineDash.virtualization_capacity.platforms[0])
        firstPlat.status = 'stale'
        firstPlat.last_good_poll_at = '2026-12-07T10:15:00Z'
        firstPlat.last_error_code = 'timeout'
        payload.virtualization_capacity = {
          ...baselineDash.virtualization_capacity,
          status: 'stale',
          platforms: [firstPlat],
        }
        payload.provisioned_vms = {
          ...baselineDash.provisioned_vms,
          status: 'stale',
        }
      }

      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(payload),
      })
    })

    // Check `no_data`: zero meters, zero fake `0 running` totals
    await page.getByTestId('dashboard-refresh-btn').click()
    await expect(page.getByTestId('virt-capacity-no-data')).toBeVisible()
    await expect(page.getByTestId('virt-platform-no-data-vpl_unpolled')).toBeVisible()
    await expect(page.getByTestId('virt-capacity-widget').getByTestId('meter-bar')).toHaveCount(0)
    await expect(page.getByTestId('prov-vms-no-data')).toBeVisible()
    await expect(page.getByTestId('prov-vms-totals')).toHaveCount(0)
    await assertAccessible(page)

    // Check `no_platforms`: explicit empty states, zero meters, zero totals
    mode = 'no_platforms'
    await page.getByTestId('dashboard-refresh-btn').click()
    await expect(page.getByTestId('virt-capacity-no-platforms')).toBeVisible()
    await expect(page.getByTestId('prov-vms-no-platforms')).toBeVisible()
    await expect(page.getByTestId('prov-vms-totals')).toHaveCount(0)
    await assertAccessible(page)

    // Check `stale`: explicit stale notices + Last good poll timestamp + error code in light & dark themes
    mode = 'stale'
    await page.getByTestId('dashboard-refresh-btn').click()
    await expect(page.getByTestId('virt-capacity-stale-notice')).toBeVisible()
    await expect(page.getByTestId('virt-capacity-widget')).toContainText(
      'Last good poll: 2026-12-07 10:15:00 UTC',
    )
    await expect(page.getByTestId('virt-capacity-widget')).toContainText('timeout')
    await expect(page.getByTestId('prov-vms-stale-notice')).toBeVisible()
    await assertAccessible(page)

    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('theme-toggle').click()
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
    await assertAccessible(page)
    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('theme-toggle').click()
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'light')

    await page.unrouteAll({ behavior: 'ignoreErrors' })
    expect(external).toEqual([])
  })
})
