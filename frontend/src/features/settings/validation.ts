import {
  type BadgeTone,
  MAX_FREEFORM_STRING_LENGTH,
  clonePlain,
  formatBytes,
  isSecretRefString,
  looksLikeSecretMaterial,
  patternIsSafe,
} from '../../shell'
import {
  QUOTA_DIMENSION_KEYS,
  type QuotaDimensionKey,
  type QuotaDimensionsRecord,
  type SettingApply,
  type SettingItemView,
  type SettingPropertyConstraint,
  type SettingSource,
} from './types'

export interface SettingValidationResult {
  valid: boolean
  code?: string
  message?: string
  normalized?: unknown
}

export interface TenantQuotaRowDraft {
  id: string
  tenant: string
  limits: Record<QuotaDimensionKey, string>
}

export interface SettingDiffItem {
  key: string
  label: string
  apply: SettingApply
  beforeText: string
  afterText: string
  value: unknown
  revision: number
}

const TENANT_NAME_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$/

export const QUOTA_DIMENSION_LABELS: Readonly<Record<QuotaDimensionKey, string>> = {
  vcpu: 'vCPU',
  memory_mb: 'Memory (MB)',
  storage_gb: 'Storage (GB)',
  physical_duts: 'Physical DUTs',
  generator_ports: 'Generator ports',
  licenses: 'Licenses',
  access_grants: 'Access grants',
}

export function sourceBadgeMeta(source: SettingSource): {
  label: string
  status: string
  tone: BadgeTone
} {
  switch (source) {
    case 'settings':
      return { label: 'Settings', status: 'settings', tone: 'success' }
    case 'environment':
      return { label: 'Environment', status: 'environment', tone: 'info' }
    case 'default':
    default:
      return { label: 'Default', status: 'default', tone: 'neutral' }
  }
}

export function applyBadgeMeta(apply: SettingApply): {
  label: string
  status: string
  tone: BadgeTone
} {
  switch (apply) {
    case 'live':
      return { label: 'Live', status: 'live', tone: 'success' }
    case 'restart':
      return { label: 'Restart required', status: 'restart', tone: 'warning' }
    case 'deployment':
    default:
      return { label: 'Deployment only', status: 'deployment', tone: 'neutral' }
  }
}

/**
 * Determine the initial editable draft value for a catalog setting.
 * Uses `stored_value` when an override is stored (so pending-restart edits show the saved target),
 * falling back to `effective_value`.
 */
export function initialSettingValue(item: SettingItemView): unknown {
  const raw = item.has_stored_value ? item.stored_value : item.effective_value
  return clonePlain(raw)
}

/** Convert a raw setting value into the UI draft representation edited by controls. */
export function createDraftValue(item: SettingItemView): unknown {
  const base = initialSettingValue(item)
  switch (item.value_type) {
    case 'boolean':
      return Boolean(base)
    case 'integer':
    case 'number':
      return base === null || base === undefined ? '' : String(base)
    case 'choice':
    case 'string':
    case 'cidr':
    case 'endpoint':
    case 'secret_ref':
      return typeof base === 'string' ? base : base === null || base === undefined ? '' : String(base)
    case 'path':
      return typeof base === 'string' ? base : ''
    case 'list':
      return Array.isArray(base) ? base.map((v) => (typeof v === 'string' ? v : JSON.stringify(v))) : []
    case 'object': {
      if (item.bounds.properties && typeof base === 'object' && base !== null && !Array.isArray(base)) {
        const out: Record<string, string> = {}
        const src = base as Record<string, unknown>
        for (const prop of Object.keys(item.bounds.properties)) {
          out[prop] = src[prop] === undefined || src[prop] === null ? '' : String(src[prop])
        }
        return out
      }
      return clonePlain(base)
    }
    case 'tenant_quotas': {
      const rows: TenantQuotaRowDraft[] = []
      if (typeof base === 'object' && base !== null && !Array.isArray(base)) {
        const entries = Object.entries(base as Record<string, Record<string, unknown>>).sort(
          ([a], [b]) => a.localeCompare(b),
        )
        for (const [tenant, rawLimits] of entries) {
          const limits = {} as Record<QuotaDimensionKey, string>
          for (const dim of QUOTA_DIMENSION_KEYS) {
            const val = rawLimits?.[dim]
            limits[dim] = typeof val === 'number' ? String(val) : '0'
          }
          rows.push({ id: `tq-${tenant}`, tenant, limits })
        }
      }
      return rows
    }
    case 'status':
    default:
      return clonePlain(base)
  }
}

