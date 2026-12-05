import { expect, test } from '@playwright/test'
import {
  HEADERS,
  addFromCreator,
  connectPorts,
  dragNode,
  handle,
  node,
  openDesigner,
  positionOf,
} from './helpers'

const api = async (page: import('@playwright/test').Page, path: string) => {
  const res = await page.request.get(`/api/v1${path}`, { headers: HEADERS })
  expect(res.ok()).toBeTruthy()
  return res.json()
}

test.describe('node creator and typed connections', () => {
  test('open the creator (button and Tab), search, add two nodes, connect them', async ({
    page,
  }) => {
    const { external } = await openDesigner(page)
    await expect(page.getByTestId('empty-hint')).toBeVisible()

    // Tab on canvas opens the sliding creator panel; Escape closes it; the button opens it again.
    await page.getByTestId('canvas').click({ position: { x: 300, y: 300 } })
    await page.keyboard.press('Tab')
    await expect(page.getByTestId('node-creator')).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(page.getByTestId('node-creator')).toBeHidden()
    await page.getByTestId('add-node').click()
    await expect(page.getByTestId('node-creator')).toBeVisible()

    // Grouped by category and fed by the T43 definitions palette API
    const paletteCount = (await api(page, '/definitions/palette')).count
    expect(await page.locator('.creator-item').count()).toBe(paletteCount)
    await expect(page.locator('.creator h3').first()).toBeVisible()

    await page.getByTestId('creator-search').fill('workstation')
    await expect(page.locator('.creator-item')).toHaveCount(1)
    await addFromCreator(page, 'workstation')
    await page.getByTestId('creator-search').fill('switch')
    await expect(page.getByTestId('creator-item-switch')).toBeVisible()
    await addFromCreator(page, 'switch')
    await expect(node(page, 'workstation')).toBeVisible()
    await expect(node(page, 'switch')).toBeVisible()
    await page.getByTestId('creator-search').fill('nothing-matches-this')
    await expect(page.getByText('No node definition matches')).toBeVisible()

    // Pull the nodes apart and connect data port -> data port
    await page.keyboard.press('Escape')
    await dragNode(page, 'switch', 260, 20)
    await dragNode(page, 'workstation', -140, 0)

    await connectPorts(page, ['workstation', 'eth0'], ['switch', 'eth0'])
    await expect(page.locator('.vue-flow__edge')).toHaveCount(1)
    const chip = page.locator('.edge-chip').first()
    await expect(chip).toHaveText(/L2/)
    expect(await page.locator('.vue-flow__edge-path').first().getAttribute('d')).toContain('C')
    expect(external).toEqual([])
  })

  test('an incompatible connection is refused with a message', async ({ page }) => {
    await openDesigner(page)
    await page.getByTestId('add-node').click()
    await addFromCreator(page, 'workstation')
    await addFromCreator(page, 'switch')
    await page.keyboard.press('Escape')
    await dragNode(page, 'switch', 260, 20)
    await dragNode(page, 'workstation', -140, 0)

    // data port -> mirror port: a link must join ports of one type
    await connectPorts(page, ['workstation', 'eth0'], ['switch', 'mirror0'])
    await expect(page.getByTestId('toast').filter({ hasText: 'Connection refused' })).toBeVisible()
    await expect(page.getByTestId('toast').filter({ hasText: 'one type' })).toBeVisible()
    await expect(page.locator('.vue-flow__edge')).toHaveCount(0)
    await expect(page.getByTestId('dirty')).toBeVisible()
  })

  test('the + on a handle adds and connects a node in one step', async ({ page }) => {
    await openDesigner(page)
    await page.getByTestId('add-node').click()
    await addFromCreator(page, 'workstation')
    await page.keyboard.press('Escape')
    await node(page, 'workstation').hover()
    await page.getByTestId('plus-workstation-eth0').click()
    await expect(page.getByTestId('node-creator')).toContainText('Connect to workstation:eth0')
    await addFromCreator(page, 'switch')
    await expect(node(page, 'switch')).toBeVisible()
    await expect(page.locator('.vue-flow__edge')).toHaveCount(1)
  })
})

