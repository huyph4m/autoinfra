import type { LocationQuery, LocationQueryRaw } from 'vue-router'
import type { ChartSeries, TreeNodeData } from '../../shell'
import type {
  AssetTreeNodeView,
  CapacityHostRow,
  CapacityPlatformItem,
  HostView,
  ManagedFilter,
  PlatformAssetSummaryView,
  PlatformKind,
  PlatformView,
  UtilizationRange,
  UtilizationSeriesView,
  VirtualizationScopeFilter,
  VirtualizationUrlQueryState,
  VmPowerState,
  VmView,
} from './types'

const VALID_RANGES = new Set<UtilizationRange>(['1h', '24h', '7d', '30d'])
const VALID_POWER_STATES = new Set<VmPowerState>([
  'powered_on',
  'powered_off',
  'suspended',
  'unknown',
])
const VALID_KINDS = new Set<PlatformKind>(['vcenter', 'simulated'])

function firstQueryString(val: unknown): string {
  if (Array.isArray(val)) {
    return typeof val[0] === 'string' ? val[0].trim() : ''
  }
  return typeof val === 'string' ? val.trim() : ''
}

export function normalizeTenantQuery(raw: unknown): string {
  const trimmed = firstQueryString(raw)
  if (!trimmed || trimmed.length > 63 || !/^[a-z0-9][a-z0-9_-]*$/i.test(trimmed)) {
    return ''
  }
  return trimmed
}

export function parseManagedQuery(raw: unknown): ManagedFilter {
  const v = firstQueryString(raw).toLowerCase()
  if (v === 'managed' || v === 'true' || v === '1') return 'managed'
  if (v === 'unmanaged' || v === 'false' || v === '0') return 'unmanaged'
  return 'all'
}

export function parseIncludeInactiveQuery(raw: unknown): boolean {
  const v = firstQueryString(raw).toLowerCase()
  return v === '1' || v === 'true' || v === 'yes'
}

/**
 * Parse `/virtualization` URL query parameters into normalized state.
 * Compatible with T80 Operations Dashboard links:
 * `?platform=&node=&range=&power=&tenant=&include_inactive=&q=&managed=`
 */
export function parseVirtualizationQuery(
  query: LocationQuery | Record<string, unknown>,
): VirtualizationUrlQueryState {
  const platformRaw = firstQueryString(query.platform)
  const platform = platformRaw.length <= 80 ? platformRaw : ''

  const nodeRaw = firstQueryString(query.node)
  const node = nodeRaw.length <= 600 ? nodeRaw : ''

  const rangeRaw = firstQueryString(query.range) as UtilizationRange
  const range: UtilizationRange = VALID_RANGES.has(rangeRaw) ? rangeRaw : '24h'

  const powerRaw = firstQueryString(query.power) as VmPowerState
  const power: VmPowerState | '' = VALID_POWER_STATES.has(powerRaw) ? powerRaw : ''

  const tenant = normalizeTenantQuery(query.tenant)

  let includeInactive = parseIncludeInactiveQuery(query.include_inactive)
  if (power === 'powered_off' || power === 'suspended' || power === 'unknown') {
    includeInactive = true
  }

  const qRaw = firstQueryString(query.q)
  const q = qRaw.slice(0, 100)

  const managed = parseManagedQuery(query.managed)

  return {
    platform,
    node,
    range,
    power,
    tenant,
    includeInactive,
    q,
    managed,
  }
}

/**
 * Serialize state back into minimal clean URL query parameters (omitting defaults).
 */
export function buildVirtualizationQuery(state: VirtualizationUrlQueryState): LocationQueryRaw {
  const out: LocationQueryRaw = {}
  if (state.platform) out.platform = state.platform
  if (state.node) out.node = state.node
  if (state.range && state.range !== '24h') out.range = state.range
  if (state.power) out.power = state.power
  if (state.tenant) out.tenant = state.tenant
  if (state.includeInactive) out.include_inactive = '1'
  if (state.q) out.q = state.q
  if (state.managed !== 'all') out.managed = state.managed
  return out
}

