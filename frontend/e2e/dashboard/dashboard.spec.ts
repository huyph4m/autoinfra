import AxeBuilder from '@axe-core/playwright'
import { type APIRequestContext, type Page, expect, test } from '@playwright/test'

const ADMIN_LOGIN = 'admin'
const ADMIN_PASS = 'Correct-Horse-9-Battery'
const AUTHOR_LOGIN = 'author'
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

async function createScenarioFromStarter(
  request: APIRequestContext,
  token: string,
  tenant: string,
  title: string,
): Promise<{ id: string; firstLabNodeId: string }> {
  const createResp = await request.post('/api/v1/scenarios', {
    headers: authHeaders(token, tenant),
    data: {
      title,
      template_id: 'trainee-sandbox',
      variables: { cohort_size: 1 },
    },
  })
  expect(createResp.status(), await createResp.text()).toBe(201)
  const created = await createResp.json()
  const nodes = (created.topology?.nodes ?? []) as Array<{ id: string; role?: string }>
  const jumpNode = nodes.find((n) => n.id.startsWith('jump-')) ?? nodes[0]
  return { id: created.id as string, firstLabNodeId: jumpNode.id }
}

test.describe('T64 Live Operations Dashboard', () => {
  test('renders onboarding empty state, blocks unauthorized viewers, indicates missing audit.view cleanly, and passes WCAG checks (Criteria 1, 4, 5)', async ({
    page,
  }) => {
    const external = trackExternalRequests(page)

    // 1. User lacking `dashboard.view` (`restricted` holds only `audit.view`) cannot see nav item or open `/dashboard`
    await page.goto('/sign-in')
    await signInViaUi(page, RESTRICTED_LOGIN, USER_PASS)
    await expect(page).toHaveURL(/\/welcome\/?$/)
    await expect(page.getByTestId('nav-item-dashboard')).toHaveCount(0)

    await page.goto('/dashboard')
    await expect(page).toHaveURL(/\/forbidden/)
    await expect(page.getByTestId('forbidden-permissions')).toContainText('dashboard.view')
    await assertAccessible(page)

    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('shell-sign-out').click()
    await expect(page).toHaveURL(/\/sign-in$/)

    // 2. Fresh installation: `author` lands on `/dashboard` via `/` redirect, sees clean onboarding empty state,
    //    no platform tenant filter, and clean `audit.view` restriction notice without errors
    await signInViaUi(page, AUTHOR_LOGIN, USER_PASS)
    await expect(page).toHaveURL(/\/dashboard\/?$/)
    await expect(page.getByTestId('dashboard-view')).toBeVisible()
    await expect(page.getByTestId('dashboard-onboarding-empty')).toBeVisible()
    await expect(page.getByTestId('kpi-scenarios-total')).toContainText('0')
    await expect(page.getByTestId('kpi-instances-running')).toContainText('0')
    await expect(page.getByTestId('dashboard-tenant-filter')).toHaveCount(0)
    await expect(page.getByTestId('recent-activity-restricted')).toBeVisible()
    await expect(page.getByTestId('error-banner')).toHaveCount(0)
    await assertAccessible(page)

    // Dark theme accessibility verification on dashboard
    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('theme-toggle').click()
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
    await assertAccessible(page)
    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('theme-toggle').click()
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'light')

    expect(external).toEqual([])
  })

  test('streams live instance lifecycle updates without reload, opens VPN & Active Users drawers with T59 fields, and enforces tenant isolation + platform-admin filter (Criteria 1, 2, 3, 4, 5)', async ({
    page,
    request,
  }) => {
    const external = trackExternalRequests(page)

    const operatorAuth = await bearerSignIn(request, OPERATOR_LOGIN, USER_PASS)
    const outsiderAuth = await bearerSignIn(request, OUTSIDER_LOGIN, USER_PASS)
    const adminAuth = await bearerSignIn(request, ADMIN_LOGIN, ADMIN_PASS)

    // Seed a scenario in `globex` as `outsider` to verify cross-tenant isolation
    const globexScenario = await createScenarioFromStarter(
      request,
      outsiderAuth.token,
      'globex',
      'Globex Isolated Topology',
    )
    expect(globexScenario.id).toBeTruthy()

    // Sign in via UI as `operator` (`acme` active tenant) -> lands on `/dashboard`
    await page.goto('/sign-in')
    await signInViaUi(page, OPERATOR_LOGIN, USER_PASS)
    await expect(page).toHaveURL(/\/dashboard\/?$/)
    await expect(page.getByTestId('dashboard-view')).toBeVisible()
    await expect(page.getByTestId('dashboard-scope-badge')).toContainText('Tenant: acme')
    // Non-admin tenant user never sees the platform tenant filter
    await expect(page.getByTestId('dashboard-tenant-filter')).toHaveCount(0)

    // `operator` in `acme` sees 0 scenarios in `acme` (never `globex`'s scenario!)
    await expect(page.getByTestId('kpi-scenarios-total')).toContainText('0')
    await expect(page.getByTestId('recent-scenarios-panel')).not.toContainText('Globex Isolated Topology')

    // Create, submit, and approve a scenario in `acme` while `/dashboard` is open -> live stream updates scenarios count!
    const acmeScenario = await createScenarioFromStarter(
      request,
      operatorAuth.token,
      'acme',
      'ACME Live Range',
    )
    const submitResp = await request.post(`/api/v1/scenarios/${acmeScenario.id}/submit`, {
      headers: authHeaders(operatorAuth.token, 'acme'),
      data: {},
    })
    expect(submitResp.ok(), await submitResp.text()).toBeTruthy()

    const approveResp = await request.post(`/api/v1/scenarios/${acmeScenario.id}/approve`, {
      headers: authHeaders(operatorAuth.token, 'acme'),
      data: {},
    })
    expect(approveResp.ok(), await approveResp.text()).toBeTruthy()

    // Without reloading the page, SSE stream updates Scenarios tile to 1 (approved: 1) and shows ACME Live Range!
    await expect(page.getByTestId('kpi-scenarios-total')).toContainText('1', { timeout: 10_000 })
    await expect(page.getByTestId('kpi-scenarios-status-approved')).toContainText('1')
    await expect(page.getByTestId('recent-scenarios-panel')).toContainText('ACME Live Range')

    // Launch an instance in `acme` (4-hour window -> running=1 and expiring_within_24h=1) WITHOUT reloading `/dashboard`!
    const start = new Date(Date.now() + 1_500)
    const end = new Date(start.getTime() + 4 * 3600 * 1000)
    const launchResp = await request.post('/api/v1/instances', {
      headers: authHeaders(operatorAuth.token, 'acme'),
      data: {
        scenario_id: acmeScenario.id,
        title: 'ACME Ops Instance 01',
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

    // Criterion 2: Launching updates KPI tiles & panels automatically via SSE without page reload!
    await expect(page.getByTestId('kpi-instances-running')).toContainText('1', { timeout: 10_000 })
    await expect(page.getByTestId('kpi-instances-expiring')).toContainText('1')
    await expect(page.getByTestId('expiring-instances-count')).toContainText('1 expiring')
    await expect(page.getByTestId('kpi-capacity-reservations')).toContainText('1')

    // Ensure reservation window start time has arrived before issuing user VPN grant
    const waitMs = start.getTime() + 100 - Date.now()
    if (waitMs > 0) {
      await page.waitForTimeout(waitMs)
    }

    // Issue a WireGuard VPN grant on the active reservation -> live stream updates VPN tile!
    const grantResp = await request.post(
      `/api/v1/reservations/${launched.reservation_id}/access-grants`,
      {
        headers: authHeaders(operatorAuth.token, 'acme'),
        data: {
          protocol: 'wireguard',
          role: 'trainer',
          targets: [acmeScenario.firstLabNodeId],
        },
      },
    )
    expect(grantResp.status(), await grantResp.text()).toBe(201)

    await expect(page.getByTestId('kpi-vpn')).toContainText('/ 1', { timeout: 10_000 })

    // Criterion 1: Verify KPI figures match `GET /api/v1/dashboard` and every tile links to the matching filtered list
    const apiDashResp = await request.get('/api/v1/dashboard', {
      headers: authHeaders(operatorAuth.token, 'acme'),
    })
    expect(apiDashResp.ok()).toBeTruthy()
    const apiDash = await apiDashResp.json()
    await expect(page.getByTestId('kpi-scenarios-total')).toContainText(String(apiDash.scenarios.total))
    await expect(page.getByTestId('kpi-instances-running')).toContainText(String(apiDash.instances.running))
    await expect(page.getByTestId('kpi-users-total')).toContainText(String(apiDash.active_users.total))
    await expect(page.getByTestId('kpi-integrations-healthy')).toContainText(
      `${apiDash.integrations.healthy}`,
    )
    await expect(page.getByTestId('tenant-quota-acme')).toBeVisible()

    await expect(page.getByTestId('kpi-scenarios-link')).toHaveAttribute('href', '/scenarios')
    await expect(page.getByTestId('kpi-instances-link')).toHaveAttribute(
      'href',
      '/instances?state=active',
    )
    await expect(page.getByTestId('kpi-instances-launching')).toHaveAttribute(
      'href',
      '/instances?state=launching',
    )
    await expect(page.getByTestId('kpi-instances-failed')).toHaveAttribute(
      'href',
      '/instances?state=failed',
    )
    await expect(page.getByTestId('kpi-vpn-link')).toHaveAttribute('href', '/admin/vpn')
    await expect(page.getByTestId('kpi-users-link')).toHaveAttribute('href', '/admin/users')
    await expect(page.getByTestId('kpi-integrations-link')).toHaveAttribute(
      'href',
      '/admin/health',
    )

    // Criterion 3: Open VPN Connections drawer -> inspect all T59 fields + accessibility + keyboard Escape close
    await page.getByTestId('kpi-vpn-open-drawer').click()
    const vpnDrawer = page.getByTestId('vpn-sessions-drawer')
    await expect(vpnDrawer).toBeVisible()
    await expect(vpnDrawer).toContainText(launched.id)
    await expect(vpnDrawer).toContainText(operatorAuth.userId)
    await expect(vpnDrawer).toContainText('Connected Since')
    await expect(vpnDrawer).toContainText('Last Seen')
    await expect(vpnDrawer).toContainText('Expires At')
    await assertAccessible(page)
    await page.keyboard.press('Escape')
    await expect(vpnDrawer).toHaveCount(0)

    // Criterion 3: Open Active Users drawer -> inspect all T59 fields + accessibility + keyboard Escape close
    await page.getByTestId('kpi-users-open-drawer').click()
    const usersDrawer = page.getByTestId('active-users-drawer')
    await expect(usersDrawer).toBeVisible()
    await expect(usersDrawer).toContainText('operator')
    await expect(usersDrawer).toContainText('Owen Operator')
    await expect(usersDrawer).toContainText('acme')
    await expect(usersDrawer).toContainText('Last Activity')
    await expect(usersDrawer).toContainText('Last Sign-In')
    await assertAccessible(page)
    await page.keyboard.press('Escape')
    await expect(usersDrawer).toHaveCount(0)

    // Criterion 2: Suspend then Tear Down the instance via API -> dashboard updates live without reload!
    const suspendResp = await request.post(`/api/v1/instances/${launched.id}/suspend`, {
      headers: authHeaders(operatorAuth.token, 'acme'),
    })
    expect(suspendResp.status(), await suspendResp.text()).toBe(202)
    await expect(page.getByTestId('kpi-instances-running')).toContainText('0', { timeout: 10_000 })
    await expect(page.getByTestId('kpi-instances-suspended')).toContainText('1')

    const teardownResp = await request.post(`/api/v1/instances/${launched.id}/teardown`, {
      headers: authHeaders(operatorAuth.token, 'acme'),
      data: { reason: 'e2e dashboard teardown check' },
    })
    expect(teardownResp.status(), await teardownResp.text()).toBe(202)
    await expect(page.getByTestId('kpi-instances-suspended')).toContainText('0', { timeout: 10_000 })
    await expect(page.getByTestId('kpi-instances-live-total')).toContainText('0 live · 1 archived')

    // Criterion 4: Sign out `operator` and sign in as `admin` (Platform Administrator)
    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('shell-sign-out').click()
    await expect(page).toHaveURL(/\/sign-in$/)
    await signInViaUi(page, ADMIN_LOGIN, ADMIN_PASS)
    await expect(page).toHaveURL(/\/dashboard\/?$/)
    await expect(page.getByTestId('dashboard-scope-badge')).toContainText('Scope: Platform')

    // Platform Admin sees tenant filter, both tenants' scenarios (total = 2), site capacity, and audit activity (`may_view: true`)
    const tenantFilter = page.getByTestId('dashboard-tenant-filter')
    await expect(tenantFilter).toBeVisible()
    const adminAllDash = await (
      await request.get('/api/v1/dashboard', { headers: authHeaders(adminAuth.token) })
    ).json()
    await expect(page.getByTestId('kpi-scenarios-total')).toContainText(
      String(adminAllDash.scenarios.total),
    )
    expect(adminAllDash.scenarios.total).toBe(2)
    await expect(page.getByTestId('site-capacity-section')).toBeVisible()
    await expect(page.getByTestId('recent-activity-restricted')).toHaveCount(0)
    await expect(page.getByTestId('recent-activity-panel')).toContainText('instance.teardown')
    await assertAccessible(page)

    // Filter to `globex` -> passes `?tenant=globex`, scopes figures strictly to `globex`, keeps filter visible
    await tenantFilter.selectOption('globex')
    await expect(page).toHaveURL(/\/dashboard\?tenant=globex$/)
    await expect(page.getByTestId('dashboard-scope-badge')).toContainText('Tenant: globex')
    await expect(page.getByTestId('kpi-scenarios-total')).toContainText('1')
    await expect(page.getByTestId('recent-scenarios-panel')).toContainText('Globex Isolated Topology')
    await expect(page.getByTestId('recent-scenarios-panel')).not.toContainText('ACME Live Range')
    await expect(page.getByTestId('tenant-quota-globex')).toBeVisible()
    await expect(page.getByTestId('tenant-quota-acme')).toHaveCount(0)
    await expect(tenantFilter).toBeVisible()

    // Switch back to All tenants (platform)
    await tenantFilter.selectOption('')
    await expect(page).toHaveURL(/\/dashboard\/?$/)
    await expect(page.getByTestId('dashboard-scope-badge')).toContainText('Scope: Platform')
    await expect(page.getByTestId('kpi-scenarios-total')).toContainText('2')

    expect(external).toEqual([])
  })
})
