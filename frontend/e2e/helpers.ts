import { expect, type Locator, type Page, test } from '@playwright/test'

export const IDENTITY = {
  principal: 'designer-user',
  tenant: 'acme',
  roles: 'template_owner,tenant_admin,security_approver,network_approver',
  projects: 'p1',
}

export const HEADERS = {
  'X-Test-Principal': IDENTITY.principal,
  'X-Test-Tenant': IDENTITY.tenant,
  'X-Test-Roles': IDENTITY.roles,
  'X-Test-Projects': IDENTITY.projects,
}

/** Open the designer on the test-header harness (port from playwright.config.ts); collect requests that leave the origin. */
export async function openDesigner(page: Page, subpath = ''): Promise<{ external: string[] }> {
  const external: string[] = []
  // The harness port is per worktree (playwright.config.ts), so compare against the project baseURL.
  const appOrigin = new URL(test.info().project.use.baseURL ?? 'http://127.0.0.1:8765').origin
  page.on('request', (req) => {
    const url = new URL(req.url())
    if (!['data:', 'blob:'].includes(url.protocol) && url.origin !== appOrigin) {
      external.push(req.url())
    }
  })
  await page.addInitScript((identity) => {
    try {
      if (!sessionStorage.getItem('identity-set')) {
        localStorage.setItem('designer.identity', JSON.stringify(identity))
        sessionStorage.setItem('identity-set', '1')
      }
    } catch {
      /* ignore */
    }
  }, IDENTITY)
  await page.goto(`/designer/${subpath}`)
  await expect(page.getByTestId('topbar')).toBeVisible()
  await expect(page.getByTestId('canvas')).toBeVisible()
  return { external }
}

export const node = (page: Page, id: string): Locator => page.getByTestId(`node-${id}`)
export const handle = (page: Page, nodeId: string, port: string): Locator =>
  page.locator(`.vue-flow__handle[data-nodeid="${nodeId}"][data-handleid="${port}"]`)

/** Drag from one port handle to another with real mouse events. */
export async function connectPorts(
  page: Page,
  a: [string, string],
  b: [string, string],
): Promise<void> {
  const from = await handle(page, a[0], a[1]).boundingBox()
  const to = await handle(page, b[0], b[1]).boundingBox()
  if (!from || !to) throw new Error('handle not found')
  await page.mouse.move(from.x + from.width / 2, from.y + from.height / 2)
  await page.mouse.down()
  await page.mouse.move((from.x + to.x) / 2, (from.y + to.y) / 2 + 12, { steps: 6 })
  await page.mouse.move(to.x + to.width / 2, to.y + to.height / 2, { steps: 8 })
  await page.mouse.up()
}

export async function addFromCreator(page: Page, definitionId: string): Promise<void> {
  await page.getByTestId(`creator-item-${definitionId}`).click()
}

/** Drag a definition from the palette onto the canvas using real HTML5 DragEvent DataTransfer. */
export async function dragFromCreatorToCanvas(
  page: Page,
  definitionId: string,
  canvasOffset: { x: number; y: number },
): Promise<void> {
  const source = page.getByTestId(`creator-item-${definitionId}`)
  const target = page.getByTestId('canvas')
  const targetBox = await target.boundingBox()
  if (!targetBox) throw new Error('canvas not visible')

  const dataTransfer = await page.evaluateHandle(() => new DataTransfer())
  await source.dispatchEvent('dragstart', { dataTransfer })
  await target.dispatchEvent('dragover', {
    dataTransfer,
    clientX: targetBox.x + canvasOffset.x,
    clientY: targetBox.y + canvasOffset.y,
  })
  await target.dispatchEvent('drop', {
    dataTransfer,
    clientX: targetBox.x + canvasOffset.x,
    clientY: targetBox.y + canvasOffset.y,
  })
}

/** Move a node on the canvas by dragging its header. */
export async function dragNode(page: Page, id: string, dx: number, dy: number): Promise<void> {
  const box = await node(page, id).locator('.head').boundingBox()
  if (!box) throw new Error('node not visible')
  const x = box.x + box.width / 2
  const y = box.y + box.height / 2
  await page.mouse.move(x, y)
  await page.mouse.down()
  await page.mouse.move(x + dx / 2, y + dy / 2, { steps: 5 })
  await page.mouse.move(x + dx, y + dy, { steps: 5 })
  await page.mouse.up()
}

export async function positionOf(page: Page, id: string): Promise<{ x: number; y: number }> {
  const b = await node(page, id).boundingBox()
  if (!b) throw new Error('node not visible')
  return { x: Math.round(b.x), y: Math.round(b.y) }
}
