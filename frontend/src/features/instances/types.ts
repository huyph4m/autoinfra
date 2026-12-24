import type { ListParams, ListResponse } from '../../shell'

export const INSTANCE_STREAM_EVENT_TYPES = [
  'launch',
  'state',
  'node',
  'step',
  'operation',
  'expiry',
  'sharing',
  'access',
] as const

export type InstanceState =
  | 'launching'
  | 'provisioning'
  | 'configuring'
  | 'readiness_verification'
  | 'active'
  | 'suspended'
  | 'expiring'
  | 'degraded'
  | 'failed'
  | 'teardown'
  | 'archived'
  | string

export interface InstanceView {
  id: string
  tenant: string
  project: string | null
  owner: string
  title: string
  scenario_id: string
  revision_id: string
  state: InstanceState
  window_start: string | null
  window_end: string | null
  expires_at: string | null
  extensions: number
  connection: string | null
  reservation_id: string
  range_id: string | null
  nodes: string[]
  shared_with: string[]
  warnings: string[]
  approval_rules: string[]
  variables: Record<string, unknown>
  created_by: string
  created_at: string
  updated_at: string
  archived_at: string | null
}

export type NodeProgressState = 'pending' | 'running' | 'succeeded' | 'failed' | string

export type ComponentKind =
  | 'node'
  | 'link'
  | 'access'
  | 'telemetry'
  | 'readiness'
  | 'platform'
  | string

export interface StageProgressView {
  stage: string
  order: number
  status: NodeProgressState
  steps: number
  succeeded: number
  running: number
  failed: number
  pending: number
  started_at: string | null
  updated_at: string | null
  duration_seconds: number | null
  error_code: string | null
}

export interface ComponentStatusView {
  id: string
  name: string
  kind: ComponentKind
  state: NodeProgressState
  node_type: string | null
  role: string | null
  plane: string | null
  image: string | null
  definition_id: string | null
  definition_version: string | null
  current_stage: string | null
  current_operation: string | null
  steps: number
  succeeded: number
  running: number
  failed: number
  pending: number
  progress_percent: number
  started_at: string | null
  updated_at: string | null
  duration_seconds: number | null
  error_code: string | null
  operator_action: string | null
  stages: StageProgressView[]
  step_ids: string[]
  connected_to: string[]
}

export interface NodeStatusView {
  node: string
  state: NodeProgressState
  steps: number
  succeeded: number
  failed: number
  current_stage?: string | null
  current_operation?: string | null
  error_code?: string | null
  node_type?: string | null
  role?: string | null
  plane?: string | null
}

export interface StepView {
  step_id: string
  stage: string
  operation: string
  target: string | null
  status: string
  attempts: number
  started_at: string | null
  updated_at: string | null
  error_code: string | null
  family?: string | null
  component_id?: string | null
  duration_seconds?: number | null
  operator_action?: string | null
}

export interface WorkflowView {
  id: string
  kind: string
  status: string
}

export interface InstanceStatusView {
  instance_id: string
  state: InstanceState
  window_start: string | null
  window_end: string | null
  nodes: NodeStatusView[]
  timeline: StepView[]
  workflow: WorkflowView | null
  operation_in_progress: string | null
  stages?: StageProgressView[]
  components?: ComponentStatusView[]
}

export interface InstanceCustomizationsResponse {
  instance_id: string
  reservation_id: string
  count: number
  items: Array<{
    execution_id: string
    reservation_id: string
    instance_id: string | null
    tenant: string
    node_id: string
    definition_id: string
    definition_version: string
    definition_digest: string
    mode: string
    os_family: string
    transport: string
    status: string
    started_at: string
    finished_at: string
    duration_ms: number
    interpreter: string | null
    ai_provider: string | null
    ai_model: string | null
    plan_digest: string | null
    steps: Array<{
      step_id: string
      title: string
      phase: string
      status: string
      exit_code: number
      stdout: string
      stderr: string
      verified: boolean
      duration_ms: number
      changes: string[]
    }>
    ai_turns: Array<{
      iteration: number
      phase: string
      summary: string
      planned_step_ids: string[]
      applied_step_ids: string[]
      verified_step_ids: string[]
      status: string
    }>
    summary: string
    error_code: string | null
    error_message: string | null
  }>
}

export interface InstanceEventView {
  seq: number
  at: string
  kind: string
  name: string
  data: Record<string, unknown>
}

export interface ExecutionView {
  id: string
  kind: string
  status: string
  outcome: 'running' | 'succeeded' | 'failed' | string
  actor: string
  started_at: string
  finished_at: string | null
  duration_seconds: number | null
  steps: number
  error_code: string | null
  parameters: Record<string, string>
}

export interface RouteEntryView {
  target: string
  prefix: string
}

export interface GrantView {
  id: string
  identity: string
  role: string
  protocol: 'wireguard' | 'openvpn' | string
  status: string
  targets: string[]
  routes: RouteEntryView[]
  client_address: string
  public_key: string
  credential_refs: Record<string, string>
  issued_at: string
  expires_at: string
  open_sessions: number
}

export interface AddressView {
  kind: string
  purpose: string
  value: string
  plane: string | null
}

export interface ConsoleView {
  node: string
  reference: string
}

export interface AccessView {
  instance_id: string
  state: InstanceState
  expires_at: string | null
  grants: GrantView[]
  jump_hosts: string[]
  addresses: AddressView[]
  consoles: ConsoleView[]
}

export interface RenderedConfigView {
  grant_id: string
  protocol: string
  filename: string
  client_config: string
  routes: string[]
  content_hash: string
}

export interface IssuedAccessGrantView {
  id: string
  reservation_id: string
  identity: string
  role: string
  kind: string
  protocol: string
  targets: string[]
  routes: Array<Record<string, unknown>>
  client_address: string
  status: string
  issued_at: string
  expires_at: string
  revoked_at: string | null
  bandwidth_limit_mbps: number
}

export interface JobView {
  id: string
  kind: string
  status: 'queued' | 'running' | 'succeeded' | 'failed'
  subject_type: string
  subject_id: string
  requested_by: string
  created_at: string
  updated_at: string
  result: Record<string, unknown> | null
  error: {
    code: string
    detail: string
    details?: Record<string, unknown>
  } | null
}

export interface OperationResponseView {
  instance: InstanceView
  job: JobView
}

export interface SharingResponseView {
  instance: InstanceView
}

export interface InstanceListQuery extends ListParams {
  state?: string
  owner?: string
  scenario_id?: string
  expiring_within_minutes?: number
}

export type InstanceListResponse = ListResponse<InstanceView>
export type ExecutionListResponse = ListResponse<ExecutionView>

/** Minimal run fields shown on a range (`GET /runs`, filtered client-side by range). */
export interface RangeRunRow {
  id: string
  state: string
  range_id: string | null
  reservation_id: string
  test_case: { test_case_id?: string }
  approvals: unknown[]
  approval_required_roles: string[]
  result: { validity?: string } | null
  created_at: string
}
