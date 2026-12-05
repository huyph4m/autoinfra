import { beforeEach, describe, expect, it, vi } from 'vitest'
import { apiClient, validateAgainstSchema } from '../../../shell'
import {
  defaultRoleForDefinition,
  initialConfigForDefinition,
  legacyParamsToJsonSchema,
  nodeFromDefinition,
  pinKey,
  resolveNodeDefinition,
} from '../model/definitions'
import { extractSchemaDiagnosticsForNode, indexDiagnostics } from '../model/diagnostics'
import type {
  DefinitionPaletteEntry,
  DefinitionRecordView,
  Diagnostic,
  ScenarioView,
} from '../model/types'
import { setDesignerRouteSync, useDesigner } from '../state/designer'

const SWITCH_ENTRY: DefinitionPaletteEntry = {
  id: 'def_switch_1',
  definition_id: 'switch',
  version: '1.0.0',
  display_name: 'Switch',
  category: 'network',
  kind: 'switch',
  description: 'Virtual layer-2 switch',
  icon: { path: 'icon.png', media_type: 'image/png' },
  keywords: ['network', 'switch', 'data'],
  ports: [
    { id: 'mgmt', type: 'management' },
    { id: 'eth0', type: 'data' },
    { id: 'eth1', type: 'data' },
  ],
  parameter_schema: {
    type: 'object',
    properties: {
      hostname: { type: 'string', format: 'hostname', title: 'Host name' },
      mtu: { type: 'integer', minimum: 576, maximum: 9216, default: 1500 },
      spanning_tree: { type: 'boolean', default: true },
    },
    required: ['hostname'],
    additionalProperties: false,
  },
  default_resources: { vcpu: 1, memory_mb: 1024, storage_gb: 4 },
  health_checks: [{ name: 'reachable', kind: 'icmp' }],
  pin: {
    id: 'switch',
    version: '1.0.0',
    digest: 'sha256:1111111111111111111111111111111111111111111111111111111111111111',
  },
  scope: 'platform',
}

const WORKSTATION_ENTRY: DefinitionPaletteEntry = {
  id: 'def_ws_1',
  definition_id: 'workstation',
  version: '1.0.0',
  display_name: 'Workstation',
  category: 'endpoints',
  kind: 'endpoint',
  description: 'Trainee workstation endpoint',
  icon: null,
  keywords: ['endpoint', 'workstation'],
  ports: [
    { id: 'mgmt', type: 'management' },
    { id: 'eth0', type: 'data' },
  ],
  parameter_schema: {
    type: 'object',
    properties: {
      hostname: { type: 'string', format: 'hostname' },
      os_family: { type: 'string', enum: ['linux', 'windows'], default: 'linux' },
      desktop: { type: 'boolean', default: true },
    },
    required: ['hostname'],
    additionalProperties: false,
  },
  pin: {
    id: 'workstation',
    version: '1.0.0',
    digest: 'sha256:2222222222222222222222222222222222222222222222222222222222222222',
  },
  scope: 'platform',
}

