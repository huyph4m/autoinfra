import {
  type AuthStore,
  type BadgeTone,
  type JsonSchemaSubset,
  type SchemaValidationIssue,
  validateAgainstSchema,
} from '../../shell'
import type { DiffChange, ScenarioSummary, ScenarioView, TemplateParamSpec } from './types'

export const MAX_PACKAGE_BYTES = 1024 * 1024 // 1 MiB server limit (Invariant 14)

const INTERNAL_SCENARIO_VARIABLE_KEYS = new Set(['template', 'template_version'])

function humanizeKey(key: string): string {
  return key
    .split(/[_-]+/)
    .filter(Boolean)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ')
}

export function formatBoundaryHint(spec: TemplateParamSpec): string {
  const parts: string[] = []
  if (spec.type === 'integer') {
    if (spec.allowed && spec.allowed.length > 0) {
      parts.push(`Allowed: ${spec.allowed.join(', ')}`)
    } else if (spec.min !== undefined && spec.min !== null && spec.max !== undefined && spec.max !== null) {
      parts.push(`Range: ${spec.min}..${spec.max}`)
    }
  } else if (spec.type === 'enum' && spec.allowed && spec.allowed.length > 0) {
    parts.push(`Options: ${spec.allowed.join(', ')}`)
  } else if (spec.type === 'boolean') {
    parts.push('Boolean (true / false)')
  }
  if (spec.unit) {
    parts.push(`Unit: ${spec.unit}`)
  }
  parts.push(`Default: ${String(spec.default)}`)
  return parts.join(' · ')
}

/**
 * Convert `Template.variables` (`ParamSpec` map from `/api/v1/templates`) into a strict
 * `JsonSchemaSubset` suitable for `SchemaForm` inline validation (T60 Criterion 1 & T51 Criterion 2).
 */
export function templateParamsToJsonSchema(
  variables: Readonly<Record<string, TemplateParamSpec>>,
): JsonSchemaSubset {
  const keys = Object.keys(variables).sort()
  const properties: Record<string, JsonSchemaSubset> = {}

  for (const key of keys) {
    const spec = variables[key]
    const hint = formatBoundaryHint(spec)
    const description = spec.description ? `${spec.description} (${hint})` : hint
    const title = spec.unit ? `${humanizeKey(key)} (${spec.unit})` : humanizeKey(key)

    if (spec.type === 'boolean') {
      properties[key] = {
        type: 'boolean',
        title,
        description,
        default: Boolean(spec.default),
      }
    } else if (spec.type === 'enum') {
      const enumOpts = spec.allowed && spec.allowed.length > 0 ? [...spec.allowed] : [String(spec.default)]
      properties[key] = {
        type: 'string',
        title,
        description,
        default: String(spec.default),
        enum: enumOpts,
      }
    } else {
      const prop: JsonSchemaSubset = {
        type: 'integer',
        title,
        description,
        default: Number(spec.default),
      }
      if (typeof spec.min === 'number') prop.minimum = spec.min
      if (typeof spec.max === 'number') prop.maximum = spec.max
      if (spec.allowed && spec.allowed.length > 0) {
        prop.enum = [...spec.allowed]
      }
      properties[key] = prop
    }
  }

  return {
    type: 'object',
    additionalProperties: false,
    required: keys,
    properties,
  }
}

export function validateTemplateVariables(
  variablesSpec: Readonly<Record<string, TemplateParamSpec>>,
  candidate: Record<string, unknown>,
): SchemaValidationIssue[] {
  const schema = templateParamsToJsonSchema(variablesSpec)
  return validateAgainstSchema(schema, candidate, '', { rootObject: true })
}

/**
 * Convert a scenario topology's declared `variables` map into a `JsonSchemaSubset` for the
 * Launch Instance dialog (`InstanceService._variables` accepts declared keys of matching kind
 * and rejects undeclared keys).
 */
export function scenarioVariablesToJsonSchema(
  declared: Readonly<Record<string, unknown>> | undefined | null,
): JsonSchemaSubset {
  const properties: Record<string, JsonSchemaSubset> = {}
  const keys = Object.keys(declared ?? {})
    .filter((k) => !INTERNAL_SCENARIO_VARIABLE_KEYS.has(k))
    .sort()

  for (const key of keys) {
    const val = declared?.[key]
    const title = humanizeKey(key)
    if (typeof val === 'boolean') {
      properties[key] = {
        type: 'boolean',
        title,
        default: val,
        description: `Scenario boolean variable (default: ${String(val)})`,
      }
    } else if (typeof val === 'number' && Number.isFinite(val)) {
      const isInt = Number.isInteger(val)
      properties[key] = {
        type: isInt ? 'integer' : 'number',
        title,
        default: val,
        description: `Scenario ${isInt ? 'integer' : 'numeric'} variable (default: ${val})`,
      }
    } else if (typeof val === 'string') {
      properties[key] = {
        type: 'string',
        title,
        default: val,
        maxLength: 256,
        description: `Scenario string variable (default: ${val || 'empty'})`,
      }
    }
  }

  return {
    type: 'object',
    additionalProperties: false,
    required: keys,
    properties,
  }
}

