import {
  ApiError,
  type JsonSchemaSubset,
  assertSupportedSchema,
  isSecretRefString,
  looksLikeSecretMaterial,
} from '../../shell'
import type {
  AuditRecordView,
  ConnectionSettingSpec,
  ConnectionUsageItem,
  DefinitionRecordView,
  PermissionSpecView,
  PlatformTemplateEntry,
  ScreeningDiagnostic,
  UserView,
} from './types'

const CONNECTION_REF_SEGMENT = /^[a-z0-9]+$/
const VERSION_ALIAS_SEGMENT = /^v[0-9]+$/

/**
 * Convert a ConnectionType's non-endpoint `SettingView[]` into a T49 `JsonSchemaSubset`
 * so `SchemaForm` renders and validates connection settings cleanly.
 */
export function connectionSettingsToJsonSchema(
  settings: readonly ConnectionSettingSpec[],
): JsonSchemaSubset {
  const properties: Record<string, JsonSchemaSubset> = {}
  const required: string[] = []

  const sorted = [...settings].filter((s) => !s.is_endpoint).sort((a, b) => a.name.localeCompare(b.name))
  for (const spec of sorted) {
    const prop: JsonSchemaSubset = {
      title: spec.name
        .split(/[_-]+/)
        .filter(Boolean)
        .map((p) => p.charAt(0).toUpperCase() + p.slice(1))
        .join(' '),
      description: spec.description || undefined,
    }
    if (spec.kind === 'integer') {
      prop.type = 'integer'
      if (typeof spec.default === 'number') prop.default = spec.default
    } else if (spec.kind === 'boolean') {
      prop.type = 'boolean'
      if (typeof spec.default === 'boolean') prop.default = spec.default
    } else {
      prop.type = 'string'
      if (spec.choices && spec.choices.length > 0) {
        prop.enum = [...spec.choices]
      }
      if (typeof spec.default === 'string' && spec.default !== '') {
        prop.default = spec.default
      }
      if (spec.required) {
        prop.minLength = 1
      }
    }
    properties[spec.name] = prop
    if (spec.required) {
      required.push(spec.name)
    }
  }

  const schema: JsonSchemaSubset = {
    type: 'object',
    properties,
    ...(required.length > 0 ? { required } : {}),
    additionalProperties: false,
  }
  assertSupportedSchema(schema)
  return schema
}

export function findEndpointSetting(
  settings: readonly ConnectionSettingSpec[],
): ConnectionSettingSpec | null {
  return settings.find((s) => s.is_endpoint) ?? null
}

/**
 * Validate a `secret://` reference input on the client without ever echoing raw credential material
 * (Safety Invariants 8 & 13 + T50 finding 8 version-segment guard).
 */
export function validateSecretRefInput(raw: string, required: boolean): string | null {
  const trimmed = raw.trim()
  if (!trimmed) {
    return required ? 'A secret:// credential reference is required for this connection type.' : null
  }
  if (!trimmed.startsWith('secret://')) {
    if (looksLikeSecretMaterial(trimmed)) {
      return 'Enter an opaque secret:// reference, never a literal secret or credential value.'
    }
    return 'Credential reference must start with secret:// (for example secret://tenants/acme/vcenter).'
  }
  if (!isSecretRefString(trimmed)) {
    return 'Invalid secret:// reference syntax.'
  }
  const body = trimmed.slice('secret://'.length)
  const segments = body.split('/')
  if (segments.length === 0 || segments.some((s) => !CONNECTION_REF_SEGMENT.test(s))) {
    return 'Each secret:// path segment must contain lowercase letters and digits only ([a-z0-9]+).'
  }
  if (VERSION_ALIAS_SEGMENT.test(segments[segments.length - 1] ?? '')) {
    return 'Final segment cannot match v<n> (credential versions are tracked automatically via Rotate).'
  }
  return null
}

/**
 * Explain whether an actor may include `spec` in a custom role (Safety Invariant 15).
 * Returns `selectable: false` with a clear human-readable explanation whenever the permission is
 * approver-restricted or not held outright by the caller.
 */
export function explainPermissionChoice(
  spec: PermissionSpecView,
  actorHeldPermissions: ReadonlySet<string>,
): { selectable: boolean; reason: string | null } {
  if (spec.restricted) {
    return {
      selectable: false,
      reason: 'Approver-grade permission reserved to built-in roles (cannot be placed in a custom role).',
    }
  }
  if (!actorHeldPermissions.has(spec.id)) {
    return {
      selectable: false,
      reason: 'Unavailable: your account does not hold this permission, so you cannot grant it.',
    }
  }
  return { selectable: true, reason: null }
}

/**
 * Determine whether `user` is the sole active platform administrator in the loaded user set
 * (Safety Invariant 15).
 */
export function isSoleActivePlatformAdmin(
  target: UserView,
  allUsers: readonly UserView[],
): boolean {
  if (!target.platform_admin || target.status !== 'active') return false
  const activeAdmins = allUsers.filter((u) => u.platform_admin && u.status === 'active')
  return activeAdmins.length <= 1 && activeAdmins.some((u) => u.id === target.id)
}

/**
 * Evaluate whether the signed-in user may approve a node definition version (Safety Invariant 11).
 * Self-approval by the author or submitter is explicitly disabled with a visible explanation.
 */
