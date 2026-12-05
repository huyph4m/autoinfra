import fs from 'node:fs/promises'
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
  await page.goto('/sign-in')
  await expect(page.getByTestId('sign-in-view')).toBeVisible()
  await page.getByTestId('sign-in-login').fill(login)
  await page.getByTestId('sign-in-password').fill(password)
  await page.getByTestId('sign-in-submit').click()
  await expect(page.getByTestId('shell-layout')).toBeVisible()
}

async function bearerTokenFor(
  request: APIRequestContext,
  login: string,
  password: string,
): Promise<{ token: string; userId: string }> {
  const res = await request.post('/api/v1/auth/sign-in', {
    data: { login, password, delivery: 'bearer' },
  })
  expect(res.ok(), await res.text()).toBeTruthy()
  const body = (await res.json()) as { token: string; user: { id: string } }
  return { token: body.token, userId: body.user.id }
}

async function ensureColleagueViewer(
  request: APIRequestContext,
  adminToken: string,
  loginName: string,
): Promise<{ login: string; userId: string }> {
  const inviteRes = await request.post('/api/v1/users', {
    headers: { Authorization: `Bearer ${adminToken}`, 'X-Cyberrange-Tenant': 'acme' },
    data: {
      login: loginName,
      display_name: 'Casey Colleague',
      email: `${loginName}@acme.invalid`,
    },
  })
  expect(inviteRes.ok(), await inviteRes.text()).toBeTruthy()
  const invited = (await inviteRes.json()) as {
    user: { id: string }
    invitation: { token: string }
  }

  const acceptRes = await request.post('/api/v1/auth/accept-invitation', {
    data: { token: invited.invitation.token, password: USER_PASS },
  })
  expect(acceptRes.ok(), await acceptRes.text()).toBeTruthy()

  const assignRes = await request.post('/api/v1/rbac/assignments', {
    headers: { Authorization: `Bearer ${adminToken}`, 'X-Cyberrange-Tenant': 'acme' },
    data: {
      user_id: invited.user.id,
      role: 'viewer',
      scope: 'tenant',
    },
  })
  expect(assignRes.ok(), await assignRes.text()).toBeTruthy()
  return { login: loginName, userId: invited.user.id }
}

async function createApprovedScenario(
  request: APIRequestContext,
  authorToken: string,
  operatorToken: string,
  title: string,
): Promise<{ id: string; revisionId: string }> {
  // Instantiate starter definition-backed template or minimal valid topology
  const tplList = await request.get('/api/v1/templates', {
    headers: { Authorization: `Bearer ${authorToken}`, 'X-Cyberrange-Tenant': 'acme' },
  })
  expect(tplList.ok(), await tplList.text()).toBeTruthy()
  const templates = ((await tplList.json()) as { items: Array<{ id: string }> }).items
  const chosenTemplate =
    templates.find((t) => t.id === 'single-vm-sandbox') ??
    templates.find((t) => t.id === 'inline-dut') ??
    templates[0]
  expect(chosenTemplate).toBeTruthy()

  const createRes = await request.post('/api/v1/scenarios', {
    headers: { Authorization: `Bearer ${authorToken}`, 'X-Cyberrange-Tenant': 'acme' },
    data: {
      title,
      template_id: chosenTemplate!.id,
      sharing: { audience: 'tenant', right: 'view', users: [] },
    },
  })
  expect(createRes.status(), await createRes.text()).toBe(201)
  const scenario = (await createRes.json()) as { id: string }

  const submitRes = await request.post(`/api/v1/scenarios/${scenario.id}/submit`, {
    headers: { Authorization: `Bearer ${authorToken}`, 'X-Cyberrange-Tenant': 'acme' },
    data: { comment: 'Ready for Knowledge Center publication' },
  })
  expect(submitRes.ok(), await submitRes.text()).toBeTruthy()

  const approveRes = await request.post(`/api/v1/scenarios/${scenario.id}/approve`, {
    headers: { Authorization: `Bearer ${operatorToken}`, 'X-Cyberrange-Tenant': 'acme' },
    data: { comment: 'Approved by operator' },
  })
  expect(approveRes.ok(), await approveRes.text()).toBeTruthy()
  const approvedBody = (await approveRes.json()) as { latest_approved_revision_id: string }

  return {
    id: scenario.id,
    revisionId: approvedBody.latest_approved_revision_id,
  }
}

