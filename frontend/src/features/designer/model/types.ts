// Shapes of the /api/v1 documents the designer reads and writes (T17 + T43 + T44 + T47 + T51).
// Topology documents are kept as open records: the server model is authoritative and fields the
// designer does not edit must survive a round trip untouched (so the content hash is stable).
import type { JsonSchemaSubset } from '../../../shell'

export const PORT_TYPES = ['data', 'management', 'mirror', 'tunnel', 'access', 'telemetry'] as const
export type PortType = (typeof PORT_TYPES)[number]

export const LINK_TYPES = [
  'l2_segment',
  'routed',
  'inline_forwarding',
  'tap_mirror',
  'oob_management',
  'encrypted_site_to_site',
] as const
export type LinkType = (typeof LINK_TYPES)[number]

export const PLANES = ['management', 'control', 'lab_data', 'access', 'evidence', 'external_poc'] as const
export type Plane = (typeof PLANES)[number]

export const NODE_ROLES = [
  'generator',
  'traffic_sink',
  'inline_dut',
  'passive_sensor',
  'endpoint',
  'application',
  'database',
  'jump_host',
  'collector',
  'access_gateway',
  'controller',
  'forwarding',
  'external_enclave',
] as const

export interface NodeDefinitionPin {
  id: string
  version: string
  digest: string
}

export interface TopoPort {
  id: string
  type: PortType
  speed_mbps?: number | null
  address?: string | null
  vlan?: number | null
  description?: string
  [k: string]: unknown
}

export interface TopoHealthCheck {
  name: string
  kind: string
  port?: number | null
  path?: string | null
  interval_seconds?: number
  timeout_seconds?: number
  [k: string]: unknown
}

export interface TopoNode {
  id: string
  type: string
  role: string
  plane: Plane
  label?: string
  definition?: NodeDefinitionPin | null
  component?: string | null
  image?: { name: string; version: string; kind?: string; checksum?: string | null } | null
  ports: TopoPort[]
  placement?: Record<string, unknown>
  config_schema?: string | null
  config?: Record<string, unknown>
  health_checks?: TopoHealthCheck[]
  control_class?: string | null
  os?: string | null
  range_owned?: boolean
  tags?: string[]
  [k: string]: unknown
}

export interface Endpoint {
  node: string
  port: string
}

export interface TopoLink {
  id: string
  type: LinkType
  plane: Plane
  endpoints: [Endpoint, Endpoint]
  bandwidth_mbps?: number | null
  subnet?: string | null
  vlan?: number | null
  inspection_required?: boolean
  description?: string
  [k: string]: unknown
}

export interface CanvasNoteDoc {
  id: string
  text: string
  x: number
  y: number
  width?: number | null
  height?: number | null
  color?: string | null
}

export interface LayoutDoc {
  nodes: Record<string, { x: number; y: number; extra?: Record<string, unknown> }>
  notes: CanvasNoteDoc[]
  view: Record<string, unknown>
}

export interface TopologyDoc {
  schema_version?: number
  name: string
  tenant?: string
  description?: string
  nodes: TopoNode[]
  links: TopoLink[]
  variables?: Record<string, unknown>
  expected_flows?: unknown[]
  egress?: unknown
  layout?: Partial<LayoutDoc>
  [k: string]: unknown
}

export interface Diagnostic {
  code: string
  severity: 'error' | 'warning' | 'info'
  message: string
  nodes: string[]
  links: string[]
  ports: string[]
  flow: string | null
  field?: string | null
}

export interface DiagnosticsView {
  ok: boolean
  error_count: number
  warning_count: number
  topology_hash: string | null
  diagnostics: Diagnostic[]
}

export interface ParamSpec {
  type: 'integer' | 'enum' | 'boolean'
  default: number | string | boolean
  description?: string
  unit?: string | null
  min?: number | null
  max?: number | null
  allowed?: (number | string)[] | null
}

