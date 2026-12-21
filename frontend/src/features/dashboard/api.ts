import {
  type ApiClient,
  type ListResponse,
  apiClient,
} from '../../shell'
import type {
  DashboardInstancePreview,
  DashboardSummaryView,
} from './types'

export const DASHBOARD_SUMMARY_PATH = '/dashboard'
export const DASHBOARD_STREAM_PATH = '/api/v1/dashboard/stream'

/**
 * Fetch the live operations summary (`GET /api/v1/dashboard`).
 * Only passes `tenant` when explicitly selected by a platform administrator, and optional
 * `include_inactive_vms` when explicitly requested; unknown parameters are never sent because
 * T59/T77 fail closed with `422 unknown_parameter`.
 */
export async function fetchDashboardSummary(
  tenant?: string | null,
  client: ApiClient = apiClient,
  signal?: AbortSignal,
  includeInactiveVms?: boolean,
): Promise<DashboardSummaryView> {
  const cleanTenant = tenant?.trim() || undefined
  const query: Record<string, string | boolean> = {}
  if (cleanTenant) {
    query.tenant = cleanTenant
  }
  if (includeInactiveVms !== undefined) {
    query.include_inactive_vms = includeInactiveVms
  }
  return client.get<DashboardSummaryView>(
    DASHBOARD_SUMMARY_PATH,
    Object.keys(query).length > 0 ? query : undefined,
    { signal },
  )
}

/**
 * Fetch a bounded preview of expiring-within-24h or failed instances (`GET /api/v1/instances`)
 * when the viewer has `range.view` in an active tenant context. Fails closed to an empty list
 * when the caller lacks `range.view` or is viewing an unfiltered cross-tenant summary.
 */
export async function fetchAttentionInstances(
  params: {
    state?: 'failed'
    expiringWithinMinutes?: number
    limit?: number
  },
  client: ApiClient = apiClient,
  signal?: AbortSignal,
): Promise<DashboardInstancePreview[]> {
  try {
    const res: ListResponse<DashboardInstancePreview> = await client.list<DashboardInstancePreview>(
      '/instances',
      {
        limit: params.limit ?? 10,
        offset: 0,
        ...(params.state ? { state: params.state } : {}),
        ...(params.expiringWithinMinutes !== undefined
          ? { expiring_within_minutes: params.expiringWithinMinutes }
          : {}),
      },
      { signal },
    )
    return Array.isArray(res.items) ? res.items : []
  } catch {
    return []
  }
}
