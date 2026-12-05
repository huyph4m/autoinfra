import type { TopologyDoc } from '../../src/features/designer/model/types'

export function sample(): TopologyDoc {
  return {
    schema_version: 1,
    name: 'Inline IPS',
    tenant: 'acme',
    description: 'sample',
    nodes: [
      {
        id: 'gen',
        type: 'traffic_source',
        role: 'generator',
        plane: 'lab_data',
        label: 'TRex',
        component: 'trex-generator',
        ports: [
          { id: 'mgmt', type: 'management' },
          { id: 'p0', type: 'data', address: '10.40.1.10/24', speed_mbps: 1000 },
        ],
        config: { scale_pct: 100 },
        future_field: { kept: true },
      },
      {
        id: 'dut',
        type: 'security_appliance',
        role: 'inline_dut',
        plane: 'lab_data',
        label: 'IPS',
        ports: [
          { id: 'in', type: 'data' },
          { id: 'out', type: 'data' },
          { id: 'tel', type: 'telemetry' },
        ],
      },
      {
        id: 'sink',
        type: 'target_workload',
        role: 'traffic_sink',
        plane: 'lab_data',
        ports: [{ id: 'eth0', type: 'data' }],
      },
      {
        id: 'col',
        type: 'collector',
        role: 'collector',
        plane: 'evidence',
        ports: [{ id: 't1', type: 'telemetry' }],
      },
      {
        id: 'seg',
        type: 'network',
        role: 'forwarding',
        plane: 'lab_data',
        ports: [{ id: 'a', type: 'data' }, { id: 'b', type: 'data' }, { id: 'mir', type: 'mirror' }],
      },
    ],
    links: [
      { id: 'l-gen-dut', type: 'inline_forwarding', plane: 'lab_data', endpoints: [{ node: 'gen', port: 'p0' }, { node: 'dut', port: 'in' }] },
    ],
    variables: { speed: 1000 },
    layout: {
      nodes: {
        gen: { x: 0, y: 0 },
        dut: { x: 300, y: 0, extra: { collapsed: false } },
        sink: { x: 600, y: 0 },
        col: { x: 300, y: 200 },
        seg: { x: 0, y: 200 },
      },
      notes: [{ id: 'note-1', text: 'hello', x: 10, y: 10, width: 200, height: 100, color: 'yellow' }],
      view: { zoom: 1 },
    },
  }
}
