import type { ListResponse } from '../../shell'

export type PlatformKind = 'vcenter' | 'simulated'

export type PlatformStatus =
  | 'ok'
  | 'stale'
  | 'unreachable'
  | 'auth_failed'
  | 'not_opted_in'
  | 'disabled'
  | 'no_data'

export type VirtualizationDataStatus =
  | 'ok'
  | 'stale'
  | 'unreachable'
  | 'no_platforms'
  | 'monitoring_off'
  | 'no_data'

export type AssetTreeNodeType =
  | 'platform_type'
  | 'platform'
  | 'datacenter'
  | 'cluster'
  | 'host'
  | 'vm'

export type AssetTreeStatusDot = 'ok' | 'warning' | 'danger' | 'info' | 'neutral'

export type UtilizationRange = '1h' | '24h' | '7d' | '30d'

export type UtilizationGranularity = 'raw' | 'hourly'

export type VmPowerState = 'powered_on' | 'powered_off' | 'suspended' | 'unknown'

export type ManagedFilter = 'all' | 'managed' | 'unmanaged'

export type HostConnectionState = 'connected' | 'disconnected' | 'not_responding'

export type HostPowerState = 'powered_on' | 'powered_off' | 'standby' | 'unknown'

export type IssueSeverity = 'error' | 'warning' | 'info'

export type EventLevel = 'error' | 'warning' | 'info'

export type AlarmSeverity = 'error' | 'warning'

export interface MetricGroupsView {
  capacity: boolean
  vm_inventory: boolean
  utilization_history: boolean
  alarms_and_events: boolean
}

export interface PlatformProbeView {
  ok: boolean
  status: string
  reason: string
  latency_ms: number
  product_version: string | null
  api_type: string | null
  simulated: boolean
  observed_at: string
}

export interface PlatformView {
  id: string
  name: string
  kind: PlatformKind
  source: 'inventory_site' | 'connection'
  connection_id: string | null
  linked_site: string | null
  endpoint: string
  visibility: 'platform_admins' | 'all_tenants' | 'shared'
  shared_with: string[]
  polling_interval_seconds: number
  uses_default_interval: boolean
  metric_groups: MetricGroupsView
  enabled: boolean
  real_vcenter_opted_in: boolean
  simulated: boolean
  status: PlatformStatus
  last_poll_at: string | null
  last_poll_duration_ms: number | null
  last_good_poll_at: string | null
  missed_polls: number
  last_error_code: string | null
  product_version: string | null
  last_probe: PlatformProbeView | null
  has_data: boolean
  cluster_count: number
  host_count: number
  connected_host_count: number
  datastore_count: number
  vm_count: number
  running_vm_count: number
  deletable: boolean
  revision: number
  created_at: string
  updated_at: string
  created_by: string
}

export type PlatformListResponse = ListResponse<PlatformView>

export interface PlatformPollView {
  platform: PlatformView
  succeeded: boolean
  polled_at: string
  duration_ms: number
  error_code: string | null
  partial: boolean
  cluster_count: number
  host_count: number
  datastore_count: number
  vm_count: number
  running_vm_count: number
}

export interface AssetSummaryRollupView {
  platform_count: number
  vcenter_count: number
  simulated_count: number
  datacenter_count: number
  cluster_count: number
  resource_pool_count: number
  host_count: number
  clustered_host_count: number
  standalone_host_count: number
  connected_host_count: number
  datastore_count: number
  vm_count: number
  running_vm_count: number
  physical_cores: number
  cpu_capacity_mhz: number
  cpu_used_mhz: number
  cpu_usage_percent: number
  memory_capacity_mb: number
  memory_used_mb: number
  memory_usage_percent: number
  storage_capacity_bytes: number
  storage_used_bytes: number
  storage_free_bytes: number
  storage_used_percent: number
  last_poll_at: string | null
  last_good_poll_at: string | null
}

export interface PlatformTypeSummaryView {
  kind: PlatformKind
  label: string
  simulated: boolean
  summary: AssetSummaryRollupView
}