/** Deterministic 977-byte 64x64 1.2s VP8 WebM video with Cues seek index (zero runtime tool dependency). */
const VALID_WEBM_BASE64 =
  'GkXfo59ChoEBQveBAULygQRC84EIQoKEd2VibUKHgQJChYECGFOAZwH/////////EU2bdKtNu4tTq4QVSalmU6yBoU27i1OrhBZUrmtTrIHLTbuMU6uEElTDZ1OsggEY7AEAAAAAAABoAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAVSalmpSrXsYMPQkBNgIxMYXZmNjMuMS4xMDJXQYxMYXZmNjMuMS4xMDIWVK5ryK4BAAAAAAAAP9eBAXPFiAa9mJyafUranIEAIrWcg3VuZIiBAIaFVl9WUDiDgQEj44OEBfXhAOCQsIFAuoFAmoECVbCEVbmBARJUw2fWc3OfY8CAZ8iZRaOHRU5DT0RFUkSHjExhdmY2My4xLjEwMnNzsWPAi2PFiAa9mJyafUraZ8igRaOHRU5DT0RFUkSHk0xhdmM2My4xLjEwMiBsaWJ2cHgfQ7Z1QgfngQCjwIEAAIBQAwCdASpAAEAAAEcIhYWIhYSIAgICdaoCBsZG/VBakJgCmAD+/43k//20D/9tA//bQP/toH+N5vNasQCjloEAZADRAQABEBAAGAAYWC/0AAiOgACjwIEAyIBQAwCdASpAAEAAAEcIhYWIhYSIAgICdaoCBsZG/VBakJgCmAD+/43k//20D/9tA//bQP/toH+N5vNasQCjloEBLADRAQABEBAAGAAYWC/0AAiOgACjwIEBkIBQAwCdASpAAEAAAEcIhYWIhYSIAgICdaoCBsZG/VBakJgCmAD+/43k//20D/9tA//bQP/toH+N5vNasQCjloEB9ADRAQABEBAAGAAYWC/0AAiOgACjwIECWIBQAwCdASpAAEAAAEcIhYWIhYSIAgICdaoCBsZG/VBakJgCmAD+/43k//20D/9tA//bQP/toH+N5vNasQCjloECvADRAQABEBAAGAAYWC/0AAiOgACjwIEDIIBQAwCdASpAAEAAAEcIhYWIhYSIAgICdaoCBsZG/VBakJgCmAD+/43k//20D/9tA//bQP/toH+N5vNasQCjloEDhADRAQABEBAAGAAYWC/0AAiOgACjwIED6IBQAwCdASpAAEAAAEcIhYWIhYSIAgICdaoCBsZG/VBakJgCmAD+/43k//20D/9tA//bQP/toH+N5vNasQAfQ7Z1nOeCBEyjloEAAADRAQABEBAAGAAYWC/0AAiOgAA='

