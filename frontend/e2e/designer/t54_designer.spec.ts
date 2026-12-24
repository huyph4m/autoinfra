import AxeBuilder from '@axe-core/playwright'
import { type APIRequestContext, type Page, expect, test } from '@playwright/test'
import { dragFromCreatorToCanvas, dragNode, node, positionOf } from '../helpers'

const AUTHOR_LOGIN = 'author'
const EVALUATOR_LOGIN = 'evaluator'
const OPERATOR_LOGIN = 'operator'
const USER_PASS = 'Another-Strong-Pass-7'

const STARTER_DEFINITION_IDS = [
  'switch',
  'router',
  'firewall',
  'waf',
  'proxy',
  'vm',
  'docker-container',
  'workstation',
] as const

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

function customDefinitionPayload(id: string, displayName: string, version = '1.0.0') {
  return {
    manifest: {
      id,
      version,
      display_name: displayName,
      category: 'security',
      kind: 'security_appliance',
      description: `${displayName} appliance for tenant scenarios.`,
      ports: [
        { id: 'mgmt', type: 'management' },
        { id: 'eth0', type: 'data' },
      ],
      parameter_schema: {
        type: 'object',
        properties: {
          hostname: { type: 'string', format: 'hostname' },
          max_sessions: { type: 'integer', minimum: 10, maximum: 5000, default: 250 },
        },
        required: ['hostname'],
        additionalProperties: false,
      },
      default_resources: { vcpu: 2, memory_mb: 2048, storage_gb: 8 },
      health_checks: [{ name: 'reachable', kind: 'icmp' }],
      engine: {
        name: 'simulated',
        entry_point: 'iac/main.sim.yaml',
        inputs: ['hostname', 'max_sessions'],
        outputs: ['management_address'],
      },
    },
    files: {
      'iac/main.sim.yaml':
        'engine: simulated\nnode_kind: security_appliance\ncreates:\n  - resource: appliance\noutputs:\n  - management_address\n',
    },
    visibility: 'tenant',
  }
}

