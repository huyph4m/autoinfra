import AxeBuilder from '@axe-core/playwright'
import { type APIRequestContext, type Page, expect, test } from '@playwright/test'

const AUTHOR_LOGIN = 'author'
const OPERATOR_LOGIN = 'operator'
const OUTSIDER_LOGIN = 'outsider'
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

test.describe('T60 Scenarios, Templates Gallery, Revisions Diff & Role-Gated Approvals', () => {
  test('create blank & from Templates Gallery with SchemaForm validation, search/tag filter, duplicate, archive/restore, export/import, delete, and WCAG Axe (Criteria 1, 7)', async ({
    page,
  }) => {
    const external = trackExternalRequests(page)
    const uniqueSuffix = Date.now().toString(36)
    const blankTitle = `Blank Recon ${uniqueSuffix}`
    const tplTitle = `Segmented Cohort ${uniqueSuffix}`
    const uniqueTag = `cohort-${uniqueSuffix}`
    const importedTitle = `Imported Cohort ${uniqueSuffix}`

    await signInViaUi(page, AUTHOR_LOGIN, USER_PASS)

    // Left rail auto-discovers Scenarios without editing shared shell files
    await page.getByTestId('nav-item-scenarios').click()
    await expect(page).toHaveURL(/\/scenarios$/)
    await expect(page.getByTestId('scenarios-list-view')).toBeVisible()
    await assertAccessible(page)

    // 1. Create a blank scenario
    await page.getByTestId('scenarios-create-blank-btn').click()
    await expect(page.getByTestId('create-scenario-dialog')).toBeVisible()
    await assertAccessible(page)

    await page.getByTestId('create-scenario-title').fill(blankTitle)
    await page.getByTestId('create-scenario-summary').fill('Author blank topology workspace')
    await page.getByTestId('create-scenario-tags').fill(`recon, ${uniqueTag}-blank`)
    await page.getByTestId('create-scenario-audience').selectOption('private')
    await page.getByTestId('create-scenario-submit').click()

    await expect(page).toHaveURL(/\/scenarios\/scn_/)
    const blankId = page.url().split('/scenarios/')[1].split(/[?#]/)[0]
    await expect(page.getByTestId('scenario-detail-title')).toHaveText(blankTitle)
    await assertAccessible(page)

    // 2. Browse Templates Gallery (`/scenarios/templates`) and instantiate T51 starter template with variables
    await page.getByTestId('scenario-back-link').click()
    await page.getByTestId('scenarios-open-templates-btn').click()
    await expect(page).toHaveURL(/\/scenarios\/templates$/)
    await expect(page.getByTestId('templates-gallery-view')).toBeVisible()
    await expect(page.getByTestId('template-card-segmented-network')).toBeVisible()
    await expect(page.getByTestId('template-card-single-vm-sandbox')).toBeVisible()
    await assertAccessible(page)

    await page.getByTestId('template-open-segmented-network').click()
    await expect(page.getByTestId('template-instantiate-drawer')).toBeVisible()
    await expect(page.getByTestId('template-schema-table')).toBeVisible()
    await assertAccessible(page)

    // Out-of-range variable fails inline via SchemaForm and disables submission
    const wsInput = page.getByTestId('schema-field-workstation_count')
    await wsInput.fill('999')
    await expect(page.getByTestId('schema-error-workstation_count')).toBeVisible()
    await expect(page.getByTestId('template-create-scenario-btn')).toBeDisabled()

    // Valid variable value enables preview & draft scenario creation
    await wsInput.fill('3')
    await expect(page.getByTestId('schema-error-workstation_count')).toHaveCount(0)
    await page.getByTestId('template-scenario-title').fill(tplTitle)
    await page.getByTestId('template-scenario-tags').fill(`${uniqueTag}, starter`)

    await page.getByTestId('template-preview-btn').click()
    await expect(page.getByTestId('template-preview-banner')).toContainText('0 errors')

    await page.getByTestId('template-create-scenario-btn').click()
    await expect(page).toHaveURL(/\/scenarios\/scn_/)
    const tplScenarioId = page.url().split('/scenarios/')[1].split(/[?#]/)[0]
    await expect(page.getByTestId('scenario-detail-title')).toHaveText(tplTitle)
    await expect(page.getByTestId('scenario-detail-origin')).toContainText('template: segmented-network')
    const originalHash = await page.getByTestId('scenario-topology-hash').innerText()

    // 3. Return to `/scenarios`: search by title and filter by tag
    await page.getByTestId('scenario-back-link').click()
    await expect(page.getByTestId('scenarios-list-view')).toBeVisible()

    await page.getByTestId('data-table-search').fill(tplTitle)
    await expect(page.getByTestId(`scenario-link-${tplScenarioId}`)).toBeVisible()
    await expect(page.getByTestId(`scenario-link-${blankId}`)).toHaveCount(0)
    await page.getByTestId('scenarios-clear-filters').click()

    await page.getByTestId('scenarios-tag-filter').fill(uniqueTag)
    await expect(page.getByTestId(`scenario-link-${tplScenarioId}`)).toBeVisible()
    await expect(page.getByTestId(`scenario-link-${blankId}`)).toHaveCount(0)
    await page.getByTestId('scenarios-clear-filters').click()

    // 4. Duplicate scenario
    await page.getByTestId(`scenario-duplicate-${tplScenarioId}`).click()
    await expect(page.getByRole('link', { name: `${tplTitle} (Copy)`, exact: true })).toBeVisible()

    // 5. Archive & Restore via ConfirmDialog
    await page.getByTestId(`scenario-archive-${blankId}`).click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await assertAccessible(page)
    await page.getByTestId('confirm-accept').click()
    await expect(page.getByTestId(`scenario-link-${blankId}`)).toHaveCount(0)

    await page.getByTestId('scenarios-status-filter').selectOption('archived')
    await expect(page.getByTestId(`scenario-link-${blankId}`)).toBeVisible()
    await page.getByTestId(`scenario-restore-${blankId}`).click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-accept').click()

    await page.getByTestId('scenarios-status-filter').selectOption('')
    await expect(page.getByTestId(`scenario-link-${blankId}`)).toBeVisible()

    // 6. Export package & Import package preserving topology content hash
    await page.getByTestId(`scenario-export-${tplScenarioId}`).click()
    await expect(page.getByTestId('export-scenario-dialog')).toBeVisible()
    await assertAccessible(page)
    const exportedYaml = await page.getByTestId('export-scenario-yaml').inputValue()
    expect(exportedYaml).toContain('segmented')
    await page.keyboard.press('Escape')
    await expect(page.getByTestId('export-scenario-dialog')).toHaveCount(0)

    await page.getByTestId('scenarios-import-btn').click()
    await expect(page.getByTestId('import-scenario-dialog')).toBeVisible()
    await assertAccessible(page)
    await page.getByTestId('import-scenario-title').fill(importedTitle)
    await page.getByTestId('import-scenario-yaml').fill(exportedYaml)
    await page.getByTestId('import-scenario-submit').click()

    await expect(page).toHaveURL(/\/scenarios\/scn_/)
    await expect(page.getByTestId('scenario-detail-title')).toHaveText(importedTitle)
    await expect(page.getByTestId('scenario-topology-hash')).toHaveText(originalHash.trim())

    // 7. Delete blank scenario via ConfirmDialog (cancel first, then accept)
    await page.goto(`/scenarios/${blankId}`)
    await expect(page.getByTestId('scenario-detail-title')).toHaveText(blankTitle)
    await page.getByTestId('scenario-detail-delete').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-cancel').click()
    await expect(page.getByTestId('scenario-detail-title')).toHaveText(blankTitle)

    await page.getByTestId('scenario-detail-delete').click()
    await expect(page.getByTestId('confirm-dialog')).toBeVisible()
    await page.getByTestId('confirm-accept').click()
    await expect(page).toHaveURL(/\/scenarios$/)
    expect(external).toEqual([])
  })

  test('revision history, structural graph diff, permission-gated approval actions, and cross-tenant isolation (Criteria 2, 5, 7)', async ({
    page,
    request,
  }) => {
    const external = trackExternalRequests(page)
    const suffix = Date.now().toString(36)
    const sharedTitle = `Approval Diff Scenario ${suffix}`
    const privateTitle = `Private Author Scenario ${suffix}`

    // Seed a private scenario owned by `author` in `acme` to verify visibility isolation
    const authorToken = await bearerToken(request, AUTHOR_LOGIN, USER_PASS)
    const privRes = await request.post('/api/v1/scenarios', {
      headers: { Authorization: `Bearer ${authorToken}`, 'X-Cyberrange-Tenant': 'acme' },
      data: {
        title: privateTitle,
        sharing: { audience: 'private', right: 'view', users: [] },
      },
    })
    expect(privRes.ok()).toBeTruthy()
    const privateId = (await privRes.json()).id as string

    // Sign in as `author` (holds `topology.submit`, lacks `topology.approve`)
    await signInViaUi(page, AUTHOR_LOGIN, USER_PASS)
    await page.goto('/scenarios/templates')
    await page.getByTestId('template-open-single-vm-sandbox').click()
    await page.getByTestId('template-scenario-title').fill(sharedTitle)
    await page.getByTestId('template-create-scenario-btn').click()

    await expect(page).toHaveURL(/\/scenarios\/scn_/)
    const scenarioId = page.url().split('/scenarios/')[1].split(/[?#]/)[0]

    // Share with tenant (`edit`) so `operator` can also view/approve/edit
    await page.getByTestId('scenario-edit-metadata-btn').click()
    await expect(page.getByTestId('edit-scenario-dialog')).toBeVisible()
    await page.getByTestId('edit-scenario-audience').selectOption('tenant')
    await page.getByTestId('edit-scenario-right').selectOption('edit')
    await page.getByTestId('edit-scenario-save').click()
    await expect(page.getByTestId('edit-scenario-dialog')).toHaveCount(0)

    // Submit for review as `author`
    await page.getByTestId('scenario-submit-btn').click()
    await expect(page.getByTestId('scenario-decision-dialog')).toBeVisible()
    await page.getByTestId('scenario-decision-comment').fill('Ready for v1 security review')
    await page.getByTestId('scenario-decision-confirm').click()
    await expect(page.getByTestId('scenario-detail-status')).toContainText('In Review')

    // Criterion 2: `author` lacks `topology.approve` -> Approve/Reject buttons MUST NOT render
    await expect(page.getByTestId('scenario-approve-btn')).toHaveCount(0)
    await expect(page.getByTestId('scenario-reject-btn')).toHaveCount(0)
    await assertAccessible(page)

    // Sign out and sign in as `operator` (`range_operator` holds `topology.approve`)
    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('shell-sign-out').click()
    await signInViaUi(page, OPERATOR_LOGIN, USER_PASS)
    await page.goto(`/scenarios/${scenarioId}`)

    await expect(page.getByTestId('scenario-approve-btn')).toBeVisible()
    await expect(page.getByTestId('scenario-reject-btn')).toBeVisible()
    await page.getByTestId('scenario-approve-btn').click()
    await page.getByTestId('scenario-decision-comment').fill('Approved v1 baseline')
    await page.getByTestId('scenario-decision-confirm').click()
    await expect(page.getByTestId('scenario-detail-status')).toContainText('Approved')

    // Save a modified working draft on top of Approved Revision #1 to produce a structural diff
    const opToken = await bearerToken(request, OPERATOR_LOGIN, USER_PASS)
    const currentScn = await (
      await request.get(`/api/v1/scenarios/${scenarioId}`, {
        headers: { Authorization: `Bearer ${opToken}`, 'X-Cyberrange-Tenant': 'acme' },
      })
    ).json()
    const modifiedTopology = structuredClone(currentScn.topology)
    modifiedTopology.description = 'Updated topology description for revision diff check'
    modifiedTopology.variables = {
      ...(modifiedTopology.variables ?? {}),
      cohort_label: 'cohort-two',
    }
    const saveDraftRes = await request.put(`/api/v1/scenarios/${scenarioId}/draft`, {
      headers: { Authorization: `Bearer ${opToken}`, 'X-Cyberrange-Tenant': 'acme' },
      data: {
        topology: modifiedTopology,
        expected_version: currentScn.version,
        comment: 'Draft v2 changes',
      },
    })
    expect(saveDraftRes.ok()).toBeTruthy()

    await page.reload()
    await expect(page.getByTestId('scenario-revisions-table')).toContainText('Revision #1')
    await expect(page.getByTestId('scenario-revisions-table')).toContainText('Working Draft')
    await expect(page.getByTestId('scenario-diff-viewer')).toBeVisible()
    await expect(page.getByTestId('diff-changes-list')).toContainText('cohort_label')
    await assertAccessible(page)

    // Criterion 5: `operator` in `acme` cannot reach `author`'s private scenario by address
    await page.goto(`/scenarios/${privateId}`)
    await expect(page.getByTestId('scenario-not-found')).toBeVisible()
    await expect(page.locator('body')).not.toContainText(privateTitle)
    await assertAccessible(page)

    // Criterion 5: `outsider` in `globex` sees neither `acme` scenario in list nor by address
    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('shell-sign-out').click()
    await signInViaUi(page, OUTSIDER_LOGIN, USER_PASS)
    await page.goto('/scenarios')
    await expect(page.locator('body')).not.toContainText(sharedTitle)
    await page.goto(`/scenarios/${scenarioId}`)
    await expect(page.getByTestId('scenario-not-found')).toBeVisible()
    await expect(page.locator('body')).not.toContainText(sharedTitle)
    expect(external).toEqual([])
  })
})