describe('T54 definition model helpers', () => {
  it('creates nodes pinned to { id, version, digest } with valid initial schema parameters', () => {
    const sw = nodeFromDefinition(SWITCH_ENTRY, 'switch-1')
    expect(sw.definition).toEqual(SWITCH_ENTRY.pin)
    expect(sw.type).toBe('switch')
    expect(sw.role).toBe('forwarding')
    expect(sw.plane).toBe('lab_data')
    expect(sw.ports.map((p) => p.id)).toEqual(['mgmt', 'eth0', 'eth1'])
    expect(sw.config).toEqual({
      hostname: 'switch-1',
      mtu: 1500,
      spanning_tree: true,
    })
    expect(
      validateAgainstSchema(SWITCH_ENTRY.parameter_schema, sw.config, '', { rootObject: true }),
    ).toEqual([])
  })

  it('maps starter kinds to valid default roles and initializes required fields for VM & container', () => {
    expect(defaultRoleForDefinition('firewall', 'security_appliance')).toBe('forwarding')
    expect(defaultRoleForDefinition('vm', 'vm')).toBe('endpoint')
    expect(defaultRoleForDefinition('docker-container', 'container')).toBe('application')

    const vmConfig = initialConfigForDefinition(
      {
        type: 'object',
        properties: {
          hostname: { type: 'string', format: 'hostname' },
          template: { type: 'string', minLength: 1, maxLength: 100 },
          vcpu: { type: 'integer', minimum: 1, maximum: 64, default: 2 },
        },
        required: ['hostname', 'template'],
        additionalProperties: false,
      },
      'vm_node.1',
    )
    expect(vmConfig).toEqual({
      hostname: 'vm-node-1',
      template: 'ubuntu-22.04',
      vcpu: 2,
    })
  })

  it('resolves approved, unknown, unapproved, deprecated, and digest-mismatched definition pins', () => {
    const sw = nodeFromDefinition(SWITCH_ENTRY, 'sw')
    const paletteMap = new Map([[SWITCH_ENTRY.definition_id, SWITCH_ENTRY]])
    const recordsMap = new Map<string, DefinitionRecordView>([
      [
        pinKey('switch', '1.0.0'),
        {
          id: SWITCH_ENTRY.id,
          definition_id: 'switch',
          version: '1.0.0',
          display_name: 'Switch',
          category: 'network',
          kind: 'switch',
          description: 'Switch',
          status: 'approved',
          visibility: 'platform',
          scope: 'platform',
          digest: SWITCH_ENTRY.pin.digest,
          package_digest: SWITCH_ENTRY.pin.digest,
          ports: SWITCH_ENTRY.ports,
          parameter_schema: SWITCH_ENTRY.parameter_schema,
        },
      ],
      [
        pinKey('draft-fw', '0.1.0'),
        {
          id: 'def_draft',
          definition_id: 'draft-fw',
          version: '0.1.0',
          display_name: 'Draft FW',
          category: 'security',
          kind: 'security_appliance',
          description: 'Draft',
          status: 'in_review',
          visibility: 'tenant',
          scope: 'tenant',
          digest: 'sha256:aaaa',
          package_digest: 'sha256:aaaa',
          ports: [],
          parameter_schema: { type: 'object', properties: {} },
        },
      ],
      [
        pinKey('old-proxy', '1.0.0'),
        {
          id: 'def_dep',
          definition_id: 'old-proxy',
          version: '1.0.0',
          display_name: 'Old Proxy',
          category: 'security',
          kind: 'security_appliance',
          description: 'Deprecated',
          status: 'deprecated',
          visibility: 'tenant',
          scope: 'tenant',
          digest: 'sha256:bbbb',
          package_digest: 'sha256:bbbb',
          ports: [],
          parameter_schema: { type: 'object', properties: {} },
          deprecation_reason: 'Use proxy v2',
        },
      ],
    ])

    expect(resolveNodeDefinition(sw, recordsMap, paletteMap, []).status).toBe('approved')

    const unknownNode = {
      ...sw,
      definition: { id: 'missing-def', version: '1.0.0', digest: 'sha256:0000' },
    }
    const unknownRes = resolveNodeDefinition(unknownNode, recordsMap, paletteMap, [])
    expect(unknownRes.status).toBe('unknown')
    expect(unknownRes.badgeLabel).toBe('unknown definition')

    const unapprovedNode = {
      ...sw,
      type: 'security_appliance',
      definition: { id: 'draft-fw', version: '0.1.0', digest: 'sha256:aaaa' },
    }
    expect(resolveNodeDefinition(unapprovedNode, recordsMap, paletteMap, []).status).toBe(
      'unapproved',
    )

    const deprecatedNode = {
      ...sw,
      type: 'security_appliance',
      definition: { id: 'old-proxy', version: '1.0.0', digest: 'sha256:bbbb' },
    }
    const depRes = resolveNodeDefinition(deprecatedNode, recordsMap, paletteMap, [])
    expect(depRes.status).toBe('deprecated')
    expect(depRes.deprecationReason).toBe('Use proxy v2')

    const mismatchNode = {
      ...sw,
      definition: { ...SWITCH_ENTRY.pin, digest: 'sha256:deadbeef' },
    }
    expect(resolveNodeDefinition(mismatchNode, recordsMap, paletteMap, []).status).toBe(
      'digest_mismatch',
    )
  })

  it('converts legacy component ParamSpec schemas to JsonSchemaSubset', () => {
    const schema = legacyParamsToJsonSchema({
      scale_pct: { type: 'integer', default: 100, min: 10, max: 500, unit: '%' },
      mode: { type: 'enum', default: 'ips', allowed: ['ids', 'ips'] },
      capture: { type: 'boolean', default: false },
    })
    expect(schema).toBeTruthy()
    expect(validateAgainstSchema(schema!, { scale_pct: 200, mode: 'ips', capture: true })).toEqual(
      [],
    )
    expect(
      validateAgainstSchema(schema!, { scale_pct: 9999, mode: 'ips', capture: true })[0].reason,
    ).toMatch(/maximum/)
  })
})

