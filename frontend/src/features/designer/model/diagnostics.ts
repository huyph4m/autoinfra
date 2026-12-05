import type { Diagnostic } from './types'

export interface DiagnosticIndex {
  byNode: Map<string, Diagnostic[]>
  byLink: Map<string, Diagnostic[]>
}

export function indexDiagnostics(diags: Diagnostic[]): DiagnosticIndex {
  const byNode = new Map<string, Diagnostic[]>()
  const byLink = new Map<string, Diagnostic[]>()
  const add = (m: Map<string, Diagnostic[]>, key: string, d: Diagnostic) => {
    const list = m.get(key)
    if (list) list.push(d)
    else m.set(key, [d])
  }
  for (const d of diags) {
    const nodes = new Set(d.nodes)
    for (const p of d.ports) nodes.add(p.split(':', 1)[0])
    for (const n of nodes) add(byNode, n, d)
    for (const l of d.links) add(byLink, l, d)
  }
  return { byNode, byLink }
}

export type Worst = 'error' | 'warning' | 'info' | null

export function worstSeverity(diags: Diagnostic[] | undefined): Worst {
  if (!diags || diags.length === 0) return null
  if (diags.some((d) => d.severity === 'error')) return 'error'
  if (diags.some((d) => d.severity === 'warning')) return 'warning'
  return 'info'
}

export function counts(diags: Diagnostic[] | undefined): { error: number; warning: number; info: number } {
  const c = { error: 0, warning: 0, info: 0 }
  for (const d of diags ?? []) c[d.severity]++
  return c
}
