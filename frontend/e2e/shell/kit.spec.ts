import path from 'node:path'
import { fileURLToPath } from 'node:url'
import AxeBuilder from '@axe-core/playwright'
import vue from '@vitejs/plugin-vue'
import { type Page, expect, test } from '@playwright/test'
import { build } from 'vite'

const HERE = path.dirname(fileURLToPath(import.meta.url))
let html = ''

test.beforeAll(async () => {
  const result = (await build({
    root: HERE,
    configFile: false,
    logLevel: 'silent',
    plugins: [vue()],
    define: { 'process.env.NODE_ENV': '"production"', __VUE_OPTIONS_API__: 'true', __VUE_PROD_DEVTOOLS__: 'false' },
    build: {
      write: false,
      cssCodeSplit: false,
      lib: { entry: path.join(HERE, 'harness/main.ts'), formats: ['iife'], name: 'KitHarness', fileName: 'kit' },
    },
  })) as { output: { type: string; fileName: string; code?: string; source?: string | Uint8Array }[] }[] | { output: { type: string; fileName: string; code?: string; source?: string | Uint8Array }[] }
  const outputs = (Array.isArray(result) ? result[0] : result).output
  const js = outputs.find((o) => o.type === 'chunk')?.code ?? ''
  const css = String(outputs.find((o) => o.fileName.endsWith('.css'))?.source ?? '')
  html = `<!doctype html><html lang="en" data-theme="light"><head><meta charset="utf-8"><title>Kit harness</title><style>${css}</style></head><body><div id="app"></div><script>${js.replace(/<\/script/g, '<\\/script')}</script></body></html>`
})

async function open(page: Page, theme: 'light' | 'dark' = 'light') {
  page.on('pageerror', (err) => { throw err })
  await page.route('**/kit-harness', (route) => route.fulfill({ contentType: 'text/html', body: html }))
  await page.goto('/kit-harness')
  await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme)
  await expect(page.locator('#kit-root')).toBeVisible()
}

for (const theme of ['light', 'dark'] as const) {
  test(`kit has no WCAG A/AA violations in ${theme} theme (T69 c2)`, async ({ page }) => {
    await open(page, theme)
    await page.locator('details.cr-kit-chart-table').first().evaluate((d) => ((d as HTMLDetailsElement).open = true))
    const results = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']).analyze()
    expect(results.violations, results.violations.map((v) => `${v.id}: ${v.help} ${v.nodes.map((n) => n.target).join(' ')}`).join('\n')).toEqual([])
  })
}

test('wizard gates invalid steps, keeps data on Back, confirms Cancel only when data entered, moves focus (T69 c3)', async ({ page }) => {
  await open(page)
  // Cancel with NO entered data cancels immediately without confirmation dialog
  await page.getByTestId('wizard-cancel').click()
  await expect(page.getByTestId('confirm-message')).toHaveCount(0)
  await expect(page.getByTestId('wizard-log')).toHaveText('cancelled')

  // Reload fresh harness for validation + entered-data Cancel flow
  await open(page)
  await page.getByTestId('wizard-next').click()
  await expect(page.getByTestId('wizard-error')).toHaveText('name_required')
  await expect(page.getByTestId('wizard-step-basics')).toHaveAttribute('data-state', 'current')
  await page.getByLabel(/^Name/).fill('lab-1')
  await page.getByTestId('wizard-next').click()
  await expect(page.getByTestId('wizard-heading')).toBeFocused()
  await expect(page.getByTestId('wizard-step-basics')).toHaveAttribute('data-state', 'done')
  await expect(page.getByTestId('review-name')).toHaveText('lab-1')
  await page.getByTestId('wizard-back').click()
  await expect(page.getByTestId('wizard-heading')).toBeFocused()
  await expect(page.getByLabel(/^Name/)).toHaveValue('lab-1')
  await page.getByTestId('wizard-cancel').click()
  await expect(page.getByTestId('confirm-message')).toBeVisible()
  await page.getByTestId('confirm-cancel').click()
  await expect(page.getByTestId('wizard-log')).toHaveText('idle')
  await page.getByTestId('wizard-cancel').click()
  await page.getByTestId('confirm-accept').click()
  await expect(page.getByTestId('wizard-log')).toHaveText('cancelled')
})

test('form field label association and error code (T69 c3)', async ({ page }) => {
  await open(page)
  const port = page.getByLabel('Port')
  await expect(port).toHaveAttribute('aria-describedby', /error/)
  await expect(page.getByTestId('form-field-error-code')).toHaveText('invalid_port')
})

test('tabs work by keyboard (T69 c4)', async ({ page }) => {
  await open(page)
  const one = page.getByTestId('tab-one')
  await one.focus()
  await page.keyboard.press('ArrowRight')
  await expect(page.getByTestId('tab-two')).toBeFocused()
  await expect(page.getByTestId('tab-two')).toHaveAttribute('aria-selected', 'true')
  await page.keyboard.press('ArrowRight') // skips disabled, wraps
  await expect(page.getByTestId('tab-one')).toHaveAttribute('aria-selected', 'true')
  await page.keyboard.press('End')
  await expect(page.getByTestId('tab-two')).toBeFocused()
})

