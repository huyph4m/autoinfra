import { type ApiClient, type QueryParams, apiClient } from '../../shell'
import type {
  CalculatorResultView,
  ConflictResolutionAction,
  CreateSubnetPayload,
  IpAddressStatus,
  IpamAddressListView,
  IpamAddressView,
  IpamConflictListView,
  IpamConflictView,
  IpamScanRunView,
  IpamSubnetListView,
  IpamSubnetView,
  IpamSummaryView,
  UpdateAddressPayload,
  UpdateSubnetPayload,
  VirtualNetworksView,
} from './ipamTypes'

export async function fetchVirtualNetworks(
  params: {
    platform_id?: string | null
    switch_type?: string | null
    vlan_id?: number | null
    q?: string
  } = {},
  client: ApiClient = apiClient,
): Promise<VirtualNetworksView> {
  const query: QueryParams = {}
  if (params.platform_id) query.platform_id = params.platform_id
  if (params.switch_type) query.switch_type = params.switch_type
  if (params.vlan_id !== null && params.vlan_id !== undefined) query.vlan_id = params.vlan_id
  if (params.q?.trim()) query.q = params.q.trim()
  return client.get<VirtualNetworksView>('/virtualization/networks', query)
}

export async function fetchIpamSummary(
  params: { platform_id?: string | null; tenant?: string | null } = {},
  client: ApiClient = apiClient,
): Promise<IpamSummaryView> {
  const query: QueryParams = {}
  if (params.platform_id) query.platform_id = params.platform_id
  if (params.tenant) query.tenant = params.tenant
  return client.get<IpamSummaryView>('/virtualization/ipam/summary', query)
}

export async function fetchIpamSubnets(
  params: {
    platform_id?: string | null
    site?: string | null
    tenant?: string | null
    plane?: string | null
    vlan_id?: number | null
    assigned_user?: string | null
    tag?: string | null
    q?: string
    user_ranges_only?: boolean
  } = {},
  client: ApiClient = apiClient,
): Promise<IpamSubnetListView> {
  const query: QueryParams = {}
  if (params.platform_id) query.platform_id = params.platform_id
  if (params.site) query.site = params.site
  if (params.tenant) query.tenant = params.tenant
  if (params.plane) query.plane = params.plane
  if (params.vlan_id !== null && params.vlan_id !== undefined) query.vlan_id = params.vlan_id
  if (params.assigned_user?.trim()) query.assigned_user = params.assigned_user.trim()
  if (params.tag?.trim()) query.tag = params.tag.trim()
  if (params.q?.trim()) query.q = params.q.trim()
  if (params.user_ranges_only) query.user_ranges_only = true
  return client.get<IpamSubnetListView>('/virtualization/ipam/subnets', query)
}

export async function createIpamSubnet(
  payload: CreateSubnetPayload,
  client: ApiClient = apiClient,
): Promise<IpamSubnetView> {
  return client.post<IpamSubnetView>('/virtualization/ipam/subnets', payload)
}

export async function updateIpamSubnet(
  subnetId: string,
  payload: UpdateSubnetPayload,
  client: ApiClient = apiClient,
): Promise<IpamSubnetView> {
  return client.patch<IpamSubnetView>(
    `/virtualization/ipam/subnets/${encodeURIComponent(subnetId)}`,
    payload,
  )
}

export async function deleteIpamSubnet(
  subnetId: string,
  client: ApiClient = apiClient,
): Promise<void> {
  await client.delete(`/virtualization/ipam/subnets/${encodeURIComponent(subnetId)}`)
}

export async function splitIpamSubnet(
  subnetId: string,
  payload: { target_prefix: number; name_prefix?: string; tags?: string[] },
  client: ApiClient = apiClient,
): Promise<IpamSubnetListView> {
  return client.post<IpamSubnetListView>(
    `/virtualization/ipam/subnets/${encodeURIComponent(subnetId)}/split`,
    payload,
  )
}

export async function calculateSubnetPlan(
  payload: { cidr: string; split_prefix?: number | null },
  client: ApiClient = apiClient,
): Promise<CalculatorResultView> {
  return client.post<CalculatorResultView>('/virtualization/ipam/calculator', payload)
}

export async function fetchIpamAddresses(
  params: {
    platform_id?: string | null
    subnet_id?: string | null
    status?: IpAddressStatus | '' | null
    vlan_id?: number | null
    assigned_user?: string | null
    tag?: string | null
    reservation_id?: string | null
    q?: string
    limit?: number
    offset?: number
  } = {},
  client: ApiClient = apiClient,
): Promise<IpamAddressListView> {
  const query: QueryParams = {
    limit: params.limit ?? 50,
    offset: params.offset ?? 0,
  }
  if (params.platform_id) query.platform_id = params.platform_id
  if (params.subnet_id) query.subnet_id = params.subnet_id
  if (params.status) query.status = params.status
  if (params.vlan_id !== null && params.vlan_id !== undefined) query.vlan_id = params.vlan_id
  if (params.assigned_user?.trim()) query.assigned_user = params.assigned_user.trim()
  if (params.tag?.trim()) query.tag = params.tag.trim()
  if (params.reservation_id?.trim()) query.reservation_id = params.reservation_id.trim()
  if (params.q?.trim()) query.q = params.q.trim()
  return client.get<IpamAddressListView>('/virtualization/ipam/addresses', query)
}

export async function updateIpamAddress(
  addressId: string,
  payload: UpdateAddressPayload,
  client: ApiClient = apiClient,
): Promise<IpamAddressView> {
  return client.patch<IpamAddressView>(
    `/virtualization/ipam/addresses/${encodeURIComponent(addressId)}`,
    payload,
  )
}

export async function scanIpam(
  platformId?: string | null,
  client: ApiClient = apiClient,
): Promise<IpamScanRunView> {
  return client.post<IpamScanRunView>(
    '/virtualization/ipam/scan',
    platformId ? { platform_id: platformId } : {},
  )
}

export async function fetchIpamConflicts(
  params: { status?: string | null; platform_id?: string | null } = {},
  client: ApiClient = apiClient,
): Promise<IpamConflictListView> {
  const query: QueryParams = {}
  if (params.status) query.status = params.status
  if (params.platform_id) query.platform_id = params.platform_id
  return client.get<IpamConflictListView>('/virtualization/ipam/conflicts', query)
}

export async function resolveIpamConflict(
  conflictId: string,
  payload: { action: ConflictResolutionAction; note?: string },
  client: ApiClient = apiClient,
): Promise<IpamConflictView> {
  return client.post<IpamConflictView>(
    `/virtualization/ipam/conflicts/${encodeURIComponent(conflictId)}/resolve`,
    payload,
  )
}

export async function fetchUserIpRanges(
  params: { user?: string; tenant?: string; site?: string; plane?: string } = {},
  client: ApiClient = apiClient,
): Promise<IpamSubnetListView> {
  const query: QueryParams = {}
  if (params.user) query.user = params.user
  if (params.tenant) query.tenant = params.tenant
  if (params.site) query.site = params.site
  if (params.plane) query.plane = params.plane
  return client.get<IpamSubnetListView>('/virtualization/ipam/user-ranges', query)
}

export async function autoAssignUserIpRanges(
  payload: { user: string; tenant: string; site?: string | null; tags?: string[] },
  client: ApiClient = apiClient,
): Promise<IpamSubnetListView> {
  return client.post<IpamSubnetListView>('/virtualization/ipam/user-ranges/auto-assign', payload)
}
