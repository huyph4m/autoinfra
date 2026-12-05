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
