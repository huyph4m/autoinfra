import type {
  EffectivePermissionView,
  EffectivePermissionsResponse,
  UserView,
} from '../../shell'

export type { EffectivePermissionView, EffectivePermissionsResponse, UserView }

export type AdminScopeMode = 'tenant' | 'platform'

// ----------------------------------------------------------------------------- Users & Sessions

export interface IssuedTokenView {
  user_id: string
  purpose: string
  expires_at: string
  token: string | null
}

export interface InvitedUserResponse {
  user: UserView
  invitation: IssuedTokenView
}

export interface InviteUserPayload {
  login: string
  display_name: string
  email?: string | null
  tenants?: string[] | null
  platform_admin?: boolean
}

export interface UpdateUserPayload {
  display_name?: string
  email?: string | null
  tenants?: string[]
  platform_admin?: boolean
}

export interface UserSessionView {
  id: string
  user_id: string
  created_at: string
  last_active_at: string
  absolute_expires_at: string
  revoked_at: string | null
}

export interface RevokedSessionsView {
  revoked: number
}

// ----------------------------------------------------------------------------- RBAC

export interface PermissionSpecView {
  id: string
  area: string
  description: string
  restricted: boolean
}

export interface PermissionAreaView {
  area: string
  permissions: PermissionSpecView[]
}

export interface PermissionCatalogResponse {
  areas: PermissionAreaView[]
  count: number
}

export type RoleKind = 'builtin_platform' | 'builtin_range' | 'custom'

export interface RoleView {
  id: string
  kind: RoleKind
  tenant: string | null
  version: number | null
  description: string
  permissions: string[]
  conditional_permissions: string[]
  content_hash: string
  editable: boolean
  created_by: string | null
  created_at: string | null
}

export interface CreateRolePayload {
  id: string
  description: string
  permissions: string[]
}

export interface UpdateRolePayload {
  description?: string
  permissions?: string[]
  expected_version?: number
}

export type AssignmentScope = 'platform' | 'tenant' | 'project'

export interface AssignmentView {
  id: string
  user_id: string
  role: string
  scope: AssignmentScope
  tenant: string | null
  project: string | null
  active: boolean
  role_hash: string
  created_by: string
  created_at: string
  revoked_at: string | null
  revoked_by: string | null
}

export interface AssignRolePayload {
  user_id: string
  role: string
  scope: AssignmentScope
  tenant?: string | null
  project?: string | null
}

export interface EffectiveWithProjectsResponse extends EffectivePermissionsResponse {
  project_assignments: AssignmentView[]
}

// ----------------------------------------------------------------------------- Connections

export interface ConnectionSettingSpec {
  name: string
  kind: 'string' | 'integer' | 'boolean' | string
  required: boolean
  default: string | number | boolean | null
  description: string
  choices: string[]
  is_endpoint: boolean
}

export interface ConnectionTypeView {
  connection_type: string
  label: string
  description: string
  requires_credential: boolean
  supports_tls: boolean
  settings: ConnectionSettingSpec[]
}

export interface ConnectionTypeListResponse {
  types: ConnectionTypeView[]
}

export interface ConnectionProbeView {
  status: 'healthy' | 'degraded' | 'down' | 'unknown' | string
  reason: string
  latency_ms: number
  observed_at: string
}

export interface ConnectionView {
  id: string
  name: string
  connection_type: string
  scope: 'tenant' | 'platform' | string | null
  tenant: string | null
  shared_with: string[] | null
  description: string | null
  endpoint: string | null
  settings: Record<string, string | number | boolean> | null
  credential_ref: string | null
  secret_version: number | null
  tls_verify: boolean | null
  ca_ref: string | null
  status: 'enabled' | 'disabled' | string | null
  owner: string | null
  revision: number | null
  created_at: string | null
  updated_at: string | null
  last_probe: ConnectionProbeView | null
  can_manage: boolean
}

export interface CreateConnectionPayload {
  name: string
  connection_type: string
  scope?: 'tenant' | 'platform'
  endpoint?: string | null
  settings?: Record<string, unknown>
  credential_ref?: string | null
  tls_verify?: boolean
  ca_ref?: string | null
  description?: string
  shared_with?: string[]
}

