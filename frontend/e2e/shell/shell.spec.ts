import AxeBuilder from '@axe-core/playwright'
import { type Page, expect, test } from '@playwright/test'

const ADMIN_LOGIN = 'admin'
const ADMIN_PASS = 'Correct-Horse-9-Battery'
const AUTHOR_LOGIN = 'author'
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

test.describe('T49 web application shell, sign-in, RBAC guards, and accessibility', () => {
  test('sign-in, sign-out, and server-side session expiry return user to sign-in and restore their route (Criteria 1, 5, 6)', async ({
    page,
    request,
  }) => {
    const external = trackExternalRequests(page)

    // 1. Visiting a deep route `/designer` while unauthenticated redirects to `/sign-in` with redirect query
    await page.goto('/designer')
    await expect(page).toHaveURL(/\/sign-in\?.*redirect=(?:\/|%2F)designer/)
    await expect(page.getByTestId('sign-in-view')).toBeVisible()
    await assertAccessible(page)

    // 2. Invalid password surfaces the API's stable error code + readable message (Criterion 7)
    await signInViaUi(page, AUTHOR_LOGIN, 'Wrong-Password-Attempt')
    await expect(page.getByTestId('error-banner')).toBeVisible()
    await expect(page.getByTestId('error-code')).toContainText(/invalid_credentials|unauthenticated/)
    await assertAccessible(page)

    // 3. Valid sign-in restores the requested `/designer` route inside the unified shell
    await signInViaUi(page, AUTHOR_LOGIN, USER_PASS)
    await expect(page).toHaveURL(/\/designer\/?$/)
    await expect(page.getByTestId('shell-layout')).toBeVisible()
    await expect(page.getByTestId('nav-rail')).toBeVisible()
    await expect(page.getByTestId('shell-user-chip')).toContainText('Alice Author')
    await expect(page.getByTestId('canvas')).toBeVisible()

    // 4. Revoke `author`'s sessions on the server via the admin API to simulate session expiry
    const adminSignIn = await request.post('/api/v1/auth/sign-in', {
      data: { login: ADMIN_LOGIN, password: ADMIN_PASS, delivery: 'bearer' },
    })
    expect(adminSignIn.ok()).toBeTruthy()
    const adminToken = (await adminSignIn.json()).token as string

    const usersResp = await request.get('/api/v1/users?q=author', {
      headers: { Authorization: `Bearer ${adminToken}` },
    })
    expect(usersResp.ok()).toBeTruthy()
    const authorUser = (await usersResp.json()).items.find(
      (u: { login: string }) => u.login === AUTHOR_LOGIN,
    )
    expect(authorUser).toBeTruthy()

    const revokeResp = await request.delete(`/api/v1/users/${authorUser.id}/sessions`, {
      headers: { Authorization: `Bearer ${adminToken}` },
    })
    expect(revokeResp.ok()).toBeTruthy()

    // 5. Next authenticated interaction detects 401 -> redirects to `/sign-in` with expired banner & redirect
    await page.getByTestId('shell-tenant-select').selectOption('globex')
    await expect(page).toHaveURL(/\/sign-in\?.*redirect=(?:\/|%2F)designer/)
    await expect(page.getByTestId('session-expired-banner')).toBeVisible()
    await assertAccessible(page)

    // 6. Signing back in returns `author` straight to `/designer`
    await signInViaUi(page, AUTHOR_LOGIN, USER_PASS)
    await expect(page).toHaveURL(/\/designer\/?$/)
    await expect(page.getByTestId('shell-layout')).toBeVisible()

    // 7. Navigate to Dashboard (`nav-item-dashboard`) and `/welcome`, check accessibility, then Sign Out cleanly
    await page.getByTestId('nav-item-dashboard').click()
    await expect(page).toHaveURL(/\/dashboard\/?$/)
    await expect(page.getByTestId('dashboard-view')).toBeVisible()
    await assertAccessible(page)

    await page.goto('/welcome')
    await expect(page.getByTestId('shell-home-view')).toBeVisible()
    await assertAccessible(page)

    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('shell-sign-out').click()
    await expect(page).toHaveURL(/\/sign-in$/)
    await expect(page.getByTestId('signed-out-banner')).toBeVisible()

    // Visiting `/` after sign-out stays gated by `/sign-in`
    await page.goto('/')
    await expect(page).toHaveURL(/\/sign-in/)
    expect(external).toEqual([])
  })

  test('a user without permission neither sees the menu entry nor opens the route by address (Criterion 2 & 6)', async ({
    page,
  }) => {
    const external = trackExternalRequests(page)

    await page.goto('/sign-in')
    await signInViaUi(page, RESTRICTED_LOGIN, USER_PASS)
    await expect(page.getByTestId('shell-home-view')).toBeVisible()
    await expect(page.getByTestId('home-user-name')).toHaveText('Bob Restricted')

    // Restricted user (`audit.view` only) lands on `/welcome` and sees neither Dashboard (`dashboard.view`) nor Designer (`topology.view`)
    await expect(page).toHaveURL(/\/welcome\/?$/)
    await expect(page.getByTestId('nav-item-dashboard')).toHaveCount(0)
    await expect(page.getByTestId('nav-item-designer')).toHaveCount(0)
    await expect(page.getByTestId('module-card-designer')).toHaveCount(0)
    await assertAccessible(page)

    // Opening `/designer` directly by address is refused and renders ForbiddenView
    await page.goto('/designer')
    await expect(page).toHaveURL(/\/forbidden/)
    await expect(page.getByTestId('forbidden-view')).toBeVisible()
    await expect(page.getByTestId('forbidden-permissions')).toContainText('topology.view')
    await expect(page.getByTestId('canvas')).toHaveCount(0)
    await assertAccessible(page)

    // Return home via button
    await page.getByTestId('forbidden-home-link').click()
    await expect(page.getByTestId('shell-home-view')).toBeVisible()
    expect(external).toEqual([])
  })

  test('destructive actions pass through ConfirmDialog, API errors show stable codes, and controls are keyboard-reachable (Criteria 5, 6, 7)', async ({
    page,
  }) => {
    const external = trackExternalRequests(page)

    await page.goto('/sign-in')
    await signInViaUi(page, AUTHOR_LOGIN, USER_PASS)
    await expect(page.getByTestId('dashboard-view')).toBeVisible()

    // Keyboard navigation: skip link + rail toggle + theme toggle
    await page.keyboard.press('Tab')
    await expect(page.getByTestId('skip-to-main')).toBeFocused()
    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('theme-toggle').click()
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
    await assertAccessible(page)
    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('theme-toggle').click()
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'light')

    // Open self-service password change -> submitting requires ConfirmDialog first
    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('open-change-password').click()
    await expect(page.getByTestId('change-password-dialog')).toBeVisible()
    await assertAccessible(page)

    await page.getByTestId('change-pw-current').fill('WrongCurrentPass!1')
    await page.getByTestId('change-pw-new').fill('NewValidPassword!2026')
    await page.getByTestId('change-pw-submit').click()

    // ConfirmDialog intercepts before any API request is sent
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await assertAccessible(page)

    // Cancelling confirmation aborts the action
    await page.getByTestId('confirm-cancel').click()
    await expect(page.getByTestId('confirm-dialog')).toHaveCount(0)
    await expect(page.getByTestId('error-banner')).toHaveCount(0)

    // Accepting confirmation sends CSRF-protected request -> wrong current password shows stable code in ErrorBanner
    await page.getByTestId('change-pw-submit').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-accept').click()

    await expect(page.getByTestId('error-banner')).toBeVisible()
    await expect(page.getByTestId('error-code')).toContainText(/invalid_credentials|unauthenticated/)
    await assertAccessible(page)

    await page.keyboard.press('Escape')
    await expect(page.getByTestId('change-password-dialog')).toHaveCount(0)

    // Unknown route shows accessible NotFoundView
    await page.goto('/non-existent-workspace-route')
    await expect(page.getByTestId('not-found-view')).toBeVisible()
    await assertAccessible(page)

    // Root `/` serves self-only CSP header
    const rootResp = await page.request.get('/')
    expect(rootResp.headers()['content-security-policy']).toContain("default-src 'none'")
    expect(external).toEqual([])
  })
})
