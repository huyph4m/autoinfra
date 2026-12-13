import { createSSRApp, h } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'
import { renderToString } from 'vue/server-renderer'
import { describe, expect, it } from 'vitest'
import {
  TENANT_HEADER,
  type EventSourceLike,
  createApiClient,
  createAuthStore,
  createShellRouter,
  discoverFeatures,
  visibleNavGroups,
} from '../../../shell'
import {
  ProvisionedVmsWidget,
  VirtualizationCapacityWidget,
  VirtualizationView,
  buildKitTreeNodes,
  buildPlatformCapacityMeters,
  buildVirtualizationQuery,
  buildVmsCsv,
  createVirtualizationEventSourceFactory,
  findTreeAncestorIds,
  formatDurationSeconds,
  formatMemoryMb,
  formatRunningTime,
  formatStorageBytes,
  parseSseChunkBuffer,
  parseTreeNodeScope,
  parseVirtualizationQuery,
  resolveEffectiveScope,
  toChartSeries,
  useVirtualizationState,
  virtualizationFeature,
  type AssetTreeNodeView,
  type CapacityHostRow,
  type CapacityPlatformItem,
  type EventListResponse,
  type HostListResponse,
  type IssuesSummaryView,
  type PlatformListResponse,
  type UtilizationView,
  type VirtualizationSummaryView,
  type VirtualizationTreeView,
  type VmListResponse,
  type VmView,
} from '../index'

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      'content-type': status >= 400 ? 'application/problem+json' : 'application/json',
    },
  })
}

const mockClient = (fetchImpl: typeof fetch) =>
  createApiClient({
    getCsrfToken: () => 'csrf',
    getActiveTenant: () => 'acme',
    fetchImpl,
  })

async function renderWithRouter(
  comp: object,
  props: Record<string, unknown> = {},
  initialUrl = '/virtualization',
): Promise<string> {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/virtualization', component: { render: () => h('div') } },
      { path: '/instances/:id', component: { render: () => h('div') } },
      { path: '/settings/:pathMatch(.*)*', component: { render: () => h('div') } },
    ],
  })
  await router.push(initialUrl)
  await router.isReady()
  const app = createSSRApp({
    render: () => h(comp as never, props),
  })
  app.use(router)
  return renderToString(app)
}