export function queriesEqual(
  a: VirtualizationUrlQueryState,
  b: VirtualizationUrlQueryState,
): boolean {
  return (
    a.platform === b.platform &&
    a.node === b.node &&
    a.range === b.range &&
    a.power === b.power &&
    a.tenant === b.tenant &&
    a.includeInactive === b.includeInactive &&
    a.q === b.q &&
    a.managed === b.managed
  )
}

/**
 * Deterministically parse a tree node ID before or without a loaded tree response.
 * Node ID grammar from `VirtualizationService.asset_tree`:
 * - `kind:<kind>`
 * - `platform:<platform_id>`
 * - `datacenter:<platform_id>:<dc>`
 * - `cluster:<platform_id>:<dc>:<cluster>`
 * - `host:<platform_id>:<dc>:<cluster_or_->:<host>`
 * - `vm:<platform_id>:<dc>:<cluster_or_->:<host>:<vm_name>` (client-side on-demand host VM leaf)
 */
export function parseTreeNodeScope(nodeId: string): VirtualizationScopeFilter {
  if (!nodeId) return {}
  const parts = nodeId.split(':')
  const prefix = parts[0]
  if (prefix === 'kind' && parts[1] && VALID_KINDS.has(parts[1] as PlatformKind)) {
    return { kind: parts[1] as PlatformKind }
  }
  if (prefix === 'platform' && parts[1]) {
    return { platform_id: parts[1] }
  }
  if (prefix === 'datacenter' && parts[1] && parts.length >= 3) {
    return {
      platform_id: parts[1],
      datacenter: parts.slice(2).join(':'),
    }
  }
  if (prefix === 'cluster' && parts[1] && parts[2] && parts.length >= 4) {
    return {
      platform_id: parts[1],
      datacenter: parts[2],
      cluster: parts.slice(3).join(':'),
    }
  }
  if (prefix === 'host' && parts[1] && parts[2] && parts[3] && parts.length >= 5) {
    const rawCluster = parts[3]
    return {
      platform_id: parts[1],
      datacenter: parts[2],
      ...(rawCluster !== '-' ? { cluster: rawCluster } : {}),
      host: parts.slice(4).join(':'),
    }
  }
  if (prefix === 'vm' && parts[1] && parts[2] && parts[3] && parts[4] && parts.length >= 6) {
    const rawCluster = parts[3]
    return {
      platform_id: parts[1],
      datacenter: parts[2],
      ...(rawCluster !== '-' ? { cluster: rawCluster } : {}),
      host: parts[4],
      vm_name: parts.slice(5).join(':'),
    }
  }
  return {}
}

export function findTreeNodeById(
  nodes: readonly AssetTreeNodeView[],
  targetId: string,
): AssetTreeNodeView | null {
  for (const node of nodes) {
    if (node.id === targetId) return node
    if (node.children.length > 0) {
      const found = findTreeNodeById(node.children, targetId)
      if (found) return found
    }
  }
  return null
}

/**
 * Find all ancestor node IDs leading to `targetId` so `TreeView` auto-expands to a deep-linked node.
 */
export function findTreeAncestorIds(
  nodes: readonly AssetTreeNodeView[],
  targetId: string,
  trail: readonly string[] = [],
): string[] {
  for (const node of nodes) {
    if (node.id === targetId) {
      return [...trail]
    }
    if (node.children.length > 0) {
      const found = findTreeAncestorIds(node.children, targetId, [...trail, node.id])
      if (found.length > 0 || node.children.some((c) => c.id === targetId)) {
        return found.length > 0 ? found : [...trail, node.id]
      }
    }
  }
  return []
}

/**
 * Default expanded IDs for the Assets tree (platform_type, platform, datacenter, cluster)
 * while keeping total expanded nodes bounded when 500+ hosts exist.
 */
export function defaultExpandedTreeIds(nodes: readonly AssetTreeNodeView[]): string[] {
  const ids: string[] = []
  const walk = (list: readonly AssetTreeNodeView[], depth: number) => {
    for (const node of list) {
      if (node.children.length > 0 && depth <= 3 && ids.length < 40) {
        ids.push(node.id)
        walk(node.children, depth + 1)
      }
    }
  }
  walk(nodes, 1)
  return ids
}

