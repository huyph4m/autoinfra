import {
  type JsonSchemaSubset,
  assertSupportedSchema,
  clonePlain,
  extractSchemaDefaults,
} from '../../../shell'
import { defaultPlaneForNode } from './compat'
import type {
  DefinitionPaletteEntry,
  DefinitionRecordView,
  Diagnostic,
  NodeDefinitionPin,
  ParamSpec,
  PortType,
  TopoNode,
} from './types'

export type PinResolutionStatus =
  | 'approved'
  | 'unknown'
  | 'unapproved'
  | 'deprecated'
  | 'digest_mismatch'
  | 'kind_mismatch'

export const DEFINITION_DIAGNOSTIC_CODES = new Set([
  'definition_unknown',
  'definition_unapproved',
  'definition_deprecated',
  'definition_digest_mismatch',
  'definition_kind_mismatch',
  'definition_parameter_invalid',
  'definition_port_undeclared',
  'definition_port_type_mismatch',
])

const PIN_STATUS_BY_CODE: Readonly<Record<string, PinResolutionStatus>> = {
  definition_unknown: 'unknown',
  definition_unapproved: 'unapproved',
  definition_deprecated: 'deprecated',
  definition_digest_mismatch: 'digest_mismatch',
  definition_kind_mismatch: 'kind_mismatch',
}

const PIN_BADGE_LABELS: Readonly<Record<Exclude<PinResolutionStatus, 'approved'>, string>> = {
  unknown: 'unknown definition',
  unapproved: 'unapproved',
  deprecated: 'deprecated',
  digest_mismatch: 'digest mismatch',
  kind_mismatch: 'kind mismatch',
}

/** Map a definition's `(id, kind)` to a valid default `NodeRole` that validates cleanly out of the box. */
export function defaultRoleForDefinition(_definitionId: string, kind: string): string {
  switch (kind) {
    case 'switch':
    case 'router':
    case 'network':
    case 'security_appliance':
      return 'forwarding'
    case 'vm':
    case 'endpoint':
      return 'endpoint'
    case 'container':
    case 'target_workload':
      return 'application'
    case 'database':
      return 'database'
    case 'sensor':
      return 'passive_sensor'
    case 'collector':
      return 'collector'
    case 'access_gateway':
      return 'access_gateway'
    case 'jump_host':
      return 'jump_host'
    case 'traffic_source':
      return 'generator'
    case 'external_enclave':
      return 'external_enclave'
    default:
      return 'endpoint'
  }
}

function sanitizeHostname(raw: string): string {
  const cleaned = raw
    .toLowerCase()
    .replace(/[^a-z0-9-]+/g, '-')
    .replace(/-+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 61)
  return cleaned || 'node'
}

/**
 * Extract schema defaults and fill required scalar defaults for starter/custom definitions
 * so a freshly added node starts with valid required values (editable inline via SchemaForm).
 */
export function initialConfigForDefinition(
  schema: JsonSchemaSubset | undefined,
  nodeId: string,
): Record<string, unknown> {
  if (!schema || typeof schema !== 'object') return {}
  let base: Record<string, unknown> = {}
  try {
    assertSupportedSchema(schema)
    base = extractSchemaDefaults(schema)
  } catch {
    return {}
  }
  const props = schema.properties ?? {}
  for (const reqKey of schema.required ?? []) {
    if (reqKey in base && base[reqKey] !== undefined) continue
    const prop = props[reqKey]
    if (!prop) continue
    if (prop.enum && prop.enum.length > 0) {
      base[reqKey] = clonePlain(prop.enum[0])
    } else if (prop.type === 'string') {
      if (prop.format === 'hostname' || reqKey === 'hostname') {
        base[reqKey] = sanitizeHostname(nodeId)
      } else if (prop.format === 'ipv4') {
        base[reqKey] = '10.0.0.10'
      } else if (prop.format === 'ipv6') {
        base[reqKey] = '2001:db8::10'
      } else if (prop.format === 'cidr') {
        base[reqKey] = '10.0.0.0/24'
      } else if (prop.format === 'uri') {
        base[reqKey] = 'https://example.invalid'
      } else if (reqKey === 'template') {
        base[reqKey] = 'ubuntu-22.04'
      } else if (reqKey === 'image') {
        base[reqKey] = 'nginx'
      } else if (!prop.pattern) {
        const minLen = prop.minLength ?? 1
        let candidate = sanitizeHostname(nodeId)
        if (candidate.length < minLen) candidate = candidate.padEnd(minLen, 'x')
        if (prop.maxLength !== undefined && candidate.length > prop.maxLength) {
          candidate = candidate.slice(0, prop.maxLength)
        }
        base[reqKey] = candidate
      }
    } else if (prop.type === 'integer' || prop.type === 'number') {
      base[reqKey] = prop.minimum ?? 1
    }
  }
  return base
}

/** Instantiate a `TopoNode` pinned to a T43 `DefinitionPaletteEntry` (`{ id, version, digest }`). */
export function nodeFromDefinition(entry: DefinitionPaletteEntry, id: string): TopoNode {
  const pin: NodeDefinitionPin = {
    id: entry.pin.id,
    version: entry.pin.version,
    digest: entry.pin.digest,
  }
  const node: TopoNode = {
    id,
    type: entry.kind,
    role: defaultRoleForDefinition(entry.definition_id, entry.kind),
    plane: defaultPlaneForNode(entry.kind),
    label: entry.display_name,
    definition: pin,
    ports: entry.ports.map((p) => ({
      id: p.id,
      type: (p.type ?? 'data') as PortType,
      ...(p.speed_mbps ? { speed_mbps: p.speed_mbps } : {}),
    })),
    config: initialConfigForDefinition(entry.parameter_schema, id),
  }
  if (entry.health_checks && entry.health_checks.length > 0) {
    node.health_checks = clonePlain(entry.health_checks)
  }
  if (entry.kind === 'vm' || entry.kind === 'endpoint' || entry.kind === 'container') {
    node.range_owned = true
  }
  return node
}

