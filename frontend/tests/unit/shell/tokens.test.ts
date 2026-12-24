import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'
import { TOKENS_CSS_PATH, TOKENS_JSON_PATH, renderTokensCss } from '../../../scripts/generateTokens'

const FRONTEND_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..')

describe('Direction C design tokens (UX-AUDIT §9, §9.13)', () => {
  const doc = JSON.parse(fs.readFileSync(path.join(FRONTEND_ROOT, TOKENS_JSON_PATH), 'utf8'))
  const css = fs.readFileSync(path.join(FRONTEND_ROOT, TOKENS_CSS_PATH), 'utf8')

  it('keeps tokens.css in sync with design/tokens.json', () => {
    expect(css).toBe(renderTokensCss(doc))
  })

  it('declares light and dark values plus color-scheme for every themed token', () => {
    const lightBlock = css.slice(css.indexOf(":root,\nhtml[data-theme='light']"), css.indexOf("html[data-theme='dark']"))
    const darkBlock = css.slice(css.indexOf("html[data-theme='dark']"))
    expect(lightBlock).toContain('color-scheme: light')
    expect(darkBlock).toContain('color-scheme: dark')
    expect(lightBlock).toContain('--cr-accent: #234cc7;')
    expect(darkBlock).toContain('--cr-accent: #3864e8;')
    expect(darkBlock).toContain('--cr-viz-2: #2fc1c0;')
    expect(css).toContain('--cr-space-0_5: 2px;')
  })

  it('aliases every legacy --cr-* and designer token onto the new system (§9.13)', () => {
    const shellCss = fs.readFileSync(path.join(FRONTEND_ROOT, 'src/shell/styles/shell.css'), 'utf8')
    for (const legacy of [
      '--cr-bg',
      '--cr-surface',
      '--cr-surface-subtle',
      '--cr-ink',
      '--cr-ink-secondary',
      '--cr-ink-muted',
      '--cr-border',
      '--cr-primary',
      '--cr-primary-hover',
      '--cr-primary-ink',
      '--cr-primary-soft',
      '--cr-focus-ring',
      '--cr-danger',
      '--cr-success-ink',
      '--cr-accent-soft',
      '--cr-mono',
    ]) {
      expect(shellCss, legacy).toMatch(new RegExp(`${legacy}:\\s*var\\(--cr-`))
    }
    // Brand red never doubles as the action colour (UX-007).
    expect(shellCss).not.toMatch(/--cr-primary:\s*#c73724/)
  })
})