function makeSeededFixtures() {
  const platforms: PlatformListResponse = {
    items: [
      {
        id: 'vpl_east',
        name: 'lab-east vCenter',
        kind: 'vcenter',
        source: 'connection',
        connection_id: 'con_east',
        linked_site: 'lab-east',
        endpoint: 'vcenter-east.lab.internal',
        visibility: 'all_tenants',
        shared_with: ['acme', 'globex'],
        polling_interval_seconds: 300,
        uses_default_interval: true,
        metric_groups: {
          capacity: true,
          vm_inventory: true,
          utilization_history: true,
          alarms_and_events: true,
        },
        enabled: true,
        real_vcenter_opted_in: true,
        simulated: true,
        status: 'ok',
        last_poll_at: '2026-12-07T12:00:00Z',
        last_poll_duration_ms: 42,
        last_good_poll_at: '2026-12-07T12:00:00Z',
        missed_polls: 0,
        last_error_code: null,
        product_version: '8.0.2',
        last_probe: null,
        has_data: true,
        cluster_count: 2,
        host_count: 3,
        connected_host_count: 3,
        datastore_count: 2,
        vm_count: 3,
        running_vm_count: 3,
        deletable: true,
        revision: 2,
        created_at: '2026-12-07T10:00:00Z',
        updated_at: '2026-12-07T12:00:00Z',
        created_by: 'usr_admin',
      },
    ],
    count: 1,
    total: 1,
    limit: 200,
    offset: 0,
    next_offset: null,
  }

  const rollup = {
    platform_count: 1,
    vcenter_count: 1,
    simulated_count: 1,
    datacenter_count: 1,
    cluster_count: 2,
    resource_pool_count: 3,
    host_count: 3,
    clustered_host_count: 3,
    standalone_host_count: 0,
    connected_host_count: 3,
    datastore_count: 2,
    vm_count: 3,
    running_vm_count: 3,
    physical_cores: 96,
    cpu_capacity_mhz: 230_400,
    cpu_used_mhz: 64_512,
    cpu_usage_percent: 28.0,
    memory_capacity_mb: 786_432,
    memory_used_mb: 290_979,
    memory_usage_percent: 37.0,
    storage_capacity_bytes: 28 * 1024 ** 4,
    storage_used_bytes: 10 * 1024 ** 4,
    storage_free_bytes: 18 * 1024 ** 4,
    storage_used_percent: 35.7,
    last_poll_at: '2026-12-07T12:00:00Z',
    last_good_poll_at: '2026-12-07T12:00:00Z',
  }

  const summary: VirtualizationSummaryView = {
    scope: 'platform',
    tenant: null,
    monitoring_enabled: true,
    has_platforms: true,
    has_data: true,
    simulated: true,
    status: 'ok',
    last_seq: 5,
    overall: rollup,
    by_platform_type: [
      {
        kind: 'vcenter',
        label: 'vCenter',
        simulated: true,
        summary: rollup,
      },
    ],
    by_platform: [
      {
        platform_id: 'vpl_east',
        name: 'lab-east vCenter',
        kind: 'vcenter',
        simulated: true,
        status: 'ok',
        has_data: true,
        reserved_vcpu: 12,
        reserved_memory_mb: 32_768,
        reserved_storage_gb: 500,
        summary: rollup,
      },
    ],
    provisioned_vms: {
      vm_count: 1,
      running_vm_count: 1,
      powered_off_vm_count: 0,
      suspended_vm_count: 0,
      running_vcpu: 4,
      running_memory_mb: 8192,
      running_storage_used_bytes: 18 * 1024 ** 3,
      running_storage_provisioned_bytes: 40 * 1024 ** 3,
    },
  }

  const tree: VirtualizationTreeView = {
    monitoring_enabled: true,
    has_platforms: true,
    nodes: [
      {
        id: 'kind:vcenter',
        label: 'vCenter',
        node_type: 'platform_type',
        status: 'info',
        status_label: 'info',
        simulated: true,
        kind: 'vcenter',
        platform_id: null,
        datacenter: null,
        cluster: null,
        host: null,
        host_count: 3,
        vm_count: 3,
        running_vm_count: 3,
        children: [
          {
            id: 'platform:vpl_east',
            label: 'lab-east vCenter',
            node_type: 'platform',
            status: 'info',
            status_label: 'ok',
            simulated: true,
            kind: 'vcenter',
            platform_id: 'vpl_east',
            datacenter: null,
            cluster: null,
            host: null,
            host_count: 3,
            vm_count: 3,
            running_vm_count: 3,
            children: [
              {
                id: 'datacenter:vpl_east:dc-east',
                label: 'dc-east',
                node_type: 'datacenter',
                status: 'info',
                status_label: 'info',
                simulated: true,
                kind: 'vcenter',
                platform_id: 'vpl_east',
                datacenter: 'dc-east',
                cluster: null,
                host: null,
                host_count: 3,
                vm_count: 3,
                running_vm_count: 3,
                children: [
                  {
                    id: 'cluster:vpl_east:dc-east:range-cluster-a',
                    label: 'range-cluster-a',
                    node_type: 'cluster',
                    status: 'ok',
                    status_label: 'ok',
                    simulated: true,
                    kind: 'vcenter',
                    platform_id: 'vpl_east',
                    datacenter: 'dc-east',
                    cluster: 'range-cluster-a',
                    host: null,
                    host_count: 2,
                    vm_count: 2,
                    running_vm_count: 2,
                    children: [
                      {
                        id: 'host:vpl_east:dc-east:range-cluster-a:esx-01.lab.internal',
                        label: 'esx-01.lab.internal',
                        node_type: 'host',
                        status: 'ok',
                        status_label: 'connected',
                        simulated: true,
                        kind: 'vcenter',
                        platform_id: 'vpl_east',
                        datacenter: 'dc-east',
                        cluster: 'range-cluster-a',
                        host: 'esx-01.lab.internal',
                        host_count: 1,
                        vm_count: 2,
                        running_vm_count: 2,
                        children: [],
                      },
                    ],
                  },
                ],
              },
            ],
          },
        ],
      },
    ],
  }

  const utilization: UtilizationView = {
    range: '24h',
    granularity: 'raw',
    history_days: 30,
    window_start: '2026-12-06T12:00:00Z',
    window_end: '2026-12-07T12:00:00Z',
    subject_kind: 'cluster',
    cpu_series: [
      {
        id: 'cpu-cluster-a',
        label: 'range-cluster-a',
        platform_id: 'vpl_east',
        platform_name: 'lab-east vCenter',
        simulated: true,
        subject_kind: 'cluster',
        subject_name: 'range-cluster-a',
        datacenter: 'dc-east',
        cluster: 'range-cluster-a',
        unit: '%',
        latest_value: 42.0,
        average_value: 39.5,
        peak_value: 48.0,
        points: [
          { at: '2026-12-07T11:55:00Z', value: 37.0 },
          { at: '2026-12-07T12:00:00Z', value: 42.0 },
        ],
      },
    ],
    memory_series: [
      {
        id: 'mem-cluster-a',
        label: 'range-cluster-a',
        platform_id: 'vpl_east',
        platform_name: 'lab-east vCenter',
        simulated: true,
        subject_kind: 'cluster',
        subject_name: 'range-cluster-a',
        datacenter: 'dc-east',
        cluster: 'range-cluster-a',
        unit: '%',
        latest_value: 54.0,
        average_value: 52.0,
        peak_value: 55.0,
        points: [
          { at: '2026-12-07T11:55:00Z', value: 50.0 },
          { at: '2026-12-07T12:00:00Z', value: 54.0 },
        ],
      },
    ],
    datastore_series: [],
  }

  const issues: IssuesSummaryView = {
    thresholds: {
      host_cpu_percent: 90,
      host_memory_percent: 90,
      datastore_used_percent: 85,
    },
    total_issues: 1,
    counts_by_severity: { error: 0, warning: 0, info: 1 },
    rules: [
      {
        code: 'host_in_maintenance',
        severity: 'info',
        title: 'Host in maintenance mode',
        description: 'ESXi host is currently in maintenance mode.',
        count: 1,
        items: [
          {
            code: 'host_in_maintenance',
            severity: 'info',
            platform_id: 'vpl_east',
            platform_name: 'lab-east vCenter',
            platform_kind: 'vcenter',
            simulated: true,
            subject_kind: 'host',
            subject_id: 'esx-03.lab.internal',
            subject_name: 'esx-03.lab.internal',
            datacenter: 'dc-east',
            cluster: 'mgmt-cluster-b',
            host: 'esx-03.lab.internal',
            folder_path: null,
            instance_id: null,
            instance_title: null,
            tenant: null,
            observed_value: 'maintenance',
            threshold_value: null,
            detail: 'Host esx-03.lab.internal is in maintenance mode.',
          },
        ],
      },
    ],
    items: [
      {
        code: 'host_in_maintenance',
        severity: 'info',
        platform_id: 'vpl_east',
        platform_name: 'lab-east vCenter',
        platform_kind: 'vcenter',
        simulated: true,
        subject_kind: 'host',
        subject_id: 'esx-03.lab.internal',
        subject_name: 'esx-03.lab.internal',
        datacenter: 'dc-east',
        cluster: 'mgmt-cluster-b',
        host: 'esx-03.lab.internal',
        folder_path: null,
        instance_id: null,
        instance_title: null,
        tenant: null,
        observed_value: 'maintenance',
        threshold_value: null,
        detail: 'Host esx-03.lab.internal is in maintenance mode.',
      },
    ],
  }

  const events: EventListResponse = {
    items: [
      {
        platform_id: 'vpl_east',
        platform_name: 'lab-east vCenter',
        platform_kind: 'vcenter',
        simulated: true,
        event_id: 'evt-1002',
        occurred_at: '2026-12-07T11:55:00Z',
        level: 'info',
        entity_kind: 'cluster',
        entity_name: 'range-cluster-a',
        message: 'DRS load check completed on range-cluster-a',
      },
    ],
    counters: { error: 0, warning: 0, info: 1, total: 1 },
    alarms: [
      {
        platform_id: 'vpl_east',
        platform_name: 'lab-east vCenter',
        platform_kind: 'vcenter',
        simulated: true,
        alarm_key: 'alarm-maint-03',
        entity_kind: 'host',
        entity_name: 'esx-03.lab.internal',
        name: 'Host maintenance schedule active',
        severity: 'warning',
        triggered_at: '2026-12-07T11:40:00Z',
      },
    ],
    alarm_counters: { error: 0, warning: 1, total: 1 },
    count: 1,
    total: 1,
    limit: 10,
    offset: 0,
    next_offset: null,
  }

  const vms: VmListResponse = {
    items: [
      {
        moid: 'vm-prov-01',
        name: 'acme-waf-01',
        power_state: 'powered_on',
        folder_path: '/dc-east/vm/cyber-range/res_001',
        datacenter: 'dc-east',
        cluster: 'range-cluster-a',
        host: 'esx-01.lab.internal',
        resource_pool: 'rp-res_001',
        vcpu: 4,
        memory_mb: 8192,
        storage_provisioned_bytes: 40 * 1024 ** 3,
        storage_used_bytes: 18 * 1024 ** 3,
        powered_on_since: '2026-12-07T11:15:00Z',
        running_seconds: 2700,
        guest_os_family: 'linuxGuest',
        tools_status: 'running',
        managed: true,
        platform_id: 'vpl_east',
        platform_name: 'lab-east vCenter',
        platform_kind: 'vcenter',
        simulated: true,
        instance_id: 'ins_000001',
        instance_title: 'ACME Active Lab 01',
        instance_state: 'active',
        tenant: 'acme',
        owner: 'operator',
        scenario_id: 'scn_000001',
        scenario_title: 'ACME Segmented Range',
      },
      {
        moid: 'vm-infra-01',
        name: 'vcenter-appliance',
        power_state: 'powered_on',
        folder_path: '/dc-east/vm/infrastructure',
        datacenter: 'dc-east',
        cluster: 'mgmt-cluster-b',
        host: 'esx-01.lab.internal',
        resource_pool: 'Mgmt-Pool',
        vcpu: 8,
        memory_mb: 24_576,
        storage_provisioned_bytes: 500 * 1024 ** 3,
        storage_used_bytes: 220 * 1024 ** 3,
        powered_on_since: '2026-11-07T12:00:00Z',
        running_seconds: 30 * 86_400,
        guest_os_family: 'linuxGuest',
        tools_status: 'running',
        managed: false,
        platform_id: 'vpl_east',
        platform_name: 'lab-east vCenter',
        platform_kind: 'vcenter',
        simulated: true,
        instance_id: null,
        instance_title: null,
        instance_state: null,
        tenant: null,
        owner: null,
        scenario_id: null,
        scenario_title: null,
      },
    ],
    count: 2,
    total: 2,
    limit: 25,
    offset: 0,
    next_offset: null,
  }

  const hosts: HostListResponse = {
    items: [
      {
        platform_id: 'vpl_east',
        platform_name: 'lab-east vCenter',
        platform_kind: 'vcenter',
        simulated: true,
        name: 'esx-01.lab.internal',
        datacenter: 'dc-east',
        cluster: 'range-cluster-a',
        standalone: false,
        connection_state: 'connected',
        power_state: 'powered_on',
        maintenance_mode: false,
        esxi_version: '8.0.2',
        cpu_model: 'Intel Xeon Gold 6338',
        cpu_sockets: 2,
        physical_cores: 32,
        logical_threads: 64,
        cpu_capacity_mhz: 76_800,
        cpu_used_mhz: 32_256,
        cpu_usage_percent: 42.0,
        memory_total_mb: 262_144,
        memory_used_mb: 152_043,
        memory_usage_percent: 58.0,
        uptime_seconds: 5_270_400,
        running_vms: 2,
        total_vms: 2,
      },
    ],
    count: 1,
    total: 1,
    limit: 10,
    offset: 0,
    next_offset: null,
  }

  return { platforms, summary, tree, utilization, issues, events, vms, hosts }
}