test.describe('T54 — Designer inside the shell on node definitions & Scenario API', () => {
  test('Criteria 1 & 2: T43 palette (all 8 starters + custom approved definition), drag-to-canvas pinning, and SchemaForm inline validation rejecting invalid values before save', async ({
    page,
    request,
  }) => {
    const external = trackExternalRequests(page)
    const authorTok = await bearerToken(request, AUTHOR_LOGIN)
    const evaluatorTok = await bearerToken(request, EVALUATOR_LOGIN)

    // Register & two-person approve a custom 9th node definition
    const customId = `custom-gw-${Date.now().toString(36)}`
    const regResp = await request.post('/api/v1/definitions', {
      headers: authHeaders(authorTok),
      data: customDefinitionPayload(customId, 'Custom Gateway'),
    })
    expect(regResp.ok()).toBeTruthy()
    const customRec = await regResp.json()

    const subResp = await request.post(`/api/v1/definitions/${customRec.id}/submit`, {
      headers: authHeaders(authorTok),
    })
    expect(subResp.ok()).toBeTruthy()

    const appResp = await request.post(`/api/v1/definitions/${customRec.id}/approve`, {
      headers: authHeaders(evaluatorTok),
    })
    expect(appResp.ok()).toBeTruthy()
    const approvedRec = await appResp.json()

    await signInViaUi(page, AUTHOR_LOGIN)
    await page.getByTestId('nav-item-designer').click()
    await expect(page).toHaveURL(/\/designer$/)
    await expect(page.getByTestId('designer-root')).toBeVisible()

    // Open Nodes palette and verify all 8 starter definitions + custom approved definition
    await page.getByTestId('add-node').click()
    await expect(page.getByTestId('node-creator')).toBeVisible()
    for (const starterId of STARTER_DEFINITION_IDS) {
      await expect(page.getByTestId(`creator-item-${starterId}`)).toBeVisible()
    }
    await expect(page.getByTestId(`creator-item-${customId}`)).toBeVisible()

    // Drag starter `switch` and `vm` + custom definition onto the canvas
    await dragFromCreatorToCanvas(page, 'switch', { x: 260, y: 240 })
    await dragFromCreatorToCanvas(page, 'vm', { x: 640, y: 240 })
    await dragFromCreatorToCanvas(page, customId, { x: 450, y: 470 })
    await page.keyboard.press('Escape')

    await expect(node(page, 'switch')).toBeVisible()
    await expect(node(page, 'vm')).toBeVisible()
    await expect(node(page, customId)).toBeVisible()

    // Open `switch` details -> shared SchemaForm renders parameter_schema and validates inline
    await node(page, 'switch').dblclick()
    await expect(page.getByTestId('node-details')).toBeVisible()
    await expect(page.getByTestId('schema-form')).toBeVisible()
    await expect(page.getByTestId('node-definition-pin')).toContainText('switch · v1.0.0')

    const mtuInput = page.getByTestId('schema-field-mtu')
    const hostnameInput = page.getByTestId('schema-field-hostname')
    await expect(mtuInput).toHaveValue('1500')

    // Invalid parameter values show inline errors and reject saving before any network write
    await mtuInput.fill('99999')
    await expect(page.getByTestId('schema-error-mtu')).toContainText('above the maximum of 9216')
    await hostnameInput.fill('invalid hostname!')
    await expect(page.getByTestId('schema-error-hostname')).toContainText('not a valid hostname')

    await page.getByTestId('save').click()
    await expect(
      page.getByTestId('toast').filter({ hasText: 'Invalid parameter on switch' }),
    ).toBeVisible()
    await expect(page).toHaveURL(/\/designer$/) // Still unsaved!

    // Fix parameters -> inline errors clear -> save succeeds and pins exact { id, version, digest }
    await mtuInput.fill('9000')
    await hostnameInput.fill('core-switch-01')
    await expect(page.getByTestId('schema-error-mtu')).toHaveCount(0)
    await expect(page.getByTestId('schema-error-hostname')).toHaveCount(0)

    await page.getByTestId('topology-name').fill('Pinned Definitions Scenario')
    await page.getByTestId('topology-name').blur()
    await page.getByTestId('save').click()
    await expect(page.getByTestId('toast').filter({ hasText: 'Draft saved' })).toBeVisible()
    await expect(page).toHaveURL(/\/designer\/scn_/)

    const scnId = (await page.getByTestId('revision-tag').getAttribute('data-scenario-id'))!
    const storedResp = await request.get(`/api/v1/scenarios/${scnId}`, {
      headers: authHeaders(authorTok),
    })
    expect(storedResp.ok()).toBeTruthy()
    const storedScn = await storedResp.json()
    const nodesById = Object.fromEntries(
      storedScn.topology.nodes.map((n: { id: string; definition: unknown; config: unknown }) => [
        n.id,
        n,
      ]),
    )
    expect(nodesById.switch.definition).toEqual(
      expect.objectContaining({ id: 'switch', version: '1.0.0', digest: expect.stringMatching(/^sha256:/) }),
    )
    expect(nodesById.switch.config.mtu).toBe(9000)
    expect(nodesById.switch.config.hostname).toBe('core-switch-01')
    expect(nodesById[customId].definition).toEqual({
      id: customId,
      version: '1.0.0',
      digest: approvedRec.digest,
    })
    expect(external).toEqual([])
  })

  test('Criterion 3: T47 Scenario API (/designer/:scenarioId, layout-only saves preserve hash, 409 conflict banner & reload, submit, approve, revisions & diff)', async ({
    page,
    request,
  }) => {
    const external = trackExternalRequests(page)
    const authorTok = await bearerToken(request, AUTHOR_LOGIN)

    await signInViaUi(page, AUTHOR_LOGIN)
    await page.goto('/designer')
    await expect(page.getByTestId('designer-root')).toBeVisible()

    // Create scenario from starter template `single-vm-sandbox`
    await page.getByTestId('open-templates').click()
    await page.getByTestId('template-single-vm-sandbox').click()
    await page.getByTestId('template-name').fill('T47 Scenario Lifecycle')
    await page.getByTestId('template-create-scenario').click()

    await expect(page).toHaveURL(/\/designer\/scn_/)
    const scnId = (await page.getByTestId('revision-tag').getAttribute('data-scenario-id'))!

    const initialGet = await request.get(`/api/v1/scenarios/${scnId}`, {
      headers: authHeaders(authorTok),
    })
    const initialScn = await initialGet.json()
    const initialHash = initialScn.topology_hash as string
    expect(initialScn.version).toBe(1)

    // 1. Move node & add sticky note -> Save calls PUT /scenarios/{id}/layout and NEVER mutates topology_hash
    await dragNode(page, 'vm', 90, 60)
    await page.getByTestId('add-note').click()
    await page.locator('.sticky textarea').first().fill('Layout hint outside hash')
    await page.locator('.sticky textarea').first().blur()
    await page.getByTestId('save').click()
    await expect(page.getByTestId('toast').filter({ hasText: 'Layout saved' })).toBeVisible()

    const afterLayoutGet = await request.get(`/api/v1/scenarios/${scnId}`, {
      headers: authHeaders(authorTok),
    })
    const afterLayoutScn = await afterLayoutGet.json()
    expect(afterLayoutScn.topology_hash).toBe(initialHash)
    expect(afterLayoutScn.version).toBe(1)
    expect(afterLayoutScn.layout_version).toBeGreaterThan(initialScn.layout_version)
    expect(afterLayoutScn.layout.notes).toHaveLength(1)

    // 2. Deep-linking straight to `/designer/:scenarioId` restores scenario & layout
    await page.goto(`/designer/${scnId}`)
    await expect(node(page, 'vm')).toBeVisible()
    await expect(page.locator('.sticky')).toHaveCount(1)

    // 3. Simulate concurrent server draft update (bumping server version to v2) -> stale UI save surfaces 409 conflict banner
    const concurrentTopo = structuredClone(afterLayoutScn.topology)
    concurrentTopo.nodes[0].label = 'Concurrent Server Edit'
    const concurrentPut = await request.put(`/api/v1/scenarios/${scnId}/draft`, {
      headers: authHeaders(authorTok),
      data: { topology: concurrentTopo, expected_version: 1 },
    })
    expect(concurrentPut.ok()).toBeTruthy()
    expect((await concurrentPut.json()).version).toBe(2)

    // Local stale edit against v1
    await node(page, 'vm').dblclick()
    await page.getByTestId('field-label').fill('Stale Local Edit')
    await page.getByTestId('field-label').blur()
    await page.keyboard.press('Escape')
    await page.getByTestId('save').click()

    const conflictBanner = page.getByTestId('version-conflict-banner')
    await expect(conflictBanner).toBeVisible()
    await expect(page.getByTestId('conflict-code')).toHaveText('version_conflict')
    await expect(page.getByTestId('conflict-current-version')).toContainText('v2')

    // Reload latest resolves conflict and syncs to v2
    await page.getByTestId('conflict-reload').click()
    await expect(conflictBanner).toHaveCount(0)
    await expect(page.getByTestId('scenario-version-pill')).toHaveText('v2')

    // 4. Submit as `author`, then sign in as `operator` (`topology.approve`) to approve & inspect revisions/diff
    await page.getByTestId('submit').click()
    await expect(page.getByTestId('revision-tag')).toHaveText('In review')

    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('shell-sign-out').click()
    await signInViaUi(page, OPERATOR_LOGIN)
    await page.goto(`/designer/${scnId}`)
    await expect(page.getByTestId('revision-tag')).toHaveText('In review')

    await page.getByTestId('open-revisions').click()
    await expect(page.getByTestId('revisions-dialog')).toBeVisible()
    await page.getByTestId('approve').click()
    await expect(page.getByTestId('revision-tag')).toHaveText('Approved r1')
    await page.keyboard.press('Escape')

    // Sign back in as scenario owner `author` (`Right.EDIT`) -> editing approved scenario starts a new draft, diff against r1 shows exact change
    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('shell-sign-out').click()
    await signInViaUi(page, AUTHOR_LOGIN)
    await page.goto(`/designer/${scnId}`)
    await expect(page.getByTestId('revision-tag')).toHaveText('Approved r1')

    await node(page, 'vm').dblclick()
    await page.getByTestId('field-label').fill('Post-Approval VM')
    await page.getByTestId('field-label').blur()
    await page.keyboard.press('Escape')
    await page.getByTestId('save').click()
    await expect(page.getByTestId('revision-tag')).toHaveText('Draft')

    await page.getByTestId('open-revisions').click()
    const revRows = page.locator('[data-testid^="rev-"]')
    await expect(revRows).toHaveCount(2)
    await revRows.nth(1).getByTestId('diff-btn').click()
    await expect(page.getByTestId('diff-result')).toContainText('Post-Approval VM')
    expect(external).toEqual([])
  })

  test('Criteria 3 & 5: T44 diagnostics marked on exact node, field, and port + unknown, unapproved, and deprecated definition badges', async ({
    page,
    request,
  }) => {
    const authorTok = await bearerToken(request, AUTHOR_LOGIN)
    const evaluatorTok = await bearerToken(request, EVALUATOR_LOGIN)

    // 1. Register an unapproved (draft) definition
    const unapprovedId = `draft-fw-${Date.now().toString(36)}`
    const draftDefResp = await request.post('/api/v1/definitions', {
      headers: authHeaders(authorTok),
      data: customDefinitionPayload(unapprovedId, 'Draft Firewall', '0.1.0'),
    })
    expect(draftDefResp.ok()).toBeTruthy()
    const draftDef = await draftDefResp.json()

    // 2. Register, approve, and deprecate a definition
    const deprecatedId = `legacy-fw-${Date.now().toString(36)}`
    const depReg = await request.post('/api/v1/definitions', {
      headers: authHeaders(authorTok),
      data: customDefinitionPayload(deprecatedId, 'Legacy Firewall', '1.0.0'),
    })
    const depRec = await depReg.json()
    await request.post(`/api/v1/definitions/${depRec.id}/submit`, {
      headers: authHeaders(authorTok),
    })
    await request.post(`/api/v1/definitions/${depRec.id}/approve`, {
      headers: authHeaders(evaluatorTok),
    })
    const depDone = await request.post(`/api/v1/definitions/${depRec.id}/deprecate`, {
      headers: authHeaders(authorTok),
      data: { reason: 'Retired in favour of firewall v2' },
    })
    expect(depDone.ok()).toBeTruthy()

    // 3. Read starter `switch` pin
    const palResp = await request.get('/api/v1/definitions/palette', {
      headers: authHeaders(authorTok),
    })
    const palItems = (await palResp.json()).categories.flatMap(
      (c: { items: { definition_id: string; pin: { id: string; version: string; digest: string } }[] }) =>
        c.items,
    )
    const switchPin = palItems.find(
      (i: { definition_id: string }) => i.definition_id === 'switch',
    ).pin

    // 4. Create a draft scenario containing all T44 diagnostic cases
    const createScn = await request.post('/api/v1/scenarios', {
      headers: authHeaders(authorTok, {
        'Idempotency-Key': `diag-scn-${Date.now()}`,
      }),
      data: {
        title: 'T44 Diagnostics Showcase',
        topology: {
          name: 'T44 Diagnostics Showcase',
          nodes: [
            {
              id: 'n-unknown',
              type: 'vm',
              role: 'endpoint',
              plane: 'lab_data',
              definition: { id: 'nonexistent-appliance', version: '9.9.9', digest: switchPin.digest },
              ports: [{ id: 'eth0', type: 'data' }],
              config: {},
            },
            {
              id: 'n-unapproved',
              type: 'security_appliance',
              role: 'forwarding',
              plane: 'lab_data',
              definition: { id: unapprovedId, version: '0.1.0', digest: draftDef.digest },
              ports: [{ id: 'eth0', type: 'data' }],
              config: { hostname: 'draft-node' },
            },
            {
              id: 'n-deprecated',
              type: 'security_appliance',
              role: 'forwarding',
              plane: 'lab_data',
              definition: { id: deprecatedId, version: '1.0.0', digest: depRec.digest },
              ports: [{ id: 'eth0', type: 'data' }],
              config: { hostname: 'legacy-node' },
            },
            {
              id: 'n-bad-sw',
              type: 'switch',
              role: 'forwarding',
              plane: 'lab_data',
              definition: switchPin,
              ports: [
                { id: 'eth0', type: 'mirror' }, // port type mismatch (declared data)
                { id: 'rogue0', type: 'data' }, // undeclared port
              ],
              config: {
                hostname: 'sw-bad',
                mtu: 100, // below minimum 576
                undeclared_flag: true, // rejected by additionalProperties: false
              },
            },
          ],
          links: [],
        },
      },
    })
    expect(createScn.ok()).toBeTruthy()
    const diagScn = await createScn.json()

    await signInViaUi(page, AUTHOR_LOGIN)
    await page.goto(`/designer/${diagScn.id}`)
    await expect(node(page, 'n-unknown')).toBeVisible()

    // Canvas badges for unknown, unapproved, and deprecated definitions + port error markers
    await expect(page.getByTestId('badge-def-n-unknown')).toHaveText('unknown definition')
    await expect(page.getByTestId('badge-def-n-unapproved')).toHaveText('unapproved')
    await expect(page.getByTestId('badge-def-n-deprecated')).toHaveText('deprecated')
    await expect(page.getByTestId('port-diag-n-bad-sw-eth0')).toBeVisible()
    await expect(page.getByTestId('port-diag-n-bad-sw-rogue0')).toBeVisible()

    // Inspect unknown definition in NodeDetails
    await node(page, 'n-unknown').dblclick()
    await expect(page.getByTestId('node-definition-status')).toContainText('unknown definition')
    await expect(page.getByTestId('field-diag-definition')).toContainText('definition_unknown')

    // Inspect unapproved definition in NodeDetails
    await node(page, 'n-unapproved').dblclick()
    await expect(page.getByTestId('node-definition-status')).toContainText('unapproved')
    await expect(page.getByTestId('field-diag-definition')).toContainText('definition_unapproved')

    // Inspect deprecated definition in NodeDetails
    await node(page, 'n-deprecated').dblclick()
    await expect(page.getByTestId('node-definition-status')).toContainText('deprecated')
    await expect(page.getByTestId('field-diag-definition')).toContainText('definition_deprecated')
    await expect(page.getByTestId('node-definition-pin')).toContainText(
      'Retired in favour of firewall v2',
    )

    // Inspect parameter field & port diagnostics on `n-bad-sw`
    await node(page, 'n-bad-sw').dblclick()
    await expect(page.getByTestId('schema-error-mtu')).toContainText('below the minimum of 576')
    await expect(page.getByTestId('schema-unmatched-diagnostics')).toContainText(
      'definition_parameter_invalid',
    )
    await expect(page.getByTestId('schema-unmatched-diagnostics')).toContainText(
      'config.undeclared_flag',
    )
    await expect(page.getByTestId('port-diag-msg-eth0')).toContainText(
      'definition_port_type_mismatch',
    )
    await expect(page.getByTestId('port-diag-msg-rogue0')).toContainText(
      'definition_port_undeclared',
    )
  })

  test('Criterion 4: Full keyboard-only authoring workflow (add from panel, connect, open details, nudge, duplicate, delete) + @axe-core/playwright WCAG checks in light & dark themes', async ({
    page,
  }) => {
    const external = trackExternalRequests(page)
    await signInViaUi(page, AUTHOR_LOGIN)
    await page.goto('/designer')
    await expect(page.getByTestId('designer-root')).toBeVisible()
    await assertAccessible(page)

    // 1. Keyboard: open palette (`N`), search & Enter to add `switch` and `workstation`, `Escape` to close
    await page.keyboard.press('n')
    await expect(page.getByTestId('node-creator')).toBeVisible()
    await assertAccessible(page)

    await page.keyboard.type('switch')
    await page.keyboard.press('Enter')
    await expect(node(page, 'switch')).toBeVisible()

    await page.getByTestId('creator-search').fill('workstation')
    await page.keyboard.press('Enter')
    await expect(node(page, 'workstation')).toBeVisible()

    await page.keyboard.press('Escape')
    await expect(page.getByTestId('node-creator')).toBeHidden()

    // 2. Keyboard: connect the two nodes (`C` -> ConnectDialog -> `Enter`)
    await page.keyboard.press('c')
    await expect(page.getByTestId('connect-dialog')).toBeVisible()
    await expect(page.getByTestId('connect-preview')).toContainText('l2 segment')
    await assertAccessible(page)

    await page.getByTestId('connect-submit').focus()
    await page.keyboard.press('Enter')
    await expect(page.getByTestId('connect-dialog')).toHaveCount(0)
    await expect(page.locator('.vue-flow__edge')).toHaveCount(1)

    // 3. Keyboard: cycle selection (`]`) and press `Enter` to open NodeDetails, check accessibility, then `Escape`
    await page.keyboard.press(']')
    await page.keyboard.press('Enter')
    await expect(page.getByTestId('node-details')).toBeVisible()
    await expect(page.getByTestId('schema-form')).toBeVisible()
    await assertAccessible(page)

    await page.keyboard.press('Escape')
    await expect(page.getByTestId('node-details')).toBeHidden()

    // 4. Keyboard: nudge selected node with ArrowRight, duplicate (`Control+d`), and delete (`Delete`)
    const selectedId = (await node(page, 'switch').evaluate((el) =>
      el.classList.contains('selected'),
    ))
      ? 'switch'
      : 'workstation'
    const beforePos = await positionOf(page, selectedId)
    await page.keyboard.press('ArrowRight')
    await expect
      .poll(async () => (await positionOf(page, selectedId)).x)
      .toBeGreaterThan(beforePos.x)

    await page.keyboard.press('Control+d')
    await expect(page.locator('.node-card')).toHaveCount(3)

    await page.keyboard.press('Delete')
    await expect(page.locator('.node-card')).toHaveCount(2)

    // 5. Accessibility across Problems Drawer, Templates Gallery, Import/Export, Shortcuts, and Dark Mode
    await page.getByTestId('toggle-problems').click()
    await expect(page.getByTestId('problems-drawer')).toBeVisible()
    await assertAccessible(page)

    await page.getByTestId('open-templates').click()
    await expect(page.getByTestId('templates-gallery')).toBeVisible()
    await assertAccessible(page)
    await page.keyboard.press('Escape')

    await page.getByTestId('open-import').click()
    await expect(page.getByTestId('import-export')).toBeVisible()
    await assertAccessible(page)
    await page.keyboard.press('Escape')

    await page.getByTestId('open-shortcuts').click()
    await expect(page.getByTestId('shortcuts-dialog')).toBeVisible()
    await assertAccessible(page)
    await page.keyboard.press('Escape')

    // Switch to dark theme and re-run WCAG contrast & accessibility audit
    await page.getByTestId('shell-user-menu').click()
    await page.getByTestId('theme-toggle').click()
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
    await assertAccessible(page)

    expect(external).toEqual([])
  })
})
