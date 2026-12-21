import { type ApiClient, apiClient, createIdempotencyKey } from '../../shell'
import type {
  AccessView,
  ExecutionListResponse,
  GrantView,
  InstanceCustomizationsResponse,
  InstanceListQuery,
  InstanceListResponse,
  InstanceStatusView,
  InstanceView,
  IssuedAccessGrantView,
  JobView,
  OperationResponseView,
  RenderedConfigView,
  SharingResponseView,
} from './types'

export interface IssueVpnGrantPayload {
  protocol: 'wireguard' | 'openvpn'
  role?: 'trainee' | 'trainer' | 'evaluator'
  targets: string[]
}

export function createInstancesApi(client: ApiClient = apiClient) {
  return {
    listInstances(params: InstanceListQuery = {}): Promise<InstanceListResponse> {
      return client.list('/instances', params)
    },

    getInstance(instanceId: string): Promise<InstanceView> {
      return client.get(`/instances/${encodeURIComponent(instanceId)}`)
    },

    getStatus(instanceId: string): Promise<InstanceStatusView> {
      return client.get(`/instances/${encodeURIComponent(instanceId)}/status`)
    },

    getCustomizations(instanceId: string): Promise<InstanceCustomizationsResponse> {
      return client.get(`/instances/${encodeURIComponent(instanceId)}/customizations`)
    },

    listExecutions(
      instanceId: string,
      params: { limit?: number; offset?: number; sort?: string } = { limit: 100 },
    ): Promise<ExecutionListResponse> {
      return client.list(`/instances/${encodeURIComponent(instanceId)}/executions`, params)
    },

    getAccess(instanceId: string): Promise<AccessView> {
      return client.get(`/instances/${encodeURIComponent(instanceId)}/access`)
    },

    issueVpnGrant(
      reservationId: string,
      body: IssueVpnGrantPayload,
      idempotencyKey = createIdempotencyKey('vpn-grant'),
    ): Promise<IssuedAccessGrantView> {
      return client.post(
        `/reservations/${encodeURIComponent(reservationId)}/access-grants`,
        {
          kind: 'user_vpn',
          ...body,
        },
        { idempotencyKey },
      )
    },

    renderVpnConfig(grantId: string): Promise<RenderedConfigView> {
      return client.get(`/access-grants/${encodeURIComponent(grantId)}/config`)
    },

    revokeGrant(instanceId: string, grantId: string, reason = 'revoked'): Promise<GrantView> {
      return client.post(
        `/instances/${encodeURIComponent(instanceId)}/access/${encodeURIComponent(grantId)}/revoke`,
        { reason },
      )
    },

    extendInstance(
      instanceId: string,
      newEndIso: string,
      idempotencyKey = createIdempotencyKey('ins-extend'),
    ): Promise<InstanceView> {
      return client.post(
        `/instances/${encodeURIComponent(instanceId)}/extend`,
        { new_end: newEndIso },
        { idempotencyKey },
      )
    },

    suspendInstance(
      instanceId: string,
      idempotencyKey = createIdempotencyKey('ins-suspend'),
    ): Promise<OperationResponseView> {
      return client.post(`/instances/${encodeURIComponent(instanceId)}/suspend`, undefined, {
        idempotencyKey,
      })
    },

    resumeInstance(
      instanceId: string,
      idempotencyKey = createIdempotencyKey('ins-resume'),
    ): Promise<OperationResponseView> {
      return client.post(`/instances/${encodeURIComponent(instanceId)}/resume`, undefined, {
        idempotencyKey,
      })
    },

    resetInstance(
      instanceId: string,
      idempotencyKey = createIdempotencyKey('ins-reset'),
    ): Promise<OperationResponseView> {
      return client.post(`/instances/${encodeURIComponent(instanceId)}/reset`, undefined, {
        idempotencyKey,
      })
    },

    redeployNode(
      instanceId: string,
      nodeId: string,
      idempotencyKey = createIdempotencyKey('ins-redeploy'),
    ): Promise<OperationResponseView> {
      return client.post(
        `/instances/${encodeURIComponent(instanceId)}/nodes/${encodeURIComponent(nodeId)}/redeploy`,
        undefined,
        { idempotencyKey },
      )
    },

    teardownInstance(
      instanceId: string,
      reason = 'closeout',
      idempotencyKey = createIdempotencyKey('ins-teardown'),
    ): Promise<OperationResponseView> {
      return client.post(
        `/instances/${encodeURIComponent(instanceId)}/teardown`,
        { reason },
        { idempotencyKey },
      )
    },

    forceCleanupInstance(
      instanceId: string,
      reason: string,
      confirmId: string,
      idempotencyKey = createIdempotencyKey('ins-force-cleanup'),
    ): Promise<OperationResponseView> {
      return client.post(
        `/instances/${encodeURIComponent(instanceId)}/force-cleanup`,
        { reason, confirm: confirmId },
        { idempotencyKey },
      )
    },

    updateSharing(instanceId: string, users: string[]): Promise<SharingResponseView> {
      return client.put(`/instances/${encodeURIComponent(instanceId)}/sharing`, { users })
    },

    getJob(jobId: string): Promise<JobView> {
      return client.get(`/jobs/${encodeURIComponent(jobId)}`)
    },

    async waitForJob(jobId: string, timeoutMs = 15_000, intervalMs = 120): Promise<JobView> {
      const deadline = Date.now() + timeoutMs
      while (true) {
        const job = await client.get<JobView>(`/jobs/${encodeURIComponent(jobId)}`)
        if (job.status === 'succeeded' || job.status === 'failed') {
          return job
        }
        if (Date.now() >= deadline) {
          return job
        }
        await new Promise((r) => setTimeout(r, intervalMs))
      }
    },
  }
}

export const instancesApi = createInstancesApi()
