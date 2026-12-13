import { type ApiClient, apiClient, createIdempotencyKey } from '../../../shell'
import type {
  CreatePlatformConnectionInput,
  CreatePlatformRequest,
  PlatformConnectionList,
  PlatformConnectionSummary,
  PlatformList,
  PlatformPollView,
  PlatformProbeView,
  PlatformTypeList,
  PlatformTypeView,
  PlatformView,
  ProbeCandidateRequest,
  SecretWriteStatusView,
  UpdatePlatformRequest,
  WriteEncryptedSecretInput,
} from './types'

export async function fetchPlatformTypes(
  client: ApiClient = apiClient,
): Promise<PlatformTypeView[]> {
  const res = await client.get<PlatformTypeList>('/virtualization/platform-types')
  return Array.isArray(res.types) ? res.types : []
}

export async function fetchPlatforms(
  query: { q?: string; status?: string; kind?: string } = {},
  client: ApiClient = apiClient,
): Promise<PlatformList> {
  return client.get<PlatformList>('/virtualization/platforms', {
    limit: 200,
    ...(query.q ? { q: query.q } : {}),
    ...(query.status ? { status: query.status } : {}),
    ...(query.kind ? { kind: query.kind } : {}),
  })
}

export async function probePlatformCandidate(
  payload: ProbeCandidateRequest,
  client: ApiClient = apiClient,
): Promise<PlatformProbeView> {
  return client.post<PlatformProbeView>('/virtualization/probe', payload)
}

export async function listPlatformVCenterConnections(
  client: ApiClient = apiClient,
): Promise<PlatformConnectionSummary[]> {
  const res = await client.get<PlatformConnectionList>('/connections', {
    connection_type: 'vcenter',
    scope: 'platform',
    limit: 200,
  })
  return Array.isArray(res.items) ? res.items : []
}

export async function createPlatformVCenterConnection(
  input: CreatePlatformConnectionInput,
  client: ApiClient = apiClient,
): Promise<PlatformConnectionSummary> {
  return client.post<PlatformConnectionSummary>(
    '/connections',
    {
      name: input.name,
      connection_type: input.connection_type,
      scope: 'platform',
      endpoint: input.endpoint,
      settings: {
        username: input.username,
      },
      credential_ref: input.credential_ref,
      tls_verify: input.tls_verify,
      ca_ref: input.tls_verify && input.ca_ref ? input.ca_ref : null,
      description:
        input.description ?? 'Read-only monitoring connection created by virtualization setup wizard',
      shared_with: input.shared_with,
    },
    {
      idempotencyKey: createIdempotencyKey('virt-conn'),
    },
  )
}

export async function deleteConnectionQuietly(
  connectionId: string,
  client: ApiClient = apiClient,
): Promise<void> {
  try {
    await client.delete(`/connections/${encodeURIComponent(connectionId)}`)
  } catch {
    /* best-effort rollback when platform registration fails after creating connection */
  }
}

/**
 * Write-only encrypted secret store entry for T72 (`PUT /api/v1/secrets`), invoked ONLY
 * when `GET /api/v1/settings/status` reports `encrypted_secret_store_available === true`
 * and the administrator selects "New credential" mode (decision D18, T78 c4).
 */
export async function writeEncryptedSecret(
  input: WriteEncryptedSecretInput,
  client: ApiClient = apiClient,
): Promise<SecretWriteStatusView> {
  return client.put<SecretWriteStatusView>(
    '/secrets',
    {
      ref: input.ref,
      username: input.username,
      password: input.password,
    },
    {
      idempotencyKey: createIdempotencyKey('virt-secret'),
    },
  )
}

export async function createVirtualizationPlatform(
  payload: CreatePlatformRequest,
  client: ApiClient = apiClient,
): Promise<PlatformView> {
  return client.post<PlatformView>('/virtualization/platforms', payload, {
    idempotencyKey: createIdempotencyKey('virt-platform'),
  })
}

export async function updateVirtualizationPlatform(
  platformId: string,
  payload: UpdatePlatformRequest,
  client: ApiClient = apiClient,
): Promise<PlatformView> {
  return client.patch<PlatformView>(
    `/virtualization/platforms/${encodeURIComponent(platformId)}`,
    payload,
  )
}

export async function enableVirtualizationPlatform(
  platformId: string,
  revision?: number,
  client: ApiClient = apiClient,
): Promise<PlatformView> {
  return client.post<PlatformView>(
    `/virtualization/platforms/${encodeURIComponent(platformId)}/enable`,
    revision !== undefined ? { revision } : {},
  )
}

export async function disableVirtualizationPlatform(
  platformId: string,
  revision?: number,
  client: ApiClient = apiClient,
): Promise<PlatformView> {
  return client.post<PlatformView>(
    `/virtualization/platforms/${encodeURIComponent(platformId)}/disable`,
    revision !== undefined ? { revision } : {},
  )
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

export async function deleteVirtualizationPlatform(
  platformId: string,
  client: ApiClient = apiClient,
): Promise<void> {
  await client.delete(`/virtualization/platforms/${encodeURIComponent(platformId)}`)
}