test.describe('T62 Knowledge Center UI/UX, Sharing, XSS Safety, Media, and Accessibility', () => {
  test('publishes a scenario, searches/filters library, enforces audience visibility with zero existence leak, and updates sharing immediately (Criteria 1, 5, 6)', async ({
    browser,
    page,
    request,
  }) => {
    const external = trackExternalRequests(page)

    const adminAuth = await bearerTokenFor(request, ADMIN_LOGIN, ADMIN_PASS)
    const authorAuth = await bearerTokenFor(request, AUTHOR_LOGIN, USER_PASS)
    const operatorAuth = await bearerTokenFor(request, OPERATOR_LOGIN, USER_PASS)
    const colleague = await ensureColleagueViewer(
      request,
      adminAuth.token,
      `colleague_${Date.now()}`,
    )

    const approved = await createApprovedScenario(
      request,
      authorAuth.token,
      operatorAuth.token,
      'Segmented WAF & IDS Reference Lab',
    )

    // 1. Restricted user (`audit.view` only) neither sees Knowledge Center nav item nor opens `/knowledge`
    await signInViaUi(page, RESTRICTED_LOGIN, USER_PASS)
    await expect(page.getByTestId('nav-item-knowledge')).toHaveCount(0)
    await page.goto('/knowledge')
    await expect(page).toHaveURL(/\/forbidden/)
    await expect(page.getByTestId('forbidden-view')).toBeVisible()
    await assertAccessible(page)
    await page.getByTestId('shell-sign-out').click()

    // 2. Sign in as `author`, navigate to Knowledge Center via left rail, and publish approved scenario
    await signInViaUi(page, AUTHOR_LOGIN, USER_PASS)
    await page.getByTestId('nav-item-knowledge').click()
    await expect(page).toHaveURL(/\/knowledge$/)
    await expect(page.getByTestId('knowledge-library-view')).toBeVisible()
    await assertAccessible(page)

    await page.getByTestId('open-publish-modal-btn').click()
    await expect(page.getByTestId('publish-scenario-modal')).toBeVisible()
    await assertAccessible(page)

    await page.getByTestId('publish-scenario-select').selectOption(approved.id)
    await page.getByTestId('publish-title-input').fill('Enterprise WAF Detection Blueprint')
    await page
      .getByTestId('publish-summary-input')
      .fill('Reference WAF and inline sensor architecture with walkthrough.')
    await page.getByTestId('publish-category-input').fill('detection')
    await page.getByTestId('publish-difficulty-select').selectOption('advanced')
    await page.getByTestId('publish-tags-input').fill('waf, inline-inspection')
    await page.getByTestId('publish-products-input').fill('acme-waf')
    await page.getByTestId('publish-audience-select').selectOption('private')
    await page
      .getByTestId('publish-script-input')
      .fill('# WAF Lab\n\nUnique walkthrough phrase: astral-falcon-telemetry.\n')
    await page.getByTestId('publish-submit-btn').click()

    await expect(page).toHaveURL(/\/knowledge\/lib_[A-Za-z0-9]+$/)
    await expect(page.getByTestId('entry-title')).toHaveText('Enterprise WAF Detection Blueprint')
    await expect(page.getByTestId('entry-origin-lineage')).toContainText(approved.id)
    await expect(page.getByTestId('topology-preview-card')).toBeVisible()
    await assertAccessible(page)

    const entryId = page.url().split('/').pop()!

    // 3. Open Share dialog -> verify current audience (`private`) and share with named user `operator` (`use` right)
    await page.getByTestId('entry-share-btn').click()
    await expect(page.getByTestId('share-entry-modal')).toBeVisible()
    await expect(page.getByTestId('share-current-summary')).toContainText('private')
    await assertAccessible(page)

    await page.getByTestId('share-audience-select').selectOption('users')
    await page.getByTestId('share-right-select').selectOption('use')
    await page.getByTestId('share-users-input').fill(operatorAuth.userId)
    await page.getByTestId('share-save-btn').click()

    await expect(page.getByTestId('share-entry-modal')).toHaveCount(0)
    await expect(page.getByTestId('entry-audience-badge')).toContainText(operatorAuth.userId)

    // 4. Verify in-audience user (`operator`) finds entry via search (title, tag, script text) and category/product filters
    const opCtx = await browser.newContext()
    const opPage = await opCtx.newPage()
    const opExternal = trackExternalRequests(opPage)
    await signInViaUi(opPage, OPERATOR_LOGIN, USER_PASS)
    await opPage.goto('/knowledge')
    await expect(opPage.getByTestId(`kc-card-${entryId}`)).toBeVisible()

    // Search by script-only text (`astral-falcon-telemetry`) + category + product filter
    await opPage.getByTestId('kc-search-input').fill('astral-falcon-telemetry')
    await opPage.getByTestId('kc-category-filter').selectOption('detection')
    await opPage.getByTestId('kc-product-filter').selectOption('acme-waf')
    await expect(opPage.getByTestId(`kc-card-${entryId}`)).toBeVisible()

    // Switch to Table view and check accessibility
    await opPage.getByTestId('kc-view-table').click()
    await expect(opPage.getByTestId('data-table')).toBeVisible()
    await assertAccessible(opPage)
    expect(opExternal).toEqual([])
    await opCtx.close()

    // 5. Verify out-of-audience same-tenant user (`colleague`) AND cross-tenant user (`outsider`) fail to find it with zero existence leak
    const colCtx = await browser.newContext()
    const colPage = await colCtx.newPage()
    await signInViaUi(colPage, colleague.login, USER_PASS)
    await colPage.goto('/knowledge')
    await colPage.getByTestId('kc-search-input').fill('astral-falcon-telemetry')
    await expect(colPage.getByTestId(`kc-card-${entryId}`)).toHaveCount(0)
    await expect(colPage.getByTestId('kc-empty-state')).toBeVisible()

    // Direct URL probe gives identical not-found screen with zero hint of existence
    await colPage.goto(`/knowledge/${entryId}`)
    await expect(colPage.getByTestId('kc-entry-not-found')).toBeVisible()
    await expect(colPage.locator('body')).not.toContainText('Enterprise WAF Detection Blueprint')
    await assertAccessible(colPage)

    const outCtx = await browser.newContext()
    const outPage = await outCtx.newPage()
    await signInViaUi(outPage, OUTSIDER_LOGIN, USER_PASS)
    await outPage.goto(`/knowledge/${entryId}`)
    await expect(outPage.getByTestId('kc-entry-not-found')).toBeVisible()
    await outCtx.close()

    // 6. Change Share dialog to `tenant` (`view` right) -> takes effect immediately for `colleague`!
    await page.getByTestId('entry-share-btn').click()
    await page.getByTestId('share-audience-select').selectOption('tenant')
    await page.getByTestId('share-right-select').selectOption('view')
    await page.getByTestId('share-save-btn').click()
    await expect(page.getByTestId('entry-audience-badge')).toContainText('tenant · view')

    await colPage.goto(`/knowledge/${entryId}`)
    await expect(colPage.getByTestId('entry-title')).toHaveText('Enterprise WAF Detection Blueprint')
    await expect(colPage.getByTestId('entry-caller-right')).toContainText('Your right: view')
    // View-only user does NOT see Use, Launch, Share, or Unpublish buttons
    await expect(colPage.getByTestId('entry-use-btn')).toHaveCount(0)
    await expect(colPage.getByTestId('entry-launch-btn')).toHaveCount(0)
    await colCtx.close()

    expect(external).toEqual([])
  })

  test('"Use this scenario" opens an independent copy in Designer, "Launch" starts an instance, and versions + confirmed unpublish work (Criteria 2, 6)', async ({
    browser,
    page,
    request,
  }) => {
    const external = trackExternalRequests(page)
    const authorAuth = await bearerTokenFor(request, AUTHOR_LOGIN, USER_PASS)
    const operatorAuth = await bearerTokenFor(request, OPERATOR_LOGIN, USER_PASS)

    const approved = await createApprovedScenario(
      request,
      authorAuth.token,
      operatorAuth.token,
      'Launchable Range Topology',
    )

    // Publish entry shared with tenant (`use` right)
    const pubRes = await request.post('/api/v1/knowledge/entries', {
      headers: { Authorization: `Bearer ${authorAuth.token}`, 'X-Cyberrange-Tenant': 'acme' },
      data: {
        scenario_id: approved.id,
        title: 'Incident Response Range v1',
        summary: 'Ready-to-launch blue-team topology.',
        category: 'training',
        tags: ['ir', 'sandbox'],
        products: ['acme-siem'],
        difficulty: 'intermediate',
        estimated_duration_minutes: 60,
        estimated_resources: { vcpu: 2, memory_mb: 4096, storage_gb: 20 },
        change_note: 'Initial v1 release',
        sharing: { audience: 'tenant', right: 'use', users: [] },
      },
    })
    expect(pubRes.status(), await pubRes.text()).toBe(201)
    const entry = (await pubRes.json()) as { id: string; revision_digest: string }

    // 1. Author publishes v2 and inspects version lineage + version selector (Criterion 6)
    await signInViaUi(page, AUTHOR_LOGIN, USER_PASS)
    await page.goto(`/knowledge/${entry.id}`)
    await expect(page.getByTestId('entry-title')).toHaveText('Incident Response Range v1')

    await page.getByTestId('entry-new-version-btn').click()
    await expect(page.getByTestId('new-version-modal')).toBeVisible()
    await assertAccessible(page)

    await page.getByTestId('new-version-title-input').fill('Incident Response Range v2')
    await page.getByTestId('new-version-note-input').fill('Updated title and notes for v2')
    await page.getByTestId('new-version-submit-btn').click()

    await expect(page.getByTestId('entry-title')).toHaveText('Incident Response Range v2')
    await expect(page.getByTestId('entry-version-row-1')).toBeVisible()
    await expect(page.getByTestId('entry-version-row-2')).toBeVisible()

    // Selecting v1 displays v1's historical metadata
    await page.getByTestId('entry-version-select').selectOption('1')
    await expect(page.getByTestId('entry-title')).toHaveText('Incident Response Range v1')
    await page.getByTestId('entry-version-select').selectOption('2')
    await expect(page.getByTestId('entry-title')).toHaveText('Incident Response Range v2')

    // 2. Operator launches an instance directly AND clicks "Use this scenario" to copy into Designer (Criterion 2)
    const opCtx = await browser.newContext()
    const opPage = await opCtx.newPage()
    const opExternal = trackExternalRequests(opPage)
    await signInViaUi(opPage, OPERATOR_LOGIN, USER_PASS)
    await opPage.goto(`/knowledge/${entry.id}`)

    // Launch instance via Launch modal
    await opPage.getByTestId('entry-launch-btn').click()
    await expect(opPage.getByTestId('launch-entry-modal')).toBeVisible()
    await assertAccessible(opPage)

    await opPage.getByTestId('launch-title-input').fill('Operator Live Drill Instance')
    await opPage.getByTestId('launch-submit-btn').click()

    await expect(opPage.getByTestId('launched-instance-banner')).toBeVisible()
    const bannerText = await opPage.getByTestId('launched-instance-banner').textContent()
    const instanceIdMatch = /ins_[A-Za-z0-9]+/.exec(bannerText ?? '')
    expect(instanceIdMatch).toBeTruthy()

    // Verify instance is active via API
    const insCheck = await request.get(`/api/v1/instances/${instanceIdMatch![0]}`, {
      headers: { Authorization: `Bearer ${operatorAuth.token}`, 'X-Cyberrange-Tenant': 'acme' },
    })
    expect(insCheck.ok(), await insCheck.text()).toBeTruthy()
    expect(((await insCheck.json()) as { state: string }).state).toBe('active')

    // Click "Use this scenario" -> creates independent copy with origin recorded & opens in Designer!
    await opPage.getByTestId('entry-use-btn').click()
    await expect(opPage).toHaveURL(/\/designer\/scn_[A-Za-z0-9]+$/)
    await expect(opPage.getByTestId('canvas')).toBeVisible()

    const copiedScenarioId = opPage.url().split('/').pop()!
    const copiedCheck = await request.get(`/api/v1/scenarios/${copiedScenarioId}`, {
      headers: { Authorization: `Bearer ${operatorAuth.token}`, 'X-Cyberrange-Tenant': 'acme' },
    })
    expect(copiedCheck.ok(), await copiedCheck.text()).toBeTruthy()
    const copiedScenario = (await copiedCheck.json()) as {
      origin: { kind: string; id: string; topology_hash: string }
    }
    expect(copiedScenario.origin).toEqual({
      kind: 'library_entry',
      id: entry.id,
      topology_hash: entry.revision_digest,
    })

    // 3. Author unpublishes entry -> intercepted by ConfirmDialog first (Criterion 6)
    await page.getByTestId('entry-unpublish-btn').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await assertAccessible(page)

    // Cancel keeps entry published
    await page.getByTestId('confirm-cancel').click()
    await expect(page.getByTestId('confirm-dialog')).toHaveCount(0)

    // Accept unpublishes entry
    await page.getByTestId('entry-unpublish-btn').click()
    await page.getByTestId('confirm-accept').click()
    await expect(page.getByTestId('entry-republish-btn')).toBeVisible()

    // Operator can no longer view unpublished entry, while existing copied scenario stays intact
    await opPage.goto(`/knowledge/${entry.id}`)
    await expect(opPage.getByTestId('kc-entry-not-found')).toBeVisible()
    const keptCheck = await request.get(`/api/v1/scenarios/${copiedScenarioId}`, {
      headers: { Authorization: `Bearer ${operatorAuth.token}`, 'X-Cyberrange-Tenant': 'acme' },
    })
    expect(keptCheck.ok()).toBeTruthy()

    expect(opExternal).toEqual([])
    expect(external).toEqual([])
    await opCtx.close()
  })

  test('renders hostile Markdown without XSS, edits/previews script versions, plays & seeks uploaded video via HTTP Range, handles external links without fetching, pre-checks over-limit uploads before sending bytes, and manages attachments (Criteria 3, 4, 6)', async ({
    page,
    request,
  }) => {
    const external = trackExternalRequests(page)
    const authorAuth = await bearerTokenFor(request, AUTHOR_LOGIN, USER_PASS)
    const operatorAuth = await bearerTokenFor(request, OPERATOR_LOGIN, USER_PASS)

    const approved = await createApprovedScenario(
      request,
      authorAuth.token,
      operatorAuth.token,
      'Media & Script Verification Lab',
    )

    const hostileMarkdown = [
      '# Hostile Demo Script',
      '',
      '<script>window.__kcXssScript = true</script>',
      '',
      '<img src="x" onerror="window.__kcXssImg = true">',
      '',
      'Click [Attack Link](javascript:window.__kcXssLink=true) or [Safe Guide](https://guide.example.org/step1).',
    ].join('\n')

    const pubRes = await request.post('/api/v1/knowledge/entries', {
      headers: { Authorization: `Bearer ${authorAuth.token}`, 'X-Cyberrange-Tenant': 'acme' },
      data: {
        scenario_id: approved.id,
        title: 'XSS & Video Range Lab',
        summary: 'Verifies safe Markdown rendering, Range video seeking, and asset checksums.',
        category: 'detection',
        tags: ['media'],
        products: ['acme-sensor'],
        difficulty: 'beginner',
        sharing: { audience: 'tenant', right: 'use', users: [] },
        script: hostileMarkdown,
      },
    })
    expect(pubRes.status(), await pubRes.text()).toBe(201)
    const entry = (await pubRes.json()) as { id: string }

    await signInViaUi(page, AUTHOR_LOGIN, USER_PASS)
    await page.goto(`/knowledge/${entry.id}`)

    // 1. Criterion 3: Demo Script reader renders Markdown safely without executing `<script>`, `onerror`, or `javascript:`
    await page.getByTestId('tab-script').click()
    const reader = page.getByTestId('script-reader-html')
    await expect(reader).toBeVisible()
    await expect(reader).toContainText('Hostile Demo Script')
    await expect(reader).toContainText('<script>window.__kcXssScript = true</script>')
    await expect(reader.locator('script')).toHaveCount(0)
    await expect(reader.locator('img')).toHaveCount(0)
    await expect(reader.locator('a[href^="javascript:"]')).toHaveCount(0)

    const safeAnchor = reader.locator('a', { hasText: 'Safe Guide' })
    await expect(safeAnchor).toHaveAttribute('href', 'https://guide.example.org/step1')
    await expect(safeAnchor).toHaveAttribute('rel', /noopener/)

    const xssFlags = await page.evaluate(() => ({
      s: (window as unknown as Record<string, unknown>).__kcXssScript,
      i: (window as unknown as Record<string, unknown>).__kcXssImg,
      l: (window as unknown as Record<string, unknown>).__kcXssLink,
    }))
    expect(xssFlags).toEqual({ s: undefined, i: undefined, l: undefined })
    await assertAccessible(page)

    // Split-pane Markdown editor previews safely and saves v2 with history
    await page.getByTestId('script-edit-btn').click()
    await expect(page.getByTestId('script-editor-pane')).toBeVisible()
    await assertAccessible(page)

    await page
      .getByTestId('script-editor-textarea')
      .fill('# Clean Walkthrough v2\n\n- Verify sensor link\n- Inspect alerts\n')
    await expect(page.getByTestId('script-live-preview')).toContainText('Clean Walkthrough v2')
    await expect(page.getByTestId('script-live-preview')).toContainText('Verify sensor link')
    await page.getByTestId('script-change-note-input').fill('Cleaned up walkthrough for v2')
    await page.getByTestId('script-save-btn').click()

    await expect(page.getByTestId('script-reader-html')).toContainText('Clean Walkthrough v2')
    await page.getByTestId('script-version-select').selectOption('1')
    await expect(page.getByTestId('script-historical-banner')).toBeVisible()
    await expect(page.getByTestId('script-reader-html')).toContainText('Hostile Demo Script')
    await page.getByTestId('script-version-select').selectOption('2')

    // 2. Criterion 4: Video & Attachments tab — client-side over-limit pre-check BEFORE sending any bytes
    await page.getByTestId('tab-media').click()
    await expect(page.getByTestId('video-and-assets-panel')).toBeVisible()
    await assertAccessible(page)

    let uploadApiCalls = 0
    page.on('request', (req) => {
      if (req.url().includes('/uploads')) {
        uploadApiCalls += 1
      }
    })

    // Select a 26 MB attachment (default attachment limit is 25 MB) -> rejected client-side with 0 network bytes sent!
    const overLimitBuffer = Buffer.alloc(26 * 1024 * 1024, 0x25)
    await page.getByTestId('attachment-file-input').setInputFiles({
      name: 'oversize-guide.pdf',
      mimeType: 'application/pdf',
      buffer: overLimitBuffer,
    })
    await expect(page.getByTestId('attachment-upload-limit-error')).toBeVisible()
    await expect(page.getByTestId('attachment-upload-limit-error')).toContainText('25 MB')
    await expect(page.getByTestId('attachment-upload-submit-btn')).toBeDisabled()
    expect(uploadApiCalls).toBe(0)

    // Also verify video client-side limit pre-check before any bytes are sent
    await page.evaluate(() => {
      window.__CYBERRANGE_KNOWLEDGE_LIMITS__ = {
        maxVideoBytes: 1024 * 1024, // 1 MB configured limit for fast video pre-check verification
      }
    })
    await page.getByTestId('video-file-input').setInputFiles({
      name: 'too-large-demo.webm',
      mimeType: 'video/webm',
      buffer: Buffer.alloc(2 * 1024 * 1024, 0x1a),
    })
    await expect(page.getByTestId('video-upload-limit-error')).toBeVisible()
    await expect(page.getByTestId('video-upload-limit-error')).toContainText('1 MB')
    await expect(page.getByTestId('video-upload-submit-btn')).toBeDisabled()
    expect(uploadApiCalls).toBe(0)

    // Restore default 500 MB video limit and upload a genuine playable WebM video
    await page.evaluate(() => {
      delete window.__CYBERRANGE_KNOWLEDGE_LIMITS__
    })
    const webmBuffer = Buffer.from(VALID_WEBM_BASE64, 'base64')
    const rangeStatuses: number[] = []
    const acceptRangesHeaders: string[] = []
    page.on('response', (res) => {
      if (res.url().includes(`/api/v1/knowledge/entries/${entry.id}/assets/`)) {
        rangeStatuses.push(res.status())
        const ar = res.headers()['accept-ranges']
        if (ar) acceptRangesHeaders.push(ar)
      }
    })

    await page.getByTestId('video-file-input').setInputFiles({
      name: 'walkthrough.webm',
      mimeType: 'video/webm',
      buffer: webmBuffer,
    })
    await expect(page.getByTestId('video-upload-limit-error')).toHaveCount(0)
    await page.getByTestId('video-upload-submit-btn').click()

    const videoEl = page.getByTestId('knowledge-video-player')
    await expect(videoEl).toBeVisible()
    await expect(page.getByTestId('video-asset-metadata')).toContainText('walkthrough.webm')
    await expect(page.getByTestId('video-asset-metadata')).toContainText('SHA-256')
    expect(rangeStatuses).toContain(206)
    expect(acceptRangesHeaders).toContain('bytes')

    // Play & seek the uploaded video in the browser, and verify direct HTTP Range 206 partial slice
    const seekResult = await videoEl.evaluate(async (el: HTMLVideoElement) => {
      el.muted = true
      if (el.readyState < 1) {
        await new Promise<void>((resolve, reject) => {
          const timer = setTimeout(() => resolve(), 4000)
          el.addEventListener(
            'loadedmetadata',
            () => {
              clearTimeout(timer)
              resolve()
            },
            { once: true },
          )
          el.addEventListener(
            'error',
            () => {
              clearTimeout(timer)
              reject(new Error(`Video load error code=${el.error?.code}`))
            },
            { once: true },
          )
        })
      }

      const seeked = new Promise<void>((resolve) => {
        const timer = setTimeout(() => resolve(), 3000)
        el.addEventListener(
          'seeked',
          () => {
            clearTimeout(timer)
            resolve()
          },
          { once: true },
        )
      })
      el.currentTime = 0.5
      await seeked

      return {
        readyState: el.readyState,
        duration: el.duration,
        currentTime: el.currentTime,
      }
    })
    expect(seekResult.readyState).toBeGreaterThanOrEqual(1)
    expect(seekResult.duration).toBeGreaterThan(0.5)
    expect(seekResult.currentTime).toBeGreaterThanOrEqual(0.4)

    // Also verify partial byte-range request directly against the asset endpoint
    const assetListRes = await request.get(`/api/v1/knowledge/entries/${entry.id}/assets`, {
      headers: { Authorization: `Bearer ${authorAuth.token}`, 'X-Cyberrange-Tenant': 'acme' },
    })
    const videoAssetId = ((await assetListRes.json()) as { items: Array<{ id: string }> }).items[0]!.id
    const partialRes = await request.get(
      `/api/v1/knowledge/entries/${entry.id}/assets/${videoAssetId}`,
      {
        headers: {
          Authorization: `Bearer ${authorAuth.token}`,
          'X-Cyberrange-Tenant': 'acme',
          Range: 'bytes=0-31',
        },
      },
    )
    expect(partialRes.status()).toBe(206)
    expect(partialRes.headers()['content-range']).toBe(`bytes 0-31/${webmBuffer.length}`)

    // External video link: stored and displayed cleanly without server or page fetching external host
    await page
      .getByTestId('video-link-input')
      .fill('https://videos.example.org/demo-recording?session=9')
    await page.getByTestId('video-link-save-btn').click()

    await expect(page.getByTestId('knowledge-video-link-card')).toBeVisible()
    await expect(page.getByTestId('knowledge-video-external-link')).toHaveAttribute(
      'href',
      'https://videos.example.org/demo-recording?session=9',
    )

    // Upload valid PDF attachment, verify checksum, download cleanly, and delete with ConfirmDialog
    const pdfPayload = Buffer.from('%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n', 'utf-8')
    await page.getByTestId('attachment-file-input').setInputFiles({
      name: 'Lab-Handout.pdf',
      mimeType: 'application/pdf',
      buffer: pdfPayload,
    })
    await page.getByTestId('attachment-upload-submit-btn').click()

    await expect(page.getByTestId('attachments-table')).toContainText('Lab-Handout.pdf')
    await expect(page.getByTestId('attachments-table')).toContainText('application/pdf')
    await expect(page.getByTestId('attachments-table')).toContainText('sha256:')

    const downloadBtn = page.locator('[data-testid^="attachment-download-"]').first()
    const [download] = await Promise.all([page.waitForEvent('download'), downloadBtn.click()])
    const downloadedPath = await download.path()
    expect(downloadedPath).toBeTruthy()
    const downloadedBytes = await fs.readFile(downloadedPath!)
    expect(downloadedBytes.equals(pdfPayload)).toBe(true)

    // Dark theme WCAG accessibility check on populated Entry Detail media tab
    await page.getByTestId('theme-toggle').click()
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
    await assertAccessible(page)
    await page.getByTestId('theme-toggle').click()

    // Delete attachment requires ConfirmDialog confirmation (Criterion 6)
    const deleteBtn = page.locator('[data-testid^="attachment-delete-"]').first()
    await deleteBtn.click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-accept').click()
    await expect(page.getByTestId('attachments-empty-state')).toBeVisible()

    expect(external).toEqual([])
  })
})
