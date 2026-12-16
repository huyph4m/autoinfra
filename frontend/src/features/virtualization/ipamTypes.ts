export interface VirtualSwitchView {
  platform_id: string
  platform_name: string
  simulated: boolean
  datacenter: string
  name: string
  switch_type: 'standard' | 'distributed' | string
  version: string
  mtu: number
  uplinks: string[]
  hosts: string[]
  portgroup_count: number
  connected_vms: number
  vlan_ranges: string[]
}

export interface VirtualPortGroupView {
  platform_id: string
  platform_name: string
  simulated: boolean
  datacenter: string
  name: string
  switch_name: string
  switch_type: 'standard' | 'distributed' | string
  vlan_id: number | null
  vlan_range: string | null
  vlan_mode: 'none' | 'access' | 'trunk' | string
  subnet_cidr: string | null
  subnet_id: string | null
  port_count: number
  connected_vms: number
  hosts: string[]
  reservation_id: string | null
  tags: string[]
}

export interface VlanSummaryView {
  vlan_id: number
  platform_ids: string[]
  switches: string[]
  portgroups: string[]
  subnets: string[]
  connected_vms: number
  tracked_ips: number
  tags: string[]
}

export interface VirtualNetworksView {
  standard_switch_count: number
  distributed_switch_count: number
  portgroup_count: number
  vlan_count: number
  switches: VirtualSwitchView[]
  portgroups: VirtualPortGroupView[]
  vlans: VlanSummaryView[]
}

export interface SubnetUtilizationView {
  usable_total: number
  used: number
  reserved: number
  transient: number
  conflict: number
  available: number
  utilization_percent: number
  threshold_status: 'normal' | 'warning' | 'critical' | string
}

export interface IpamSubnetView {
  id: string
  name: string
  cidr: string
  tenant: string | null
  parent_id: string | null
  is_supernet: boolean
  site: string | null
  platform_id: string | null
  plane: string | null
  vlan_id: number | null
  switch_name: string | null
  portgroup_name: string | null
  gateway: string | null
  assigned_user: string | null
  tags: string[]
  description: string
  auto_discovered: boolean
  warn_threshold_percent: number
  critical_threshold_percent: number
  created_at: string
  updated_at: string
  created_by: string
  utilization: SubnetUtilizationView
  child_count: number
}

export interface IpamSubnetListView {
  items: IpamSubnetView[]
  total: number
}

export type IpAddressStatus = 'used' | 'available' | 'reserved' | 'transient' | 'conflict'

export interface IpamAddressView {
  id: string
  ip: string
  subnet_id: string | null
  tenant: string | null
  status: IpAddressStatus | string
  mac_address: string | null
  hostname: string | null
  asset_kind: string | null
  asset_id: string | null
  asset_name: string | null
  platform_id: string | null
  switch_name: string | null
  portgroup_name: string | null
  vlan_id: number | null
  reservation_id: string | null
  instance_id: string | null
  component_id: string | null
  assigned_user: string | null
  tags: string[]
  description: string
  first_seen_at: string
  last_seen_at: string
  updated_at: string
}

export interface IpamAddressListView {
  items: IpamAddressView[]
  total: number
  limit: number
  offset: number
}

export interface ConflictClaimantView {
  asset_kind: string
  asset_id: string
  asset_name: string
  mac_address: string | null
  platform_id: string | null
  portgroup_name: string | null
  vlan_id: number | null
  reservation_id: string | null
  assigned_user: string | null
}

export type ConflictResolutionAction = 'keep_primary' | 'release_stale' | 'acknowledge' | 'ignore'

export interface IpamConflictView {
  id: string
  ip: string
  subnet_id: string | null
  platform_id: string | null
  tenant: string | null
  kind: string
  severity: 'warning' | 'critical' | string
  status: 'open' | 'resolved' | 'ignored' | string
  claimants: ConflictClaimantView[]
  detail: string
  resolution_action: string | null
  resolution_note: string | null
  resolved_by: string | null
  resolved_at: string | null
  detected_at: string
}

export interface IpamConflictListView {
  items: IpamConflictView[]
  total: number
}

export interface IpamScanRunView {
  id: string
  platform_id: string | null
  actor: string
  started_at: string
  completed_at: string
  platforms_scanned: number
  subnets_discovered: number
  ips_scanned: number
  ips_used: number
  ips_reserved: number
  ips_transient: number
  conflicts_detected: number
}

export interface IpamSummaryView {
  total_subnets: number
  supernet_count: number
  user_range_count: number
  tracked_ips: number
  used_ips: number
  reserved_ips: number
  transient_ips: number
  conflict_ips: number
  open_conflicts: number
  switches: number
  dswitches: number
  portgroups: number
  vlans: number
  last_scan: IpamScanRunView | null
  top_utilized: IpamSubnetView[]
}

export interface SubnetCalculationView {
  cidr: string
  version: number
  network_address: string
  broadcast_address: string
  netmask: string
  hostmask: string
  prefix_length: number
  total_addresses: number
  usable_hosts: number
  first_usable: string
  last_usable: string
  is_private: boolean
}

export interface PlannedSplitBlockView {
  cidr: string
  usable_hosts: number
  first_usable: string
  last_usable: string
  overlapping_subnet_ids: string[]
  available: boolean
}

export interface CalculatorResultView {
  calculation: SubnetCalculationView
  planned_blocks: PlannedSplitBlockView[]
}

export interface CreateSubnetPayload {
  name: string
  cidr: string
  tenant?: string | null
  parent_id?: string | null
  is_supernet?: boolean
  site?: string | null
  platform_id?: string | null
  plane?: string | null
  vlan_id?: number | null
  switch_name?: string | null
  portgroup_name?: string | null
  gateway?: string | null
  assigned_user?: string | null
  tags?: string[]
  description?: string
  warn_threshold_percent?: number
  critical_threshold_percent?: number
}

export interface UpdateSubnetPayload {
  name?: string
  description?: string
  tenant?: string | null
  site?: string | null
  platform_id?: string | null
  plane?: string | null
  vlan_id?: number | null
  switch_name?: string | null
  portgroup_name?: string | null
  gateway?: string | null
  assigned_user?: string | null
  tags?: string[]
  warn_threshold_percent?: number
  critical_threshold_percent?: number
}

export interface UpdateAddressPayload {
  status?: IpAddressStatus
  hostname?: string | null
  assigned_user?: string | null
  tags?: string[]
  description?: string
}
