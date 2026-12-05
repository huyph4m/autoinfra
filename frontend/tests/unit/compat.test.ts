import { describe, expect, it } from 'vitest'
import {
  compatibleLinkTypes,
  connectionProblems,
  defaultPlaneForLink,
  evaluateConnection,
  isCompatible,
  pickLinkType,
  retypeProblem,
} from '../../src/features/designer/model/compat'
import { LINK_TYPES, PORT_TYPES } from '../../src/features/designer/model/types'
import { sample } from './fixtures'

describe('port/link compatibility', () => {
  it('accepts matching data ports on routed, l2 and inline links', () => {
    expect(compatibleLinkTypes('data', 'data')).toEqual(['l2_segment', 'routed', 'inline_forwarding'])
  })

  it('only mirror ports join on a tap_mirror link', () => {
    expect(compatibleLinkTypes('mirror', 'mirror')).toEqual(['tap_mirror'])
    expect(isCompatible('tap_mirror', 'data', 'data')).toBe(false)
  })

  it('refuses mixed port types with the validator codes', () => {
    const codes = connectionProblems('l2_segment', 'data', 'telemetry').map((p) => p.code)
    expect(codes).toEqual(['port_type_mismatch'])
    expect(compatibleLinkTypes('data', 'telemetry')).toEqual([])
  })

  it('applies plane separation: telemetry belongs on the evidence plane', () => {
    const problems = connectionProblems('l2_segment', 'telemetry', 'telemetry', 'lab_data')
    expect(problems.map((p) => p.code)).toEqual(['evidence_path_in_band'])
    expect(isCompatible('l2_segment', 'telemetry', 'telemetry', 'evidence')).toBe(true)
    expect(connectionProblems('routed', 'management', 'management', 'lab_data')[0].code).toBe('plane_separation')
  })

  it('every link type has a compatible port pair and a default plane', () => {
    for (const lt of LINK_TYPES) {
      expect(PORT_TYPES.some((p) => isCompatible(lt, p, p))).toBe(true)
    }
    expect(defaultPlaneForLink('tap_mirror', 'mirror')).toBe('evidence')
    expect(defaultPlaneForLink('l2_segment', 'access')).toBe('access')
    expect(defaultPlaneForLink('routed', 'data')).toBe('lab_data')
  })

  it('picks sensible link types for a fresh connection', () => {
    const t = sample()
    const [gen, dut, , , seg] = t.nodes
    expect(pickLinkType('management', 'management')).toBe('oob_management')
    expect(pickLinkType('mirror', 'mirror')).toBe('tap_mirror')
    expect(pickLinkType('data', 'data', gen, dut)).toBe('inline_forwarding')
    expect(pickLinkType('data', 'data', gen, seg)).toBe('l2_segment')
    expect(pickLinkType('data', 'data', gen, gen)).toBe('routed')
  })

  it('retypeProblem explains why a link type change is refused', () => {
    expect(retypeProblem('tap_mirror', 'evidence', 'data', 'data')).toMatch(/cannot attach to a data port/)
    expect(retypeProblem('routed', 'lab_data', 'data', 'data')).toBeNull()
  })
})

describe('evaluateConnection (drag-time refusal)', () => {
  const t = sample()
  const req = (s: string, sh: string, tg: string, th: string) => ({ source: s, sourceHandle: sh, target: tg, targetHandle: th })

  it('allows compatible, free ports and returns type and plane', () => {
    const d = evaluateConnection(req('dut', 'out', 'sink', 'eth0'), t.nodes, t.links)
    expect(d.ok).toBe(true)
    expect(d.linkType).toBe('inline_forwarding')
    expect(d.plane).toBe('lab_data')
  })

  it('refuses incompatible port types with a reason', () => {
    const d = evaluateConnection(req('gen', 'mgmt', 'sink', 'eth0'), t.nodes, t.links)
    expect(d.ok).toBe(false)
    expect(d.reason).toMatch(/one type, not management and data/)
  })

  it('refuses a port that already has a link', () => {
    const d = evaluateConnection(req('gen', 'p0', 'sink', 'eth0'), t.nodes, t.links)
    expect(d.ok).toBe(false)
    expect(d.reason).toMatch(/already linked/)
  })

  it('refuses self links and missing handles', () => {
    expect(evaluateConnection(req('sink', 'eth0', 'sink', 'eth0'), t.nodes, t.links).ok).toBe(false)
    expect(evaluateConnection({ source: 'a', sourceHandle: null, target: 'b', targetHandle: null }, t.nodes, t.links).ok).toBe(false)
    expect(evaluateConnection(req('ghost', 'x', 'sink', 'eth0'), t.nodes, t.links).ok).toBe(false)
  })

  it('orients a mirror link from the segment to the sensor regardless of drag direction', () => {
    const d = evaluateConnection(req('col', 't1', 'seg', 'mir'), [...t.nodes, {
      id: 'sens', type: 'sensor', role: 'passive_sensor', plane: 'evidence', ports: [{ id: 'm', type: 'mirror' }],
    }], t.links)
    expect(d.ok).toBe(false) // telemetry vs mirror

    const nodes = [...t.nodes, { id: 'sens', type: 'sensor', role: 'passive_sensor', plane: 'evidence' as const, ports: [{ id: 'm', type: 'mirror' as const }] }]
    const back = evaluateConnection(req('sens', 'm', 'seg', 'mir'), nodes, t.links)
    expect(back.ok).toBe(true)
    expect(back.endpoints?.[0].node).toBe('seg')
    expect(back.linkType).toBe('tap_mirror')
    expect(back.plane).toBe('evidence')
  })
})
