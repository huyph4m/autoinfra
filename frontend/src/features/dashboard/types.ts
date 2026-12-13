/**
 * Read-model and SSE stream types matching `src/cyberrange/api/routers/dashboard.py` (tasks T59/T64/T77/T80).
 */

export type DashboardScopeMode = 'platform' | 'tenant'

export interface DashboardScopeView {
  mode: DashboardScopeMode
  tenant: string | null
  available_tenants: string[]
}

export interface RecentScenarioView {
  id: string
  tenant: string
  title: string
  status: string
  owner: string
  updated_at: string
}

export interface ScenariosSummaryView {
  total: number
  by_status: Record<string, number>
  recently_changed_count: number
  recently_changed: RecentScenarioView[]
}

export interface InstancesSummaryView {
  total: number
  archived: number
  running: number
  launching: number
  suspended: number
  failed: number
  expiring_within_24h: number
  by_state: Record<string, number>
  by_owner: Record<string, number>
}

export interface DashboardVpnSessionView {
  id: string
  tenant: string
  user: string
  instance_id: string
  reservation_id: string
  connected: boolean
  connected_since: string | null
  last_seen: string | null
  expires_at: string
}

export interface VpnSummaryView {
  total: number
  connected: number
  gateway_readable: boolean
  items: DashboardVpnSessionView[]
}

export interface ActiveUserView {
  id: string
  login: string
  display_name: string
  tenants: string[]
  last_activity_at: string
  last_sign_in_at: string | null
}

export interface ActiveUsersSummaryView {
  total: number
  window_seconds: number
  items: ActiveUserView[]
}

export interface DashboardIntegrationView {
  id: string
  kind: string
  name: string
  connection_type: string | null
  tenant: string | null
  scope: string | null
  status: string
  availability: string
  reason: string
  latency_ms: number
  last_checked_at: string | null
  maintenance: boolean
}

export interface IntegrationsSummaryView {
  total: number
  healthy: number
  degraded: number
  down: number
  unknown: number
  in_maintenance: number
  by_status: Record<string, number>
  items: DashboardIntegrationView[]
}

export interface QuotaDimensionsView {
  vcpu: number
  memory_mb: number
  storage_gb: number
  physical_duts: number
  generator_ports: number
  licenses: number
  access_grants: number
}

export interface TenantCapacityQuotaView {
  tenant: string
  held_reservations: number
  limit: QuotaDimensionsView | null
  used: QuotaDimensionsView
  active_now: QuotaDimensionsView
  remaining: QuotaDimensionsView | null
}

export interface SiteCapacityView {
  site: string
  provider: string
  capacity_vcpu: number
  capacity_memory_mb: number
  capacity_storage_gb: number
  used_vcpu: number
  used_memory_mb: number
  used_storage_gb: number
  free_vcpu: number
  free_memory_mb: number
  free_storage_gb: number
}

export interface CapacityQuotaSummaryView {
  tenants: TenantCapacityQuotaView[]
  sites: SiteCapacityView[]
}

export interface ActivityItemView {
  sequence: number
  id: string
  timestamp: string
  actor: string
  action: string
  subject_type: string
  subject_id: string
  tenant: string | null
  outcome: string
  correlation_id: string
}

export interface RecentActivitySummaryView {
  may_view: boolean
  total: number
  items: ActivityItemView[]
}

export interface OrphanedResourceView {
  site: string
  resource_id: string
  kind: string
  name: string
  reservation_id: string | null
  range_id: string | null
  tenant: string | null
  reconciled_at: string
}

export interface OrphanedResourcesSummaryView {
  total: number
  last_reconciled_at: string | null
  items: OrphanedResourceView[]
}

export type VirtualizationWidgetStatus =
  | 'ok'
  | 'stale'
  | 'no_platforms'
  | 'monitoring_off'
  | 'no_data'

