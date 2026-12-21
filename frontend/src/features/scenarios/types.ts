import type { ListParams, ListResponse } from '../../shell'

export type ScenarioStatus = 'draft' | 'in_review' | 'approved' | 'archived'
export type ScenarioFilterStatus = ScenarioStatus | 'all' | ''
export type ScenarioAudience = 'private' | 'users' | 'tenant' | 'platform'
export type ScenarioRight = 'view' | 'use' | 'edit'

export interface SharingSpec {
  audience: ScenarioAudience
  right: ScenarioRight
  users: string[]
}

export interface OriginView {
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
  sharing: SharingSpec
  right: ScenarioRight
  origin: OriginView | null
  created_by: string
  created_at: string
  updated_at: string
}

export interface DiagnosticEntry {
  code?: string
  severity?: 'error' | 'warning' | 'info' | string
  message?: string
  node_id?: string | null
  link_id?: string | null
  field?: string | null
  port_id?: string | null
  [key: string]: unknown
}

export interface DiagnosticsView {
  ok: boolean
  error_count: number
  warning_count: number
  topology_hash: string | null
  diagnostics: DiagnosticEntry[]
}

export interface TopologyNodeSummary {
  id: string
  type?: string
  role?: string
  plane?: string
  label?: string
  component?: string
  definition?: {
    id: string
    version: string | number
    digest?: string
  }
  ports?: Array<{ id: string; type?: string }>
  config?: Record<string, unknown>
}

export interface TopologyLinkSummary {
  id: string
  type?: string
  plane?: string
  endpoints?: Array<{ node: string; port: string }>
}

export interface TopologyData {
  name?: string
  tenant?: string
  description?: string
  nodes?: TopologyNodeSummary[]
  links?: TopologyLinkSummary[]
  expected_flows?: Array<Record<string, unknown>>
  egress?: Record<string, unknown>
  variables?: Record<string, unknown>
  [key: string]: unknown
}

export interface ScenarioView extends ScenarioSummary {
  draft_revision_id: string | null
  latest_approved_revision_id: string | null
  approved_number: number | null
  topology_hash: string
  topology: TopologyData
  layout: Record<string, unknown>
  validation: DiagnosticsView | null
}

export interface ExportView {
  filename: string
  content_hash: string
  package: string
}

export interface RevisionView {
  id: string
  topology_id: string
  tenant: string
  status: string
  number: number | null
  content_hash: string
  parent_revision_id: string | null
  submitted_by: string
  submitted_at: string
  updated_at: string
  comment: string
  decided_by: string | null
  decided_at: string | null
  decision_comment: string
  validation: DiagnosticsView | null
  topology?: TopologyData | null
}

export type DiffChangeKind = 'added' | 'removed' | 'changed'
export type DiffEntityKind =
  | 'topology'
  | 'node'
  | 'port'
  | 'link'
  | 'flow'
  | 'egress_rule'
  | 'variable'
  | string

export interface DiffChange {
  kind: DiffChangeKind
  entity: DiffEntityKind
  ref: string
  field?: string | null
  old?: unknown
  new?: unknown
}

export interface DiffView {
  old_revision_id: string
  new_revision_id: string
  is_empty: boolean
  summary: Record<string, number>
  changes: DiffChange[]
}

export interface TemplateParamSpec {
  type: 'integer' | 'enum' | 'boolean'
  default: number | string | boolean
  description?: string
  unit?: string | null
  min?: number | null
  max?: number | null
  allowed?: Array<number | string> | null
}

export interface TemplateGalleryEntry {
  id: string
  version: number
  display_name: string
  category: string
  icon: string
  description: string
  control_class: string | null
  safety_class: string
  definitions: string[]
  variables: Record<string, TemplateParamSpec>
}

export interface TemplatePreviewView {
  template_id: string
  template_version: number
  topology_hash: string
  node_count: number
  link_count: number
  topology: TopologyData
  validation: DiagnosticsView
}

export interface TemplateScenarioView extends ScenarioView {
  template_id: string
  template_version: number
}

export interface ConnectionOption {
  id: string
  name: string
  connection_type: string
  status?: string | null
  scope?: string | null
  last_probe?: {
    status: string
    reason: string
    latency_ms: number
    observed_at: string
  } | null
}

export interface RelatedInstanceSummary {
  id: string
  title: string
  owner: string
  scenario_id: string
  revision_id: string
  state: string
  window_start: string | null
  window_end: string | null
  expires_at: string | null
  extensions: number
  connection: string | null
  created_at: string
}