/** T43 `/api/v1/definitions/palette` item. */
export interface DefinitionPaletteEntry {
  id: string
  definition_id: string
  version: string
  display_name: string
  category: string
  kind: string
  description: string
  icon?: { path: string; media_type: string } | null
  keywords: string[]
  ports: { id: string; type?: PortType; speed_mbps?: number | null; description?: string }[]
  parameter_schema: JsonSchemaSubset
  default_resources?: { vcpu?: number; memory_mb?: number; storage_gb?: number }
  health_checks?: TopoHealthCheck[]
  pin: NodeDefinitionPin
  scope: 'platform' | 'tenant' | string
}

export interface DefinitionPaletteCategory {
  category: string
  items: DefinitionPaletteEntry[]
}

export interface DefinitionPaletteResponse {
  categories: DefinitionPaletteCategory[]
  count: number
}

/** T43 `/api/v1/definitions` item (includes draft, in_review, approved, deprecated versions visible to caller). */
export interface DefinitionRecordView {
  id: string
  definition_id: string
  version: string
  display_name: string
  category: string
  kind: string
  description: string
  status: 'draft' | 'in_review' | 'approved' | 'deprecated' | string
  visibility: string
  scope: string
  digest: string
  package_digest: string
  ports: { id: string; type?: PortType; speed_mbps?: number | null; description?: string }[]
  parameter_schema: JsonSchemaSubset
  default_resources?: Record<string, unknown>
  health_checks?: TopoHealthCheck[]
  deprecation_reason?: string
  has_icon?: boolean
}

/** Legacy `/api/v1/catalog/components` entry (for inspecting legacy component-based template nodes). */
export interface LegacyComponentEntry {
  id: string
  display_name: string
  category: string
  icon: string
  description: string
  node_type: string
  role: string
  control_class: string | null
  status: string
  selectable: boolean
  port_types: string[]
  default_ports: { id: string; type?: PortType }[]
  config_schema: Record<string, ParamSpec>
  images: { name: string; version: string; kind: string; status: string }[]
  licence_required: boolean
}

export interface TemplateEntry {
  id: string
  version: number
  display_name: string
  category: string
  icon: string
  description: string
  control_class?: string | null
  safety_class: string
  definitions?: string[]
  variables: Record<string, ParamSpec>
}

export interface TemplatePreviewView {
  template_id: string
  template_version: number
  topology_hash: string
  node_count: number
  link_count: number
  topology: TopologyDoc
  validation: DiagnosticsView
}

export type ScenarioStatus = 'draft' | 'in_review' | 'approved' | 'archived' | string
export type ScenarioRight = 'view' | 'use' | 'edit' | string

export interface ScenarioSharingView {
  audience: 'private' | 'users' | 'tenant' | 'platform' | string
  right: ScenarioRight
  users: string[]
}

export interface ScenarioOriginView {
  kind: string
  id: string | null
  topology_hash: string | null
}

export interface ScenarioSummary {
  id: string
  tenant: string
  project: string | null
  owner: string
  title: string
  summary: string
  tags: string[]
  status: ScenarioStatus
  restore_status: ScenarioStatus | null
  version: number
  layout_version: number
  topology_id: string
  sharing: ScenarioSharingView
  right: ScenarioRight
  origin: ScenarioOriginView | null
  created_by: string
  created_at: string
  updated_at: string
}

export interface ScenarioView extends ScenarioSummary {
  draft_revision_id: string | null
  latest_approved_revision_id: string | null
  approved_number: number | null
  topology_hash: string
  topology: TopologyDoc
  layout: Partial<LayoutDoc>
  validation: DiagnosticsView | null
}

export interface ScenarioExportView {
  filename: string
  content_hash: string
  package: string
}

export interface RevisionView {
  id: string
  topology_id: string
  tenant: string
  status: 'draft' | 'approved' | 'rejected' | string
  number: number | null
  content_hash: string
  parent_revision_id: string | null
  submitted_by: string
  submitted_at: string
  updated_at: string
  comment: string
  decided_by?: string | null
  decided_at?: string | null
  decision_comment?: string
  topology?: TopologyDoc | null
  validation?: DiagnosticsView | null
}

export interface DiffChange {
  kind: 'added' | 'removed' | 'changed'
  entity: string
  ref: string
  field: string | null
  old: unknown
  new: unknown
}

export interface DiffView {
  old_revision_id: string
  new_revision_id: string
  is_empty: boolean
  summary: Record<string, number>
  changes: DiffChange[]
}