/**
 * Resolve effective API filter parameters from top-level `platform` filter + selected `node`.
 */
export function resolveEffectiveScope(
  selectedPlatformId: string,
  selectedNodeId: string,
  treeNodes: readonly AssetTreeNodeView[],
): VirtualizationScopeFilter {
  const scope: VirtualizationScopeFilter = {}
  if (selectedPlatformId) {
    scope.platform_id = selectedPlatformId
  }
  if (!selectedNodeId) {
    return scope
  }

  const matched = findTreeNodeById(treeNodes, selectedNodeId)
  if (matched && matched.node_type !== 'vm') {
    if (matched.kind) scope.kind = matched.kind
    if (matched.platform_id) scope.platform_id = matched.platform_id
    if (matched.datacenter) scope.datacenter = matched.datacenter
    if (matched.cluster) scope.cluster = matched.cluster
    if (matched.host) scope.host = matched.host
    return scope
  }

  const parsed = parseTreeNodeScope(selectedNodeId)
  return {
    ...scope,
    ...parsed,
  }
}

export function describeActiveScope(
  scope: VirtualizationScopeFilter,
  platformsById: ReadonlyMap<string, { name: string }>,
): string {
  const parts: string[] = []
  if (scope.kind && !scope.platform_id) {
    parts.push(scope.kind === 'vcenter' ? 'vCenter platforms' : 'Simulated platforms')
  }
  if (scope.platform_id) {
    parts.push(platformsById.get(scope.platform_id)?.name ?? scope.platform_id)
  }
  if (scope.datacenter) parts.push(scope.datacenter)
  if (scope.cluster) parts.push(scope.cluster)
  if (scope.host) parts.push(scope.host)
  if (scope.vm_name) parts.push(scope.vm_name)
  return parts.length > 0 ? parts.join(' / ') : 'All platforms'
}

export function vmStatusDot(powerState: VmPowerState): AssetTreeNodeView['status'] {
  if (powerState === 'powered_on') return 'ok'
  if (powerState === 'suspended') return 'warning'
  if (powerState === 'unknown') return 'danger'
  return 'neutral'
}

/**
 * Convert `AssetTreeNodeView[]` into T69 `TreeNodeData[]`, attaching any on-demand loaded host VMs
 * and marking simulated platforms explicitly.
 */
export function buildKitTreeNodes(
  nodes: readonly AssetTreeNodeView[],
  hostVmsByNodeId: ReadonlyMap<string, readonly VmView[]>,
): TreeNodeData[] {
  const mapNode = (node: AssetTreeNodeView): TreeNodeData => {
    const loadedVms = node.node_type === 'host' ? hostVmsByNodeId.get(node.id) : undefined
    let children: TreeNodeData[] | undefined

    if (node.children.length > 0) {
      children = node.children.map(mapNode)
    } else if (loadedVms && loadedVms.length > 0) {
      const clusterToken = node.cluster || '-'
      children = loadedVms.map((vm) => ({
        id: `vm:${node.platform_id ?? ''}:${node.datacenter ?? ''}:${clusterToken}:${node.host ?? ''}:${vm.name}`,
        label: `${vm.name} (${formatPowerStateLabel(vm.power_state)}${vm.managed ? '' : ' · Unmanaged'})`,
        status: vmStatusDot(vm.power_state),
        statusLabel: vm.power_state,
      }))
    }

    const simTag =
      node.node_type === 'platform' &&
      node.simulated &&
      !node.label.toLowerCase().includes('simulated')
        ? ' [Simulated]'
        : ''

    const countSuffix =
      node.node_type === 'host'
        ? ` (${node.running_vm_count}/${node.vm_count} VMs)`
        : node.node_type === 'cluster' ||
            node.node_type === 'datacenter' ||
            node.node_type === 'platform'
          ? ` (${node.host_count}h · ${node.running_vm_count}/${node.vm_count} VMs)`
          : ''

    return {
      id: node.id,
      label: `${node.label}${simTag}${countSuffix}`,
      status: node.status,
      statusLabel: node.status_label,
      ...(children && children.length > 0 ? { children } : {}),
    }
  }

  return nodes.map(mapNode)
}

// ----------------------------------------------------------------------------- formatters

