import AxeBuilder from '@axe-core/playwright'
import { type Page, expect, test } from '@playwright/test'

const ADMIN_LOGIN = 'admin'
const ADMIN_PASS = 'Correct-Horse-9-Battery'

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

async function signIn(page: Page, login: string, password: string) {
  await page.goto('/sign-in')
  await expect(page.getByTestId('sign-in-view')).toBeVisible()
  await page.getByTestId('sign-in-login').fill(login)
  await page.getByTestId('sign-in-password').fill(password)
  await page.getByTestId('sign-in-submit').click()
  await expect(page.getByTestId('shell-layout')).toBeVisible()
}

test.describe('Virtualization Networking (vSwitch/dSwitch/PortGroup/VLAN) & SolarWinds Core IPAM', () => {
  test('monitors virtual switches/dSwitches/portgroups/VLANs and manages IPAM subnets, tagging, user ranges, scanner, tracker, and planner', async ({
    page,
  }) => {
    const external = trackExternalRequests(page)
    await signIn(page, ADMIN_LOGIN, ADMIN_PASS)

    await page.goto('/virtualization')
    await expect(page.getByTestId('virtualization-view')).toBeVisible()
    await expect(page.getByTestId('virt-workspace-tabs')).toBeVisible()

    // 1. Switch to Virtual Networks tab (vSwitch / dSwitch / PortGroup / VLAN)
    await page.getByTestId('virt-tab-networks').click()
    await expect(page.getByTestId('virtual-networks-panel')).toBeVisible()
    await expect(page.getByTestId('vnet-switches-table')).toBeVisible()
    await expect(page.getByTestId('vnet-switch-row-vSwitch0')).toBeVisible()
    await expect(page.getByTestId('vnet-portgroups-table')).toBeVisible()
    await expect(page.getByTestId('vnet-vlans-table')).toBeVisible()
    await assertAccessible(page)

    // 2. Switch to IPAM & User IP Ranges workspace
    await page.getByTestId('virt-tab-ipam').click()
    await expect(page.getByTestId('ipam-workspace-panel')).toBeVisible()
    await expect(page.getByTestId('ipam-subnets-table')).toBeVisible()

    // Trigger read-only IPAM discovery scan across virtualization platforms
    await page.getByTestId('ipam-scan-btn').click()
    await expect(page.getByTestId('ipam-kpi-tracked')).not.toHaveText('0', { timeout: 10_000 })

    // Create a new tagged user IP range for provisioning
    const uniqueOctet = 180 + (Date.now() % 60)
    const testCidr = `10.98.${uniqueOctet}.0/24`
    await page.getByTestId('ipam-create-subnet-btn').click()
    await expect(page.getByTestId('ipam-subnet-modal')).toBeVisible()
    await page.getByTestId('ipam-form-name').fill('E2E Tagged Range')
    await page.getByTestId('ipam-form-cidr').fill(testCidr)
    await page.getByTestId('ipam-form-user').fill('e2e-lab-user')
    await page.getByTestId('ipam-form-tenant').fill('acme')
    await page.getByTestId('ipam-form-vlan').fill('166')
    await page.getByTestId('ipam-form-tags').fill('team:red, env:e2e')
    await page.getByTestId('ipam-form-submit').click()

    await expect(page.getByTestId(`ipam-subnet-row-${testCidr}`)).toBeVisible({ timeout: 10_000 })
    await expect(page.getByTestId(`subnet-user-${testCidr}`)).toContainText('e2e-lab-user')
    await assertAccessible(page)

    // 3. IP Address Tracker & Find IP Address
    await page.getByTestId('ipam-find-input').fill('10.20.')
    await page.getByTestId('ipam-find-btn').click()
    await expect(page.getByTestId('ipam-tracker-section')).toBeVisible()
    await expect(page.getByTestId('ipam-addresses-table')).toBeVisible()

    // 4. Subnetting & IP Planner
    await page.getByTestId('ipam-tab-planner').click()
    await expect(page.getByTestId('ipam-planner-section')).toBeVisible()
    await page.getByTestId('ipam-calc-cidr-input').fill('10.77.0.0/22')
    await page.getByTestId('ipam-calc-split-input').fill('24')
    await page.getByTestId('ipam-calc-run-btn').click()
    await expect(page.getByTestId('ipam-calc-summary')).toContainText('10.77.0.0/22')
    await expect(page.getByTestId('ipam-planner-blocks-table')).toBeVisible()

    // 5. IP Conflicts tab + dark mode accessibility
    await page.getByTestId('ipam-tab-conflicts').click()
    await expect(page.getByTestId('ipam-conflicts-section')).toBeVisible()
    await page.evaluate(() => {
      document.documentElement.setAttribute('data-theme', 'dark')
    })
    await assertAccessible(page)

    expect(external).toEqual([])
  })
})
