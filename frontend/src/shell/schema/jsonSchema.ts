/**
 * Supported JSON Schema subset validator & defaults extractor (T49 Criterion 4).
 *
 * Mirrors `cyberrange.domain.definition.check_parameter_schema` and
 * `cyberrange.topology.definitions.check_against_schema` so client-side forms:
 * 1. Reject unsupported keywords, types, formats, or excessive nesting with `UnsupportedSchemaError`
 *    at build/mount/test time (fail closed, invariant 1).
 * 2. Validate values inline as the user types using the exact server constraints (including safe
 *    regex patterns, IPv4/IPv6/CIDR/hostname/URI formats, and secret-material screening).
 */

export const MAX_SCHEMA_DEPTH = 6
export const MAX_SCHEMA_PATTERN_LENGTH = 200
export const MAX_SCHEMA_PROPERTIES = 100
export const MAX_FREEFORM_STRING_LENGTH = 4096
export const MAX_PATTERN_INPUT = 256
export const MAX_QUANTIFIERS = 3
export const MAX_REPEAT = 1000

export const SUPPORTED_SCHEMA_KEYWORDS = new Set([
  'type',
  'title',
  'description',
  'default',
  'enum',
  'const',
  'minimum',
  'maximum',
  'minLength',
  'maxLength',
  'pattern',
  'format',
  'properties',
  'required',
  'additionalProperties',
  'items',
  'minItems',
  'maxItems',
])

export const SUPPORTED_SCHEMA_TYPES = new Set([
  'string',
  'integer',
  'number',
  'boolean',
  'array',
  'object',
])

export const SUPPORTED_SCHEMA_FORMATS = new Set([
  'ipv4',
  'ipv6',
  'cidr',
  'hostname',
  'uri',
])

export type JsonSchemaType = 'string' | 'integer' | 'number' | 'boolean' | 'array' | 'object'
export type JsonSchemaFormat = 'ipv4' | 'ipv6' | 'cidr' | 'hostname' | 'uri'

export interface JsonSchemaSubset {
  type?: JsonSchemaType
  title?: string
  description?: string
  default?: unknown
  enum?: readonly unknown[]
  const?: unknown
  minimum?: number
  maximum?: number
  minLength?: number
  maxLength?: number
  pattern?: string
  format?: JsonSchemaFormat
  properties?: Readonly<Record<string, JsonSchemaSubset>>
  required?: readonly string[]
  additionalProperties?: boolean
  items?: JsonSchemaSubset
  minItems?: number
  maxItems?: number
  [unsupportedKeyword: string]: unknown
}

export class UnsupportedSchemaError extends Error {
  override readonly name = 'UnsupportedSchemaError'

  constructor(
    readonly code:
      | 'unsupported_schema_keyword'
      | 'unsupported_schema_type'
      | 'unsupported_schema_format'
      | 'invalid_schema'
      | 'schema_too_deep'
      | 'schema_too_large'
      | 'value_too_long'
      | 'secret_value_forbidden',
    message: string,
    readonly path: string,
  ) {
    super(`${message} at ${path || '<root>'}`)
  }
}

export interface SchemaValidationIssue {
  path: string
  reason: string
}

const SECRET_MARKERS = [
  /-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----/,
  /\b(?:AKIA|ASIA)[0-9A-Z]{16}\b/,
  /\bgh[pousr]_[A-Za-z0-9_]{20,}\b/,
  /\bsk-[A-Za-z0-9]{20,}\b/,
]

export function looksLikeSecretMaterial(value: string): boolean {
  return SECRET_MARKERS.some((re) => re.test(value))
}