export function formatCount(n: number | null | undefined): string {
  if (n === null || n === undefined || !Number.isFinite(n)) return '—'
  return Math.round(n).toLocaleString('en-US')
}

export function formatPercent(n: number | null | undefined): string {
  if (n === null || n === undefined || !Number.isFinite(n)) return '—'
  return `${Math.round(n * 10) / 10}%`
}

export function formatMemoryMb(mb: number | null | undefined): string {
  if (mb === null || mb === undefined || !Number.isFinite(mb)) return '—'
  if (mb < 1024) return `${Math.round(mb)} MB`
  const gb = mb / 1024
  if (gb >= 1024) {
    return `${+(gb / 1024).toFixed(2)} TB`
  }
  return `${+gb.toFixed(1)} GB`
}

export function formatStorageBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes)) return '—'
  if (bytes < 1024) return `${Math.round(bytes)} B`
  if (bytes < 1024 ** 2) return `${+(bytes / 1024).toFixed(1)} KB`
  if (bytes < 1024 ** 3) return `${+(bytes / 1024 ** 2).toFixed(1)} MB`
  if (bytes < 1024 ** 4) return `${+(bytes / 1024 ** 3).toFixed(1)} GB`
  return `${+(bytes / 1024 ** 4).toFixed(2)} TB`
}

export function formatUtcTimestamp(iso: string | null | undefined): string {
  if (!iso) return 'Never'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return String(iso)
  return d.toISOString().replace('T', ' ').slice(0, 19) + ' UTC'
}

export function formatDurationSeconds(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds) || seconds < 0) {
    return '—'
  }
  const total = Math.floor(seconds)
  const days = Math.floor(total / 86_400)
  const hours = Math.floor((total % 86_400) / 3600)
  const minutes = Math.floor((total % 3600) / 60)

  if (days > 0) {
    return hours > 0 ? `${days}d ${hours}h` : `${days}d`
  }
  if (hours > 0) {
    return `${hours}h ${minutes}m`
  }
  if (minutes > 0) {
    return `${minutes}m`
  }
  return `${total}s`
}

export function formatRunningTime(
  runningSeconds: number | null | undefined,
  powerState: string,
): string {
  if (powerState !== 'powered_on') return '—'
  return formatDurationSeconds(runningSeconds)
}

export function formatPowerStateLabel(state: string): string {
  switch (state) {
    case 'powered_on':
      return 'Running'
    case 'powered_off':
      return 'Powered off'
    case 'suspended':
      return 'Suspended'
    default:
      return 'Unknown'
  }
}

export function formatPlatformKindLabel(kind: string): string {
  return kind === 'vcenter' ? 'vCenter' : kind === 'simulated' ? 'Simulated' : kind
}

export function formatHostState(host: Pick<CapacityHostRow, 'connection_state' | 'maintenance_mode' | 'state'>): string {
  if (host.state) return host.state
  if (host.maintenance_mode && host.connection_state === 'connected') {
    return 'maintenance'
  }
  return host.connection_state
}

export interface CapacityMeterProps {
  label: string
  used: number
  capacity: number
  unit: string
  marker: number | null
  markerLabel: string
}

/**
 * Derive CPU, Memory, and Storage `MeterBar` props with reservation markers matching T77/A4.5.
 */