describe('T54 T44 field & port diagnostic indexing', () => {
  it('indexes node, port, and nested config field diagnostics accurately', () => {
    const diags: Diagnostic[] = [
      {
        code: 'definition_parameter_invalid',
        severity: 'error',
        message: "node 'sw': above the maximum of 9216 at config.mtu",
        nodes: ['sw'],
        links: [],
        ports: [],
        flow: null,
        field: 'config.mtu',
      },
      {
        code: 'definition_parameter_invalid',
        severity: 'error',
        message: "node 'sw': not a declared parameter at config.rogue_key",
        nodes: ['sw'],
        links: [],
        ports: [],
        flow: null,
        field: 'config.rogue_key',
      },
      {
        code: 'definition_port_undeclared',
        severity: 'error',
        message: "port sw:extra0 is not declared by definition 'switch' 1.0.0",
        nodes: ['sw'],
        links: [],
        ports: ['sw:extra0'],
        flow: null,
        field: 'ports.extra0',
      },
    ]

    const idx = indexDiagnostics(diags)
    expect(idx.byNode.get('sw')).toHaveLength(3)
    expect(idx.byNodePort.get('sw:extra0')).toHaveLength(1)
    expect(idx.byNodePort.get('sw:extra0')?.[0].code).toBe('definition_port_undeclared')

    const extracted = extractSchemaDiagnosticsForNode(idx, 'sw', SWITCH_ENTRY.parameter_schema)
    expect(extracted.fieldErrors.mtu).toContain('definition_parameter_invalid')
    expect(extracted.unmatched).toHaveLength(1)
    expect(extracted.unmatched[0].field).toBe('config.rogue_key')
  })
})