export function canonicalJson(value: unknown): string {
  if (value === null || value === undefined) return 'null'
  if (typeof value !== 'object') return JSON.stringify(value)
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(',')}]`
  const obj = value as Record<string, unknown>
  const keys = Object.keys(obj).sort()
  return `{${keys.map((k) => `${JSON.stringify(k)}:${canonicalJson(obj[k])}`).join(',')}}`
}

export function valuesEqual(a: unknown, b: unknown): boolean {
  return canonicalJson(a) === canonicalJson(b)
}

function parseStrictInteger(raw: unknown): number | null {
  if (typeof raw === 'number') {
    return Number.isSafeInteger(raw) ? raw : null
  }
  if (typeof raw !== 'string') return null
  const trimmed = raw.trim()
  if (!/^-?\d+$/.test(trimmed)) return null
  const parsed = Number(trimmed)
  return Number.isSafeInteger(parsed) ? parsed : null
}

function parseStrictNumber(raw: unknown): number | null {
  if (typeof raw === 'number') {
    return Number.isFinite(raw) ? raw : null
  }
  if (typeof raw !== 'string') return null
  const trimmed = raw.trim()
  if (!trimmed) return null
  const parsed = Number(trimmed)
  return Number.isFinite(parsed) ? parsed : null
}

function checkNumericBounds(
  num: number,
  bounds: {
    minimum?: number | null
    exclusive_minimum?: number | null
    maximum?: number | null
    unit?: string | null
  },
  label: string,
): SettingValidationResult | null {
  const unitSuffix = bounds.unit ? ` ${bounds.unit}` : ''
  if (bounds.minimum !== null && bounds.minimum !== undefined && num < bounds.minimum) {
    return {
      valid: false,
      code: 'out_of_bounds',
      message: `${label} must be at least ${bounds.minimum}${unitSuffix}.`,
    }
  }
  if (
    bounds.exclusive_minimum !== null &&
    bounds.exclusive_minimum !== undefined &&
    num <= bounds.exclusive_minimum
  ) {
    return {
      valid: false,
      code: 'out_of_bounds',
      message: `${label} must be greater than ${bounds.exclusive_minimum}${unitSuffix}.`,
    }
  }
  if (bounds.maximum !== null && bounds.maximum !== undefined && num > bounds.maximum) {
    return {
      valid: false,
      code: 'out_of_bounds',
      message: `${label} must be at most ${bounds.maximum}${unitSuffix}.`,
    }
  }
  return null
}

export function humanizePropertyKey(prop: string): string {
  return prop
    .split('_')
    .map((part, idx) => {
      if (part === 'mb') return 'MB'
      if (part === 'gb') return 'GB'
      if (part === 'vcpu') return 'vCPU'
      if (part === 'cpu') return 'CPU'
      if (part === 'ttl') return 'TTL'
      if (part === 'duts') return 'DUTs'
      if (idx === 0) return part.charAt(0).toUpperCase() + part.slice(1)
      return part
    })
    .join(' ')
}

/**
 * Validate a UI draft value against the catalog entry's declared type and bounds.
 * Returns `{ valid: true, normalized }` ready for `PUT /api/v1/settings/{key}`,
 * or `{ valid: false, code, message }` when out of catalog bounds.
 */
export function validateSettingDraft(
  item: SettingItemView,
  draft: unknown,
): SettingValidationResult {
  const b = item.bounds

  switch (item.value_type) {
    case 'boolean': {
      if (typeof draft !== 'boolean') {
        return {
          valid: false,
          code: 'invalid_boolean',
          message: `${item.label} requires a boolean switch value.`,
        }
      }
      return { valid: true, normalized: draft }
    }

    case 'integer': {
      const parsed = parseStrictInteger(draft)
      if (parsed === null) {
        return {
          valid: false,
          code: 'invalid_integer',
          message: `${item.label} must be a whole integer.`,
        }
      }
      const boundIssue = checkNumericBounds(parsed, b, item.label)
      if (boundIssue) return boundIssue
      return { valid: true, normalized: parsed }
    }

    case 'number': {
      const parsed = parseStrictNumber(draft)
      if (parsed === null) {
        return {
          valid: false,
          code: 'invalid_number',
          message: `${item.label} must be a valid finite number.`,
        }
      }
      const boundIssue = checkNumericBounds(parsed, b, item.label)
      if (boundIssue) return boundIssue
      return { valid: true, normalized: parsed }
    }

    case 'choice': {
      if (typeof draft !== 'string' || !draft) {
        return {
          valid: false,
          code: 'invalid_choice',
          message: `Select an allowed option for ${item.label}.`,
        }
      }
      if (b.choices.length > 0 && !b.choices.includes(draft)) {
        return {
          valid: false,
          code: 'invalid_choice',
          message: `${item.label} must be one of: ${b.choices.join(', ')}.`,
        }
      }
      return { valid: true, normalized: draft }
    }

    case 'secret_ref': {
      const text = typeof draft === 'string' ? draft.trim() : ''
      if (!text) {
        return {
          valid: false,
          code: 'invalid_secret_ref',
          message: `${item.label} requires a secret:// reference.`,
        }
      }
      if (!isSecretRefString(text)) {
        return {
          valid: false,
          code: 'invalid_secret_ref',
          message: `${item.label} must be an opaque secret:// reference (never a raw credential).`,
        }
      }
      if (b.pattern && patternIsSafe(b.pattern)) {
        const re = new RegExp(b.pattern)
        if (!re.test(text)) {
          return {
            valid: false,
            code: 'invalid_secret_ref',
            message: `${item.label} does not match ${b.summary || b.pattern}.`,
          }
        }
      }
      return { valid: true, normalized: text }
    }

    case 'string':
    case 'cidr':
    case 'endpoint': {
      const text = typeof draft === 'string' ? draft.trim() : ''
      if (!text) {
        return {
          valid: false,
          code: 'invalid_setting_value',
          message: `${item.label} cannot be empty.`,
        }
      }
      if (text.length > MAX_FREEFORM_STRING_LENGTH) {
        return {
          valid: false,
          code: 'value_too_long',
          message: `${item.label} exceeds maximum length (${MAX_FREEFORM_STRING_LENGTH}).`,
        }
      }
      if (item.key !== 'access_gateway_public_key' && looksLikeSecretMaterial(text)) {
        return {
          valid: false,
          code: 'secret_material_forbidden',
          message: 'Raw secret material is forbidden; supply credentials only via secret:// references.',
        }
      }
      if (b.pattern && patternIsSafe(b.pattern)) {
        const re = new RegExp(b.pattern)
        if (!re.test(text)) {
          return {
            valid: false,
            code: 'invalid_pattern',
            message: `${item.label} must match ${b.summary || b.pattern}.`,
          }
        }
      }
      return { valid: true, normalized: text }
    }

    case 'path': {
      if (draft === null || draft === undefined) {
        return { valid: true, normalized: null }
      }
      const text = typeof draft === 'string' ? draft.trim() : ''
      if (!text) {
        return { valid: true, normalized: null }
      }
      if (text.includes('\u0000') || text.length > MAX_FREEFORM_STRING_LENGTH) {
        return {
          valid: false,
          code: 'invalid_path',
          message: `${item.label} must be a valid filesystem path.`,
        }
      }
      if (looksLikeSecretMaterial(text)) {
        return {
          valid: false,
          code: 'secret_material_forbidden',
          message: 'Raw secret material is forbidden in paths.',
        }
      }
      return { valid: true, normalized: text }
    }

    case 'list': {
      if (!Array.isArray(draft)) {
        return {
          valid: false,
          code: 'invalid_list',
          message: `${item.label} requires a list of items.`,
        }
      }
      const normalized: string[] = []
      for (const rawEntry of draft) {
        const val = typeof rawEntry === 'string' ? rawEntry.trim() : ''
        if (!val) continue
        if (val.length > MAX_FREEFORM_STRING_LENGTH) {
          return {
            valid: false,
            code: 'value_too_long',
            message: `List item in ${item.label} exceeds maximum length.`,
          }
        }
        if (looksLikeSecretMaterial(val)) {
          return {
            valid: false,
            code: 'secret_material_forbidden',
            message: 'Raw secret material is forbidden in settings lists.',
          }
        }
        normalized.push(val)
      }
      return { valid: true, normalized }
    }

    case 'object': {
      if (typeof draft !== 'object' || draft === null || Array.isArray(draft)) {
        return {
          valid: false,
          code: 'invalid_object',
          message: `${item.label} requires structured fields.`,
        }
      }
      const props = b.properties
      if (!props) {
        return { valid: true, normalized: clonePlain(draft) }
      }
      const record = draft as Record<string, unknown>
      const normalized: Record<string, number> = {}
      for (const [subKey, constraint] of Object.entries(props)) {
        const subLabel = `${item.label} (${humanizePropertyKey(subKey)})`
        const parsed = parseStrictInteger(record[subKey])
        if (parsed === null) {
          return {
            valid: false,
            code: 'invalid_integer',
            message: `${subLabel} must be a whole integer.`,
          }
        }
        const c = constraint as SettingPropertyConstraint
        const boundIssue = checkNumericBounds(
          parsed,
          {
            minimum: c.minimum ?? null,
            exclusive_minimum: c.exclusive_minimum ?? null,
            maximum: c.maximum ?? null,
            unit: c.unit ?? null,
          },
          subLabel,
        )
        if (boundIssue) return boundIssue
        normalized[subKey] = parsed
      }
      return { valid: true, normalized }
    }

    case 'tenant_quotas': {
      if (!Array.isArray(draft)) {
        return {
          valid: false,
          code: 'invalid_tenant_quotas',
          message: 'Tenant quotas require a list of tenant rows.',
        }
      }
      const seenTenants = new Set<string>()
      const normalized: Record<string, QuotaDimensionsRecord> = {}

      for (const rawRow of draft as TenantQuotaRowDraft[]) {
        const tenant = typeof rawRow.tenant === 'string' ? rawRow.tenant.trim() : ''
        if (!tenant || !TENANT_NAME_RE.test(tenant)) {
          return {
            valid: false,
            code: 'invalid_tenant_name',
            message:
              'Each tenant row must have a valid tenant identifier (letters, digits, ., _, -).',
          }
        }
        if (seenTenants.has(tenant)) {
          return {
            valid: false,
            code: 'duplicate_tenant',
            message: `Duplicate quota row for tenant "${tenant}".`,
          }
        }
        seenTenants.add(tenant)

        const dims = {} as QuotaDimensionsRecord
        for (const dim of QUOTA_DIMENSION_KEYS) {
          const parsed = parseStrictInteger(rawRow.limits?.[dim])
          if (parsed === null || parsed < 0) {
            return {
              valid: false,
              code: 'out_of_bounds',
              message: `${tenant}: ${QUOTA_DIMENSION_LABELS[dim]} must be an integer >= 0.`,
            }
          }
          dims[dim] = parsed
        }
        normalized[tenant] = dims
      }

      return { valid: true, normalized }
    }

    case 'status':
    default:
      return {
        valid: false,
        code: 'setting_not_editable',
        message: `${item.label} is read-only.`,
      }
  }
}

