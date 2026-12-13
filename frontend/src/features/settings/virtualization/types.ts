import type { ListResponse } from '../../../shell'

export type PlatformKind = 'vcenter' | 'simulated'
export type PlatformSource = 'inventory_site' | 'connection'
export type PlatformStatus =
  | 'ok'
  | 'stale'
  | 'unreachable'
  | 'auth_failed'
  | 'not_opted_in'
  | 'disabled'
  | 'no_data'
export type PlatformVisibility = 'platform_admins' | 'shared' | 'all_tenants'

export type WizardCredentialMode = 'reference' | 'new'

export interface PlatformTypeView {
  kind: PlatformKind
  name: string
  description: string
  connection_type: string
  icon: string
  supports_tls: boolean
  requires_credential: boolean
}

export interface PlatformTypeList {
  types: PlatformTypeView[]
}

export interface MetricGroupsView {
  capacity: boolean
  vm_inventory: boolean
  utilization_history: boolean
  alarms_and_events: boolean
}

export interface PlatformProbeView {
  ok: boolean
  status: string
  reason: string
  latency_ms: number
  product_version: string | null
  api_type: string | null
  simulated: boolean
  observed_at: string
}

export interface PlatformView {
  id: string
  name: string
  kind: PlatformKind
  source: PlatformSource
  connection_id: string | null
  linked_site: string | null
  endpoint: string
  visibility: PlatformVisibility
  shared_with: string[]
  polling_interval_seconds: number
  uses_default_interval: boolean
  metric_groups: MetricGroupsView
  enabled: boolean
  real_vcenter_opted_in: boolean
  simulated: boolean
  status: PlatformStatus
  last_poll_at: string | null
  last_poll_duration_ms: number | null
  last_good_poll_at: string | null
  missed_polls: number
  last_error_code: string | null
  product_version: string | null
  last_probe: PlatformProbeView | null
  has_data: boolean
  cluster_count: number
  host_count: number
  connected_host_count: number
  datastore_count: number
  vm_count: number
  running_vm_count: number
  deletable: boolean
  revision: number
  created_at: string
  updated_at: string
  created_by: string
}

export type PlatformList = ListResponse<PlatformView>

export interface PlatformPollView {
  platform: PlatformView
  succeeded: boolean
  polled_at: string
  duration_ms: number
  error_code: string | null
  partial: boolean
  cluster_count: number
  host_count: number
  datastore_count: number
  vm_count: number
  running_vm_count: number
}

export interface ProbeCandidateRequest {
  kind: PlatformKind
  connection_id?: string | null
  endpoint?: string | null
  credential_ref?: string | null
  username?: string | null
  tls_verify?: boolean
  ca_ref?: string | null
  real_vcenter_opted_in?: boolean
  simulated?: boolean | null
  timeout_seconds?: number | null
}

export interface CreatePlatformRequest {
  name: string
  kind: PlatformKind
  connection_id: string
  linked_site?: string | null
  visibility: PlatformVisibility
  shared_with: string[]
  polling_interval_seconds?: number | null
  metric_groups: MetricGroupsView
  real_vcenter_opted_in: boolean
  confirm_endpoint: string
}

export interface UpdatePlatformRequest {
  revision?: number
  name?: string
  linked_site?: string | null
  clear_linked_site?: boolean
  visibility?: PlatformVisibility
  shared_with?: string[]
  polling_interval_seconds?: number | null
  use_default_polling_interval?: boolean
  metric_groups?: MetricGroupsView
}

export interface PlatformConnectionSummary {
  id: string
  name: string
  connection_type: string
  scope: string | null
  endpoint: string | null
  settings: Record<string, string | number | boolean> | null
  credential_ref: string | null
  tls_verify: boolean | null
  ca_ref: string | null
  status: string | null
}

export type PlatformConnectionList = ListResponse<PlatformConnectionSummary>

export interface CreatePlatformConnectionInput {
  name: string
  connection_type: string
  endpoint: string
  username: string
  credential_ref: string
  tls_verify: boolean
  ca_ref: string | null
  shared_with: string[]
  description?: string
}

export interface WriteEncryptedSecretInput {
  ref: string
  username: string
  password: string
}

export interface SecretWriteStatusView {
  ref: string
  version?: number
  resolved?: boolean
  store?: string
}

export type ProbeUiState =
  | {
      kind: 'passed'
      fingerprint: string
      outcome: PlatformProbeView
    }
  | {
      kind: 'failed'
      fingerprint: string
      status: string
      code: string
      message: string
    }