describe('T54 Scenario API designer store workflow', () => {
  const d = useDesigner()
  const routedPaths: (string | null)[] = []

  beforeEach(() => {
    routedPaths.length = 0
    setDesignerRouteSync((id) => routedPaths.push(id))
    d.newScenario(false)
  })

  it('saves through /scenarios, sends layout-only changes to /scenarios/{id}/layout, rejects invalid inline params, and surfaces 409 conflicts', async () => {
    const calls: { method: string; url: string; body: unknown; headers: Record<string, string> }[] =
      []
    let serverVersion = 1
    let serverLayoutVersion = 1
    const fixedHash = 'sha256:abcd1234abcd1234abcd1234abcd1234abcd1234abcd1234abcd1234abcd1234'

    const mockFetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      const headers = (init?.headers ?? {}) as Record<string, string>
      const body = init?.body ? JSON.parse(String(init.body)) : undefined
      calls.push({ method, url, body, headers })

      if (url.endsWith('/api/v1/definitions/palette')) {
        return new Response(
          JSON.stringify({
            categories: [
              { category: 'network', items: [SWITCH_ENTRY] },
              { category: 'endpoints', items: [WORKSTATION_ENTRY] },
            ],
            count: 2,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      if (url.startsWith('/api/v1/definitions?')) {
        return new Response(
          JSON.stringify({ items: [], count: 0, total: 0, limit: 200, offset: 0, next_offset: null }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      if (url.startsWith('/api/v1/templates?')) {
        return new Response(
          JSON.stringify({ items: [], count: 0, total: 0, limit: 100, offset: 0, next_offset: null }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      if (url.endsWith('/api/v1/catalog/components')) {
        return new Response(
          JSON.stringify({ items: [], count: 0, total: 0, limit: 50, offset: 0, next_offset: null }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      if (method === 'POST' && url.endsWith('/api/v1/scenarios')) {
        const view: ScenarioView = {
          id: 'scn_001',
          tenant: 'acme',
          project: null,
          owner: 'usr_1',
          title: (body as { title: string }).title,
          summary: '',
          tags: [],
          status: 'draft',
          restore_status: null,
          version: serverVersion,
          layout_version: serverLayoutVersion,
          topology_id: 'topo_001',
          sharing: { audience: 'tenant', right: 'view', users: [] },
          right: 'edit',
          origin: null,
          created_by: 'usr_1',
          created_at: '2026-12-05T10:00:00Z',
          updated_at: '2026-12-05T10:00:00Z',
          draft_revision_id: 'rev_001',
          latest_approved_revision_id: null,
          approved_number: null,
          topology_hash: fixedHash,
          topology: (body as { topology: ScenarioView['topology'] }).topology,
          layout: (body as { layout: ScenarioView['layout'] }).layout ?? {
            nodes: {},
            notes: [],
            view: {},
          },
          validation: {
            ok: true,
            error_count: 0,
            warning_count: 0,
            topology_hash: fixedHash,
            diagnostics: [],
          },
        }
        return new Response(JSON.stringify(view), {
          status: 201,
          headers: { 'Content-Type': 'application/json' },
        })
      }
      if (method === 'PUT' && url.endsWith('/api/v1/scenarios/scn_001/layout')) {
        serverLayoutVersion += 1
        const currentDoc = d.toDoc()
        const view: ScenarioView = {
          ...d.scenario!,
          layout_version: serverLayoutVersion,
          topology_hash: fixedHash,
          layout: (body as { layout: ScenarioView['layout'] }).layout,
          topology: {
            name: currentDoc.name,
            nodes: currentDoc.nodes,
            links: currentDoc.links,
          },
        }
        return new Response(JSON.stringify(view), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      }
      if (method === 'PUT' && url.endsWith('/api/v1/scenarios/scn_001/draft')) {
        const reqBody = body as { expected_version: number }
        if (reqBody.expected_version !== serverVersion) {
          return new Response(
            JSON.stringify({
              type: 'urn:cyberrange:problem:version_conflict',
              title: 'Conflict',
              status: 409,
              code: 'version_conflict',
              detail: `the scenario is at version ${serverVersion}, not ${reqBody.expected_version}`,
              details: {
                scenario_id: 'scn_001',
                current_version: serverVersion,
                expected_version: reqBody.expected_version,
              },
            }),
            { status: 409, headers: { 'Content-Type': 'application/problem+json' } },
          )
        }
        serverVersion += 1
        return new Response(
          JSON.stringify({
            ...d.scenario!,
            version: serverVersion,
            topology: (body as { topology: ScenarioView['topology'] }).topology,
            layout: (body as { layout: ScenarioView['layout'] }).layout,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      return new Response('{}', { status: 200, headers: { 'Content-Type': 'application/json' } })
    })

    apiClient.configure({
      fetchImpl: mockFetch as unknown as typeof fetch,
      getCsrfToken: () => 'csrf-tok-123',
      getActiveTenant: () => 'acme',
    })

    await d.loadCatalog()
    expect(d.palette).toHaveLength(2)

    const swId = d.addDefinition(SWITCH_ENTRY)!
    const wsId = d.addDefinition(WORKSTATION_ENTRY)!
    expect(swId).toBe('switch')
    expect(wsId).toBe('workstation')
    expect(d.connect({ source: swId, sourceHandle: 'eth0', target: wsId, targetHandle: 'eth0' })).toBeTruthy()

    // 1. Inline SchemaForm validation failure blocks save before any HTTP call
    d.setInlineFormIssues(swId, [{ path: 'mtu', reason: 'above the maximum of 9216' }])
    const blocked = await d.save()
    expect(blocked).toBe(false)
    expect(calls.some((c) => c.url.endsWith('/api/v1/scenarios'))).toBe(false)

    // Clear inline issue -> initial save creates scenario via POST /scenarios with CSRF + Idempotency-Key
    d.setInlineFormIssues(swId, [])
    const saved = await d.save()
    expect(saved).toBe(true)
    expect(d.scenario?.id).toBe('scn_001')
    expect(routedPaths).toContain('scn_001')
    const createCall = calls.find((c) => c.method === 'POST' && c.url.endsWith('/api/v1/scenarios'))!
    expect(createCall.headers['X-CSRF-Token']).toBe('csrf-tok-123')
    expect(createCall.headers['Idempotency-Key']).toMatch(/^scn-create-/)

    // 2. Nudge node + add sticky note -> layout-only save calls PUT /scenarios/scn_001/layout and keeps hash!
    d.selectNode(swId)
    d.nudgeSelection(40, 20)
    d.addNote()
    expect(d.contentDirty).toBe(false)
    expect(d.layoutDirty).toBe(true)
    const layoutSaved = await d.save()
    expect(layoutSaved).toBe(true)
    expect(calls.some((c) => c.url.endsWith('/api/v1/scenarios/scn_001/layout'))).toBe(true)
    expect(calls.some((c) => c.url.endsWith('/api/v1/scenarios/scn_001/draft'))).toBe(false)
    expect(d.scenario?.topology_hash).toBe(fixedHash)
    expect(d.scenario?.version).toBe(1)

    // 3. Simulate concurrent server bump to v3 -> content save gets 409 version_conflict
    serverVersion = 3
    d.updateNode(swId, (n) => {
      n.label = 'Core Switch'
    })
    expect(d.contentDirty).toBe(true)
    const conflicted = await d.save()
    expect(conflicted).toBe(false)
    expect(d.conflict).toEqual({
      code: 'version_conflict',
      message: 'the scenario is at version 3, not 1',
      currentVersion: 3,
      expectedVersion: 1,
      kind: 'draft',
    })
  })
})