export interface PlatformAssetSummaryView {
  platform_id: string
  name: string
  kind: PlatformKind
  simulated: boolean
  status: PlatformStatus
  has_data: boolean
  reserved_vcpu: number
  reserved_memory_mb: number
  reserved_storage_gb: number
  summary: AssetSummaryRollupView
}

export interface ProvisionedVmsRollupView {
  vm_count: number
  running_vm_count: number
  powered_off_vm_count: number
  suspended_vm_count: number
  running_vcpu: number
  running_memory_mb: number
  running_storage_used_bytes: number
  running_storage_provisioned_bytes: number
}

export interface VirtualizationSummaryView {
  scope: 'platform' | 'tenant'
  tenant: string | null
  monitoring_enabled: boolean
  has_platforms: boolean
  has_data: boolean
  simulated: boolean
  status: VirtualizationDataStatus
  last_seq: number
  overall: AssetSummaryRollupView | null
  by_platform_type: PlatformTypeSummaryView[]
  by_platform: PlatformAssetSummaryView[]
  provisioned_vms: ProvisionedVmsRollupView
}

export interface AssetTreeNodeView {
  id: string
  label: string
  node_type: AssetTreeNodeType
  status: AssetTreeStatusDot
  status_label: string
  simulated: boolean
  kind: PlatformKind | null
  platform_id: string | null
  datacenter: string | null
  cluster: string | null
  host: string | null
  host_count: number
  vm_count: number
  running_vm_count: number
  children: AssetTreeNodeView[]
}

export interface VirtualizationTreeView {
  monitoring_enabled: boolean
  has_platforms: boolean
  nodes: AssetTreeNodeView[]
}

export interface HostView {
  platform_id: string
  platform_name: string
  platform_kind: PlatformKind
  simulated: boolean
  name: string
  datacenter: string
  cluster: string | null
  standalone: boolean
  connection_state: HostConnectionState
  power_state: HostPowerState
  maintenance_mode: boolean
  esxi_version: string
  cpu_model: string
  cpu_sockets: number
  physical_cores: number
  logical_threads: number
  cpu_capacity_mhz: number
  cpu_used_mhz: number
  cpu_usage_percent: number
  memory_total_mb: number
  memory_used_mb: number
  memory_usage_percent: number
  uptime_seconds: number | null
  running_vms: number
  total_vms: number
}

export type HostListResponse = ListResponse<HostView>

export interface VmView {
  moid: string
  name: string
  power_state: VmPowerState
  folder_path: string
  datacenter: string
  cluster: string | null
  host: string | null
  resource_pool: string | null
  vcpu: number
  memory_mb: number
  storage_provisioned_bytes: number
  storage_used_bytes: number
  powered_on_since: string | null
  running_seconds: number | null
  guest_os_family: string | null
  tools_status: string
  managed: boolean
  platform_id: string
  platform_name: string
  platform_kind: PlatformKind
  simulated: boolean
  instance_id: string | null
  instance_title: string | null
  instance_state: string | null
  tenant: string | null
  owner: string | null
  scenario_id: string | null
  scenario_title: string | null
}

export type VmListResponse = ListResponse<VmView>

export interface UtilizationPointView {
  at: string
  value: number
}

export interface UtilizationSeriesView {
  id: string
  label: string
  platform_id: string
  platform_name: string
  simulated: boolean
  subject_kind: string
  subject_name: string
  datacenter: string | null
  cluster: string | null
  unit: string
  latest_value: number | null
  average_value: number | null
  peak_value: number | null
  points: UtilizationPointView[]
}

export interface UtilizationView {
  range: UtilizationRange
  granularity: UtilizationGranularity
  history_days: number
  window_start: string
  window_end: string
  subject_kind: string
  cpu_series: UtilizationSeriesView[]
  memory_series: UtilizationSeriesView[]
  datastore_series: UtilizationSeriesView[]
}

export interface IssueThresholdsView {
  host_cpu_percent: number
  host_memory_percent: number
  datastore_used_percent: number
}