export interface UpdateConnectionPayload {
  revision?: number | null
  name?: string
  description?: string
  endpoint?: string | null
  settings?: Record<string, unknown>
  tls_verify?: boolean
  ca_ref?: string | null
  clear_ca_ref?: boolean
  shared_with?: string[]
}

export interface ConnectionUsageItem {
  kind: string
  id: string
  name: string
  tenant?: string | null
}

export interface ConnectionUsageResponse {
  used_by: ConnectionUsageItem[]
  count: number
}

// ----------------------------------------------------------------------------- Integration Health

export interface MaintenanceView {
  enabled: boolean
  reason: string | null
  since: string | null
  by: string | null
}

export interface IntegrationView {
  id: string
  kind: string
  name: string
  connection_type: string | null
  scope: string | null
  status: string
  availability: string
  reason: string
  observed_status: string
  observed_reason: string
  latency_ms: number
  last_checked_at: string | null
  next_check_at: string | null
  status_since: string | null
  consecutive_failures: number
  detail: Record<string, string | number | boolean>
  maintenance: MaintenanceView
  can_manage: boolean
}

export interface IntegrationSampleView {
  seq: number
  observed_at: string
  observed_status: string
  status: string
  reason: string
  latency_ms: number
}

export interface IntegrationHistoryResponse {
  items: IntegrationSampleView[]
  count: number
}

// ----------------------------------------------------------------------------- Node Definitions & Templates

export interface DefinitionFileEntry {
  path: string
  size: number
  digest: string
}

export interface DefinitionRecordView {
  id: string
  definition_id: string
  version: string
  display_name: string
  category: string
  kind: string
  description: string
  status: 'draft' | 'in_review' | 'approved' | 'deprecated' | string
  visibility: 'private' | 'shared' | 'tenant' | 'platform' | string
  scope: 'platform' | 'tenant' | string
  digest: string
  package_digest: string
  ports: Array<Record<string, unknown>>
  parameter_schema: Record<string, unknown>
  default_resources: Record<string, unknown>
  health_checks: Array<Record<string, unknown>>
  author: string
  submitted_by: string | null
  approved_by: string | null
  deprecated_by: string | null
  deprecation_reason: string
  created_at: string
  updated_at: string
  has_icon: boolean
  files?: DefinitionFileEntry[]
  engine?: Record<string, unknown>
}

export interface RegisterDefinitionPayload {
  manifest: Record<string, unknown>
  files: Record<string, string>
  icon_base64?: string | null
  visibility?: 'private' | 'shared' | 'tenant'
  shared_with?: string[]
}

export interface ScreeningDiagnostic {
  code: string
  message: string
  path?: string | null
  line?: number | null
  limit?: number | null
  findings?: Array<{ code: string; message: string; path?: string | null }>
}

export interface PlatformTemplateEntry {
  id: string
  display_name: string
  category: string
  version: number
  description: string
  definitions: string[]
  status: 'approved' | 'deprecated' | string
  deprecated_by: string | null
  deprecated_at: string | null
  deprecation_reason: string
}

// ----------------------------------------------------------------------------- VPN Sessions

export interface VpnSessionView {
  id: string
  user: string
  instance_id: string
  connected: boolean
  connected_since: string | null
  last_seen: string | null
  issued_at: string
  expires_at: string
  rx_bytes: number
  tx_bytes: number
  remote_endpoint: string | null
  gateway_readable: boolean
}

// ----------------------------------------------------------------------------- Audit Log

export interface AuditEventPayload {
  id: string
  timestamp: string
  actor: string
  action: string
  subject_type: string
  subject_id: string
  tenant: string | null
  correlation_id: string
  outcome: 'success' | 'denied' | 'failure' | string
  details: Record<string, unknown>
}

export interface AuditRecordView {
  sequence: number
  record_hash: string
  previous_hash: string
  event: AuditEventPayload
}

export interface AuditPageResponse {
  items: AuditRecordView[]
  count: number
  total: number
  limit: number
  offset: number
  next_offset: number | null
  next_after_sequence: number | null
}
