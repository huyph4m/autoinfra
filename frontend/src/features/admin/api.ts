import {
  type ApiClient,
  type ListParams,
  type QueryParams,
  apiClient,
  createIdempotencyKey,
} from '../../shell'
import type {
  AdminScopeMode,
  AssignRolePayload,
  AssignmentView,
  AuditPageResponse,
  ConnectionProbeView,
  ConnectionTypeListResponse,
  ConnectionUsageResponse,
  ConnectionView,
  CreateConnectionPayload,
  CreateRolePayload,
  DefinitionRecordView,
  EffectiveWithProjectsResponse,
  IntegrationHistoryResponse,
  IntegrationView,
  InviteUserPayload,
  InvitedUserResponse,
  IssuedTokenView,
  PermissionCatalogResponse,
  PlatformTemplateEntry,
  RegisterDefinitionPayload,
  RevokedSessionsView,
  RoleView,
  UpdateConnectionPayload,
  UpdateRolePayload,
  UpdateUserPayload,
  UserSessionView,
  UserView,
  VpnSessionView,
} from './types'

export function createAdminApi(client: ApiClient = apiClient) {
  return {
    // ------------------------------------------------------------------------- Users & Auth Tokens
    listUsers: (params?: ListParams & { scope?: AdminScopeMode; status?: string; platform_admin?: boolean }) =>
      client.list<UserView>('/users', params),

    inviteUser: (body: InviteUserPayload, scope: AdminScopeMode = 'tenant') =>
      client.post<InvitedUserResponse>('/users', body, {
        query: scope === 'platform' ? { scope: 'platform' } : undefined,
        idempotencyKey: createIdempotencyKey('invite-user'),
      }),

    updateUser: (userId: string, body: UpdateUserPayload, scope: AdminScopeMode = 'tenant') =>
      client.patch<UserView>(`/users/${encodeURIComponent(userId)}`, body, {
        query: scope === 'platform' ? { scope: 'platform' } : undefined,
      }),

    disableUser: (userId: string, scope: AdminScopeMode = 'tenant') =>
      client.post<UserView>(`/users/${encodeURIComponent(userId)}/disable`, undefined, {
        query: scope === 'platform' ? { scope: 'platform' } : undefined,
      }),

    enableUser: (userId: string, scope: AdminScopeMode = 'tenant') =>
      client.post<UserView>(`/users/${encodeURIComponent(userId)}/enable`, undefined, {
        query: scope === 'platform' ? { scope: 'platform' } : undefined,
      }),

    resetCredentials: (userId: string, scope: AdminScopeMode = 'tenant') =>
      client.post<IssuedTokenView>(`/users/${encodeURIComponent(userId)}/reset-credentials`, undefined, {
        query: scope === 'platform' ? { scope: 'platform' } : undefined,
        idempotencyKey: createIdempotencyKey('reset-creds'),
      }),

    listUserSessions: (userId: string, scope: AdminScopeMode = 'tenant', params?: ListParams) =>
      client.list<UserSessionView>(`/users/${encodeURIComponent(userId)}/sessions`, {
        ...params,
        ...(scope === 'platform' ? { scope: 'platform' } : {}),
      }),

    revokeAllUserSessions: (userId: string, scope: AdminScopeMode = 'tenant') =>
      client.delete<RevokedSessionsView>(`/users/${encodeURIComponent(userId)}/sessions`, undefined, {
        query: scope === 'platform' ? { scope: 'platform' } : undefined,
      }),

    revokeUserSession: (userId: string, sessionId: string, scope: AdminScopeMode = 'tenant') =>
      client.delete<void>(
        `/users/${encodeURIComponent(userId)}/sessions/${encodeURIComponent(sessionId)}`,
        undefined,
        {
          query: scope === 'platform' ? { scope: 'platform' } : undefined,
          responseType: 'void',
        },
      ),

    acceptInvitation: (token: string, password: string) =>
      client.post<UserView>(
        '/auth/accept-invitation',
        { token, password },
        { skipAuthRedirect: true },
      ),

    completeReset: (token: string, password: string) =>
      client.post<UserView>(
        '/auth/complete-reset',
        { token, password },
        { skipAuthRedirect: true },
      ),

    // ------------------------------------------------------------------------- RBAC
    getPermissionCatalog: () => client.get<PermissionCatalogResponse>('/rbac/permissions'),

    getMyEffectivePermissions: () =>
      client.get<EffectiveWithProjectsResponse>('/auth/me/effective-permissions'),

    listRoles: (params?: ListParams & { kind?: string; scope?: AdminScopeMode; tenant?: string }) =>
      client.list<RoleView>('/rbac/roles', params),

    createRole: (body: CreateRolePayload, opts?: { scope?: AdminScopeMode; tenant?: string }) =>
      client.post<RoleView>('/rbac/roles', body, {
        query: opts?.scope === 'platform' ? { scope: 'platform', tenant: opts.tenant } : undefined,
        idempotencyKey: createIdempotencyKey('create-role'),
      }),

    updateRole: (
      roleId: string,
      body: UpdateRolePayload,
      opts?: { scope?: AdminScopeMode; tenant?: string },
    ) =>
      client.put<RoleView>(`/rbac/roles/${encodeURIComponent(roleId)}`, body, {
        query: opts?.scope === 'platform' ? { scope: 'platform', tenant: opts.tenant } : undefined,
      }),

    deleteRole: (roleId: string, opts?: { scope?: AdminScopeMode; tenant?: string }) =>
      client.delete<void>(`/rbac/roles/${encodeURIComponent(roleId)}`, undefined, {
        query: opts?.scope === 'platform' ? { scope: 'platform', tenant: opts.tenant } : undefined,
        responseType: 'void',
      }),

    listRoleVersions: (
      roleId: string,
      opts?: { scope?: AdminScopeMode; tenant?: string; limit?: number; offset?: number },
    ) =>
      client.list<RoleView>(`/rbac/roles/${encodeURIComponent(roleId)}/versions`, {
        limit: opts?.limit ?? 25,
        offset: opts?.offset ?? 0,
        ...(opts?.scope === 'platform' ? { scope: 'platform', tenant: opts.tenant } : {}),
      }),

    listAssignments: (
      params?: ListParams & {
        user_id?: string
        role?: string
        kind?: string
        status?: 'active' | 'revoked' | 'all'
        scope?: AdminScopeMode
      },
    ) => client.list<AssignmentView>('/rbac/assignments', params),

    createAssignment: (body: AssignRolePayload, scope: AdminScopeMode = 'tenant') =>
      client.post<AssignmentView>('/rbac/assignments', body, {
        query: scope === 'platform' ? { scope: 'platform' } : undefined,
        idempotencyKey: createIdempotencyKey('assign-role'),
      }),

    revokeAssignment: (assignmentId: string, scope: AdminScopeMode = 'tenant') =>
      client.delete<void>(`/rbac/assignments/${encodeURIComponent(assignmentId)}`, undefined, {
        query: scope === 'platform' ? { scope: 'platform' } : undefined,
        responseType: 'void',
      }),

    getUserEffectivePermissions: (
      userId: string,
      opts?: { scope?: AdminScopeMode; tenant?: string },
    ) =>
      client.get<EffectiveWithProjectsResponse>(
        `/rbac/users/${encodeURIComponent(userId)}/effective-permissions`,
        opts?.scope === 'platform' ? { scope: 'platform', tenant: opts.tenant } : undefined,
      ),

    // ------------------------------------------------------------------------- Connections
    listConnectionTypes: () => client.get<ConnectionTypeListResponse>('/connection-types'),

    listConnections: (
      params?: ListParams & { connection_type?: string; status?: string; scope?: string },
    ) => client.list<ConnectionView>('/connections', params),

    getConnection: (connectionId: string) =>
      client.get<ConnectionView>(`/connections/${encodeURIComponent(connectionId)}`),

    createConnection: (body: CreateConnectionPayload) =>
      client.post<ConnectionView>('/connections', body, {
        idempotencyKey: createIdempotencyKey('create-conn'),
      }),

    updateConnection: (connectionId: string, body: UpdateConnectionPayload) =>
      client.patch<ConnectionView>(`/connections/${encodeURIComponent(connectionId)}`, body),

    disableConnection: (connectionId: string, revision?: number | null) =>
      client.post<ConnectionView>(
        `/connections/${encodeURIComponent(connectionId)}/disable`,
        revision ? { revision } : {},
      ),

    enableConnection: (connectionId: string, revision?: number | null) =>
      client.post<ConnectionView>(
        `/connections/${encodeURIComponent(connectionId)}/enable`,
        revision ? { revision } : {},
      ),

    testConnection: (connectionId: string, timeoutSeconds?: number) =>
      client.post<ConnectionProbeView>(
        `/connections/${encodeURIComponent(connectionId)}/test`,
        timeoutSeconds ? { timeout_seconds: timeoutSeconds } : {},
      ),

    rotateConnectionSecret: (
      connectionId: string,
      opts?: { revision?: number | null; credential_ref?: string | null },
    ) =>
      client.post<ConnectionView>(`/connections/${encodeURIComponent(connectionId)}/rotate`, {
        ...(opts?.revision ? { revision: opts.revision } : {}),
        ...(opts?.credential_ref ? { credential_ref: opts.credential_ref } : {}),
      }),

    getConnectionUsage: (connectionId: string) =>
      client.get<ConnectionUsageResponse>(`/connections/${encodeURIComponent(connectionId)}/usage`),

    deleteConnection: (connectionId: string) =>
      client.delete<void>(`/connections/${encodeURIComponent(connectionId)}`, undefined, {
        responseType: 'void',
      }),

    // ------------------------------------------------------------------------- Integration Health
    listIntegrations: (
      params?: ListParams & { kind?: string; status?: string; maintenance?: boolean },
    ) => client.list<IntegrationView>('/integrations', params),

    getIntegration: (integrationId: string) =>
      client.get<IntegrationView>(`/integrations/${encodeURIComponent(integrationId)}`),

    getIntegrationHistory: (integrationId: string, limit = 50) =>
      client.get<IntegrationHistoryResponse>(
        `/integrations/${encodeURIComponent(integrationId)}/history`,
        { limit },
      ),

    checkIntegrationNow: (integrationId: string) =>
      client.post<IntegrationView>(`/integrations/${encodeURIComponent(integrationId)}/check`),

    setIntegrationMaintenance: (integrationId: string, enabled: boolean, reason?: string | null) =>
      client.put<IntegrationView>(
        `/integrations/${encodeURIComponent(integrationId)}/maintenance`,
        {
          enabled,
          reason: enabled && reason ? reason : null,
        },
      ),

    // ------------------------------------------------------------------------- Node Definitions & Templates
    listDefinitions: (params?: ListParams & { status?: string }) =>
      client.list<DefinitionRecordView>('/definitions', params),

    getDefinition: (recordId: string) =>
      client.get<DefinitionRecordView>(`/definitions/${encodeURIComponent(recordId)}`),

    getDefinitionReadme: (recordId: string) =>
      client.get<string>(`/definitions/${encodeURIComponent(recordId)}/readme`, undefined, {
        responseType: 'text',
      }),

    registerDefinition: (body: RegisterDefinitionPayload) =>
      client.post<DefinitionRecordView>('/definitions', body),

    importDefinitionArchive: (
      archiveBytes: ArrayBuffer | Uint8Array | Blob,
      visibility: 'private' | 'shared' | 'tenant' = 'tenant',
    ) =>
      client.post<DefinitionRecordView>('/definitions/import', undefined, {
        query: { visibility },
        headers: { 'Content-Type': 'application/zip' },
        rawBody: archiveBytes as BodyInit,
      }),

    submitDefinition: (recordId: string) =>
      client.post<DefinitionRecordView>(`/definitions/${encodeURIComponent(recordId)}/submit`),

    approveDefinition: (recordId: string) =>
      client.post<DefinitionRecordView>(`/definitions/${encodeURIComponent(recordId)}/approve`),

    deprecateDefinition: (recordId: string, reason = '') =>
      client.post<DefinitionRecordView>(`/definitions/${encodeURIComponent(recordId)}/deprecate`, {
        reason,
      }),

    exportDefinitionArchive: (recordId: string) =>
      client.get<Blob>(`/definitions/${encodeURIComponent(recordId)}/export`, undefined, {
        responseType: 'blob',
      }),

    listPlatformTemplates: (
      params?: ListParams & { category?: string; include_deprecated?: boolean },
    ) => client.list<PlatformTemplateEntry>('/templates', params),

    deprecatePlatformTemplate: (templateId: string, reason = '') =>
      client.post<PlatformTemplateEntry>(`/templates/${encodeURIComponent(templateId)}/deprecate`, {
        reason,
      }),

    // ------------------------------------------------------------------------- VPN Sessions
    listVpnSessions: (
      params?: ListParams & { instance_id?: string; user?: string; connected?: boolean },
    ) => client.list<VpnSessionView>('/vpn/sessions', params),

    revokeVpnSession: (sessionId: string, reason: string) =>
      client.post<VpnSessionView>(`/vpn/sessions/${encodeURIComponent(sessionId)}/revoke`, {
        reason,
      }),

    // ------------------------------------------------------------------------- Audit Log
    queryAudit: (
      params?: QueryParams & {
        limit?: number
        offset?: number
        sort?: string
        q?: string
        actor?: string
        action?: string
        subject_type?: string
        subject_id?: string
        correlation_id?: string
        start?: string
        end?: string
        after_sequence?: number
      },
    ) => client.get<AuditPageResponse>('/audit', params),
  }
}

export const adminApi = createAdminApi()