export interface VirtualizationIssueView {
  code: string
  severity: IssueSeverity
  platform_id: string
  platform_name: string
  platform_kind: PlatformKind
  simulated: boolean
  subject_kind: string
  subject_id: string
  subject_name: string
  datacenter: string | null
  cluster: string | null
  host: string | null
  folder_path: string | null
  instance_id: string | null
  instance_title: string | null
  tenant: string | null
  observed_value: number | string | null
  threshold_value: number | null
  detail: string
}

export interface IssueRuleSummaryView {
  code: string
  severity: IssueSeverity
  title: string
  description: string
  count: number
  items: VirtualizationIssueView[]
}

export interface IssuesSummaryView {
  thresholds: IssueThresholdsView
  total_issues: number
  counts_by_severity: Record<string, number>
  rules: IssueRuleSummaryView[]
  items: VirtualizationIssueView[]
}

export interface EventCountersView {
  error: number
  warning: number
  info: number
  total: number
}

export interface AlarmCountersView {
  error: number
  warning: number
  total: number
}

export interface VirtualizationAlarmView {
  platform_id: string
  platform_name: string
  platform_kind: PlatformKind
  simulated: boolean
  alarm_key: string
  entity_kind: string
  entity_name: string
  name: string
  severity: AlarmSeverity
  triggered_at: string
}

export interface VirtualizationEventView {
  platform_id: string
  platform_name: string
  platform_kind: PlatformKind
  simulated: boolean
  event_id: string
  occurred_at: string
  level: EventLevel
  entity_kind: string
  entity_name: string
  message: string
}

export interface EventListResponse extends ListResponse<VirtualizationEventView> {
  counters: EventCountersView
  alarms: VirtualizationAlarmView[]
  alarm_counters: AlarmCountersView
}

export interface VirtualizationStreamEventView {
  seq: number
  at: string
  kind: 'poll'
  platform_id: string
  platform_kind: PlatformKind
  simulated: boolean
  platform_name: string | null
  status: PlatformStatus | null
  succeeded: boolean | null
  duration_ms: number | null
  error_code: string | null
  tenant: string | null
  provisioned_vm_count: number | null
}

export const VIRTUALIZATION_STREAM_EVENT_TYPES = ['poll'] as const

/**
 * Normalized capacity host row usable by both T79 (`/virtualization/hosts`) and T80 (`/dashboard`).
 */
export interface CapacityHostRow {
  name: string
  cluster?: string | null
  state: string
  connection_state: string
  power_state: string
  maintenance_mode: boolean
  physical_cores: number
  cpu_usage_percent: number
  memory_usage_percent: number
  running_vms: number
  total_vms: number
  uptime_seconds: number | null
}

/**
 * Normalized per-platform capacity block usable by both T79 and T80 (`VirtualizationCapacityWidget`).
 */
export interface CapacityPlatformItem {
  platform_id: string
  name: string
  kind: string
  simulated: boolean
  enabled?: boolean
  status: string
  has_data: boolean
  last_poll_at: string | null
  last_good_poll_at: string | null
  last_error_code?: string | null
  hosts_connected: number
  hosts_total: number
  physical_cores: number
  vms_running: number
  vms_total: number
  cpu_used_mhz: number
  cpu_capacity_mhz: number
  memory_used_mb: number
  memory_capacity_mb: number
  storage_used_bytes: number
  storage_capacity_bytes: number
  reserved_vcpu: number
  reserved_cpu_mhz?: number | null
  reserved_memory_mb: number
  reserved_storage_gb: number
  reserved_storage_bytes?: number | null
  hosts?: readonly CapacityHostRow[]
}

/**
 * Hierarchy filter resolved from a selected tree node + top-level platform filter.
 */
export interface VirtualizationScopeFilter {
  kind?: PlatformKind
  platform_id?: string
  datacenter?: string
  cluster?: string
  host?: string
  vm_name?: string
}

/**
 * URL query contract for `/virtualization` (shared with Operations Dashboard T80 deep links).
 */
export interface VirtualizationUrlQueryState {
  platform: string
  node: string
  range: UtilizationRange
  power: VmPowerState | ''
  tenant: string
  includeInactive: boolean
  q: string
  managed: ManagedFilter
}
