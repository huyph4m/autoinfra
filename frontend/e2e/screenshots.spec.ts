// Regenerates docs/designer/*.png (only when DESIGNER_SCREENSHOTS=1): the four views the orchestrator reviews for n8n-like UX.
import { test } from '@playwright/test'
import { fileURLToPath } from 'node:url'
import { node, openDesigner } from './helpers'

const OUT = fileURLToPath(new URL('../../docs/designer', import.meta.url))

test('capture designer screenshots', async ({ page }) => {
  test.skip(!process.env.DESIGNER_SCREENSHOTS, 'set DESIGNER_SCREENSHOTS=1 to regenerate docs/designer/*.png')
  await openDesigner(page)
  await page.waitForTimeout(400)
  await page.screenshot({ path: `${OUT}/01-empty-canvas.png` })

  await page.getByTestId('open-templates').click()
  await page.getByTestId('template-inline-dut').click()
  await page.getByTestId('template-name').fill('Inline IPS bake-off')
  await page.screenshot({ path: `${OUT}/05-templates-gallery.png` })
  await page.getByTestId('template-load').click()
  await node(page, 'dut').waitFor()
  await page.getByTestId('add-note').click()
  await page.locator('.sticky textarea').first().fill('DUT must see every business-traffic flow. Keep OOB management off the lab-data plane.')
  await page.locator('.sticky textarea').first().blur()
  // cut the generator off the DUT so the server reports real diagnostics
  await page.locator('.edge-chip', { hasText: 'inline' }).first().click()
  await page.getByTestId('delete-link').click()
  await page.getByTestId('validate').click()
  await page.getByTestId('problem-item').first().waitFor()
  await page.waitForTimeout(500)
  await page.screenshot({ path: `${OUT}/02-populated-with-diagnostics.png` })

  await page.getByTestId('toggle-problems').click()
  await page.getByTestId('add-node').click()
  await page.waitForTimeout(300)
  await page.screenshot({ path: `${OUT}/03-node-creator.png` })
  await page.keyboard.press('Escape')

  await node(page, 'dut').dblclick()
  await page.getByTestId('node-details').waitFor()
  await page.waitForTimeout(300)
  await page.screenshot({ path: `${OUT}/04-node-details.png` })
})