test('tree works by keyboard (T69 c4)', async ({ page }) => {
  await open(page)
  const dc = page.getByTestId('tree-node-dc')
  await dc.focus()
  await expect(dc).toHaveAttribute('aria-expanded', 'false')
  await page.keyboard.press('ArrowRight')
  await expect(dc).toHaveAttribute('aria-expanded', 'true')
  await page.keyboard.press('ArrowDown')
  await expect(page.getByTestId('tree-node-cl')).toBeFocused()
  await page.keyboard.press('ArrowRight')
  await page.keyboard.press('ArrowDown')
  await expect(page.getByTestId('tree-node-h1')).toBeFocused()
  await page.keyboard.press('ArrowLeft')
  await expect(page.getByTestId('tree-node-cl')).toBeFocused()
  await page.keyboard.press('Space')
  await expect(page.getByTestId('tree-selected')).toHaveText('cl')
  await page.keyboard.press('Enter')
  await page.keyboard.press('ArrowLeft')
  await page.keyboard.press('ArrowLeft')
  await expect(dc).toBeFocused()
  await expect(page.getByTestId('tree-node-cl')).toHaveCount(1)
})

test('tag input chips, suggestions and keyboard (T69 c4)', async ({ page }) => {
  await open(page)
  const input = page.getByTestId('tag-input-field')
  await input.focus()
  await input.fill('b')
  await page.keyboard.press('ArrowDown')
  await page.keyboard.press('Enter')
  await expect(page.getByTestId('tag-chip')).toHaveCount(2)
  await expect(page.getByTestId('tag-chip').nth(1)).toContainText('beta')
  await input.fill('custom')
  await page.keyboard.press('Enter')
  await expect(page.getByTestId('tag-chip')).toHaveCount(3)
  await input.fill('ALPHA')
  await page.keyboard.press('Enter')
  await expect(page.getByTestId('tag-chip')).toHaveCount(3)
  await page.keyboard.press('Backspace')
  await expect(page.getByTestId('tag-chip')).toHaveCount(2)
})

test('split button menu keyboard (T69 c4)', async ({ page }) => {
  await open(page)
  await page.getByTestId('split-toggle').focus()
  await page.keyboard.press('ArrowDown')
  await expect(page.getByTestId('split-item-draft')).toBeFocused()
  await page.keyboard.press('ArrowDown') // skips disabled
  await expect(page.getByTestId('split-item-copy')).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(page.getByTestId('split-toggle')).toBeFocused()
  await expect(page.getByTestId('split-toggle')).toHaveAttribute('aria-expanded', 'false')
  await page.keyboard.press('ArrowDown')
  await page.keyboard.press('Enter')
  await expect(page.getByTestId('split-log')).toHaveText('draft')
  await page.getByTestId('split-primary').click()
  await expect(page.getByTestId('split-log')).toHaveText('primary')
})

test('file dropzone size check via picker and drag-and-drop (T69 c1)', async ({ page }) => {
  await open(page)
  await page.getByTestId('dropzone-input').setInputFiles([
    { name: 'ok.txt', mimeType: 'text/plain', buffer: Buffer.from('tiny') },
    { name: 'big.txt', mimeType: 'text/plain', buffer: Buffer.from('this is more than ten bytes') },
  ])
  await expect(page.getByTestId('drop-log')).toHaveText('ok.txt|file_too_large')

  const dataTransfer = await page.evaluateHandle(() => {
    const dt = new DataTransfer()
    dt.items.add(new File(['ok2'], 'dropped.txt', { type: 'text/plain' }))
    dt.items.add(new File(['exceeds-ten-bytes-limit'], 'huge.txt', { type: 'text/plain' }))
    return dt
  })
  await page.getByTestId('dropzone-area').dispatchEvent('drop', { dataTransfer })
  await expect(page.getByTestId('drop-log')).toHaveText('dropped.txt|file_too_large')
})

test('charts: legend equals data, empty state, table alternative (T69 c1, c2)', async ({ page }) => {
  await open(page)
  const chart = page.getByTestId('line-chart').first()
  const legend = chart.getByTestId('legend-value')
  await expect(legend.nth(0)).toHaveText('32 %')
  await expect(legend.nth(1)).toHaveText('5 %')
  await expect(legend.nth(2)).toHaveText('—')
  await expect(page.getByTestId('chart-empty')).toHaveCount(1)
  await expect(chart.getByTestId('chart-table').locator('tbody tr')).toHaveCount(60)
  await expect(page.getByTestId('meter-bar').first().getByTestId('meter-marker')).toHaveCount(1)
  await expect(page.getByRole('meter', { name: 'Datastore' })).toHaveAttribute('aria-valuenow', '80')
  await expect(page.locator('canvas')).toHaveCount(0)
})

test('settings directory collapses to one column on narrow screens (T69 c1)', async ({ page }) => {
  await open(page)
  const cols = () => page.locator('.cr-kit-sd-grid').evaluate((el) => getComputedStyle(el).gridTemplateColumns.split(' ').length)
  expect(await cols()).toBe(3)
  await page.setViewportSize({ width: 420, height: 800 })
  expect(await cols()).toBe(1)
})

test('new icons render svg paths', async ({ page }) => {
  await open(page)
  await expect(page.locator('#icons svg path')).toHaveCount(8)
  const ds = await page.locator('#icons svg path').evaluateAll((els) => els.map((e) => e.getAttribute('d')))
  expect(new Set(ds).size).toBe(8)
})
