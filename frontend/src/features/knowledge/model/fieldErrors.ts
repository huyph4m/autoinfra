import { ApiError } from '../../../shell'
import type { ResourcesView, ScenarioTopologyDocument } from './types'

export interface FieldError {
  message: string
  code: string
}

export type KnowledgeFormFieldKey =
  | 'scenario_id'
  | 'revision_id'
  | 'title'
  | 'summary'
  | 'category'
  | 'difficulty'
  | 'tags'
  | 'products'
  | 'estimated_duration_minutes'
  | 'vcpu'
  | 'memory_mb'
  | 'storage_gb'
  | 'audience'
  | 'right'
  | 'users'
  | 'change_note'
  | 'script'
  | 'general'

export type FieldErrorMap = Partial<Record<KnowledgeFormFieldKey, FieldError>>

const CODE_TO_FIELD: Readonly<Record<string, KnowledgeFormFieldKey>> = {
  scenario_id_required: 'scenario_id',
  scenario_not_found: 'scenario_id',
  scenario_not_approved: 'scenario_id',
  revision_not_found: 'revision_id',
  revision_not_approved: 'revision_id',
  revision_mismatch: 'revision_id',
  title_blank: 'title',
  too_many_tags: 'tags',
  too_many_products: 'products',
  users_required: 'users',
  users_not_allowed: 'users',
  too_many_users: 'users',
  private_has_no_right: 'right',
  platform_edit_forbidden: 'right',
  use_not_supported_for_kind: 'right',
  platform_audience_denied: 'audience',
  script_too_large: 'script',
}

function mapLocToField(loc: readonly unknown[]): KnowledgeFormFieldKey | null {
  const parts = loc.map((p) => String(p))
  if (parts.includes('scenario_id')) return 'scenario_id'
  if (parts.includes('revision_id')) return 'revision_id'
  if (parts.includes('title')) return 'title'
  if (parts.includes('summary')) return 'summary'
  if (parts.includes('category')) return 'category'
  if (parts.includes('difficulty')) return 'difficulty'
  if (parts.includes('tags')) return 'tags'
  if (parts.includes('products')) return 'products'
  if (parts.includes('estimated_duration_minutes')) return 'estimated_duration_minutes'
  if (parts.includes('vcpu')) return 'vcpu'
  if (parts.includes('memory_mb')) return 'memory_mb'
  if (parts.includes('storage_gb')) return 'storage_gb'
  if (parts.includes('users')) return 'users'
  if (parts.includes('audience')) return 'audience'
  if (parts.includes('right')) return 'right'
  if (parts.includes('change_note')) return 'change_note'
  if (parts.includes('script')) return 'script'
  return null
}

function inferFieldFromMessage(message: string): KnowledgeFormFieldKey | null {
  const lower = message.toLowerCase()
  if (lower.startsWith('title ')) return 'title'
  if (lower.startsWith('summary ')) return 'summary'
  if (lower.startsWith('category ')) return 'category'
  if (lower.startsWith('change note ')) return 'change_note'
  if (lower.includes('scenario')) return 'scenario_id'
  if (lower.includes('revision')) return 'revision_id'
  return null
}

/**
 * Extract per-field errors with stable server `code`s from an `ApiError` (T83 c3, c5).
 * Preserves the server's top-level stable `code` (e.g. `secret_value_forbidden`, `title_blank`,
 * `scenario_not_approved`, `request_invalid`) alongside any `details.errors` field paths.
 */
export function extractFieldErrorsFromApiError(err: unknown): FieldErrorMap {
  if (!(err instanceof ApiError)) {
    const msg = err instanceof Error ? err.message : String(err)
    return { general: { message: msg, code: 'unexpected_error' } }
  }

  const out: FieldErrorMap = {}
  const rawErrors = Array.isArray(err.details?.errors) ? err.details.errors : []

  for (const item of rawErrors) {
    if (!item || typeof item !== 'object') continue
    const rec = item as { loc?: unknown; type?: unknown; msg?: unknown }
    const loc = Array.isArray(rec.loc) ? rec.loc : []
    const field =
      mapLocToField(loc) ??
      (typeof rec.msg === 'string' ? inferFieldFromMessage(rec.msg) : null)
    if (field && !out[field]) {
      const itemType = typeof rec.type === 'string' && rec.type ? rec.type : ''
      const genericWrapper = err.code === 'request_invalid' || err.code === 'validation_error'
      const resolvedCode = !genericWrapper && err.code ? err.code : itemType || err.code
      out[field] = {
        message: typeof rec.msg === 'string' && rec.msg ? rec.msg : err.message,
        code: resolvedCode || 'request_invalid',
      }
    }
  }

  if (Object.keys(out).length > 0) {
    return out
  }

  const mappedField = CODE_TO_FIELD[err.code] ?? inferFieldFromMessage(err.message)
  if (mappedField) {
    out[mappedField] = { message: err.message, code: err.code }
    return out
  }

  out.general = { message: err.message, code: err.code }
  return out
}

/**
 * Return the 0-based wizard step index (`0 = Source`, `1 = Details`, `2 = Sharing & publish`)
 * owning the first failing field so server validation errors focus the exact step & field.
 */
export function stepForScenarioField(errors: FieldErrorMap): number {
  if (errors.scenario_id || errors.revision_id) return 0
  if (
    errors.title ||
    errors.summary ||
    errors.category ||
    errors.difficulty ||
    errors.tags ||
    errors.products ||
    errors.estimated_duration_minutes ||
    errors.vcpu ||
    errors.memory_mb ||
    errors.storage_gb
  ) {
    return 1
  }
  return 2
}

export interface PrefilledScenarioResources {
  durationMinutes: number
  resources: ResourcesView
}

/**
 * Derive deterministic default resource estimates and lab duration from a scenario's topology
 * (Amendment A4.7 / T83 c3: prefilled from the chosen scenario and editable by the author).
 */
export function prefillResourcesFromTopology(
  topology: ScenarioTopologyDocument | null | undefined,
): PrefilledScenarioResources {
  const nodes = topology?.nodes ?? []
  if (nodes.length === 0) {
    return {
      durationMinutes: 45,
      resources: { vcpu: 2, memory_mb: 4096, storage_gb: 20 },
    }
  }

  let vcpu = 0
  let memoryMb = 0
  let storageGb = 0

  for (const node of nodes) {
    if (node.placement?.physical) continue
    vcpu += node.placement?.vcpu && node.placement.vcpu > 0 ? node.placement.vcpu : 2
    memoryMb +=
      node.placement?.memory_mb && node.placement.memory_mb > 0 ? node.placement.memory_mb : 2048
    storageGb +=
      node.placement?.storage_gb && node.placement.storage_gb > 0 ? node.placement.storage_gb : 20
  }

  return {
    durationMinutes: Math.min(480, Math.max(30, 15 + nodes.length * 15)),
    resources: {
      vcpu: Math.max(1, vcpu),
      memory_mb: Math.max(512, memoryMb),
      storage_gb: Math.max(5, storageGb),
    },
  }
}