export function evaluateDefinitionApproval(
  record: DefinitionRecordView,
  currentUserId: string | null,
  canApprovePermission: boolean,
): { canShow: boolean; enabled: boolean; reason: string | null } {
  if (record.status !== 'in_review') {
    return { canShow: false, enabled: false, reason: null }
  }
  const isSelf =
    Boolean(currentUserId) &&
    (record.author === currentUserId || record.submitted_by === currentUserId)
  if (isSelf) {
    return {
      canShow: true,
      enabled: false,
      reason:
        'Disabled: authors and submitters cannot approve their own node definition version (two-person rule).',
    }
  }
  if (!canApprovePermission) {
    return {
      canShow: true,
      enabled: false,
      reason: 'Disabled: requires the definition.approve permission (security approver or platform admin).',
    }
  }
  return { canShow: true, enabled: true, reason: null }
}

/**
 * Evaluate whether the signed-in user may deprecate an approved node definition
 * (including platform-owned starter definitions per carried T51).
 */
export function evaluateDefinitionDeprecation(
  record: DefinitionRecordView,
  isPlatformAdmin: boolean,
  canManageDefinitions: boolean,
): { canShow: boolean; enabled: boolean; reason: string | null } {
  if (record.status !== 'approved') {
    return { canShow: false, enabled: false, reason: null }
  }
  if (record.scope === 'platform') {
    if (!isPlatformAdmin || !canManageDefinitions) {
      return {
        canShow: true,
        enabled: false,
        reason: 'Platform starter definitions may only be deprecated by a platform administrator.',
      }
    }
    return { canShow: true, enabled: true, reason: null }
  }
  if (!canManageDefinitions) {
    return {
      canShow: false,
      enabled: false,
      reason: 'Requires definition.manage permission.',
    }
  }
  return { canShow: true, enabled: true, reason: null }
}

export function canDeprecatePlatformTemplate(
  template: PlatformTemplateEntry,
  isPlatformAdmin: boolean,
  canManageDefinitions: boolean,
): boolean {
  return template.status === 'approved' && isPlatformAdmin && canManageDefinitions
}

/**
 * Extract sanitised screening diagnostics from an upload/register/submit error
 * (never echoing file content — Invariant 8 & 14).
 */
export function extractScreeningDiagnostic(error: unknown): ScreeningDiagnostic | null {
  if (!(error instanceof ApiError)) return null
  const details = error.details ?? {}
  const rawFindings = Array.isArray(details.findings) ? details.findings : []
  const findings = rawFindings
    .filter((f): f is Record<string, unknown> => Boolean(f && typeof f === 'object'))
    .map((f) => ({
      code: typeof f.code === 'string' ? f.code : 'rule_failed',
      message:
        typeof f.message === 'string' && !looksLikeSecretMaterial(f.message)
          ? f.message
          : 'Package screening rule rejected file.',
      path: typeof f.path === 'string' ? f.path : null,
    }))

  return {
    code: error.code,
    message: looksLikeSecretMaterial(error.message)
      ? 'Package rejected by security screening.'
      : error.message,
    path: typeof details.path === 'string' ? details.path : null,
    line: typeof details.line === 'number' ? details.line : null,
    limit: typeof details.limit === 'number' ? details.limit : null,
    findings: findings.length > 0 ? findings : undefined,
  }
}

/**
 * Extract referencing objects (`used_by`) when `DELETE /connections/{id}` is refused with `connection_in_use`.
 */
export function extractConnectionRefusalUsages(error: unknown): {
  items: ConnectionUsageItem[]
  totalCount: number
} | null {
  if (!(error instanceof ApiError)) return null
  const rawUsedBy = error.details?.used_by
  if (!Array.isArray(rawUsedBy) && error.code !== 'connection_in_use') return null
  const items: ConnectionUsageItem[] = (Array.isArray(rawUsedBy) ? rawUsedBy : [])
    .filter((u): u is Record<string, unknown> => Boolean(u && typeof u === 'object'))
    .map((u) => ({
      kind: typeof u.kind === 'string' ? u.kind : 'resource',
      id: typeof u.id === 'string' ? u.id : '-',
      name: typeof u.name === 'string' ? u.name : String(u.id ?? '-'),
      tenant: typeof u.tenant === 'string' ? u.tenant : null,
    }))
  const totalCount =
    typeof error.details?.used_by_count === 'number' ? error.details.used_by_count : items.length
  return { items, totalCount }
}

export function filterAuditByOutcome(
  records: readonly AuditRecordView[],
  outcome: string,
): AuditRecordView[] {
  if (!outcome) return [...records]
  return records.filter((r) => r.event.outcome === outcome)
}

export function formatAuditJsonl(records: readonly AuditRecordView[]): string {
  const sorted = [...records].sort((a, b) => a.sequence - b.sequence)
  return sorted.map((r) => JSON.stringify(r)).join('\n') + (sorted.length > 0 ? '\n' : '')
}

export function parseCommaList(raw: string): string[] {
  const seen = new Set<string>()
  const out: string[] = []
  for (const part of raw.split(',')) {
    const clean = part.trim()
    if (!clean || seen.has(clean)) continue
    seen.add(clean)
    out.push(clean)
  }
  return out
}

export function formatTimestamp(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return String(iso)
  return d.toISOString().replace('T', ' ').replace(/\.\d+Z$/, ' UTC')
}

export function formatBytes(bytes: number | null | undefined): string {
  if (typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes < 0) return '0 B'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GiB`
}
