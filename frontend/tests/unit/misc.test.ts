import { describe, expect, it } from 'vitest'
import { counts, indexDiagnostics, worstSeverity } from '../../src/features/designer/model/diagnostics'
import { ImportError, exportJson, exportYaml, parseDocument } from '../../src/features/designer/model/documents'
import { History } from '../../src/features/designer/model/history'
import { isValidName, uniqueName } from '../../src/features/designer/model/ids'
import { defaultsOf, paramProblem } from '../../src/features/designer/model/params'
import type { Diagnostic } from '../../src/features/designer/model/types'
import { sample } from './fixtures'

describe('history', () => {
  it('undoes and redoes snapshots and ignores no-op pushes', () => {
    const h = new History({ n: 0 })
    expect(h.push({ n: 0 })).toBe(false)
    h.push({ n: 1 })
    h.push({ n: 2 })
    expect(h.undo()).toEqual({ n: 1 })
    expect(h.undo()).toEqual({ n: 0 })
    expect(h.undo()).toBeNull()
    expect(h.redo()).toEqual({ n: 1 })
    h.push({ n: 9 })
    expect(h.canRedo).toBe(false)
    expect(h.undo()).toEqual({ n: 1 })
  })
  it('is bounded and resettable', () => {
    const h = new History(0, 3)
    for (let i = 1; i <= 10; i++) h.push(i)
    let steps = 0
    while (h.undo() !== null) steps++
    expect(steps).toBe(3)
    h.reset(5)
    expect(h.canUndo).toBe(false)
  })
})

describe('ids', () => {
  it('generates unique, valid names', () => {
    expect(uniqueName('trex-generator', [])).toBe('trex-generator')
    expect(uniqueName('trex-generator', ['trex-generator', 'trex-generator-2'])).toBe('trex-generator-3')
    expect(isValidName(uniqueName('Weird Name!!', []))).toBe(true)
    expect(isValidName('-bad')).toBe(false)
    expect(isValidName('a'.repeat(64))).toBe(false)
  })
})

describe('params', () => {
  const schema = {
    n: { type: 'integer' as const, default: 5, min: 1, max: 10 },
    m: { type: 'enum' as const, default: 'a', allowed: ['a', 'b'] },
    f: { type: 'boolean' as const, default: false },
    s: { type: 'integer' as const, default: 100, min: 100, max: 1000, allowed: [100, 1000] },
  }
  it('defaults and validation mirror the server rules', () => {
    expect(defaultsOf(schema)).toEqual({ f: false, m: 'a', n: 5, s: 100 })
    expect(paramProblem(schema.n, 11)).toMatch(/at most 10/)
    expect(paramProblem(schema.n, 0)).toMatch(/at least 1/)
    expect(paramProblem(schema.n, 2.5)).toMatch(/whole number/)
    expect(paramProblem(schema.m, 'c')).toMatch(/one of a, b/)
    expect(paramProblem(schema.s, 500)).toMatch(/one of 100, 1000/)
    expect(paramProblem(schema.f, true)).toBeNull()
  })
})

describe('diagnostics index', () => {
  const d = (over: Partial<Diagnostic>): Diagnostic => ({ code: 'x', severity: 'error', message: 'm', nodes: [], links: [], ports: [], flow: null, ...over })
  it('indexes by node (including port refs) and link', () => {
    const idx = indexDiagnostics([d({ nodes: ['a'], links: ['l1'] }), d({ severity: 'warning', ports: ['b:p0'] })])
    expect(idx.byNode.get('a')).toHaveLength(1)
    expect(idx.byNode.get('b')).toHaveLength(1)
    expect(idx.byLink.get('l1')).toHaveLength(1)
    expect(worstSeverity(idx.byNode.get('b'))).toBe('warning')
    expect(worstSeverity(undefined)).toBeNull()
    expect(counts([d({}), d({ severity: 'info' })])).toEqual({ error: 1, warning: 0, info: 1 })
  })
})

describe('documents', () => {
  it('YAML export parses back to the identical document', () => {
    const doc = sample()
    expect(parseDocument(exportYaml(doc))).toEqual(doc)
    expect(parseDocument(exportJson(doc))).toEqual(doc)
  })
  it('accepts the node:port endpoint shorthand and fills omitted planes like the server', () => {
    const text = `name: t\nnodes:\n  - {id: a, type: network, role: forwarding, ports: [{id: p}]}\n  - {id: b, type: collector, role: collector, ports: [{id: p}]}\nlinks:\n  - {id: l, type: l2_segment, endpoints: ['a:p', 'b:p']}\n`
    const doc = parseDocument(text)
    expect(doc.links[0].endpoints).toEqual([{ node: 'a', port: 'p' }, { node: 'b', port: 'p' }])
    expect(doc.links[0].plane).toBe('lab_data')
    expect(doc.nodes[1].plane).toBe('evidence')
    expect(doc.nodes[0].ports[0].type).toBe('data')
  })
  it('rejects malformed documents with a clear error', () => {
    expect(() => parseDocument('- a\n- b')).toThrow(ImportError)
    expect(() => parseDocument('name: x')).toThrow(/no nodes/)
    expect(() => parseDocument('nodes: []')).toThrow(/no name/)
    expect(() => parseDocument('name: x\nnodes: [1]')).toThrow(/needs an id/)
    expect(() => parseDocument('{{{')).toThrow(ImportError)
  })
})
