/**
 * Generates `src/shell/styles/tokens.css` from `design/tokens.json` (Direction C, UX-AUDIT §9).
 *
 * Usage (from `frontend/`):  node scripts/generateTokens.ts
 * `tests/unit/shell/tokens.test.ts` fails when the checked-in CSS drifts from the JSON.
 */
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

interface TokenEntry {
  name: string
  cssVar: string
  type: string
  value?: string | number
  light?: string
  dark?: string
  unit?: string
  lineHeight?: number
}

interface TokensDocument {
  meta: { tokenCount: number }
  tokens: Record<string, TokenEntry[] | Record<string, { tokens: TokenEntry[] }>>
  composite: {
    elevation: TokenEntry[]
    focusRing: { width: string; offset: string; color: string }
  }
}

export function flattenTokens(doc: TokensDocument): TokenEntry[] {
  const out: TokenEntry[] = []
  for (const group of Object.values(doc.tokens)) {
    if (Array.isArray(group)) {
      out.push(...group)
    } else {
      for (const family of Object.values(group)) out.push(...family.tokens)
    }
  }
  return out
}

function formatValue(token: TokenEntry, raw: string | number): string {
  if (typeof raw === 'number') return `${raw}${token.unit ?? 'px'}`
  return raw
}

export function renderTokensCss(doc: TokensDocument): string {
  const tokens = flattenTokens(doc)
  if (tokens.length !== doc.meta.tokenCount) {
    throw new Error(`tokens.json declares ${doc.meta.tokenCount} tokens but ${tokens.length} were found`)
  }
  const shared: string[] = []
  const light: string[] = []
  const dark: string[] = []
  for (const token of tokens) {
    if (token.light !== undefined && token.dark !== undefined) {
      light.push(`  ${token.cssVar}: ${formatValue(token, token.light)};`)
      dark.push(`  ${token.cssVar}: ${formatValue(token, token.dark)};`)
    } else if (token.value !== undefined) {
      shared.push(`  ${token.cssVar}: ${formatValue(token, token.value)};`)
      if (token.lineHeight !== undefined) {
        shared.push(`  ${token.cssVar.replace('--cr-fs-', '--cr-lh-')}: ${token.lineHeight}px;`)
      }
    }
  }
  for (const elev of doc.composite.elevation) {
    if (elev.value !== undefined) shared.push(`  ${elev.cssVar}: ${elev.value};`)
    if (elev.light !== undefined) light.push(`  ${elev.cssVar}: ${elev.light};`)
    if (elev.dark !== undefined) dark.push(`  ${elev.cssVar}: ${elev.dark};`)
  }
  const ring = doc.composite.focusRing
  shared.push(`  --cr-focus-ring-width: ${ring.width};`)
  shared.push(`  --cr-focus-ring-offset: ${ring.offset};`)
  shared.push(`  --cr-focus-ring-color: var(${ring.color});`)

  return [
    '/*',
    ' * AUTO-GENERATED from design/tokens.json by scripts/generateTokens.ts. Do not edit by hand.',
    ' * Direction C (premium enterprise), UX-AUDIT §9. Regenerate: node scripts/generateTokens.ts',
    ' */',
    '',
    ':root {',
    ...shared,
    '}',
    '',
    ":root,\nhtml[data-theme='light'] {",
    '  color-scheme: light;',
    ...light,
    '}',
    '',
    "html[data-theme='dark'] {",
    '  color-scheme: dark;',
    ...dark,
    '}',
    '',
  ].join('\n')
}

export const TOKENS_JSON_PATH = '../design/tokens.json'
export const TOKENS_CSS_PATH = 'src/shell/styles/tokens.css'

const isMain = process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)
if (isMain) {
  const root = path.dirname(path.dirname(fileURLToPath(import.meta.url)))
  const doc = JSON.parse(fs.readFileSync(path.join(root, TOKENS_JSON_PATH), 'utf8')) as TokensDocument
  fs.writeFileSync(path.join(root, TOKENS_CSS_PATH), renderTokensCss(doc))
  console.log(`wrote ${TOKENS_CSS_PATH}`)
}
