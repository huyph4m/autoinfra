import { describe, expect, it } from 'vitest'
import { autoLayout } from '../../src/features/designer/model/layout'
import { contentKey, graphToTopology, isComponent, isNote, topologyToGraph } from '../../src/features/designer/model/mapping'
import { sample } from './fixtures'

describe('graph <-> topology mapping', () => {
  it('round-trips a document including layout hints and notes', () => {
    const doc = sample()
    const g = topologyToGraph(doc)
    const back = graphToTopology(g.meta, g.nodes, g.edges)
    expect(back.nodes.map((n) => n.id)).toEqual(['col', 'dut', 'gen', 'seg', 'sink'])
    expect(back.links).toEqual(doc.links)
    expect(back.layout?.nodes?.dut).toEqual({ x: 300, y: 0, extra: { collapsed: false } })
    expect(back.layout?.notes).toEqual(doc.layout!.notes)
    expect(back.layout?.view).toEqual({ zoom: 1 })
    expect(back.variables).toEqual({ speed: 1000 })
  })

  it('carries fields the designer does not edit through untouched', () => {
    const g = topologyToGraph(sample())
    const back = graphToTopology(g.meta, g.nodes, g.edges)
    expect(back.nodes.find((n) => n.id === 'gen')!.future_field).toEqual({ kept: true })
  })

  it('maps links to handle-to-handle edges and back', () => {
    const g = topologyToGraph(sample())
    expect(g.edges).toHaveLength(1)
    const e = g.edges[0]
    expect([e.source, e.sourceHandle, e.target, e.targetHandle]).toEqual(['gen', 'p0', 'dut', 'in'])
    expect(g.nodes.filter(isComponent)).toHaveLength(5)
    expect(g.nodes.filter(isNote)).toHaveLength(1)
  })

  it('moving nodes or editing sticky notes never changes the topology content', () => {
    const doc = sample()
    const before = contentKey(doc)
    const g = topologyToGraph(doc)
    g.nodes[0].position = { x: 999, y: -42 }
    const note = g.nodes.find(isNote)!
    note.data = { ...note.data, text: 'changed', color: 'pink' }
    g.nodes.push({ id: 'note-2', type: 'note', position: { x: 1, y: 2 }, data: { text: 'new' } })
    const moved = graphToTopology(g.meta, g.nodes, g.edges)
    expect(JSON.stringify(moved.layout)).not.toBe(JSON.stringify(doc.layout))
    expect(contentKey(moved)).toBe(before)
  })

  it('changing a node does change the content key', () => {
    const doc = sample()
    const g = topologyToGraph(doc)
    const n = g.nodes.find(isComponent)!
    n.data = { node: { ...n.data.node, label: 'renamed' } }
    expect(contentKey(graphToTopology(g.meta, g.nodes, g.edges))).not.toBe(contentKey(doc))
  })

  it('places nodes without layout hints deterministically in layers', () => {
    const doc = sample()
    delete doc.layout
    const a = topologyToGraph(doc)
    const b = topologyToGraph(doc)
    expect(a.nodes.map((n) => n.position)).toEqual(b.nodes.map((n) => n.position))
    const pos = autoLayout(doc.nodes, doc.links)
    expect(pos.gen.x).toBeLessThan(pos.dut.x)
    expect(new Set(Object.values(pos).map((p) => `${p.x},${p.y}`)).size).toBe(doc.nodes.length)
  })

  it('does not mutate the input document', () => {
    const doc = sample()
    const snapshot = JSON.stringify(doc)
    const g = topologyToGraph(doc)
    g.nodes[0].position.x = 5
    expect(JSON.stringify(doc)).toBe(snapshot)
  })
})