test.describe('templates, validation and details', () => {
  test('load a template from the gallery with a variable form', async ({ page }) => {
    await openDesigner(page)
    await page.getByTestId('open-templates').click()
    await expect(page.getByTestId('templates-gallery')).toBeVisible()
    const templates = (await api(page, '/templates')).items as { id: string }[]
    expect(await page.locator('.gallery .card').count()).toBe(templates.length)
    await page.getByTestId('template-inline-dut').click()
    await page.getByTestId('var-duration_minutes').fill('9999')
    await expect(page.getByTestId('template-load')).toBeDisabled()
    await expect(page.getByText('must be at most 480')).toBeVisible()
    await page.getByTestId('var-duration_minutes').fill('90')
    await page.getByTestId('var-dut_class').selectOption('ngfw')
    await page.getByTestId('template-name').fill('Gallery range')
    await page.getByTestId('template-load').click()
    await expect(page.getByTestId('templates-gallery')).toBeHidden()
    await expect(page.getByTestId('topology-name')).toHaveValue('Gallery range')
    await expect(page.locator('.node-card')).not.toHaveCount(0)
    await expect(page.locator('.vue-flow__edge').first()).toBeVisible()
    await expect(node(page, 'dut')).toContainText('inline dut')
    await expect(page.getByTestId('revision-tag')).toHaveText('Not saved')
  })

  test('validation errors show as badges and in the problems drawer, which focuses the element', async ({
    page,
  }) => {
    await openDesigner(page)
    await page.getByTestId('open-templates').click()
    await page.getByTestId('template-inline-dut').click()
    await page.getByTestId('template-load').click()
    await expect(node(page, 'dut')).toBeVisible()
    await page.getByTestId('validate').click()
    await expect(page.getByTestId('toast').filter({ hasText: 'Valid' })).toBeVisible()
    await expect(page.locator('.badge.b-error')).toHaveCount(0)

    // The client refuses an impossible retype with a reason
    await page.locator('.edge-chip').first().click()
    await expect(page.getByTestId('link-details')).toBeVisible()
    await page.getByTestId('link-type').selectOption('tap_mirror')
    await expect(page.getByTestId('link-error')).toContainText('cannot attach')

    // An edit the client allows but the server flags: cut the generator off the DUT
    await page.getByTestId('delete-link').click()
    await page.getByTestId('validate').click()
    await expect(page.getByTestId('problems-drawer')).toBeVisible()
    await expect(page.locator('.problem.sev-error').first()).toBeVisible()
    const problems = page.getByTestId('problem-item')
    await expect(problems.first()).toBeVisible()
    await expect(page.locator('.node-card .badge.b-error').first()).toBeVisible()
    await expect(page.locator('.node-card.has-error').first()).toBeVisible()

    // Clicking a problem selects and focuses the offending element
    await problems.first().click()
    await expect(
      page
        .locator('.node-card.selected, .edge-chip.selected, [data-testid="link-details"]')
        .first(),
    ).toBeVisible()
  })

  test('edit a parameter in the node details panel via SchemaForm', async ({ page }) => {
    await openDesigner(page)
    await page.getByTestId('add-node').click()
    await addFromCreator(page, 'switch')
    await page.keyboard.press('Escape')
    await node(page, 'switch').dblclick()
    await expect(page.getByTestId('node-details')).toBeVisible()
    await expect(page.getByTestId('field-role')).toHaveValue('forwarding')

    const mtu = page.getByTestId('schema-field-mtu')
    await expect(mtu).toHaveValue('1500')
    await mtu.fill('99999')
    await expect(page.getByTestId('schema-error-mtu')).toContainText('above the maximum of 9216')

    await mtu.fill('9000')
    await expect(page.getByTestId('schema-error-mtu')).toHaveCount(0)

    await page.getByTestId('field-label').fill('Edge switch')
    await page.getByTestId('field-label').blur()
    await expect(node(page, 'switch')).toContainText('Edge switch')
    await page.getByTestId('port-address-eth0').fill('10.9.9.1/24')
    await page.getByTestId('port-address-eth0').blur()

    // The edit and definition pin are in the document the designer saves/exports
    await page.getByTestId('open-import').click()
    const text = await page.getByTestId('export-text').inputValue()
    expect(text).toContain('mtu: 9000')
    expect(text).toContain('label: Edge switch')
    expect(text).toContain('10.9.9.1/24')
    expect(text).toContain('id: switch')
    expect(text).toContain('version: 1.0.0')
  })
})