describe('T79 feature registration & RBAC (c5)', () => {
  it('registers Virtualization in the Overview nav group directly under Dashboard gated by virtualization.view', async () => {
    expect(virtualizationFeature.id).toBe('virtualization')
    expect(virtualizationFeature.navGroup).toBe('overview')
    expect(virtualizationFeature.order).toBe(2)
    expect(virtualizationFeature.requiredPermissions).toEqual(['virtualization.view'])

    const allFeatures = discoverFeatures()
    const overviewGroup = visibleNavGroups(allFeatures, () => true).find(
      (g) => g.group === 'overview',
    )
    expect(overviewGroup?.items.map((i) => i.id)).toEqual(['dashboard', 'virtualization'])

    // Hidden when caller lacks `virtualization.view`
    const noVirtGroups = visibleNavGroups(allFeatures, (perms) =>
      (perms ?? []).every((p) => p !== 'virtualization.view'),
    )
    const restrictedOverview = noVirtGroups.find((g) => g.group === 'overview')
    expect(restrictedOverview?.items.map((i) => i.id) ?? []).not.toContain('virtualization')

    // Route guard enforces `virtualization.view`
    const auth = createAuthStore(
      mockClient(async (url) => {
        if (String(url).includes('/auth/me/effective-permissions')) {
          return jsonResponse(200, {
            user_id: 'u1',
            tenant: 'acme',
            permissions: [{ permission: 'dashboard.view', area: 'dashboard', description: '', conditional: false, grants: [] }],
            unresolved_roles: [],
            project_assignments: [],
          })
        }
        return jsonResponse(200, {
          user: {
            id: 'u1',
            login: 'author',
            display_name: 'Alice',
            email: null,
            tenants: ['acme'],
            status: 'active',
            platform_admin: false,
            created_at: '2026-12-07T00:00:00Z',
            last_sign_in_at: null,
            last_activity_at: null,
          },
          session_id: 's1',
          expires_at: '2026-12-08T00:00:00Z',
          csrf_token: 'csrf',
          roles_by_tenant: { acme: ['scenario_author'] },
          active_tenant: 'acme',
        })
      }),
    )
    await auth.initialize()
    const { router, dispose } = createShellRouter({
      history: createMemoryHistory(),
      auth,
      features: allFeatures,
    })
    await router.push('/virtualization')
    await router.isReady()
    expect(router.currentRoute.value.path).toBe('/forbidden')
    dispose()
  })
})

