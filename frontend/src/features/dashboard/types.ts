/**
 * Read-model and SSE stream types matching `src/cyberrange/api/routers/dashboard.py` (task T59/T64).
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
}

export type DashboardStreamEventKind =
  | 'instance'
  | 'scenario'
  | 'vpn'
  | 'user'
  | 'integration'
  | 'reconciliation'

export const DASHBOARD_STREAM_EVENT_TYPES: readonly DashboardStreamEventKind[] = [
  'instance',
  'scenario',
  'vpn',
  'user',
  'integration',
  'reconciliation',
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