export function extractEditableScenarioVariables(
  declared: Readonly<Record<string, unknown>> | undefined | null,
): Record<string, unknown> {
  const out: Record<string, unknown> = {}
  if (!declared) return out
  for (const key of Object.keys(declared).sort()) {
    if (INTERNAL_SCENARIO_VARIABLE_KEYS.has(key)) continue
    const val = declared[key]
    if (typeof val === 'boolean' || typeof val === 'number' || typeof val === 'string') {
      out[key] = val
    }
  }
  return out
}

export function parseTagsInput(raw: string): string[] {
  const seen = new Set<string>()
  const out: string[] = []
  for (const token of raw.split(/[,\n]+/)) {
    const trimmed = token.trim()
    if (!trimmed || seen.has(trimmed)) continue
    seen.add(trimmed)
    out.push(trimmed.slice(0, 64))
    if (out.length >= 20) break
  }
  return out
}

export interface FormattedDiffRow {
  key: string
  symbol: '+' | '-' | '~'
  tone: BadgeTone
  kindLabel: string
  entityLabel: string
  refLabel: string
  detail: string
}

function compactValue(val: unknown): string {
  if (val === undefined || val === null) return '(unset)'
  if (typeof val === 'string') return JSON.stringify(val)
  if (typeof val === 'number' || typeof val === 'boolean') return String(val)
  try {
    return JSON.stringify(val)
  } catch {
    return String(val)
  }
}

function summarizeAddedOrRemoved(entity: string, value: unknown): string {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    return value !== undefined && value !== null ? `= ${compactValue(value)}` : ''
  }
  const map = value as Record<string, unknown>
  if (entity === 'variable') {
    return `= ${compactValue(map.value)}`
  }
  if (entity === 'node') {
    const parts = [
      map.type ? String(map.type) : null,
      map.role ? `role ${String(map.role)}` : null,
      map.plane ? `plane ${String(map.plane)}` : null,
    ].filter(Boolean)
    return parts.length > 0 ? `(${parts.join(', ')})` : ''
  }
  if (entity === 'link') {
    const eps = Array.isArray(map.endpoints)
      ? map.endpoints
          .map((ep) => {
            if (ep && typeof ep === 'object') {
              const e = ep as Record<string, unknown>
              return `${String(e.node ?? '?')}:${String(e.port ?? '?')}`
            }
            return '?'
          })
          .join(' <-> ')
      : ''
    const parts = [
      map.type ? String(map.type) : null,
      map.plane ? `plane ${String(map.plane)}` : null,
      eps || null,
    ].filter(Boolean)
    return parts.length > 0 ? `(${parts.join(', ')})` : ''
  }
  if (entity === 'port') {
    return map.type ? `(${String(map.type)})` : ''
  }
  if (entity === 'flow') {
    return `(${String(map.source_role ?? '?')} -> ${String(map.target_role ?? '?')})`
  }
  if (entity === 'egress_rule') {
    return `(${String(map.protocol ?? 'any')} to ${String(map.destination ?? '?')})`
  }
  return ''
}

export function formatDiffChanges(changes: readonly DiffChange[]): FormattedDiffRow[] {
  return changes.map((ch, index) => {
    const symbol: '+' | '-' | '~' =
      ch.kind === 'added' ? '+' : ch.kind === 'removed' ? '-' : '~'
    const tone: BadgeTone =
      ch.kind === 'added' ? 'success' : ch.kind === 'removed' ? 'danger' : 'warning'
    const kindLabel =
      ch.kind === 'added' ? 'Added' : ch.kind === 'removed' ? 'Removed' : 'Changed'
    const entityLabel = humanizeKey(ch.entity || 'topology')
    const refLabel = ch.ref || '(topology root)'

    let detail: string
    if (ch.kind === 'changed') {
      detail = `${ch.field ?? 'value'}: ${compactValue(ch.old)} → ${compactValue(ch.new)}`
    } else {
      detail = summarizeAddedOrRemoved(
        ch.entity,
        ch.kind === 'added' ? ch.new : ch.old,
      )
    }

    return {
      key: `${ch.entity}:${ch.ref}:${ch.kind}:${ch.field ?? ''}:${index}`,
      symbol,
      tone,
      kindLabel,
      entityLabel,
      refLabel,
      detail,
    }
  })
}