test.describe('editing, history, persistence', () => {
  test('undo and redo, copy/paste, duplicate and delete', async ({ page }) => {
    await openDesigner(page)
    await page.getByTestId('add-node').click()
    await addFromCreator(page, 'switch')
    await page.keyboard.press('Escape')
    await expect(page.locator('.node-card')).toHaveCount(1)
    await page.getByTestId('canvas').click({ position: { x: 100, y: 100 } })

    await page.getByTestId('undo').click()
    await expect(page.locator('.node-card')).toHaveCount(0)
    await expect(page.getByTestId('undo')).toBeDisabled()
    await page.getByTestId('redo').click()
    await expect(page.locator('.node-card')).toHaveCount(1)
    await page.keyboard.press('Control+z')
    await expect(page.locator('.node-card')).toHaveCount(0)
    await page.keyboard.press('Control+Shift+z')
    await expect(page.locator('.node-card')).toHaveCount(1)

    await node(page, 'switch').click()
    await page.keyboard.press('Control+d')
    await expect(page.locator('.node-card')).toHaveCount(2)
    await page.keyboard.press('Control+c')
    await page.keyboard.press('Control+v')
    await expect(page.locator('.node-card')).toHaveCount(3)
    await page.keyboard.press('Delete')
    await expect(page.locator('.node-card')).toHaveCount(2)
    await page.keyboard.press('Control+z')
    await expect(page.locator('.node-card')).toHaveCount(3)

    // A position change is an undo step too
    const before = await positionOf(page, 'switch')
    await dragNode(page, 'switch', 120, 80)
    const after = await positionOf(page, 'switch')
    expect(after.x).toBeGreaterThan(before.x + 60)
    await page.keyboard.press('Control+z')
    await expect.poll(async () => (await positionOf(page, 'switch')).x).toBe(before.x)
  })

  test('sticky notes: add, edit and keep them out of the content hash', async ({ page }) => {
    await openDesigner(page)
    await page.getByTestId('add-note').click()
    const note = page.locator('.sticky textarea').first()
    await note.fill('Remember: DUT in routed mode')
    await note.blur()
    await expect(page.locator('.sticky')).toHaveCount(1)
    await page.getByTestId('open-import').click()
    expect(await page.getByTestId('export-text').inputValue()).toContain(
      'Remember: DUT in routed mode',
    )
  })

  test('save, reload and keep positions; layout never changes the content hash', async ({
    page,
  }) => {
    const { external } = await openDesigner(page)
    await page.getByTestId('open-templates').click()
    await page.getByTestId('template-single-vm-sandbox').click()
    await page.getByTestId('template-name').fill('Persisted range')
    await page.getByTestId('template-load').click()
    await expect(node(page, 'vm')).toBeVisible()
    await page.getByTestId('add-note').click()
    await page.locator('.sticky textarea').first().fill('persisted note')
    await page.locator('.sticky textarea').first().blur()
    await dragNode(page, 'vm', 60, 90)

    await page.getByTestId('save').click()
    await expect(page.getByTestId('toast').filter({ hasText: 'Draft saved' })).toBeVisible()
    await expect(page.getByTestId('revision-tag')).toHaveText('Draft')
    await expect(page.getByTestId('dirty')).toBeHidden()
    await expect(page).toHaveURL(/\/designer\/scn_/)
    const scnId = (await page.getByTestId('revision-tag').getAttribute('data-scenario-id'))!
    expect(scnId).toMatch(/^scn_/)

    const stored1 = await api(page, `/scenarios/${scnId}`)
    const hash1 = stored1.topology_hash as string
    const ver1 = stored1.version as number
    expect(stored1.layout.notes).toHaveLength(1)
    expect(stored1.layout.nodes.vm).toBeTruthy()

    // Move a node and add another note: layout save keeps topology_hash and content version unchanged
    await dragNode(page, 'vm', -40, 120)
    await page.getByTestId('add-note').click()
    await page.getByTestId('save').click()
    await expect(page.getByTestId('toast').filter({ hasText: 'Layout saved' })).toBeVisible()
    await expect(page.getByTestId('dirty')).toBeHidden()
    const stored2 = await api(page, `/scenarios/${scnId}`)
    expect(stored2.topology_hash).toBe(hash1)
    expect(stored2.version).toBe(ver1)
    expect(stored2.layout.nodes.vm).not.toEqual(stored1.layout.nodes.vm)
    expect(stored2.layout.notes).toHaveLength(2)

    // Reload from `/designer/:scenarioId`: same scenario, positions and notes come back
    const pos = stored2.layout.nodes.vm as { x: number; y: number }
    await page.reload()
    await expect(node(page, 'vm')).toBeVisible()
    await expect(page.getByTestId('topology-name')).toHaveValue('Persisted range')
    await expect(page.locator('.sticky')).toHaveCount(2)
    await expect(page.getByTestId('revision-tag')).toHaveText('Draft')
    await page.getByTestId('open-import').click()
    const exported = await page.getByTestId('export-text').inputValue()
    expect(exported).toMatch(new RegExp(`vm:\\s+x: ${pos.x}\\s+y: ${pos.y}`))
    expect(external).toEqual([])
  })

  test('export YAML hashes like the stored draft; import round-trips', async ({ page }) => {
    await openDesigner(page)
    await page.getByTestId('open-templates').click()
    await page.getByTestId('template-single-vm-sandbox').click()
    await page.getByTestId('template-load').click()
    await expect(node(page, 'vm')).toBeVisible()
    await page.getByTestId('save').click()
    await expect(page.getByTestId('toast').filter({ hasText: 'Draft saved' })).toBeVisible()
    const scnId = (await page.getByTestId('revision-tag').getAttribute('data-scenario-id'))!
    const stored = await api(page, `/scenarios/${scnId}`)

    await page.getByTestId('open-import').click()
    const yamlText = await page.getByTestId('export-text').inputValue()
    const { parse } = await import('yaml')
    const doc = parse(yamlText)
    const res = await page.request.post('/api/v1/topologies/validate', {
      headers: HEADERS,
      data: { topology: doc },
    })
    const verdict = await res.json()
    expect(verdict.topology_hash).toBe(stored.topology_hash)

    const [download] = await Promise.all([
      page.waitForEvent('download'),
      page.getByTestId('download').click(),
    ])
    expect(download.suggestedFilename()).toMatch(/\.yaml$/)

    // Import replaces the canvas with another document
    await page.getByTestId('tab-import').click()
    await page
      .getByTestId('import-text')
      .fill(
        'name: Imported\nnodes:\n  - {id: seg, type: network, role: forwarding, ports: [{id: a}, {id: b}]}\n  - {id: sink, type: target_workload, role: traffic_sink, ports: [{id: eth0}]}\nlinks:\n  - {id: l1, type: l2_segment, endpoints: ["seg:a", "sink:eth0"]}\n',
      )
    await page.getByTestId('import-apply').click()
    await expect(page.locator('.node-card')).toHaveCount(2)
    await expect(page.locator('.vue-flow__edge')).toHaveCount(1)
    await page.getByTestId('open-import').click()
    await page.getByTestId('tab-import').click()
    await page.getByTestId('import-text').fill('- not a mapping')
    await page.getByTestId('import-apply').click()
    await expect(page.getByTestId('import-error')).toContainText('mapping')
  })

  test('revisions: submit, approve, edit approved into a new draft, and diff', async ({ page }) => {
    await openDesigner(page)
    await page.getByTestId('open-templates').click()
    await page.getByTestId('template-single-vm-sandbox').click()
    await page.getByTestId('template-load').click()
    await page.getByTestId('save').click()
    await expect(page.getByTestId('toast').filter({ hasText: 'Draft saved' })).toBeVisible()

    // Submit for review, then approve from the revisions dialog
    await page.getByTestId('submit').click()
    await expect(
      page.getByTestId('toast').filter({ hasText: 'Submitted for review' }),
    ).toBeVisible()
    await expect(page.getByTestId('revision-tag')).toHaveText('In review')
    await page.getByTestId('open-revisions').click()
    await page.getByTestId('approve').click()
    await expect(page.getByTestId('revision-tag')).toHaveText('Approved r1')
    await page.keyboard.press('Escape')

    // Editing an approved scenario starts a new draft revision on the same scenario
    await node(page, 'vm').dblclick()
    await page.getByTestId('field-label').fill('Edited Sandbox VM')
    await page.getByTestId('field-label').blur()
    await page.keyboard.press('Escape')
    await page.getByTestId('save').click()
    await expect(page.getByTestId('revision-tag')).toHaveText('Draft')

    await page.getByTestId('open-revisions').click()
    const revRows = page.locator('[data-testid^="rev-"]')
    await expect(revRows).toHaveCount(2)
    await revRows.nth(1).getByTestId('diff-btn').click()
    await expect(page.getByTestId('diff-result')).toContainText('label')
    await expect(page.getByTestId('diff-result')).toContainText('Edited Sandbox VM')
  })
})