/** Convert legacy `ParamSpec` maps (on component-based evaluation templates) to `JsonSchemaSubset` for `SchemaForm`. */
export function legacyParamsToJsonSchema(
  params: Record<string, ParamSpec> | undefined,
): JsonSchemaSubset | null {
  if (!params || Object.keys(params).length === 0) return null
  const properties: Record<string, JsonSchemaSubset> = {}
  const required: string[] = []
  for (const key of Object.keys(params).sort()) {
    const spec = params[key]
    required.push(key)
    if (spec.type === 'boolean') {
      properties[key] = {
        type: 'boolean',
        default: Boolean(spec.default),
        description: spec.description,
      }
    } else if (spec.type === 'enum') {
      properties[key] = {
        type: 'string',
        default: String(spec.default),
        enum: (spec.allowed ?? []).map(String),
        description: spec.description,
      }
    } else {
      const prop: JsonSchemaSubset = {
        type: 'integer',
        default: Number(spec.default),
        description: spec.unit ? `${spec.description ?? ''} (${spec.unit})`.trim() : spec.description,
      }
      if (spec.min != null) prop.minimum = spec.min
      if (spec.max != null) prop.maximum = spec.max
      if (spec.allowed && spec.allowed.length > 0) prop.enum = [...spec.allowed]
      properties[key] = prop
    }
  }
  return {
    type: 'object',
    properties,
    required,
    additionalProperties: true,
  }
}

export function pinKey(id: string, version: string): string {
  return `${id}@${version}`
}

export interface ResolvedDefinitionInfo {
  pinned: boolean
  pin: NodeDefinitionPin | null
  status: PinResolutionStatus | null
  badgeLabel: string | null
  displayName: string | null
  category: string | null
  schema: JsonSchemaSubset | null
  declaredPorts: { id: string; type?: PortType }[]
  deprecationReason: string | null
  pinDiagnostics: Diagnostic[]
}

/**
 * Resolve a node's definition pin against both T44 server diagnostics and the loaded
 * definition registry views so unknown, unapproved, deprecated, and digest-mismatched
 * definitions are surfaced immediately and truthfully on canvas and in the details panel.
 */
export function resolveNodeDefinition(
  node: TopoNode,
  recordsByVersionKey: ReadonlyMap<string, DefinitionRecordView>,
  paletteByDefId: ReadonlyMap<string, DefinitionPaletteEntry>,
  nodeDiagnostics: readonly Diagnostic[],
  catalogLoaded = true,
): ResolvedDefinitionInfo {
  const pin = node.definition ?? null
  if (!pin) {
    return {
      pinned: false,
      pin: null,
      status: null,
      badgeLabel: null,
      displayName: null,
      category: null,
      schema: null,
      declaredPorts: [],
      deprecationReason: null,
      pinDiagnostics: [],
    }
  }

  const pinDiagnostics = nodeDiagnostics.filter(
    (d) => d.field === 'definition' || d.field === 'type' || d.code in PIN_STATUS_BY_CODE,
  )

  const record = recordsByVersionKey.get(pinKey(pin.id, pin.version))
  const paletteMatch =
    paletteByDefId.get(pin.id)?.version === pin.version ? paletteByDefId.get(pin.id) : undefined

  let status: PinResolutionStatus = 'approved'

  // 1. Authoritative T44 diagnostic wins if present
  const diagWithStatus = pinDiagnostics.find((d) => d.code in PIN_STATUS_BY_CODE)
  if (diagWithStatus) {
    status = PIN_STATUS_BY_CODE[diagWithStatus.code]
  } else if (record) {
    if (record.digest !== pin.digest) {
      status = 'digest_mismatch'
    } else if (record.status === 'deprecated') {
      status = 'deprecated'
    } else if (record.status !== 'approved') {
      status = 'unapproved'
    } else if (node.type !== record.kind) {
      status = 'kind_mismatch'
    } else {
      status = 'approved'
    }
  } else if (paletteMatch) {
    if (paletteMatch.pin.digest !== pin.digest) {
      status = 'digest_mismatch'
    } else if (node.type !== paletteMatch.kind) {
      status = 'kind_mismatch'
    } else {
      status = 'approved'
    }
  } else if (catalogLoaded) {
    status = 'unknown'
  }

  const rawSchema = record?.parameter_schema ?? paletteMatch?.parameter_schema ?? null
  let validSchema: JsonSchemaSubset | null = null
  if (rawSchema) {
    try {
      assertSupportedSchema(rawSchema)
      validSchema = rawSchema
    } catch {
      validSchema = null
    }
  }

  return {
    pinned: true,
    pin,
    status,
    badgeLabel: status === 'approved' ? null : PIN_BADGE_LABELS[status],
    displayName: record?.display_name ?? paletteMatch?.display_name ?? pin.id,
    category: record?.category ?? paletteMatch?.category ?? null,
    schema: validSchema,
    declaredPorts: record?.ports ?? paletteMatch?.ports ?? [],
    deprecationReason: record?.deprecation_reason || null,
    pinDiagnostics,
  }
}