export function toDatetimeLocalValue(date: Date): string {
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`
}

export function defaultLaunchWindowStrings(nowMs = Date.now(), durationHours = 2): {
  startLocal: string
  endLocal: string
} {
  const start = new Date(nowMs + 60_000)
  const end = new Date(start.getTime() + durationHours * 3600_000)
  return {
    startLocal: toDatetimeLocalValue(start),
    endLocal: toDatetimeLocalValue(end),
  }
}

/**
 * Resolve `datetime-local` strings into UTC ISO timestamps for `POST /api/v1/instances`.
 * If `startLocal` is within 2 minutes of "now" (e.g. default immediate launch with minute-precision
 * `datetime-local` truncation), nudge start to `now + 1s` so the server never rejects an immediate
 * launch as `window_in_past` while opening the reservation window right away.
 */
export function resolveLaunchWindowIso(
  startLocal: string,
  endLocal: string,
  nowMs = Date.now(),
): { start: string; end: string } | { error: string } {
  const parsedStart = Date.parse(startLocal)
  const parsedEnd = Date.parse(endLocal)
  if (!Number.isFinite(parsedStart) || !Number.isFinite(parsedEnd)) {
    return { error: 'Enter valid start and end timestamps for the reservation window.' }
  }
  let effectiveStartMs = parsedStart
  if (parsedStart >= nowMs - 120_000 && parsedStart <= nowMs + 2_000) {
    effectiveStartMs = nowMs + 1_000
  }
  if (parsedEnd <= effectiveStartMs) {
    return { error: 'Window end must be strictly after window start.' }
  }
  return {
    start: new Date(effectiveStartMs).toISOString(),
    end: new Date(parsedEnd).toISOString(),
  }
}

export function canCreateOrImportScenario(auth: AuthStore): boolean {
  return auth.hasPermission('topology.edit')
}

export function canEditScenario(auth: AuthStore, scenario: ScenarioSummary): boolean {
  if (!auth.hasPermission('topology.edit')) return false
  if (scenario.status === 'archived') return false
  if (auth.isPlatformAdmin.value) return true
  if (auth.state.user?.id === scenario.owner) return true
  return scenario.right === 'edit'
}

export function canManageScenarioLifecycle(auth: AuthStore, scenario: ScenarioSummary): boolean {
  if (!auth.hasPermission('topology.edit')) return false
  if (auth.isPlatformAdmin.value) return true
  return auth.state.user?.id === scenario.owner
}

export function canSubmitScenario(auth: AuthStore, scenario: ScenarioView): boolean {
  if (!auth.hasPermission('topology.submit')) return false
  if (scenario.status === 'archived' || scenario.status === 'in_review') return false
  if (scenario.status === 'approved' && !scenario.draft_revision_id) return false
  return auth.isPlatformAdmin.value || auth.state.user?.id === scenario.owner || scenario.right === 'edit'
}

export function canApproveScenario(auth: AuthStore): boolean {
  return auth.hasPermission('topology.approve')
}

export function canLaunchScenario(auth: AuthStore, scenario: ScenarioView): boolean {
  if (!scenario.latest_approved_revision_id) return false
  if (scenario.status === 'archived') return false
  if (!auth.hasPermission('reservation.create') || !auth.hasPermission('range.provision')) {
    return false
  }
  return (
    auth.isPlatformAdmin.value ||
    auth.state.user?.id === scenario.owner ||
    scenario.right === 'use' ||
    scenario.right === 'edit'
  )
}

export function formatCategoryLabel(category: string): string {
  const labels: Record<string, string> = {
    starter: 'Starter (Definitions)',
    trainee_sandbox: 'Trainee Sandbox',
    inline_control: 'Inline Control',
    passive_ids: 'Passive IDS',
    edr: 'EDR',
    database_firewall: 'Database Firewall',
    live_fire_poc: 'Live-Fire POC',
  }
  return labels[category] ?? humanizeKey(category)
}

export function formatTimestamp(iso: string | null | undefined): string {
  if (!iso) return '—'
  const ms = Date.parse(iso)
  if (!Number.isFinite(ms)) return iso
  return new Date(ms).toLocaleString(undefined, {
    year: 'numeric',
    month: 'short',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  })
}

export function downloadTextFile(filename: string, content: string, mimeType = 'application/x-yaml'): void {
  if (typeof document === 'undefined' || typeof Blob === 'undefined') return
  const blob = new Blob([content], { type: mimeType })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.style.display = 'none'
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}