function sanitizeDisplayString(itemKey: string, text: string): string {
  if (itemKey === 'access_gateway_public_key' || isSecretRefString(text)) {
    return text
  }
  if (looksLikeSecretMaterial(text)) {
    return '[REDACTED]'
  }
  return text
}

/**
 * Render an effective, pending, or candidate setting value into concise human-readable text
 * for rows and before-and-after confirmation dialogs. Never outputs secret material.
 */
export function formatSettingValue(item: SettingItemView, value: unknown): string {
  if (value === null || value === undefined) {
    if (item.value_type === 'path') return 'Default (unset)'
    if (item.value_type === 'secret_ref') return 'Not configured'
    if (item.key === 'bootstrap_admin') return 'Not configured'
    return 'None'
  }

  if (typeof value === 'boolean') {
    return value ? 'On' : 'Off'
  }

  if (typeof value === 'number') {
    if (item.bounds.unit === 'bytes') {
      return `${value.toLocaleString('en-US')} bytes (${formatBytes(value)})`
    }
    if (item.bounds.unit) {
      return `${value} ${item.bounds.unit}`
    }
    return String(value)
  }

  if (typeof value === 'string') {
    return sanitizeDisplayString(item.key, value)
  }

  if (Array.isArray(value)) {
    if (value.length === 0) return 'None'
    if (item.key === 'bootstrap_assignments') {
      return value
        .map((entry) => {
          if (typeof entry === 'object' && entry !== null) {
            const a = entry as Record<string, unknown>
            return `${String(a.user ?? '')}:${String(a.role ?? '')}:${String(a.tenant ?? '')}`
          }
          return String(entry)
        })
        .join(', ')
    }
    return value.map((v) => sanitizeDisplayString(item.key, String(v))).join(', ')
  }

  if (typeof value === 'object') {
    const obj = value as Record<string, unknown>

    if (item.key === 'bootstrap_admin') {
      const login = typeof obj.login === 'string' ? obj.login : 'configured'
      const tenant = typeof obj.tenant === 'string' ? obj.tenant : ''
      const ref = typeof obj.password_ref === 'string' && isSecretRefString(obj.password_ref)
        ? obj.password_ref
        : 'secret://(redacted)'
      return `${login}${tenant ? ` (${tenant})` : ''} — ${ref}`
    }

    if (item.key === 'secret_values') {
      const total = typeof obj.reference_count === 'number' ? obj.reference_count : 0
      const resolved = typeof obj.resolved_count === 'number' ? obj.resolved_count : 0
      return `${resolved} of ${total} secret:// reference(s) resolved`
    }

    if (item.value_type === 'tenant_quotas') {
      const tenants = Object.keys(obj).sort()
      if (tenants.length === 0) return 'Empty (policy bundle limits)'
      return tenants
        .map((t) => {
          const q = (obj[t] ?? {}) as Record<string, unknown>
          return `${t}: ${String(q.vcpu ?? 0)} vCPU, ${String(q.memory_mb ?? 0)} MB, ${String(q.storage_gb ?? 0)} GB, ${String(q.access_grants ?? 0)} grants`
        })
        .join(' · ')
    }

    const keys = Object.keys(obj)
    if (keys.length === 0) return 'None'
    return keys
      .map((k) => {
        const v = obj[k]
        if (typeof v === 'object' && v !== null) {
          return `${k}: ${JSON.stringify(v)}`
        }
        return `${k}: ${sanitizeDisplayString(item.key, String(v))}`
      })
      .join(', ')
  }

  return String(value)
}

/**
 * Explain why a read-only row cannot be modified in the browser and how to change it (A4.1, c4, c7).
 */
export function buildReadOnlyExplanation(
  item: SettingItemView,
  canManageSettings: boolean,
): string | null {
  if (!item.editable || item.apply === 'deployment') {
    const baseReason = item.read_only_reason?.trim()
    const vars = item.source_variables
    if (baseReason) {
      const missing = vars.filter((v) => !baseReason.includes(v))
      if (missing.length > 0) {
        return `${baseReason} Supplying variables: ${missing.join(', ')}.`
      }
      return baseReason
    }
    if (vars.length > 0) {
      return `Read-only (${item.apply === 'deployment' ? 'deployment-only' : 'operator-managed'}): set ${vars.join(', ')} in the deployment environment.`
    }
    return 'Read-only: configured through the deployment launcher.'
  }

  if (!canManageSettings || !item.can_edit) {
    return 'Read-only: your account holds settings.view without settings.manage.'
  }

  return null
}