describe('T79 URL query contract, tree hierarchy scoping, formatters & CSV export (c1, c2, c4)', () => {
  it('parses and serializes every T79/T80 URL query parameter deterministically', () => {
    const parsed = parseVirtualizationQuery({
      platform: 'vpl_east',
      node: 'cluster:vpl_east:dc-east:range-cluster-a',
      range: '7d',
      power: 'suspended',
      tenant: 'acme',
      include_inactive: '0',
      q: 'waf-01',
      managed: 'true',
    })
    expect(parsed).toEqual({
      platform: 'vpl_east',
      node: 'cluster:vpl_east:dc-east:range-cluster-a',
      range: '7d',
      power: 'suspended',
      tenant: 'acme',
      // Selecting `power=suspended` automatically turns on `includeInactive`
      includeInactive: true,
      q: 'waf-01',
      managed: 'managed',
    })

    const query = buildVirtualizationQuery(parsed)
    expect(query).toEqual({
      platform: 'vpl_east',
      node: 'cluster:vpl_east:dc-east:range-cluster-a',
      range: '7d',
      power: 'suspended',
      tenant: 'acme',
      include_inactive: '1',
      q: 'waf-01',
      managed: 'managed',
    })

    // Defaults produce an empty query object
    expect(buildVirtualizationQuery(parseVirtualizationQuery({}))).toEqual({})
    expect(parseVirtualizationQuery({ managed: 'false' }).managed).toBe('unmanaged')
    expect(parseVirtualizationQuery({ tenant: '../evil' }).tenant).toBe('')
  })

  it('resolves tree node scope across kind, platform, datacenter, cluster, standalone host, and on-demand VM leaf', () => {
    const { tree, vms } = makeSeededFixtures()
    expect(parseTreeNodeScope('kind:vcenter')).toEqual({ kind: 'vcenter' })
    expect(parseTreeNodeScope('platform:vpl_east')).toEqual({ platform_id: 'vpl_east' })
    expect(parseTreeNodeScope('datacenter:vpl_east:dc-east')).toEqual({
      platform_id: 'vpl_east',
      datacenter: 'dc-east',
    })
    expect(parseTreeNodeScope('host:vpl_east:dc-east:-:esx-standalone')).toEqual({
      platform_id: 'vpl_east',
      datacenter: 'dc-east',
      host: 'esx-standalone',
    })
    expect(parseTreeNodeScope('vm:vpl_east:dc-east:range-cluster-a:esx-01:acme-waf-01')).toEqual({
      platform_id: 'vpl_east',
      datacenter: 'dc-east',
      cluster: 'range-cluster-a',
      host: 'esx-01',
      vm_name: 'acme-waf-01',
    })

    const ancestors = findTreeAncestorIds(
      tree.nodes,
      'host:vpl_east:dc-east:range-cluster-a:esx-01.lab.internal',
    )
    expect(ancestors).toEqual([
      'kind:vcenter',
      'platform:vpl_east',
      'datacenter:vpl_east:dc-east',
      'cluster:vpl_east:dc-east:range-cluster-a',
    ])

    const resolved = resolveEffectiveScope(
      '',
      'cluster:vpl_east:dc-east:range-cluster-a',
      tree.nodes,
    )
    expect(resolved).toEqual({
      kind: 'vcenter',
      platform_id: 'vpl_east',
      datacenter: 'dc-east',
      cluster: 'range-cluster-a',
    })

    const hostMap = new Map<string, readonly VmView[]>([
      ['host:vpl_east:dc-east:range-cluster-a:esx-01.lab.internal', vms.items],
    ])
    const kitNodes = buildKitTreeNodes(tree.nodes, hostMap)
    const hostKitNode =
      kitNodes[0]?.children?.[0]?.children?.[0]?.children?.[0]?.children?.[0]
    expect(hostKitNode?.children).toHaveLength(2)
    expect(hostKitNode?.children?.[0]?.label).toContain('acme-waf-01')
    expect(hostKitNode?.children?.[1]?.label).toContain('Unmanaged')
  })

  it('computes capacity meters with reservation markers and formats durations/sizes accurately', () => {
    const item: CapacityPlatformItem = {
      platform_id: 'vpl_east',
      name: 'lab-east vCenter',
      kind: 'vcenter',
      simulated: true,
      status: 'ok',
      has_data: true,
      last_poll_at: '2026-12-07T12:00:00Z',
      last_good_poll_at: '2026-12-07T12:00:00Z',
      hosts_connected: 3,
      hosts_total: 3,
      physical_cores: 96,
      vms_running: 3,
      vms_total: 3,
      cpu_used_mhz: 64_500,
      cpu_capacity_mhz: 230_400,
      memory_used_mb: 256 * 1024,
      memory_capacity_mb: 768 * 1024,
      storage_used_bytes: 10 * 1024 ** 4,
      storage_capacity_bytes: 28 * 1024 ** 4,
      reserved_vcpu: 24,
      reserved_memory_mb: 64 * 1024,
      reserved_storage_gb: 2048,
    }
    const meters = buildPlatformCapacityMeters(item)
    expect(meters.cpu).toEqual({
      label: 'CPU',
      used: 64.5,
      capacity: 230.4,
      unit: 'GHz',
      marker: 57.6,
      markerLabel: 'Reserved',
    })
    expect(meters.memory).toEqual({
      label: 'Memory',
      used: 256,
      capacity: 768,
      unit: 'GB',
      marker: 64,
      markerLabel: 'Reserved',
    })
    expect(meters.storage).toEqual({
      label: 'Storage',
      used: 10,
      capacity: 28,
      unit: 'TB',
      marker: 2,
      markerLabel: 'Reserved',
    })

    expect(formatMemoryMb(8192)).toBe('8 GB')
    expect(formatStorageBytes(40 * 1024 ** 3)).toBe('40 GB')
    expect(formatDurationSeconds(5_270_400)).toBe('61d')
    expect(formatRunningTime(2700, 'powered_on')).toBe('45m')
    expect(formatRunningTime(2700, 'powered_off')).toBe('—')
  })

  it('exports filtered VMs to RFC-4180 CSV with formula-injection neutralization and tenant column isolation', () => {
    const { vms } = makeSeededFixtures()
    const dangerousVm: VmView = {
      ...vms.items[0],
      name: '=CMD|\' /C calc\'!A0',
      instance_title: 'Lab, "Alpha"',
    }

    const adminCsv = buildVmsCsv([dangerousVm, vms.items[1]], { isPlatformAdmin: true })
    expect(adminCsv).toContain('VM,Power State,Ownership,Instance ID,Instance Title,Tenant,Platform')
    expect(adminCsv).toContain('\'=CMD|\' /C calc\'!A0')
    expect(adminCsv).toContain('"Lab, ""Alpha"""')
    expect(adminCsv).toContain('unmanaged')

    // Tenant user CSV strictly omits Ownership and Tenant columns (invariant 16)
    const tenantCsv = buildVmsCsv([vms.items[0]], { isPlatformAdmin: false })
    expect(tenantCsv).not.toContain('Tenant')
    expect(tenantCsv).not.toContain('Ownership')
    expect(tenantCsv).toContain('acme-waf-01,powered_on,ins_000001,ACME Active Lab 01')
  })
})