export interface JobStatusView {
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

export interface LaunchInstancePayload {
  scenario_id: string
  revision_id?: string | null
  window: {
    start: string
    end: string
  }
  variables?: Record<string, unknown>
  connection?: string | null
  project?: string | null
  title?: string | null
}

export interface LaunchInstanceResponse {
  instance: RelatedInstanceSummary
  job: JobStatusView
  replayed: boolean
}

export interface ScenarioListQuery extends ListParams {
  owner?: string
  status?: string
  tag?: string
  project?: string
}

export type ScenarioListResponse = ListResponse<ScenarioSummary>
export type TemplateListResponse = ListResponse<TemplateGalleryEntry>
export type RevisionListResponse = ListResponse<RevisionView>
export type ConnectionListResponse = ListResponse<ConnectionOption>
export type RelatedInstanceListResponse = ListResponse<RelatedInstanceSummary>

// ---------------------------------------------------------------------------
// Custom Nodes & In-OS Customization (Option 1: Pre-Script, Option 2: AI Agent)
// ---------------------------------------------------------------------------

export type OsCustomizationMode = 'none' | 'pre_script' | 'ai_agent'
export type GuestOsFamily = 'linux' | 'windows'
export type ScriptInterpreter = 'bash' | 'sh' | 'powershell' | 'cloud_init'
export type AiProviderMode = 'deterministic' | 'live_llm'
export type AiCapability =
  | 'packages'
  | 'services'
  | 'users'
  | 'files'
  | 'firewall'
  | 'hardening'
  | 'networking'
  | 'observability'
  | 'web_app'
  | 'containers'

export interface VerifyCheckSpec {
  kind:
    | 'service_active'
    | 'port_listening'
    | 'file_exists'
    | 'package_installed'
    | 'user_exists'
    | 'command_exit_zero'
  target: string
  description?: string
}

export interface CustomizationFindingView {
  code: string
  severity: 'error' | 'warning' | 'info' | string
  message: string
  line: number | null
}

export interface ScriptValidationResultView {
  ok: boolean
  os_family: GuestOsFamily
  interpreter: ScriptInterpreter
  script_digest: string
  line_count: number
  byte_length: number
  findings: CustomizationFindingView[]
}

export interface AiPlanStepView {
  step_id: string
  order: number
  title: string
  capability: AiCapability
  rationale: string
  target_os: GuestOsFamily
  interpreter: ScriptInterpreter
  action_script: string
  verify_check: VerifyCheckSpec
  risk_level: 'low' | 'medium' | 'high' | string
}

export interface AiCustomizationPlanView {
  os_family: GuestOsFamily
  provider_mode: AiProviderMode
  model_used: string
  instruction_digest: string
  summary: string
  allowed_capabilities: AiCapability[]
  steps: AiPlanStepView[]
  warnings: string[]
  plan_digest: string
}

export interface OsCustomizationSummaryView {
  mode: OsCustomizationMode
  os_family: GuestOsFamily
  interpreter: ScriptInterpreter | null
  script_digest: string | null
  line_count: number | null
  verify_check_count: number
  provider_mode: AiProviderMode | null
  model_hint: string | null
  allowed_capabilities: AiCapability[]
  planned_step_count: number
  plan_digest: string | null
  instruction_preview: string | null
}

export interface PreScriptSpecView {
  os_family: GuestOsFamily
  interpreter: ScriptInterpreter
  script: string
  timeout_seconds: number
  run_as: string | null
  working_dir: string | null
  env_refs: Record<string, string>
  verify_checks: VerifyCheckSpec[]
}

export interface AiAgentSpecView {
  os_family: GuestOsFamily
  instruction: string
  allowed_capabilities: AiCapability[]
  max_iterations: number
  timeout_seconds: number
  provider_mode: AiProviderMode
  model_hint: string
  approved_plan: AiCustomizationPlanView | null
}

export interface OsCustomizationSpecView {
  schema_version: number
  mode: OsCustomizationMode
  os_family: GuestOsFamily
  pre_script: PreScriptSpecView | null
  ai_agent: AiAgentSpecView | null
}

export interface CustomNodeEntryView {
  id: string
  definition_id: string
  version: string
  display_name: string
  category: string
  kind: string
  description: string
  status: 'draft' | 'in_review' | 'approved' | 'deprecated' | string
  visibility: string
  scope: 'platform' | 'tenant' | string
  digest: string
  package_digest: string
  ports: Array<{ id: string; type: string; description?: string }>
  default_resources: {
    vcpu?: number
    memory_mb?: number
    storage_gb?: number
  }
  author: string
  submitted_by: string | null
  approved_by: string | null
  created_at: string
  updated_at: string
  os_customization: OsCustomizationSummaryView
}

export interface CustomNodeDetailView extends CustomNodeEntryView {
  os_customization_spec: OsCustomizationSpecView | null
}

export interface GuestStepExecutionView {
  step_id: string
  title: string
  phase: string
  status: 'succeeded' | 'failed' | 'skipped' | string
  exit_code: number
  stdout: string
  stderr: string
  verified: boolean
  duration_ms: number
  changes: string[]
}

export interface AiAgentTurnView {
  iteration: number
  phase: string
  summary: string
  planned_step_ids: string[]
  applied_step_ids: string[]
  verified_step_ids: string[]
  status: string
}

export interface CustomizationExecutionReportView {
  execution_id: string
  reservation_id: string
  instance_id: string | null
  tenant: string
  node_id: string
  definition_id: string
  definition_version: string
  definition_digest: string
  mode: OsCustomizationMode
  os_family: GuestOsFamily
  transport: string
  status: 'succeeded' | 'failed' | string
  started_at: string
  finished_at: string
  duration_ms: number
  interpreter: ScriptInterpreter | null
  ai_provider: AiProviderMode | null
  ai_model: string | null
  plan_digest: string | null
  steps: GuestStepExecutionView[]
  ai_turns: AiAgentTurnView[]
  summary: string
  error_code: string | null
  error_message: string | null
}

export interface CreateCustomNodePayload {
  definition_id: string
  version?: string
  display_name: string
  category: string
  kind: string
  description?: string
  base_image: string
  os_family: GuestOsFamily
  vcpu: number
  memory_mb: number
  storage_gb: number
  ports?: Array<{ id: string; type: string; description?: string }>
  visibility?: 'private' | 'shared' | 'tenant'
  customization_mode: OsCustomizationMode
  pre_script?: {
    interpreter: ScriptInterpreter
    script: string
    timeout_seconds?: number
    run_as?: string | null
    working_dir?: string | null
    verify_checks?: VerifyCheckSpec[]
  } | null
  ai_agent?: {
    instruction: string
    allowed_capabilities: AiCapability[]
    max_iterations?: number
    timeout_seconds?: number
    provider_mode?: AiProviderMode
    model_hint?: string
    approved_plan?: AiCustomizationPlanView | null
  } | null
  submit_for_review?: boolean
}

export type CustomNodeListResponse = ListResponse<CustomNodeEntryView>
