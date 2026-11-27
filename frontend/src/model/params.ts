import type { ParamSpec } from './types'

export function defaultsOf(schema: Record<string, ParamSpec> | undefined): Record<string, number | string | boolean> {
  const out: Record<string, number | string | boolean> = {}
  for (const key of Object.keys(schema ?? {}).sort()) out[key] = schema![key].default
  return out
}

/** Reason ``value`` violates ``spec``, or null. Mirrors catalog.params.ParamSpec.check. */
export function paramProblem(spec: ParamSpec, value: unknown): string | null {
  if (spec.type === 'boolean') return typeof value === 'boolean' ? null : 'must be true or false'
  if (spec.type === 'enum') {
    return typeof value === 'string' && (spec.allowed ?? []).includes(value)
      ? null
      : `must be one of ${(spec.allowed ?? []).join(', ')}`
  }
  if (typeof value !== 'number' || !Number.isInteger(value)) return 'must be a whole number'
  if (spec.min != null && value < spec.min) return `must be at least ${spec.min}`
  if (spec.max != null && value > spec.max) return `must be at most ${spec.max}`
  if (spec.allowed && !spec.allowed.includes(value)) return `must be one of ${spec.allowed.join(', ')}`
  return null
}