describe('T79 SSE stream parser & reactive state composable (c2, c3, c4, c5)', () => {
  it('parses SSE poll frames, attaches X-Cyberrange-Tenant, and refreshes panels automatically on poll events', async () => {
    const parsed = parseSseChunkBuffer(
      'retry: 2000\n\nid: 7\nevent: poll\ndata: {"seq":7,"kind":"poll","platform_id":"vpl_east"}\n\n',
    )
    expect(parsed.frames).toEqual([
      {
        id: '7',
        event: 'poll',
        data: '{"seq":7,"kind":"poll","platform_id":"vpl_east"}',
      },
    ])

    const seenStreamHeaders: Array<Record<string, string>> = []
    const sseFactory = createVirtualizationEventSourceFactory({
      getActiveTenant: () => 'acme',
      fetchImpl: async (_url, init) => {
        seenStreamHeaders.push((init?.headers ?? {}) as Record<string, string>)
        return new Response(
          'retry: 2000\n\nid: 9\nevent: poll\ndata: {"seq":9,"at":"2026-12-07T12:05:00Z","kind":"poll","platform_id":"vpl_east","platform_kind":"vcenter","simulated":true}\n\n',
          { status: 200, headers: { 'content-type': 'text/event-stream' } },
        )
      },
    })
    const eventsReceived: string[] = []
    const es = sseFactory('/api/v1/virtualization/stream?after=5')
    es.addEventListener('poll', (ev) => eventsReceived.push(ev.lastEventId))
    await new Promise((r) => setTimeout(r, 20))
    es.close()
    expect(seenStreamHeaders[0]?.[TENANT_HEADER]).toBe('acme')
    expect(eventsReceived).toEqual(['9'])
  })

  it('scopes API calls on tree selection, handles live SSE poll frames, and enforces tenant-only calls for tenant users', async () => {
    const fixtures = makeSeededFixtures()
    const requestedPaths: string[] = []
    let pollCounter = 0
    const sseListeners: { poll?: (ev: MessageEvent) => void } = {}

    const mockEventSourceFactory = (): EventSourceLike => ({
      readyState: 1,
      onopen: null,
      onmessage: null,
      onerror: null,
      addEventListener(type, fn) {
        if (type === 'poll') sseListeners.poll = fn
      },
      removeEventListener() {
        delete sseListeners.poll
      },
      close() {
        delete sseListeners.poll
      },
    })

    const adminClient = mockClient(async (input, init) => {
      const url = String(input)
      requestedPaths.push(`${init?.method ?? 'GET'} ${url}`)
      if (url.includes('/virtualization/platforms/vpl_east/poll')) {
        pollCounter += 1
        return jsonResponse(200, {
          platform: fixtures.platforms.items[0],
          succeeded: true,
          polled_at: '2026-12-07T12:10:00Z',
          duration_ms: 35,
          error_code: null,
          partial: false,
          cluster_count: 2,
          host_count: 3,
          datastore_count: 2,
          vm_count: 3,
          running_vm_count: 3,
        })
      }
      if (url.includes('/virtualization/summary')) return jsonResponse(200, fixtures.summary)
      if (url.includes('/virtualization/tree')) return jsonResponse(200, fixtures.tree)
      if (url.includes('/virtualization/platforms')) return jsonResponse(200, fixtures.platforms)
      if (url.includes('/virtualization/utilization')) return jsonResponse(200, fixtures.utilization)
      if (url.includes('/virtualization/issues')) return jsonResponse(200, fixtures.issues)
      if (url.includes('/virtualization/events')) return jsonResponse(200, fixtures.events)
      if (url.includes('/virtualization/hosts')) return jsonResponse(200, fixtures.hosts)
      if (url.includes('/virtualization/vms')) return jsonResponse(200, fixtures.vms)
      return jsonResponse(404, { detail: 'not found' })
    })

    const adminAuth = createAuthStore(
      mockClient(async (url) => {
        if (String(url).includes('/effective-permissions')) {
          return jsonResponse(200, {
            user_id: 'usr_admin',
            tenant: 'acme',
            permissions: [
              { permission: 'virtualization.view', area: 'virtualization', description: '', conditional: false, grants: [] },
              { permission: 'virtualization.manage', area: 'virtualization', description: '', conditional: false, grants: [] },
              { permission: 'settings.view', area: 'settings', description: '', conditional: false, grants: [] },
            ],
            unresolved_roles: [],
            project_assignments: [],
          })
        }
        return jsonResponse(200, {
          user: {
            id: 'usr_admin',
            login: 'admin',
            display_name: 'Platform Admin',
            email: null,
            tenants: ['acme'],
            status: 'active',
            platform_admin: true,
            created_at: '2026-12-07T00:00:00Z',
            last_sign_in_at: null,
            last_activity_at: null,
          },
          session_id: 's_admin',
          expires_at: '2026-12-08T00:00:00Z',
          csrf_token: 'csrf',
          roles_by_tenant: { acme: ['platform_admin'] },
          active_tenant: 'acme',
        })
      }),
    )
    await adminAuth.initialize()

    let capturedCsv = ''
    const state = useVirtualizationState({
      client: adminClient,
      auth: adminAuth,
      autoStart: false,
      createEventSource: mockEventSourceFactory,
      onCsvGenerated: (_name, csv) => {
        capturedCsv = csv
      },
    })

    await state.loadAll()
    expect(state.summary.value?.overall?.host_count).toBe(3)
    expect(state.capacityPlatforms.value).toHaveLength(1)

    // Selecting a cluster node scopes summary, utilization, issues, events, and VMs
    requestedPaths.length = 0
    await state.selectTreeNode('cluster:vpl_east:dc-east:range-cluster-a')
    expect(
      requestedPaths.some(
        (p) =>
          p.includes('/virtualization/summary') &&
          p.includes('cluster=range-cluster-a') &&
          p.includes('datacenter=dc-east'),
      ),
    ).toBe(true)
    expect(
      requestedPaths.some(
        (p) => p.includes('/virtualization/vms') && p.includes('cluster=range-cluster-a'),
      ),
    ).toBe(true)

    // Live SSE poll event triggers silent refresh without reload
    requestedPaths.length = 0
    sseListeners.poll?.({
      lastEventId: '6',
      data: JSON.stringify({
        seq: 6,
        at: '2026-12-07T12:06:00Z',
        kind: 'poll',
        platform_id: 'vpl_east',
        platform_kind: 'vcenter',
        simulated: true,
      }),
    } as MessageEvent)
    await new Promise((r) => setTimeout(r, 20))
    expect(requestedPaths.some((p) => p.includes('/virtualization/summary'))).toBe(true)

    // Poll now & CSV export
    await state.pollNow()
    expect(pollCounter).toBe(1)
    const csv = await state.exportFilteredVmsCsv()
    expect(csv).toBe(capturedCsv)
    expect(csv).toContain('acme-waf-01')
    state.stop()

    // Non-platform-admin tenant user: NEVER calls admin-only endpoints (`/tree`, `/platforms`, `/utilization`, `/issues`, `/events`)
    const tenantRequested: string[] = []
    const tenantClient = mockClient(async (input) => {
      const url = String(input)
      tenantRequested.push(url)
      if (url.includes('/virtualization/summary')) {
        return jsonResponse(200, {
          scope: 'tenant',
          tenant: 'acme',
          monitoring_enabled: true,
          has_platforms: true,
          has_data: true,
          simulated: true,
          status: 'ok',
          last_seq: 5,
          overall: null,
          by_platform_type: [],
          by_platform: [],
          provisioned_vms: fixtures.summary.provisioned_vms,
        } satisfies VirtualizationSummaryView)
      }
      if (url.includes('/virtualization/vms')) {
        return jsonResponse(200, {
          ...fixtures.vms,
          items: [fixtures.vms.items[0]],
          count: 1,
          total: 1,
        })
      }
      return jsonResponse(403, { detail: 'forbidden' })
    })

    const tenantAuth = createAuthStore(
      mockClient(async (url) => {
        if (String(url).includes('/effective-permissions')) {
          return jsonResponse(200, {
            user_id: 'usr_op',
            tenant: 'acme',
            permissions: [
              { permission: 'virtualization.view', area: 'virtualization', description: '', conditional: false, grants: [] },
            ],
            unresolved_roles: [],
            project_assignments: [],
          })
        }
        return jsonResponse(200, {
          user: {
            id: 'usr_op',
            login: 'operator',
            display_name: 'Owen Operator',
            email: null,
            tenants: ['acme'],
            status: 'active',
            platform_admin: false,
            created_at: '2026-12-07T00:00:00Z',
            last_sign_in_at: null,
            last_activity_at: null,
          },
          session_id: 's_op',
          expires_at: '2026-12-08T00:00:00Z',
          csrf_token: 'csrf',
          roles_by_tenant: { acme: ['range_operator'] },
          active_tenant: 'acme',
        })
      }),
    )
    await tenantAuth.initialize()

    const tenantState = useVirtualizationState({
      client: tenantClient,
      auth: tenantAuth,
      initialQuery: { tenant: 'globex', platform: 'vpl_east', managed: 'unmanaged' },
      autoStart: false,
      createEventSource: mockEventSourceFactory,
    })
    await tenantState.loadAll()
    expect(tenantRequested.every((u) => u.includes('/summary') || u.includes('/vms'))).toBe(true)
    expect(tenantRequested.some((u) => u.includes('globex'))).toBe(false)
    expect(tenantState.urlQueryState.value.tenant).toBe('')
    expect(tenantState.urlQueryState.value.platform).toBe('')
    tenantState.stop()
  })
})