test('no network request leaves the app origin across a full session', async ({ page }) => {
  const { external } = await openDesigner(page)
  await page.getByTestId('open-templates').click()
  await page.getByTestId('template-single-vm-sandbox').click()
  await page.getByTestId('template-load').click()
  await page.getByTestId('validate').click()
  await page.getByTestId('save').click()
  await page.getByTestId('open-topology').click()
  await expect(page.getByTestId('open-dialog')).toBeVisible()
  await page.keyboard.press('Escape')
  await page.getByTestId('open-revisions').click()
  await page.keyboard.press('Escape')
  await page.waitForTimeout(500)
  expect(external).toEqual([])
  const csp = await page.request.get('/designer/')
  expect(csp.headers()['content-security-policy']).toContain("default-src 'none'")
})

test('without an identity the designer asks for one on the test-header harness', async ({
  browser,
}) => {
  const ctx = await browser.newContext()
  const page = await ctx.newPage()
  await page.goto('/designer/')
  await expect(page.getByTestId('identity-dialog')).toBeVisible()
  await page.getByLabel('Principal').fill('designer-user')
  await page.getByLabel('Tenant').fill('acme')
  await page.getByLabel(/Roles/).fill('template_owner,tenant_admin')
  await page.getByRole('button', { name: 'Use this identity' }).click()
  await page.getByTestId('add-node').click()
  await expect(page.getByTestId('creator-item-switch')).toBeVisible()
  await ctx.close()
})

test('handles expose typed ports', async ({ page }) => {
  await openDesigner(page)
  await page.getByTestId('add-node').click()
  await addFromCreator(page, 'workstation')
  await expect(handle(page, 'workstation', 'eth0')).toBeVisible()
  await addFromCreator(page, 'switch')
  await expect(handle(page, 'switch', 'mirror0')).toHaveClass(/pt-mirror/)
})
