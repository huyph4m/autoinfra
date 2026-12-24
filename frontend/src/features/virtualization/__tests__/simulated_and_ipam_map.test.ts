import { createSSRApp, h } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { renderToString } from 'vue/server-renderer'
import { describe, expect, it } from 'vitest'
import IpamAddressMap from '../components/IpamAddressMap.vue'
import { VirtualizationCapacityWidget, type CapacityPlatformItem } from '../index'
import type { IpamAddressView, IpamSubnetView } from '../ipamTypes'

async function render(comp: object, props: Record<string, unknown>): Promise<string> {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/:pathMatch(.*)*', component: { render: () => h('div') } }],
  })
  await router.push('/virtualization')
  await router.isReady()
  const app = createSSRApp({ render: () => h(comp as never, props) })
  app.use(router)
  return renderToString(app)
}

function platform(id: string, simulated: boolean): CapacityPlatformItem {
  return {
    platform_id: id,
    name: id,
    kind: simulated ? 'simulated' : 'vcenter',
    simulated,
    status: 'ok',
    has_data: true,
    last_poll_at: '2026-12-07T12:00:00Z',
    last_good_poll_at: '2026-12-07T12:00:00Z',
    hosts_connected: 1,
    hosts_total: 1,
    physical_cores: 8,
    vms_running: 1,
    vms_total: 1,
    cpu_used_mhz: 1000,
    cpu_capacity_mhz: 4000,
    memory_used_mb: 1024,
    memory_capacity_mb: 4096,
    storage_used_bytes: 1024 ** 3,
    storage_capacity_bytes: 4 * 1024 ** 3,
    reserved_vcpu: 0,
    reserved_memory_mb: 0,
    reserved_storage_gb: 0,
  }
}

describe('Simulated disclosure is per object (UX-006, §9.9)', () => {
  it('marks only the simulated platform when real and simulated platforms are mixed', async () => {
    const html = await render(VirtualizationCapacityWidget, {
      platforms: [platform('vpl_real', false), platform('vpl_sim', true)],
    })
    expect(html).not.toContain('data-testid="virt-capacity-simulated-badge"')
    expect(html).toContain('data-testid="capacity-simulated-vpl_sim"')
    expect(html).not.toContain('data-testid="capacity-simulated-vpl_real"')
    expect(html).toContain('cr-tone-sim')
    // The simulated platform's three meters are hatched; the real platform's are not.
    expect((html.match(/cr-kit-meter is-\w+ is-sim/g) ?? []).length).toBe(3)
  })

  it('labels the panel when every platform in it is simulated', async () => {
    const html = await render(VirtualizationCapacityWidget, {
      platforms: [platform('vpl_sim', true)],
    })
    expect(html).toContain('data-testid="virt-capacity-simulated-badge"')
  })
})

function subnet(cidr: string): IpamSubnetView {
  return {
    id: 'sub_1',
    name: 'ips-front',
    cidr,
    tenant: 'acme',
    parent_id: null,
    is_supernet: false,
    site: 'lab-east',
    platform_id: 'vpl_1',
    plane: 'lab_data',
    vlan_id: 140,
    switch_name: null,
    portgroup_name: null,
    gateway: null,
    assigned_user: null,
    tags: [],
    description: '',
    auto_discovered: true,
    warn_threshold_percent: 75,
    critical_threshold_percent: 90,
    created_at: '2026-12-07T12:00:00Z',
    updated_at: '2026-12-07T12:00:00Z',
    created_by: 'system',
    utilization: {
      usable_total: 14,
      used: 1,
      reserved: 0,
      transient: 0,
      conflict: 1,
      available: 12,
      utilization_percent: 14,
      threshold_status: 'normal',
    },
    child_count: 0,
  }
}

function address(ip: string, status: string): IpamAddressView {
  return {
    id: `ip_${ip}`,
    ip,
    subnet_id: 'sub_1',
    tenant: 'acme',
    status,
    mac_address: null,
    hostname: null,
    asset_kind: 'vm',
    asset_id: null,
    asset_name: `vm-${ip}`,
    platform_id: 'vpl_1',
    switch_name: null,
    portgroup_name: null,
    vlan_id: 140,
    reservation_id: null,
    instance_id: null,
    component_id: null,
    assigned_user: null,
    tags: [],
    description: '',
    first_seen_at: '2026-12-07T12:00:00Z',
    last_seen_at: '2026-12-07T12:00:00Z',
    updated_at: '2026-12-07T12:00:00Z',
  }
}

describe('IPAM address map (export 10, §8.9 IpRangeBar)', () => {
  it('derives one named cell per address with network, broadcast, tracked and available states', async () => {
    const html = await render(IpamAddressMap, {
      subnet: subnet('10.40.1.0/28'),
      addresses: [address('10.40.1.5', 'used'), address('10.40.1.6', 'conflict')],
      loading: false,
      simulated: true,
    })
    expect((html.match(/ cr-ipam-cell"/g) ?? []).length).toBe(16)
    expect(html).toContain('aria-label="10.40.1.0 Network or broadcast"')
    expect(html).toContain('aria-label="10.40.1.15 Network or broadcast"')
    expect(html).toContain('aria-label="10.40.1.5 Used"')
    expect(html).toContain('aria-label="10.40.1.6 Conflict"')
    expect(html).toContain('aria-label="10.40.1.3 Available"')
    // Roving tabindex: exactly one cell is in the tab order, the first used address.
    expect((html.match(/tabindex="0"/g) ?? []).length).toBe(1)
    expect(html).toMatch(/tabindex="0" aria-label="10\.40\.1\.5 Used"/)
    expect(html).toContain('is-sim cr-ipam-map')
    expect(html).not.toContain('Showing the first')
  })

  it('caps large subnets at 256 cells and points to the Addresses table', async () => {
    const html = await render(IpamAddressMap, {
      subnet: subnet('10.20.0.0/20'),
      addresses: [],
      loading: false,
      simulated: false,
    })
    expect((html.match(/ cr-ipam-cell"/g) ?? []).length).toBe(256)
    expect(html).toContain('Showing the first 256 addresses')
    expect(html).not.toContain('is-sim cr-ipam-map')
  })
})