export interface DashboardHostCapacityView {
  name: string
  cluster: string | null
  state: string
  connection_state: string
  power_state: string
  maintenance_mode: boolean
  physical_cores: number
  cpu_usage_percent: number
  memory_usage_percent: number
  memory_total_mb: number
  memory_used_mb: number
  running_vms: number
  total_vms: number
  uptime_seconds: number | null
}

export interface DashboardPlatformCapacityView {
  platform_id: string
  name: string
  kind: string
  simulated: boolean
  enabled: boolean
  status: string
  has_data: boolean
  linked_site: string | null
  last_poll_at: string | null
  last_good_poll_at: string | null
  last_error_code: string | null
  hosts_connected: number | null
  hosts_total: number | null
  physical_cores: number | null
  vms_running: number | null
  vms_total: number | null
  cpu_used_mhz: number | null
  cpu_capacity_mhz: number | null
  cpu_usage_percent: number | null
  memory_used_mb: number | null
  memory_capacity_mb: number | null
  memory_usage_percent: number | null
  storage_used_bytes: number | null
  storage_capacity_bytes: number | null
  storage_free_bytes: number | null
  storage_used_percent: number | null
  reserved_vcpu: number | null
  reserved_cpu_mhz: number | null
  reserved_memory_mb: number | null
  reserved_storage_gb: number | null
  reserved_storage_bytes: number | null
  hosts: DashboardHostCapacityView[]
}

export interface VirtualizationCapacitySummaryView {
  status: VirtualizationWidgetStatus
  monitoring_enabled: boolean
  has_platforms: boolean
  has_data: boolean
  platforms: DashboardPlatformCapacityView[]
}

export interface DashboardProvisionedVmView {
  moid: string
  name: string
  power_state: string
  instance_id: string
  instance_title: string
  tenant: string | null
  platform_id: string
  platform_name: string
  platform_kind: string
  simulated: boolean
  folder_path: string
  vcpu: number
  memory_mb: number
  storage_used_bytes: number
  storage_provisioned_bytes: number
  running_seconds: number | null
  powered_on_since: string | null
}

export interface ProvisionedVmsSummaryView {
  may_view: boolean
  status: VirtualizationWidgetStatus
  monitoring_enabled: boolean
  has_platforms: boolean
  has_data: boolean
  running: number | null
  powered_off: number | null
  suspended: number | null
  total: number | null
  counts_by_power_state: Record<string, number> | null
  running_vcpu: number | null
  running_memory_mb: number | null
  running_storage_used_bytes: number | null
  running_storage_provisioned_bytes: number | null
  items: DashboardProvisionedVmView[]
}

export interface DashboardSummaryView {
  generated_at: string
  last_seq: number
  scope: DashboardScopeView
  scenarios: ScenariosSummaryView
  instances: InstancesSummaryView
  vpn: VpnSummaryView
  active_users: ActiveUsersSummaryView
  integrations: IntegrationsSummaryView
  capacity_and_quota: CapacityQuotaSummaryView
  recent_activity: RecentActivitySummaryView
  orphaned_resources: OrphanedResourcesSummaryView
  virtualization_capacity?: VirtualizationCapacitySummaryView | null
  provisioned_vms?: ProvisionedVmsSummaryView
}

export type DashboardStreamEventKind =
  | 'instance'
  | 'scenario'
  | 'vpn'
  | 'user'
  | 'integration'
  | 'reconciliation'
  | 'virtualization'

export const DASHBOARD_STREAM_EVENT_TYPES: readonly DashboardStreamEventKind[] = [
  'instance',
  'scenario',
  'vpn',
  'user',
  'integration',
  'reconciliation',
  'virtualization',
]

export interface DashboardEventView {
  seq: number
  at: string
  kind: string
  action: string
  subject_type: string
  subject_id: string
  tenant: string | null
  actor: string
}

export interface DashboardInstancePreview {
  id: string
  tenant: string
  owner: string
  title: string
  scenario_id: string
  state: string
  expires_at: string | null
  updated_at: string
}

export interface OwnerInstanceRow {
  owner: string
  count: number
}

export interface StateInstanceRow {
  state: string
  count: number
}
