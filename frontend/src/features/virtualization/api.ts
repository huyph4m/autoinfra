import { type ApiClient, type QueryParams, apiClient } from '../../shell'
import type {
  EventLevel,
  EventListResponse,
  HostListResponse,
  IssuesSummaryView,
  PlatformKind,
  PlatformListResponse,
  PlatformPollView,
  UtilizationRange,
  UtilizationView,
  VirtualizationScopeFilter,
  VirtualizationSummaryView,
  VirtualizationTreeView,
  VmListResponse,
  VmPowerState,
  VmView,
} from './types'

export const VIRTUALIZATION_STREAM_PATH = '/virtualization/stream'

function scopeParams(scope: VirtualizationScopeFilter, opts: { allowHost?: boolean } = {}): QueryParams {
  const out: QueryParams = {}
  if (scope.kind) out.kind = scope.kind
  if (scope.platform_id) out.platform_id = scope.platform_id
  if (scope.datacenter) out.datacenter = scope.datacenter
  if (scope.cluster) out.cluster = scope.cluster
  if (opts.allowHost !== false && scope.host) out.host = scope.host
  return out
}

export async function fetchVirtualizationSummary(
  params: {
    scope?: VirtualizationScopeFilter
    tenant?: string | null
  } = {},
  client: ApiClient = apiClient,
): Promise<VirtualizationSummaryView> {
  const query: QueryParams = {
    ...(params.scope ? scopeParams(params.scope) : {}),
  }
  if (params.tenant) query.tenant = params.tenant
  return client.get<VirtualizationSummaryView>('/virtualization/summary', query)
}

export async function fetchVirtualizationTree(
  params: {
    kind?: PlatformKind
    platform_id?: string
  } = {},
  client: ApiClient = apiClient,
): Promise<VirtualizationTreeView> {
  const query: QueryParams = {}
  if (params.kind) query.kind = params.kind
  if (params.platform_id) query.platform_id = params.platform_id
  return client.get<VirtualizationTreeView>('/virtualization/tree', query)
}

export async function fetchVirtualizationPlatforms(
  client: ApiClient = apiClient,
): Promise<PlatformListResponse> {
  return client.get<PlatformListResponse>('/virtualization/platforms', {
    limit: 200,
    sort: 'name',
  })
}

export interface FetchHostsParams {
  platform_id: string
  datacenter?: string
  cluster?: string
  q?: string
  sort?: string
  limit?: number
  offset?: number
}

export async function fetchVirtualizationHosts(
  params: FetchHostsParams,
  client: ApiClient = apiClient,
): Promise<HostListResponse> {
  const query: QueryParams = {
    platform_id: params.platform_id,
    limit: params.limit ?? 10,
    offset: params.offset ?? 0,
    sort: params.sort ?? 'name',
  }
  if (params.datacenter) query.datacenter = params.datacenter
  if (params.cluster) query.cluster = params.cluster
  if (params.q?.trim()) query.q = params.q.trim()
  return client.get<HostListResponse>('/virtualization/hosts', query)
}

export interface FetchVmsParams {
  scope?: VirtualizationScopeFilter
  power_state?: VmPowerState | ''
  tenant?: string | null
  managed?: boolean | null
  q?: string
  sort?: string
  limit?: number
  offset?: number
}

export async function fetchVirtualizationVms(
  params: FetchVmsParams = {},
  client: ApiClient = apiClient,
): Promise<VmListResponse> {
  const query: QueryParams = {
    ...(params.scope ? scopeParams(params.scope) : {}),
    limit: params.limit ?? 25,
    offset: params.offset ?? 0,
    sort: params.sort || '-running_seconds',
  }
  if (params.power_state) query.power_state = params.power_state
  if (params.tenant) query.tenant = params.tenant
  if (params.managed !== null && params.managed !== undefined) {
    query.managed = params.managed
  }
  const search = params.q?.trim() || params.scope?.vm_name?.trim() || ''
  if (search) query.q = search
  return client.get<VmListResponse>('/virtualization/vms', query)
}

/**
 * Fetch all filtered VM rows across server pages (up to `maxRows`, 500 per page) for CSV export.
 */
export async function fetchAllFilteredVms(
  params: Omit<FetchVmsParams, 'limit' | 'offset'>,
  client: ApiClient = apiClient,
  maxRows = 20_000,
): Promise<VmView[]> {
  const collected: VmView[] = []
  let offset = 0
  const pageSize = 500

  while (collected.length < maxRows) {
    const page = await fetchVirtualizationVms(
      {
        ...params,
        limit: pageSize,
        offset,
      },
      client,
    )
    collected.push(...page.items)
    if (page.next_offset === null || page.next_offset === undefined || page.items.length === 0) {
      break
    }
    offset = page.next_offset
  }

  return collected
}

export async function fetchVirtualizationUtilization(
  params: {
    range: UtilizationRange
    scope?: VirtualizationScopeFilter
  },
  client: ApiClient = apiClient,
): Promise<UtilizationView> {
  const query: QueryParams = {
    range: params.range,
    ...(params.scope ? scopeParams(params.scope) : {}),
  }
  return client.get<UtilizationView>('/virtualization/utilization', query)
}

export async function fetchVirtualizationIssues(
  params: {
    scope?: VirtualizationScopeFilter
  } = {},
  client: ApiClient = apiClient,
): Promise<IssuesSummaryView> {
  const query: QueryParams = {
    ...(params.scope ? scopeParams(params.scope) : {}),
  }
  return client.get<IssuesSummaryView>('/virtualization/issues', query)
}

export interface FetchEventsParams {
  scope?: VirtualizationScopeFilter
  level?: EventLevel | ''
  q?: string
  limit?: number
  offset?: number
}

export async function fetchVirtualizationEvents(
  params: FetchEventsParams = {},
  client: ApiClient = apiClient,
): Promise<EventListResponse> {
  const query: QueryParams = {
    ...(params.scope ? scopeParams(params.scope) : {}),
    limit: params.limit ?? 10,
    offset: params.offset ?? 0,
    sort: '-occurred_at',
  }
  if (params.level) query.level = params.level
  if (params.q?.trim()) query.q = params.q.trim()
  return client.get<EventListResponse>('/virtualization/events', query)
}

export async function pollVirtualizationPlatform(
  platformId: string,
  client: ApiClient = apiClient,
): Promise<PlatformPollView> {
  return client.post<PlatformPollView>(
    `/virtualization/platforms/${encodeURIComponent(platformId)}/poll`,
    {},
  )
}