export function isSecretRefString(value: string): boolean {
  return /^secret:\/\/[A-Za-z0-9][A-Za-z0-9_./-]{0,200}$/.test(value)
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function* walkStrings(value: unknown): Generator<string> {
  if (typeof value === 'string') {
    yield value
  } else if (Array.isArray(value)) {
    for (const item of value) yield* walkStrings(item)
  } else if (isPlainObject(value)) {
    for (const v of Object.values(value)) yield* walkStrings(v)
  }
}

const ESCAPE_CLASSES = new Set(['d', 'D', 'w', 'W', 's', 'S'])
const BRACE_RE = /^\{(\d{0,4})(,(\d{0,4}))?\}/

function classEnd(pattern: string, start: number): number | null {
  let i = start + 1
  if (i < pattern.length && pattern[i] === '^') i += 1
  if (i < pattern.length && pattern[i] === ']') i += 1
  while (i < pattern.length) {
    const ch = pattern[i]
    if (ch === ']') return i + 1
    if (ch === '[') return null
    if (ch === '\\') {
      const nxt = i + 1 < pattern.length ? pattern[i + 1] : ''
      if (!nxt || (/^[A-Za-z0-9]$/.test(nxt) && !ESCAPE_CLASSES.has(nxt))) {
        return null
      }
      i += 2
      continue
    }
    i += 1
  }
  return null
}

/**
 * Mirrors `cyberrange.topology.definitions.pattern_is_safe`:
 * allows single-atom quantifiers (at most `MAX_QUANTIFIERS`) and refuses quantified groups,
 * backreferences, look-around, or stacked/possessive quantifiers.
 */
export function patternIsSafe(pattern: string): boolean {
  let quantifiers = 0
  let depth = 0
  let quantifiable = false
  let quantified = false
  let i = 0
  const n = pattern.length

  while (i < n) {
    const ch = pattern[i]
    if (ch === '\\') {
      const nxt = i + 1 < n ? pattern[i + 1] : ''
      if (!nxt || (/^[A-Za-z0-9]$/.test(nxt) && !ESCAPE_CLASSES.has(nxt))) {
        return false
      }
      quantifiable = true
      quantified = false
      i += 2
    } else if (ch === '[') {
      const end = classEnd(pattern, i)
      if (end === null) return false
      quantifiable = true
      quantified = false
      i = end
    } else if (ch === '(') {
      if (pattern.startsWith('(?', i)) {
        if (!pattern.startsWith('(?:', i)) return false
        i += 3
      } else {
        i += 1
      }
      depth += 1
      quantifiable = false
      quantified = false
    } else if (ch === ')') {
      depth -= 1
      if (depth < 0) return false
      quantifiable = false
      quantified = false
      i += 1
    } else if (ch === '|' || ch === '^' || ch === '$') {
      quantifiable = false
      quantified = false
      i += 1
    } else if (ch === '*' || ch === '+' || ch === '?' || ch === '{') {
      let width = 1
      if (ch === '{') {
        const match = BRACE_RE.exec(pattern.slice(i))
        if (!match || (match[1] === '' && match[2] === undefined)) {
          quantifiable = true
          quantified = false
          i += 1
          continue
        }
        width = match[0].length
        if ((match[1] && Number(match[1]) > MAX_REPEAT) || (match[3] && Number(match[3]) > MAX_REPEAT)) {
          return false
        }
      }
      if (quantified && ch === '?') {
        quantified = false
        i += 1
        continue
      }
      if (quantified || !quantifiable) return false
      quantifiers += 1
      if (quantifiers > MAX_QUANTIFIERS) return false
      quantifiable = false
      quantified = true
      i += width
    } else {
      quantifiable = true
      quantified = false
      i += 1
    }
  }
  return depth === 0
}

/**
 * Verify `schema` uses only the documented JSON Schema subset (`cyberrange.domain.definition`).
 * Throws `UnsupportedSchemaError` immediately on any unsupported keyword, type, format, or nesting.
 */
export function assertSupportedSchema(
  schema: unknown,
  path = '',
  depth = 1,
): asserts schema is JsonSchemaSubset {
  if (!isPlainObject(schema)) {
    throw new UnsupportedSchemaError('invalid_schema', 'a schema must be an object', path)
  }
  if (depth > MAX_SCHEMA_DEPTH) {
    throw new UnsupportedSchemaError('schema_too_deep', 'schema nests too deeply', path)
  }

  for (const key of Object.keys(schema).sort()) {
    const here = path ? `${path}.${key}` : key
    const value = schema[key]

    if (!SUPPORTED_SCHEMA_KEYWORDS.has(key)) {
      throw new UnsupportedSchemaError(
        'unsupported_schema_keyword',
        `unsupported schema keyword "${key}"`,
        here,
      )
    }
    if (key === 'type' && (typeof value !== 'string' || !SUPPORTED_SCHEMA_TYPES.has(value))) {
      throw new UnsupportedSchemaError('unsupported_schema_type', 'unsupported schema type', here)
    }
    if (key === 'format' && (typeof value !== 'string' || !SUPPORTED_SCHEMA_FORMATS.has(value))) {
      throw new UnsupportedSchemaError('unsupported_schema_format', 'unsupported schema format', here)
    }
    if (key === 'pattern') {
      if (typeof value !== 'string') {
        throw new UnsupportedSchemaError('invalid_schema', 'pattern must be a string', here)
      }
      if (value.length > MAX_SCHEMA_PATTERN_LENGTH) {
        throw new UnsupportedSchemaError('schema_too_large', 'pattern is too long', here)
      }
      try {
        new RegExp(value)
      } catch {
        throw new UnsupportedSchemaError('invalid_schema', 'pattern is not a valid regex', here)
      }
    }
    if (key === 'minimum' || key === 'maximum') {
      if (typeof value !== 'number' || !Number.isFinite(value)) {
        throw new UnsupportedSchemaError('invalid_schema', `${key} must be a finite number`, here)
      }
    }
    if (key === 'minLength' || key === 'maxLength' || key === 'minItems' || key === 'maxItems') {
      if (typeof value !== 'number' || !Number.isInteger(value) || value < 0) {
        throw new UnsupportedSchemaError('invalid_schema', `${key} must be a non-negative integer`, here)
      }
    }
    if (key === 'enum') {
      if (!Array.isArray(value) || value.length === 0) {
        throw new UnsupportedSchemaError('invalid_schema', 'enum must be a non-empty array', here)
      }
    }
    if (key === 'properties') {
      if (!isPlainObject(value)) {
        throw new UnsupportedSchemaError('invalid_schema', 'properties must be an object', here)
      }
      const propNames = Object.keys(value).sort()
      if (propNames.length > MAX_SCHEMA_PROPERTIES) {
        throw new UnsupportedSchemaError('schema_too_large', 'too many properties', here)
      }
      for (const prop of propNames) {
        assertSupportedSchema(value[prop], `${here}.${prop}`, depth + 1)
      }
    } else if (key === 'items') {
      assertSupportedSchema(value, here, depth + 1)
    } else if (key === 'required') {
      if (!Array.isArray(value) || !value.every((v) => typeof v === 'string')) {
        throw new UnsupportedSchemaError('invalid_schema', 'required must be a list of names', here)
      }
    } else if (key === 'additionalProperties') {
      if (typeof value !== 'boolean') {
        throw new UnsupportedSchemaError(
          'invalid_schema',
          'additionalProperties must be a boolean',
          here,
        )
      }
    }
    if (key === 'default' || key === 'enum' || key === 'const') {
      for (const str of walkStrings(value)) {
        if (str.length > MAX_FREEFORM_STRING_LENGTH) {
          throw new UnsupportedSchemaError('value_too_long', 'string value too long', here)
        }
        if (looksLikeSecretMaterial(str)) {
          throw new UnsupportedSchemaError(
            'secret_value_forbidden',
            'value looks like key material',
            here,
          )
        }
      }
    }
  }
}

function isValidIpv4(value: string): boolean {
  const parts = value.split('.')
  if (parts.length !== 4) return false
  return parts.every((p) => /^(?:0|[1-9]\d{0,2})$/.test(p) && Number(p) <= 255)
}

function isValidIpv6(value: string): boolean {
  if (!value || value.includes(':::')) return false
  const doubleColonParts = value.split('::')
  if (doubleColonParts.length > 2) return false
  const parseGroupList = (segment: string): number | null => {
    if (!segment) return 0
    const groups = segment.split(':')
    let count = 0
    for (let idx = 0; idx < groups.length; idx++) {
      const g = groups[idx]
      if (idx === groups.length - 1 && g.includes('.')) {
        if (!isValidIpv4(g)) return null
        count += 2
      } else if (/^[0-9A-Fa-f]{1,4}$/.test(g)) {
        count += 1
      } else {
        return null
      }
    }
    return count
  }
  if (doubleColonParts.length === 1) {
    return parseGroupList(doubleColonParts[0]) === 8
  }
  const left = parseGroupList(doubleColonParts[0])
  const right = parseGroupList(doubleColonParts[1])
  if (left === null || right === null) return false
  return left + right < 8
}

function isValidCidr(value: string): boolean {
  const slash = value.indexOf('/')
  if (slash <= 0 || slash !== value.lastIndexOf('/')) return false
  const addr = value.slice(0, slash)
  const prefixStr = value.slice(slash + 1)
  if (!/^(?:0|[1-9]\d{0,2})$/.test(prefixStr)) return false
  const prefix = Number(prefixStr)
  if (isValidIpv4(addr)) return prefix >= 0 && prefix <= 32
  if (isValidIpv6(addr)) return prefix >= 0 && prefix <= 128
  return false
}

function isValidHostname(value: string): boolean {
  if (value.length < 1 || value.length > 253) return false
  const trimmed = value.endsWith('.') ? value.slice(0, -1) : value
  if (!trimmed) return false
  const labels = trimmed.split('.')
  return labels.every((lab) => /^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$/.test(lab))
}

function isValidUri(value: string): boolean {
  if (value.length < 3 || value.length > 2048) return false
  for (let i = 0; i < value.length; i++) {
    const code = value.charCodeAt(i)
    if (code <= 0x20 || /\s/.test(value[i])) return false
  }
  const m = /^([A-Za-z][A-Za-z0-9+.-]*):\/\/([^/?#]+)/.exec(value)
  return Boolean(m && m[1] && m[2])
}

const FORMAT_VALIDATORS: Record<JsonSchemaFormat, (v: string) => boolean> = {
  ipv4: isValidIpv4,
  ipv6: isValidIpv6,
  cidr: isValidCidr,
  hostname: isValidHostname,
  uri: isValidUri,
}

function canonicalKey(value: unknown): string {
  if (value === null || typeof value !== 'object') return JSON.stringify(value)
  if (Array.isArray(value)) return `[${value.map(canonicalKey).join(',')}]`
  const obj = value as Record<string, unknown>
  const entries = Object.keys(obj)
    .sort()
    .map((k) => `${JSON.stringify(k)}:${canonicalKey(obj[k])}`)
  return `{${entries.join(',')}}`
}

function sameValue(a: unknown, b: unknown): boolean {
  return canonicalKey(a) === canonicalKey(b)
}

function checkType(wanted: JsonSchemaType, value: unknown): boolean {
  switch (wanted) {
    case 'string':
      return typeof value === 'string'
    case 'integer':
      return typeof value === 'number' && Number.isFinite(value) && Number.isInteger(value)
    case 'number':
      return typeof value === 'number' && Number.isFinite(value)
    case 'boolean':
      return typeof value === 'boolean'
    case 'array':
      return Array.isArray(value)
    case 'object':
      return isPlainObject(value)
  }
}

/**
 * Validate `value` against `schema` (asserting `schema` is in the supported subset first).
 * Mirrors `cyberrange.topology.definitions.check_against_schema`. Never echoes user values in error messages.
 */
export function validateAgainstSchema(
  schema: JsonSchemaSubset,
  value: unknown,
  path = '',
  options: { rootObject?: boolean } = {},
): SchemaValidationIssue[] {
  assertSupportedSchema(schema)
  const issues: SchemaValidationIssue[] = []
  validateNode(schema, value, path, issues, Boolean(options.rootObject))
  return issues
}

function validateNode(
  schema: JsonSchemaSubset,
  value: unknown,
  path: string,
  issues: SchemaValidationIssue[],
  rootObject: boolean,
): void {
  if (issues.length >= 100) return
  const where = path || '<root>'
  const wanted: JsonSchemaType | undefined = schema.type ?? (rootObject ? 'object' : undefined)

  if (wanted !== undefined && !checkType(wanted, value)) {
    issues.push({ path: where, reason: `expected ${wanted}` })
    return
  }

  if (typeof value === 'string' && isSecretRefString(value)) {
    if (schema.enum !== undefined || schema.const !== undefined) {
      issues.push({ path: where, reason: 'a secret reference is not an allowed value' })
    }
    return
  }

  if (schema.enum !== undefined && !schema.enum.some((opt) => sameValue(value, opt))) {
    issues.push({ path: where, reason: 'not one of the allowed values' })
  }
  if (schema.const !== undefined && !sameValue(value, schema.const)) {
    issues.push({ path: where, reason: 'not the required constant value' })
  }

  if (typeof value === 'number' && Number.isFinite(value)) {
    if (schema.minimum !== undefined && value < schema.minimum) {
      issues.push({ path: where, reason: `below the minimum of ${schema.minimum}` })
    }
    if (schema.maximum !== undefined && value > schema.maximum) {
      issues.push({ path: where, reason: `above the maximum of ${schema.maximum}` })
    }
  }

  if (typeof value === 'string') {
    if (value.length > MAX_FREEFORM_STRING_LENGTH) {
      issues.push({ path: where, reason: `longer than ${MAX_FREEFORM_STRING_LENGTH} characters` })
      return
    }
    if (looksLikeSecretMaterial(value)) {
      issues.push({ path: where, reason: 'raw key material is forbidden; use a secret:// reference' })
      return
    }
    if (schema.minLength !== undefined && value.length < schema.minLength) {
      issues.push({ path: where, reason: `shorter than ${schema.minLength} characters` })
    }
    if (schema.maxLength !== undefined && value.length > schema.maxLength) {
      issues.push({ path: where, reason: `longer than ${schema.maxLength} characters` })
    }
    if (schema.pattern !== undefined) {
      if (!patternIsSafe(schema.pattern) || value.length > MAX_PATTERN_INPUT) {
        issues.push({ path: where, reason: 'cannot be checked against an unsafe pattern' })
      } else if (!new RegExp(schema.pattern).test(value)) {
        issues.push({ path: where, reason: 'does not match the required pattern' })
      }
    }
    if (schema.format !== undefined && !FORMAT_VALIDATORS[schema.format](value)) {
      issues.push({ path: where, reason: `not a valid ${schema.format}` })
    }
  } else if (Array.isArray(value)) {
    if (schema.minItems !== undefined && value.length < schema.minItems) {
      issues.push({ path: where, reason: `fewer than ${schema.minItems} items` })
    }
    if (schema.maxItems !== undefined && value.length > schema.maxItems) {
      issues.push({ path: where, reason: `more than ${schema.maxItems} items` })
    }
    if (schema.items) {
      for (let idx = 0; idx < value.length; idx++) {
        validateNode(schema.items, value[idx], `${path}[${idx}]`, issues, false)
      }
    }
  } else if (isPlainObject(value)) {
    const props = schema.properties ?? {}
    for (const reqName of schema.required ?? []) {
      const reqVal = value[reqName]
      if (!(reqName in value) || reqVal === undefined) {
        issues.push({ path: path ? `${path}.${reqName}` : reqName, reason: 'required' })
      }
    }
    for (const key of Object.keys(value).sort()) {
      const childVal = value[key]
      if (childVal === undefined) continue
      const here = path ? `${path}.${key}` : key
      if (key in props) {
        validateNode(props[key], childVal, here, issues, false)
      } else if (schema.additionalProperties === false) {
        issues.push({ path: here, reason: 'not a declared parameter' })
      }
    }
  }
}

export function clonePlain<T>(val: T): T {
  if (val === undefined || val === null || typeof val !== 'object') return val
  return JSON.parse(JSON.stringify(val)) as T
}

/** Build initial default value for a schema or object property map. */
export function extractSchemaDefaults(schema: JsonSchemaSubset): Record<string, unknown> {
  assertSupportedSchema(schema)
  if (isPlainObject(schema.default)) {
    return clonePlain(schema.default)
  }
  const out: Record<string, unknown> = {}
  const props = schema.properties ?? {}
  for (const key of Object.keys(props).sort()) {
    const prop = props[key]
    if (prop.default !== undefined) {
      out[key] = clonePlain(prop.default)
    } else if (prop.const !== undefined) {
      out[key] = clonePlain(prop.const)
    } else if (prop.type === 'object' && prop.properties) {
      const nested = extractSchemaDefaults(prop)
      if (Object.keys(nested).length > 0 || (schema.required ?? []).includes(key)) {
        out[key] = nested
      }
    } else if (prop.type === 'boolean' && (schema.required ?? []).includes(key)) {
      out[key] = false
    } else if (prop.type === 'array' && (schema.required ?? []).includes(key)) {
      out[key] = []
    }
  }
  return out
}

export function defaultForItem(schema?: JsonSchemaSubset): unknown {
  if (!schema) return ''
  if (schema.default !== undefined) return clonePlain(schema.default)
  if (schema.const !== undefined) return clonePlain(schema.const)
  if (schema.enum && schema.enum.length > 0) return clonePlain(schema.enum[0])
  switch (schema.type) {
    case 'integer':
    case 'number':
      return schema.minimum ?? 0
    case 'boolean':
      return false
    case 'array':
      return []
    case 'object':
      return extractSchemaDefaults(schema)
    default:
      return ''
  }
}