describe('T79 SSR rendering: panels, explicit states, tenant restriction, 500-host/10k-VM scale & read-only D21 invariants (c1, c3, c5, c6, c7)', () => {
  it('renders every A4.4 panel for platform admin with Simulated badges, chart table alternatives, instance links, unmanaged markers, and zero write actions', async () => {
    const fixtures = makeSeededFixtures()
    const client = mockClient(async (input) => {
      const url = String(input)
      if (url.includes('/virtualization/summary')) return jsonResponse(200, fixtures.summary)
      if (url.includes('/virtualization/tree')) return jsonResponse(200, fixtures.tree)
      if (url.includes('/virtualization/platforms')) return jsonResponse(200, fixtures.platforms)
      if (url.includes('/virtualization/utilization')) return jsonResponse(200, fixtures.utilization)
      if (url.includes('/virtualization/issues')) return jsonResponse(200, fixtures.issues)
      if (url.includes('/virtualization/events')) return jsonResponse(200, fixtures.events)
      if (url.includes('/virtualization/vms')) return jsonResponse(200, fixtures.vms)
      return jsonResponse(200, fixtures.hosts)
    })
    const auth = createAuthStore(
      mockClient(async (url) => {
        if (String(url).includes('/effective-permissions')) {
          return jsonResponse(200, {
            user_id: 'usr_admin',
            tenant: 'acme',
            permissions: [
              { permission: 'virtualization.view', area: 'virtualization', description: '', conditional: false, grants: [] },
              { permission: 'virtualization.manage', area: 'virtualization', description: '', conditional: false, grants: [] },
              { permission: 'settings.view', area: 'settings', description: '', conditional: false, grants: [] },
            ],
            unresolved_roles: [],
            project_assignments: [],
          })
        }
        return jsonResponse(200, {
          user: {
            id: 'usr_admin',
            login: 'admin',
            display_name: 'Admin',
            email: null,
            tenants: ['acme'],
            status: 'active',
            platform_admin: true,
            created_at: '2026-12-07T00:00:00Z',
            last_sign_in_at: null,
            last_activity_at: null,
          },
          session_id: 's1',
          expires_at: '2026-12-08T00:00:00Z',
          csrf_token: 'csrf',
          roles_by_tenant: { acme: ['platform_admin'] },
          active_tenant: 'acme',
        })
      }),
    )
    await auth.initialize()

    const state = useVirtualizationState({
      client,
      auth,
      autoStart: false,
      createEventSource: () => ({
        readyState: 1,
        onopen: null,
        onmessage: null,
        onerror: null,
        addEventListener() {},
        removeEventListener() {},
        close() {},
      }),
    })
    await state.loadAll()
    state.toggleIssueRule('host_in_maintenance')

    const html = await renderWithRouter(VirtualizationView, { stateOverride: state })

    // Every panel renders with its Simulated badge (c3)
    expect(html).toContain('data-testid="virt-tree-simulated-badge"')
    expect(html).toContain('data-testid="virt-summary-simulated-badge"')
    expect(html).toContain('data-testid="virt-capacity-simulated-badge"')
    expect(html).toContain('data-testid="virt-utilization-simulated-badge"')
    expect(html).toContain('data-testid="virt-events-simulated-badge"')
    expect(html).toContain('data-testid="virt-issues-simulated-badge"')
    expect(html).toContain('data-testid="virt-vms-simulated-badge"')

    // Every chart has its table alternative (`chart-table`) and latest-value legend (c7)
    expect((html.match(/data-testid="chart-table"/g) ?? []).length).toBeGreaterThanOrEqual(2)
    expect(html).toContain('42 %')
    expect(html).toContain('54 %')

    // VM table links provisioned VM to `/instances/ins_000001` and marks unmanaged VM (c4)
    expect(html).toContain('/instances/ins_000001')
    expect(html).toContain('data-testid="vm-unmanaged-badge-vcenter-appliance"')

    // Issue expansion lists affected subject (c1)
    expect(html).toContain('data-testid="issue-rule-items-host_in_maintenance"')
    expect(html).toContain('Host esx-03.lab.internal is in maintenance mode.')

    // Read-only invariant: zero power/migrate/snapshot/acknowledge mutation buttons
    expect(html.toLowerCase()).not.toContain('power off vm')
    expect(html.toLowerCase()).not.toContain('migrate vm')
    expect(html.toLowerCase()).not.toContain('take snapshot')
    expect(html.toLowerCase()).not.toContain('acknowledge alarm')
    state.stop()
  })

  it('renders ONLY the Provisioned VMs panel for a tenant user and hides all platform/host/unmanaged elements (c5)', async () => {
    const fixtures = makeSeededFixtures()
    const client = mockClient(async (input) => {
      const url = String(input)
      if (url.includes('/virtualization/summary')) {
        return jsonResponse(200, {
          scope: 'tenant',
          tenant: 'acme',
          monitoring_enabled: true,
          has_platforms: true,
          has_data: true,
          simulated: true,
          status: 'ok',
          last_seq: 5,
          overall: null,
          by_platform_type: [],
          by_platform: [],
          provisioned_vms: fixtures.summary.provisioned_vms,
        } satisfies VirtualizationSummaryView)
      }
      return jsonResponse(200, {
        ...fixtures.vms,
        items: [fixtures.vms.items[0]],
        count: 1,
        total: 1,
      })
    })
    const auth = createAuthStore(
      mockClient(async (url) => {
        if (String(url).includes('/effective-permissions')) {
          return jsonResponse(200, {
            user_id: 'usr_op',
            tenant: 'acme',
            permissions: [{ permission: 'virtualization.view', area: 'virtualization', description: '', conditional: false, grants: [] }],
            unresolved_roles: [],
            project_assignments: [],
          })
        }
        return jsonResponse(200, {
          user: {
            id: 'usr_op',
            login: 'operator',
            display_name: 'Owen',
            email: null,
            tenants: ['acme'],
            status: 'active',
            platform_admin: false,
            created_at: '2026-12-07T00:00:00Z',
            last_sign_in_at: null,
            last_activity_at: null,
          },
          session_id: 's2',
          expires_at: '2026-12-08T00:00:00Z',
          csrf_token: 'csrf',
          roles_by_tenant: { acme: ['range_operator'] },
          active_tenant: 'acme',
        })
      }),
    )
    await auth.initialize()

    const state = useVirtualizationState({
      client,
      auth,
      autoStart: false,
      createEventSource: () => ({
        readyState: 1,
        onopen: null,
        onmessage: null,
        onerror: null,
        addEventListener() {},
        removeEventListener() {},
        close() {},
      }),
    })
    await state.loadAll()

    const html = await renderWithRouter(VirtualizationView, { stateOverride: state })
    expect(html).toContain('data-testid="virt-vms-panel"')
    expect(html).toContain('acme-waf-01')
    expect(html).not.toContain('data-testid="virt-assets-tree-panel"')
    expect(html).not.toContain('data-testid="virt-asset-summary-panel"')
    expect(html).not.toContain('data-testid="virt-capacity-panel"')
    expect(html).not.toContain('data-testid="virt-utilization-panel"')
    expect(html).not.toContain('data-testid="virt-events-panel"')
    expect(html).not.toContain('data-testid="virt-issues-panel"')
    expect(html).not.toContain('data-testid="vms-managed-filter"')
    expect(html).not.toContain('data-testid="virt-poll-now-btn"')
    state.stop()
  })

  it('renders explicit states (no_platforms, monitoring_off, no_data, stale/unreachable with last good poll) and stays paginated at 500 hosts & 10,000 VMs (c3, c6)', async () => {
    // 500 hosts passed into VirtualizationCapacityWidget -> paginates to 10 DOM rows!
    const fiveHundredHosts: CapacityHostRow[] = Array.from({ length: 500 }, (_, i) => ({
      name: `esx-${String(i + 1).padStart(3, '0')}.lab.internal`,
      cluster: 'mega-cluster',
      state: 'connected',
      connection_state: 'connected',
      power_state: 'powered_on',
      maintenance_mode: false,
      physical_cores: 32,
      cpu_usage_percent: 45,
      memory_usage_percent: 60,
      running_vms: 20,
      total_vms: 20,
      uptime_seconds: 86_400 * 30,
    }))

    const degradedPlatform: CapacityPlatformItem = {
      platform_id: 'vpl_stale',
      name: 'lab-west vCenter',
      kind: 'vcenter',
      simulated: false,
      status: 'stale',
      has_data: true,
      last_poll_at: '2026-12-07T12:00:00Z',
      last_good_poll_at: '2026-12-07T11:30:00Z',
      last_error_code: 'poll_timeout',
      hosts_connected: 500,
      hosts_total: 500,
      physical_cores: 16_000,
      vms_running: 10_000,
      vms_total: 10_000,
      cpu_used_mhz: 18_000_000,
      cpu_capacity_mhz: 38_400_000,
      memory_used_mb: 60_000_000,
      memory_capacity_mb: 128_000_000,
      storage_used_bytes: 400 * 1024 ** 4,
      storage_capacity_bytes: 900 * 1024 ** 4,
      reserved_vcpu: 4000,
      reserved_memory_mb: 16_000_000,
      reserved_storage_gb: 100_000,
      hosts: fiveHundredHosts,
    }

    const t0 = performance.now()
    const capHtml = await renderWithRouter(VirtualizationCapacityWidget, {
      platforms: [degradedPlatform],
      expandedPlatformIds: ['vpl_stale'],
    })
    const elapsedMs = performance.now() - t0
    expect(elapsedMs).toBeLessThan(1500)
    expect(capHtml).toContain('Last good poll: 2026-12-07 11:30:00 UTC')
    expect(capHtml).toContain('poll_timeout')
    expect(capHtml).toContain('Showing 1–10 of 500 hosts')
    expect((capHtml.match(/data-testid="capacity-host-row-/g) ?? []).length).toBe(10)

    // 10,000 VMs paginated page (25 items on page 1 of 10,000)
    const fixtures = makeSeededFixtures()
    const pageOf25Vms: VmView[] = Array.from({ length: 25 }, (_, i) => ({
      ...fixtures.vms.items[0],
      moid: `vm-${i + 1}`,
      name: `scale-vm-${String(i + 1).padStart(5, '0')}`,
    }))
    const vmHtml = await renderWithRouter(ProvisionedVmsWidget, {
      rollup: {
        vm_count: 10_000,
        running_vm_count: 10_000,
        powered_off_vm_count: 0,
        suspended_vm_count: 0,
        running_vcpu: 40_000,
        running_memory_mb: 81_920_000,
        running_storage_used_bytes: 180_000 * 1024 ** 3,
        running_storage_provisioned_bytes: 400_000 * 1024 ** 3,
      },
      items: pageOf25Vms,
      total: 10_000,
      limit: 25,
      offset: 0,
      isPlatformAdmin: true,
    })
    expect(vmHtml).toContain('Showing 1–25 of 10,000 VMs')
    expect((vmHtml.match(/data-testid="vm-row-/g) ?? []).length).toBe(25)

    // Chart conversion helper handles empty & populated series cleanly
    expect(toChartSeries(fixtures.utilization.cpu_series)[0]?.points).toHaveLength(2)
    const emptyTree: AssetTreeNodeView[] = []
    expect(buildKitTreeNodes(emptyTree, new Map())).toEqual([])

    // Explicit `no_platforms`, `monitoring_off`, and `no_data` state banners on VirtualizationView
    for (const [status, hasPlatforms, hasData, monitoringEnabled, expectedTestId] of [
      ['no_platforms', false, false, false, 'virt-state-no-platforms'],
      ['monitoring_off', true, false, false, 'virt-state-monitoring-off'],
      ['no_data', true, false, true, 'virt-state-no-data'],
    ] as const) {
      const stateAuth = createAuthStore(
        mockClient(async (url) => {
          if (String(url).includes('/effective-permissions')) {
            return jsonResponse(200, {
              user_id: 'usr_admin',
              tenant: 'acme',
              permissions: [
                { permission: 'virtualization.view', area: 'virtualization', description: '', conditional: false, grants: [] },
                { permission: 'virtualization.manage', area: 'virtualization', description: '', conditional: false, grants: [] },
                { permission: 'settings.view', area: 'settings', description: '', conditional: false, grants: [] },
              ],
              unresolved_roles: [],
              project_assignments: [],
            })
          }
          return jsonResponse(200, {
            user: {
              id: 'usr_admin',
              login: 'admin',
              display_name: 'Admin',
              email: null,
              tenants: ['acme'],
              status: 'active',
              platform_admin: true,
              created_at: '2026-12-07T00:00:00Z',
              last_sign_in_at: null,
              last_activity_at: null,
            },
            session_id: 's_st',
            expires_at: '2026-12-08T00:00:00Z',
            csrf_token: 'csrf',
            roles_by_tenant: { acme: ['platform_admin'] },
            active_tenant: 'acme',
          })
        }),
      )
      await stateAuth.initialize()
      const stateClient = mockClient(async (input) => {
        const url = String(input)
        if (url.includes('/virtualization/summary')) {
          return jsonResponse(200, {
            ...fixtures.summary,
            monitoring_enabled: monitoringEnabled,
            has_platforms: hasPlatforms,
            has_data: hasData,
            status,
          })
        }
        if (url.includes('/virtualization/tree')) {
          return jsonResponse(200, {
            monitoring_enabled: monitoringEnabled,
            has_platforms: hasPlatforms,
            nodes: hasPlatforms ? fixtures.tree.nodes : [],
          })
        }
        if (url.includes('/virtualization/platforms')) {
          return jsonResponse(200, {
            ...fixtures.platforms,
            items: hasPlatforms ? fixtures.platforms.items : [],
            count: hasPlatforms ? 1 : 0,
            total: hasPlatforms ? 1 : 0,
          })
        }
        if (url.includes('/virtualization/utilization')) return jsonResponse(200, fixtures.utilization)
        if (url.includes('/virtualization/issues')) return jsonResponse(200, fixtures.issues)
        if (url.includes('/virtualization/events')) return jsonResponse(200, fixtures.events)
        return jsonResponse(200, { ...fixtures.vms, items: [], count: 0, total: 0 })
      })
      const st = useVirtualizationState({
        client: stateClient,
        auth: stateAuth,
        autoStart: false,
        createEventSource: () => ({
          readyState: 1,
          onopen: null,
          onmessage: null,
          onerror: null,
          addEventListener() {},
          removeEventListener() {},
          close() {},
        }),
      })
      await st.loadAll()
      const stateHtml = await renderWithRouter(VirtualizationView, { stateOverride: st })
      expect(stateHtml).toContain(`data-testid="${expectedTestId}"`)
      if (status === 'monitoring_off') {
        expect(stateHtml).toContain('/settings/monitoring-polling')
      }
      st.stop()
    }
  })
})