export function buildPlatformCapacityMeters(item: CapacityPlatformItem): {
  cpu: CapacityMeterProps
  memory: CapacityMeterProps
  storage: CapacityMeterProps
} {
  const reservedCpuMhz =
    item.reserved_cpu_mhz !== undefined && item.reserved_cpu_mhz !== null
      ? item.reserved_cpu_mhz
      : item.physical_cores > 0 && item.cpu_capacity_mhz > 0
        ? Math.max(0, Math.round((item.reserved_vcpu * item.cpu_capacity_mhz) / item.physical_cores))
        : 0

  const useGhz = item.cpu_capacity_mhz >= 1000
  const cpuScale = useGhz ? 1000 : 1
  const cpu: CapacityMeterProps = {
    label: 'CPU',
    used: +(item.cpu_used_mhz / cpuScale).toFixed(1),
    capacity: +(item.cpu_capacity_mhz / cpuScale).toFixed(1),
    unit: useGhz ? 'GHz' : 'MHz',
    marker: +(reservedCpuMhz / cpuScale).toFixed(1),
    markerLabel: 'Reserved',
  }

  const memory: CapacityMeterProps = {
    label: 'Memory',
    used: +(item.memory_used_mb / 1024).toFixed(1),
    capacity: +(item.memory_capacity_mb / 1024).toFixed(1),
    unit: 'GB',
    marker: +(item.reserved_memory_mb / 1024).toFixed(1),
    markerLabel: 'Reserved',
  }

  const reservedStorageBytes =
    item.reserved_storage_bytes !== undefined && item.reserved_storage_bytes !== null
      ? item.reserved_storage_bytes
      : item.reserved_storage_gb * 1024 ** 3

  const useTb = item.storage_capacity_bytes >= 1024 ** 4
  const storageScale = useTb ? 1024 ** 4 : 1024 ** 3
  const storageDecimals = useTb ? 2 : 1
  const storage: CapacityMeterProps = {
    label: 'Storage',
    used: +(item.storage_used_bytes / storageScale).toFixed(storageDecimals),
    capacity: +(item.storage_capacity_bytes / storageScale).toFixed(storageDecimals),
    unit: useTb ? 'TB' : 'GB',
    marker: +(reservedStorageBytes / storageScale).toFixed(storageDecimals),
    markerLabel: 'Reserved',
  }

  return { cpu, memory, storage }
}

/**
 * Merge `PlatformAssetSummaryView` from `/virtualization/summary` with `PlatformView` metadata
 * from `/virtualization/platforms` into `CapacityPlatformItem` entries for `VirtualizationCapacityWidget`.
 */
export function mergePlatformCapacityItems(
  byPlatform: readonly PlatformAssetSummaryView[],
  platformRecords: readonly PlatformView[],
  hostsByPlatformId?: ReadonlyMap<string, readonly HostView[]>,
): CapacityPlatformItem[] {
  const recMap = new Map(platformRecords.map((p) => [p.id, p]))
  return byPlatform.map((item) => {
    const rec = recMap.get(item.platform_id)
    const hosts = hostsByPlatformId?.get(item.platform_id)
    return {
      platform_id: item.platform_id,
      name: item.name,
      kind: item.kind,
      simulated: item.simulated,
      enabled: rec?.enabled ?? true,
      status: item.status,
      has_data: item.has_data,
      last_poll_at: item.summary.last_poll_at ?? rec?.last_poll_at ?? null,
      last_good_poll_at: item.summary.last_good_poll_at ?? rec?.last_good_poll_at ?? null,
      last_error_code: rec?.last_error_code ?? null,
      hosts_connected: item.summary.connected_host_count,
      hosts_total: item.summary.host_count,
      physical_cores: item.summary.physical_cores,
      vms_running: item.summary.running_vm_count,
      vms_total: item.summary.vm_count,
      cpu_used_mhz: item.summary.cpu_used_mhz,
      cpu_capacity_mhz: item.summary.cpu_capacity_mhz,
      memory_used_mb: item.summary.memory_used_mb,
      memory_capacity_mb: item.summary.memory_capacity_mb,
      storage_used_bytes: item.summary.storage_used_bytes,
      storage_capacity_bytes: item.summary.storage_capacity_bytes,
      reserved_vcpu: item.reserved_vcpu,
      reserved_memory_mb: item.reserved_memory_mb,
      reserved_storage_gb: item.reserved_storage_gb,
      hosts: hosts?.map(hostViewToCapacityRow),
    }
  })
}

export function hostViewToCapacityRow(h: HostView): CapacityHostRow {
  return {
    name: h.name,
    cluster: h.cluster,
    state:
      h.maintenance_mode && h.connection_state === 'connected'
        ? 'maintenance'
        : h.connection_state,
    connection_state: h.connection_state,
    power_state: h.power_state,
    maintenance_mode: h.maintenance_mode,
    physical_cores: h.physical_cores,
    cpu_usage_percent: h.cpu_usage_percent,
    memory_usage_percent: h.memory_usage_percent,
    running_vms: h.running_vms,
    total_vms: h.total_vms,
    uptime_seconds: h.uptime_seconds,
  }
}

