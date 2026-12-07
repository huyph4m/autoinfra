import { ApiError, type ApiClient, apiClient, createIdempotencyKey } from '../../shell'
import type {
  ParsedInventorySiteSummary,
  SettingItemView,
  SettingsCatalogList,
  SettingsStatusView,
} from './types'

interface DashboardSitesEnvelope {
  capacity_and_quota?: {
    sites?: ParsedInventorySiteSummary[]
  }
}

export async function fetchSettingsCatalog(
  query: { page_id?: string; q?: string } = {},
  client: ApiClient = apiClient,
): Promise<SettingsCatalogList> {
  return client.get<SettingsCatalogList>('/settings', {
    limit: 500,
    ...(query.page_id ? { page_id: query.page_id } : {}),
    ...(query.q ? { q: query.q } : {}),
  })
}

export async function fetchSettingsStatus(
  client: ApiClient = apiClient,
): Promise<SettingsStatusView> {
  return client.get<SettingsStatusView>('/settings/status')
}

export async function fetchSettingItem(
  key: string,
  client: ApiClient = apiClient,
): Promise<SettingItemView> {
  return client.get<SettingItemView>(`/settings/${encodeURIComponent(key)}`)
}

export async function updateSettingItem(
  key: string,
  value: unknown,
  revision?: number,
  client: ApiClient = apiClient,
): Promise<SettingItemView> {
  return client.put<SettingItemView>(
    `/settings/${encodeURIComponent(key)}`,
    {
      value,
      ...(revision !== undefined ? { revision } : {}),
    },
    {
      idempotencyKey: createIdempotencyKey('settings'),
    },
  )
}

export async function resetSettingItem(
  key: string,
  revision?: number,
  client: ApiClient = apiClient,
): Promise<SettingItemView> {
  return client.delete<SettingItemView>(`/settings/${encodeURIComponent(key)}`, undefined, {
    query: revision !== undefined ? { revision } : undefined,
  })
}

/**
 * Read parsed inventory sites for the read-only summary on `/settings/inventory-sites` (A4.2).
 * Returns `null` when the caller holds `settings.view` without `dashboard.view`.
 */
export async function fetchParsedInventorySites(
  client: ApiClient = apiClient,
): Promise<ParsedInventorySiteSummary[] | null> {
  try {
    const summary = await client.get<DashboardSitesEnvelope>('/dashboard')
    return Array.isArray(summary.capacity_and_quota?.sites)
      ? summary.capacity_and_quota.sites
      : []
  } catch (err) {
    if (err instanceof ApiError && err.status === 403) {
      return null
    }
    throw err
  }
}
