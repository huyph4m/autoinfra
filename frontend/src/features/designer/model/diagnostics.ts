import type { JsonSchemaSubset } from '../../../shell'
import type { Diagnostic } from './types'

export interface DiagnosticIndex {
  byNode: Map<string, Diagnostic[]>
  byLink: Map<string, Diagnostic[]>
  /** Keyed by `${nodeId}:${portId}` (populated from both `d.ports` and `d.field === 'ports.<id>'`). */
  byNodePort: Map<string, Diagnostic[]>
  /** Keyed by `nodeId` -> `Map<fieldPath, Diagnostic[]>` (e.g. `'definition'`, `'type'`, `'config.hostname'`). */
  byNodeField: Map<string, Map<string, Diagnostic[]>>
}

function pushUnique(map: Map<string, Diagnostic[]>, key: string, diag: Diagnostic) {
  const existing = map.get(key)
  if (existing) {
    if (!existing.includes(diag)) existing.push(diag)
  } else {
    map.set(key, [diag])
  }
}

export function indexDiagnostics(diags: Diagnostic[]): DiagnosticIndex {
  const byNode = new Map<string, Diagnostic[]>()
  const byLink = new Map<string, Diagnostic[]>()
  const byNodePort = new Map<string, Diagnostic[]>()
  const byNodeField = new Map<string, Map<string, Diagnostic[]>>()

  for (const d of diags) {
    const nodes = new Set(d.nodes)
    for (const p of d.ports) {
      const [nodePart] = p.split(':', 1)
      if (nodePart) nodes.add(nodePart)
      pushUnique(byNodePort, p, d)
    }
    for (const n of nodes) {
      pushUnique(byNode, n, d)
      if (d.field) {
        let fieldMap = byNodeField.get(n)
        if (!fieldMap) {
          fieldMap = new Map<string, Diagnostic[]>()
          byNodeField.set(n, fieldMap)
        }
        pushUnique(fieldMap, d.field, d)
        if (d.field.startsWith('ports.')) {
          const portName = d.field.slice('ports.'.length)
          if (portName) pushUnique(byNodePort, `${n}:${portName}`, d)
        }
      }
    }
    for (const l of d.links) {
      pushUnique(byLink, l, d)
    }
  }
  return { byNode, byLink, byNodePort, byNodeField }
}

function schemaHasFieldPath(schema: JsonSchemaSubset | null, relPath: string): boolean {
  if (!schema || !relPath) return false
  const segments = relPath.split('.')
  let cur: JsonSchemaSubset | undefined = schema
  for (const seg of segments) {
    const arrayMatch = /^([^[\]]+)\[(\d+)\]$/.exec(seg)
    if (arrayMatch) {
      const propName = arrayMatch[1]
      const arrSchema: JsonSchemaSubset | undefined = cur?.properties?.[propName]
      if (!arrSchema || arrSchema.type !== 'array') return false
      cur = arrSchema.items
      if (!cur) return segments.indexOf(seg) === segments.length - 1
    } else {
      cur = cur?.properties?.[seg]
      if (!cur) return false
    }
  }
  return true
}

/**
 * Partition a node's `config` / `config.*` diagnostics into:
 * - `fieldErrors`: keyed by relative `SchemaForm` path (e.g. `'hostname'`, `'mtu'`, `'published_ports[0]'`)
 * - `unmatched`: config diagnostics whose path is root `'config'` or an undeclared property not rendered by `SchemaForm`
 */
export function extractSchemaDiagnosticsForNode(
  index: DiagnosticIndex,
  nodeId: string,
  schema: JsonSchemaSubset | null,
): { fieldErrors: Record<string, string>; unmatched: Diagnostic[] } {
  const fieldErrors: Record<string, string> = {}
  const unmatched: Diagnostic[] = []
  const fieldMap = index.byNodeField.get(nodeId)
  if (!fieldMap) return { fieldErrors, unmatched }

  for (const [fieldPath, list] of fieldMap.entries()) {
    if (fieldPath === 'config') {
      unmatched.push(...list)
      continue
    }
    if (!fieldPath.startsWith('config.')) continue
    const relPath = fieldPath.slice('config.'.length)
    if (schemaHasFieldPath(schema, relPath)) {
      fieldErrors[relPath] = list.map((d) => `[${d.code}] ${d.message}`).join('; ')
    } else {
      unmatched.push(...list)
    }
  }
  return { fieldErrors, unmatched }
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