/**
 * Convert `UtilizationSeriesView[]` from `GET /virtualization/utilization` into T69 `ChartSeries[]`.
 */
export function toChartSeries(series: readonly UtilizationSeriesView[]): ChartSeries[] {
  return series.map((s) => ({
    id: s.id,
    label: s.simulated && !s.label.toLowerCase().includes('simulated') ? `${s.label} (Sim)` : s.label,
    unit: s.unit || '%',
    points: s.points
      .map((pt) => ({
        t: new Date(pt.at).getTime(),
        v: Math.round(pt.value * 10) / 10,
      }))
      .filter((pt) => Number.isFinite(pt.t) && Number.isFinite(pt.v)),
  }))
}

// ----------------------------------------------------------------------------- CSV export

function escapeCsvCell(raw: unknown): string {
  const str = raw === null || raw === undefined ? '' : String(raw)
  // Guard spreadsheet formula-injection prefixes (`=`, `+`, `-`, `@`, tab, CR)
  const neutralized = /^[=+\-@\t\r]/.test(str) ? `'${str}` : str
  if (/[",\r\n]/.test(neutralized)) {
    return `"${neutralized.replace(/"/g, '""')}"`
  }
  return neutralized
}

/**
 * Export filtered VM rows to RFC-4180 CSV (spreadsheet-injection-hardened).
 * Omits `Tenant` and `Ownership` columns for non-admin tenant callers (invariant 16).
 */
export function buildVmsCsv(
  rows: readonly VmView[],
  opts: { isPlatformAdmin: boolean },
): string {
  const headers = opts.isPlatformAdmin
    ? [
        'VM',
        'Power State',
        'Ownership',
        'Instance ID',
        'Instance Title',
        'Tenant',
        'Platform',
        'Simulated',
        'Folder',
        'Host',
        'Cluster',
        'vCPU',
        'RAM (MB)',
        'Storage Used (Bytes)',
        'Storage Provisioned (Bytes)',
        'Running Seconds',
        'Running Time',
      ]
    : [
        'VM',
        'Power State',
        'Instance ID',
        'Instance Title',
        'Platform',
        'Simulated',
        'Folder',
        'Host',
        'Cluster',
        'vCPU',
        'RAM (MB)',
        'Storage Used (Bytes)',
        'Storage Provisioned (Bytes)',
        'Running Seconds',
        'Running Time',
      ]

  const lines: string[] = [headers.map(escapeCsvCell).join(',')]

  for (const r of rows) {
    const cols = opts.isPlatformAdmin
      ? [
          r.name,
          r.power_state,
          r.managed ? 'provisioned' : 'unmanaged',
          r.instance_id ?? '',
          r.instance_title ?? '',
          r.tenant ?? '',
          r.platform_name,
          r.simulated ? 'yes' : 'no',
          r.folder_path,
          r.host ?? '',
          r.cluster ?? '',
          r.vcpu,
          r.memory_mb,
          r.storage_used_bytes,
          r.storage_provisioned_bytes,
          r.running_seconds ?? '',
          formatRunningTime(r.running_seconds, r.power_state),
        ]
      : [
          r.name,
          r.power_state,
          r.instance_id ?? '',
          r.instance_title ?? '',
          r.platform_name,
          r.simulated ? 'yes' : 'no',
          r.folder_path,
          r.host ?? '',
          r.cluster ?? '',
          r.vcpu,
          r.memory_mb,
          r.storage_used_bytes,
          r.storage_provisioned_bytes,
          r.running_seconds ?? '',
          formatRunningTime(r.running_seconds, r.power_state),
        ]
    lines.push(cols.map(escapeCsvCell).join(','))
  }

  return lines.join('\r\n') + '\r\n'
}

export function triggerCsvDownload(filename: string, csvContent: string): void {
  if (typeof document === 'undefined' || typeof Blob === 'undefined' || typeof URL === 'undefined') {
    return
  }
  const blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  try {
    const link = document.createElement('a')
    link.href = url
    link.download = filename
    link.style.display = 'none'
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
  } finally {
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }
}