export interface InstanceSummary {
  id: string
  tenant?: string
  project?: string | null
  owner?: string
  title?: string
  scenario_id?: string | null
  revision_id?: string | null
  state: string
  window_start?: string | null
  window_end?: string | null
  expires_at?: string | null
  extensions?: number
  connection?: string | null
  reservation_id?: string
  range_id?: string | null
  nodes?: string[]
  shared_with?: string[]
  warnings?: string[]
  approval_rules?: string[]
  variables?: Record<string, unknown>
  created_by?: string
  created_at?: string
  updated_at?: string
  archived_at?: string | null
}

export interface InstanceView {
  id: string
  tenant: string
  project: string | null
  owner: string
  title: string
  scenario_id: string
  revision_id: string
  state: string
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

export type NodeStepState = 'pending' | 'running' | 'succeeded' | 'failed'

export interface NodeStatusView {
  node: string
  state: NodeStepState | string
  steps: number
  succeeded: number
  failed: number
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
}

export interface WorkflowRefView {
  id: string
  kind: string
  status: string
}

export interface InstanceStatusView {
  instance_id: string
  state: string
  window_start: string | null
  window_end: string | null
  nodes: NodeStatusView[]
  timeline: StepView[]
  workflow: WorkflowRefView | null
  operation_in_progress: string | null
}

export interface InstanceEventView {
  seq: number
  at: string
  kind: 'launch' | 'state' | 'node' | 'step' | 'operation' | 'expiry' | 'sharing' | 'access' | string
  name: string
  data: Record<string, unknown>
}

export interface InstanceEventListView {
  items: InstanceEventView[]
  count: number
  last_seq: number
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

export interface OperatorActionView {
  step_id: string
  operation: string
  code: string
  detail: string
  resource_ids?: string[]
}

export interface JobView {
  id: string
  kind: string
  status: 'queued' | 'running' | 'succeeded' | 'failed' | string
  subject_type: string
  subject_id: string
  requested_by: string
  created_at: string
  updated_at: string
  result?: Record<string, unknown> | null
  error?: Problem | null
}

export interface LaunchInstancePayload {
  scenario_id: string
  revision_id?: string | null
  window: { start: string; end: string }
  variables?: Record<string, unknown>
  connection?: string | null
  project?: string | null
  title?: string | null
}

export interface LaunchView {
  instance: InstanceView
  job: JobView
  replayed: boolean
}

export interface OperationView {
  instance: InstanceView
  job: JobView
}

export interface ConnectionProbeView {
  status: string
  reason: string
  latency_ms: number
  observed_at: string
}

export interface ConnectionView {
  id: string
  name: string
  connection_type: string
  scope?: string | null
  tenant?: string | null
  status?: string | null
  last_probe?: ConnectionProbeView | null
  can_manage?: boolean
}

export interface IntegrationMaintenanceView {
  enabled: boolean
  reason: string | null
  since: string | null
  by?: string | null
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
  maintenance: IntegrationMaintenanceView
  can_manage: boolean
}

export interface RangeSummary {
  id: string
  reservation_id: string
  state: string
  site: string
  updated_at: string
}

export interface ReservationSummary {
  id: string
  topology_revision_id: string
  state: string
}

export interface Problem {
  type?: string
  title?: string
  status?: number
  code: string
  detail?: string
  details?: Record<string, unknown>
}

// Run monitors (plan 10.4): what stopped or paused a run, and what the run controller did about
// it. Mirrors the server's `MonitorKind` and `Behaviour`; a drift-guard test
// (tests/web/test_designer_contract.py) fails when either side changes alone.
// `flag_drift` is retired but still appears in records written before T34, so it stays listed.
export const MONITOR_KINDS = [
  'traffic_path',
  'target_health',
  'telemetry_loss',
  'clock_drift',
  'config_drift',
  'evidence_store',
] as const
export type MonitorKind = (typeof MONITOR_KINDS)[number]

export const MONITOR_BEHAVIOURS = [
  'stop_revoke_isolate',
  'stop_invalidate',
  'pause_invalidate',
  'flag_drift',
] as const
export type MonitorBehaviour = (typeof MONITOR_BEHAVIOURS)[number]
