import AxeBuilder from '@axe-core/playwright'
import { type Page, expect, test } from '@playwright/test'

const AUTHOR_LOGIN = 'author'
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

async function signIn(page: Page) {
  await page.goto('/sign-in')
  await expect(page.getByTestId('sign-in-view')).toBeVisible()
  await page.getByTestId('sign-in-login').fill(AUTHOR_LOGIN)
  await page.getByTestId('sign-in-password').fill(USER_PASS)
  await page.getByTestId('sign-in-submit').click()
  await expect(page.getByTestId('shell-layout')).toBeVisible()
}

test.describe('Templates Gallery Custom Nodes (Option 1 Pre-Script & Option 2 AI Agent)', () => {
  test('creates, validates, previews, and simulates both Option 1 Pre-Script and Option 2 AI Agent custom nodes with WCAG AA', async ({
    page,
  }) => {
    const external = trackExternalRequests(page)
    const suffix = Date.now().toString(36)
    const preId = `custom-pre-${suffix}`
    const aiId = `custom-ai-${suffix}`

    await signIn(page)
    await page.goto('/scenarios/templates')
    await expect(page.getByTestId('templates-gallery-view')).toBeVisible()

    // Switch to Node Templates & Custom Nodes tab
    await page.getByTestId('templates-tab-nodes').click()
    await expect(page.getByTestId('custom-nodes-grid')).toBeVisible()
    await assertAccessible(page)

    // ------------------------------------------------------------------
    // Option 1: Create Custom Node with Pre-Script
    // ------------------------------------------------------------------
    await page.getByTestId('open-create-custom-node-btn').click()
    await expect(page.getByTestId('custom-node-creator-drawer')).toBeVisible()

    await page.getByTestId('cn-display-name').fill(`Hardened Nginx ${suffix}`)
    await page.getByTestId('cn-definition-id').fill(preId)
    await page.getByTestId('cn-mode-pre_script').click()
    await expect(page.getByTestId('cn-prescript-panel')).toBeVisible()

    // Validate pre-script live
    await page.getByTestId('cn-validate-script-btn').click()
    await expect(page.getByTestId('cn-script-validation-result')).toContainText(
      'Safety screen passed',
    )
    await assertAccessible(page)

    await page.getByTestId('cn-create-submit-btn').click()
    await expect(page.getByTestId('custom-node-inspector-drawer')).toBeVisible()
    await expect(page.getByTestId('cn-inspector-script')).toContainText('nginx')

    // Simulate Option 1 execution on VM creation
    await page.getByTestId('cn-simulate-run-btn').click()
    await expect(page.getByTestId('cn-simulation-report')).toBeVisible()
    await expect(page.getByTestId('cn-simulation-report')).toContainText('Pre-script')

    // Close inspector and verify card is visible
    await page.getByRole('button', { name: 'Close' }).first().click()
    await expect(page.getByTestId(`custom-node-card-${preId}`)).toBeVisible()

    // ------------------------------------------------------------------
    // Option 2: Create Custom Node with AI Agent Instruction
    // ------------------------------------------------------------------
    await page.getByTestId('open-create-custom-node-btn').click()
    await expect(page.getByTestId('custom-node-creator-drawer')).toBeVisible()

    await page.getByTestId('cn-display-name').fill(`AI Hardened Sensor ${suffix}`)
    await page.getByTestId('cn-definition-id').fill(aiId)
    await page.getByTestId('cn-mode-ai_agent').click()
    await expect(page.getByTestId('cn-ai-agent-panel')).toBeVisible()

    // Generate & preview AI customization plan
    await page.getByTestId('cn-generate-ai-plan-btn').click()
    await expect(page.getByTestId('cn-ai-plan-preview')).toBeVisible()
    await expect(page.getByTestId('cn-ai-plan-preview')).toContainText('AI Agent Plan')

    await page.getByTestId('cn-create-submit-btn').click()
    await expect(page.getByTestId('custom-node-inspector-drawer')).toBeVisible()
    await expect(page.getByTestId('cn-inspector-instruction')).toContainText('nginx')

    // Simulate Option 2 AI Agent observe -> plan -> apply -> verify loop
    await page.getByTestId('cn-simulate-run-btn').click()
    await expect(page.getByTestId('cn-simulation-report')).toBeVisible()
    await expect(page.getByTestId('cn-simulation-report')).toContainText('AI Agent Loop Turns')

    // Check dark mode accessibility too
    await page.getByRole('button', { name: 'Close' }).first().click()
    await expect(page.getByTestId(`custom-node-card-${aiId}`)).toBeVisible()

    await page.getByTestId('shell-user-menu').click()
    const themeBtn = page.getByTestId('theme-toggle')
    if (await themeBtn.isVisible()) {
      await themeBtn.click()
      await page.waitForTimeout(250)
      await assertAccessible(page)
    }

    expect(external).toEqual([])
  })
})
