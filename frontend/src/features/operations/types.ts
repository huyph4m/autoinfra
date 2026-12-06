import type { ListParams, ListResponse } from '../../shell'

// ---------------------------------------------------------------------------
// Shared Infrastructure Summaries (Reservations, Ranges, Scenarios, Jobs)
// ---------------------------------------------------------------------------

export interface ReservationSummaryView {
  id: string
  tenant: string
  owner: string
  project: string | null
  site: string | null
  topology_revision_id: string | null
  window: {
    start: string
    end: string
  }
  state: string
  approval_status: string
  correlation_id: string
  created_at: string
  closed_at: string | null
  close_reason: string | null
}

export type ReservationListResponse = ListResponse<ReservationSummaryView>

export interface RangeSummaryView {
  id: string
  tenant: string
  site: string
  reservation_id: string
  state: string
  plan_id: string
  provision_workflow_id: string | null
  teardown_workflow_id: string | null
  checkpoint: Record<string, unknown> | null
  transitions: Array<Record<string, unknown>>
  created_at: string
  updated_at: string
}

export type RangeListResponse = ListResponse<RangeSummaryView>

export interface ScenarioSummaryRef {
  id: string
  title: string
  status: string
  topology_id: string
  latest_approved_revision_id?: string | null
}

export interface JobProblemView {
  type: string
  title: string
  status: number
  code: string
  detail: string
  details: Record<string, unknown>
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
  error: JobProblemView | null
}

// ---------------------------------------------------------------------------
// Test Cases & Explainable Stimulus Resolver (`/testcases`)
// ---------------------------------------------------------------------------

export type ControlClassValue =
  | 'ids'
  | 'ips'
  | 'firewall_ngfw'
  | 'database_firewall'
  | 'edr'
  | (string & {})

export type SafetyClassValue =
  | 'standard_training'
  | 'controlled_validation'
  | 'live_fire_poc'
  | 'prohibited'
  | (string & {})

export type EnforcementModeValue = 'observation' | 'enforcement'

export interface TestCaseSummary {
  id: string
  number: number
  content_hash: string
  title: string
  objective: string
  scenario_family: string
  control_class: ControlClassValue
  safety_class: SafetyClassValue
  tags: string[]
  variants: string[]
  requirements: number
}

export interface TestCaseListQuery extends ListParams {
  control_class?: string
  safety_class?: string
}

export type TestCaseListResponse = ListResponse<TestCaseSummary>

export interface StimulusRequirementData {
  id: string
  input_kind: string
  source_role?: string | null
  destination_role?: string | null
  protocol?: string
  ports?: number[]
  require_inspection?: boolean
  capabilities?: string[]
  licenses?: string[]
  technique_ids?: string[]
  adversary_profile?: string | null
  planner?: string | null
  profile?: string | null
  target_os?: string[]
  rate_pps?: number | null
  duration_seconds?: number | null
  volume_bytes?: number | null
  snapshot_required?: boolean
  expected_telemetry?: string[]
  description?: string
}

export interface TestCaseVariantData {
  id: string
  title: string
  description?: string
  duration_seconds?: number | null
  rate_pps?: number | null
}

export interface ExpectedObservationData {
  id: string
  telemetry: string
  description: string
}

export interface TestCaseAssertionData {
  id: string
  statement: string
}

export interface TestCaseDocument {
  id: string
  title: string
  objective: string
  scenario_family: string
  control_class: ControlClassValue
  safety_class: SafetyClassValue
  prerequisites?: string[]
  requirements: StimulusRequirementData[]
  variants: TestCaseVariantData[]
  expected_observations?: ExpectedObservationData[]
  assertions?: TestCaseAssertionData[]
  cleanup?: string[]
  tags?: string[]
}

export interface TestCaseDetailView extends TestCaseSummary {
  test_case: TestCaseDocument
}

export interface ResolveTestCasePayload {
  reservation_id: string
  version?: number | null
  variant_id?: string | null
  enforcement_mode?: EnforcementModeValue
}

export interface RejectedCandidateData {
  adapter: string
  version?: string | null
  code: string
  reason: string
}

export interface AdapterPinData {
  name: string
  family?: string
  version: string
  manifest_hash?: string
  content_hash?: string
}

export interface RequirementBindingData {
  requirement_id: string
  input_kind: string
  binding_rule: string
  adapter: AdapterPinData
  preferred: string
  fallback_used?: boolean
  override_used?: boolean
  source_role?: string | null
  destination_role?: string | null
  source_nodes?: string[]
  destination_nodes?: string[]
  inspection_node?: string | null
  profile?: string | null
  rate_ceiling_pps?: number | null
  duration_seconds?: number | null
  volume_bytes?: number | null
  expected_telemetry?: string[]
  rationale: string[]
  rejected?: RejectedCandidateData[]
}

export interface PolicyDecisionData {
  kind?: string
  effect?: string
  allowed?: boolean
  denied?: boolean
  needs_approval?: boolean
  subject?: string
  reasons?: string[]
  rule_ids?: string[]
  required_approver_roles?: string[]
}

export interface PhaseWindowData {
  phase: string
  duration_seconds: number
}

export interface StimulusPlanData {
  id: string
  test_case: {
    test_case_id: string
    number: number
    variant_id: string
    content_hash: string
  }
  topology_revision: {
    id: string
    number: number
    content_hash: string
  }
  tenant: string
  scenario_family: string
  control_class: string
  safety_class: string
  enforcement_mode: EnforcementModeValue
  bindings: RequirementBindingData[]
  adapters: AdapterPinData[]
  phases: PhaseWindowData[]
  limits?: Record<string, unknown>
  expected_telemetry?: string[]
  safety_decision?: PolicyDecisionData
  approval_requirement?: PolicyDecisionData | null
  egress_decision?: PolicyDecisionData
  resolved_by: string
  resolved_at: string
  correlation_id: string
}

export interface UnmetRequirementData {
  requirement_id: string
  input_kind: string
  binding_rule?: string | null
  reason: string
  rejected?: RejectedCandidateData[]
}

export interface RejectionData {
  code: string
  reason: string
  subject?: string | null
  decision?: PolicyDecisionData | null
  diagnostics?: string[]
  details?: Record<string, unknown>
}

export interface ResolutionView {
  status: 'resolved' | 'needs_authoring' | 'rejected'
  plan_id: string | null
  plan: StimulusPlanData | null
  unmet: UnmetRequirementData[]
  rejections: RejectionData[]
}

// ---------------------------------------------------------------------------
// Evaluation Runs & Emergency Controls (`/runs` & `/reservations/...`)
// ---------------------------------------------------------------------------

export type RunStateValue =
  | 'draft'
  | 'approved'
  | 'planned'
  | 'provisioning'
  | 'ready'
  | 'executing'
  | 'degraded'
  | 'collecting'
  | 'scoring'
  | 'cleaning'
  | 'stopped'
  | 'invalid'
  | 'closed'
  | (string & {})

export type EvidenceValidityValue = 'valid' | 'invalid' | 'partial' | 'failed' | (string & {})

export interface RunApprovalData {
  approval_id?: string
  approver_id?: string
  approver_role?: string
  role?: string
  subject_hash?: string
  approved_at?: string
}

export interface RunEngineData {
  name: string
  adapter: string
  requirement_id: string
  input_kind: string
  targets: string[]
  duration_seconds: number
  expect_detect: boolean
  resource_id?: string | null
  snapshot_receipt_id?: string | null
}

export interface StopInfoData {
  source: string
  requested_by: string
  reason: string
  at: string
  halted_engines?: string[]
  receipt_digests?: string[]
}

export interface RunFailureData {
  step: string
  code: string
  message: string
}

export interface RunResultData {
  end_condition?: string | null
  validity: EvidenceValidityValue
  scorecard_id?: string | null
  package_id?: string | null
  package_digest?: string | null
  package_verified?: boolean
  artifact_ids?: string[]
  flags?: string[]
}

export interface RunView {
  id: string
  tenant: string
  state: RunStateValue
  reservation_id: string
  range_id: string | null
  requested_by: string
  test_case: {
    test_case_id?: string
    number?: number
    variant_id?: string
    content_hash?: string
    [key: string]: unknown
  }
  safety_class: SafetyClassValue
  manifest_hash: string
  signed: boolean
  approval_required_roles: string[]
  approvals: RunApprovalData[]
  engines: RunEngineData[]
  end_condition: string | null
  stop: StopInfoData | null
  failures: RunFailureData[]
  result: RunResultData | null
  created_at: string
  updated_at: string
}

export interface RunListQuery extends ListParams {
  state?: string
}

export type RunListResponse = ListResponse<RunView>

export interface RunCreatePayload {
  stimulus_plan_id: string
  range_id: string
  seed?: number
  starts_at?: string | null
}

export interface RunApprovePayload {
  role: string
  manifest_hash: string
}

export interface TransitionRecordData {
  from_state?: string | null
  to_state: string
  at: string
  actor?: string
  reason?: string
}

export interface PhaseRecordData {
  phase: string
  planned_seconds: number
  started_at?: string | null
  ended_at?: string | null
  executed: boolean
  note?: string | null
}

export interface MonitorEventData {
  sequence: number
  kind: string
  behaviour: string
  phase: string
  at: string
  subjects?: string[]
  detail?: string
  resolved?: boolean
}

export interface TimelineView {
  run_id: string
  state: RunStateValue
  transitions: TransitionRecordData[]
  phases: PhaseRecordData[]
  monitor_events: MonitorEventData[]
  stop: StopInfoData | null
}

export interface QuarantineView {
  reservation_id: string
  quarantined_at: string
  actor: string
  reason: string
}

export interface QuarantineState {
  reservation_id: string
  quarantined: boolean
  quarantine: QuarantineView | null
}

export interface EmergencyDisconnectView {
  reservation_id: string
  revoked_grants: string[]
  ended_sessions: string[]
  quarantined: boolean
  quarantine: QuarantineView | null
  active_grants: number
}

export interface QuarantineLiftView {
  reservation_id: string
  lifted: boolean
  quarantined: boolean
  active_grants: number
}

// ---------------------------------------------------------------------------
// Evidence Packages & Scorecards (`/runs/{id}/evidence` & `/scorecard`)
// ---------------------------------------------------------------------------

export interface EvidenceEntryData {
  name: string
  kind?: string
  content_hash: string
  size_bytes?: number
  source?: string | null
}

export interface EvidenceView {
  run_id: string
  validity: EvidenceValidityValue
  end_condition: string | null
  package_id: string
  package_digest: string
  verified: boolean
  problems: string[]
  entries: EvidenceEntryData[]
}

export interface EvidenceRecoverView {
  run_id: string
  package_id: string
  recovered: string[]
  already_present: string[]
  artifact_ids: string[]
}

export interface DetectionMeasuresData {
  true_positives: number
  false_negatives: number
  false_positives: number
  true_negatives: number
  detection_rate?: number | null
  precision?: number | null
}

export interface LatencyMeasuresData {
  count: number
  min_ms?: number | null
  mean_ms?: number | null
  p50_ms?: number | null
  p90_ms?: number | null
  p95_ms?: number | null
  p99_ms?: number | null
  max_ms?: number | null
}

export interface ThroughputMeasuresData {
  bytes_sent: number
  bytes_received: number
  packets_sent: number
  packets_received: number
  byte_loss_ratio?: number | null
  packet_loss_ratio?: number | null
}

export interface AvailabilityMeasuresData {
  samples: number
  healthy_samples: number
  availability?: number | null
}

export interface ExpectedVsObservedRowData {
  stimulus_id: string
  phase: string
  expected: string
  observed: string
  correct: boolean
  latency_ms?: number | null
}

export interface PhaseScoreData {
  phase: string
  validity: EvidenceValidityValue
  scored: boolean
  note?: string | null
  detection?: DetectionMeasuresData | null
  alert_latency?: LatencyMeasuresData | null
  enforcement_latency?: LatencyMeasuresData | null
  throughput?: ThroughputMeasuresData | null
  availability?: AvailabilityMeasuresData | null
  rows?: ExpectedVsObservedRowData[]
}

export interface QualificationPhaseVerdict {
  phase: string
  validity: EvidenceValidityValue
  reasons?: string[]
}

export interface ScorecardDocument {
  id: string
  run_id: string
  correlation_id: string
  tenant: string
  overall_validity: EvidenceValidityValue
  qualification?: {
    run_validity: EvidenceValidityValue
    phases?: QualificationPhaseVerdict[]
  }
  phases: PhaseScoreData[]
  created_at: string
}

export interface ScorecardView {
  run_id: string
  validity: EvidenceValidityValue
  scorecard: ScorecardDocument
}

// ---------------------------------------------------------------------------
// POC Charters, Sessions, Gates, Vendor Access, Bake-offs & Closeout (`/poc`)
// ---------------------------------------------------------------------------

export type TopologyModeValue =
  | 'passive_tap'
  | 'inline_transparent'
  | 'inline_routed'
  | 'proxy'
  | 'agent'
  | (string & {})

export type ScoreMeasureValue =
  | 'detection_rate'
  | 'precision'
  | 'false_positives'
  | 'false_negatives'
  | 'alert_latency_p95_ms'
  | 'enforcement_latency_p95_ms'
  | 'packet_loss_ratio'
  | 'target_availability'

export interface CharterDocumentData {
  id?: string
  tenant?: string
  title: string
  sponsor: string
  evaluator: string
  control_class: ControlClassValue
  product: {
    vendor: string
    product: string
    version: string
    firmware_version: string
    policy_version: string
    policy_hash?: string | null
  }
  topology_mode: TopologyModeValue
  topology?: {
    id: string
    number: number
    content_hash: string
  } | null
  scope: {
    target_nodes: string[]
    dut_nodes: string[]
    non_destructive_only?: boolean
  }
  permitted_test_cases: string[]
  scorecard: {
    version: string
    measures: ScoreMeasureValue[]
    thresholds?: Record<string, number>
  }
  data_handling: {
    data_class: 'synthetic' | 'sanitized'
    sanitization_attested_by?: string | null
    evidence_retention_days: number
    evidence_access: string[]
    credential_refs?: Array<{ ref: string }>
    temporary_secret_refs?: Array<{ ref: string }>
    temporary_licences?: string[]
  }
  window: {
    start: string
    end: string
  }
  max_run_duration_seconds: number
  max_rate_pps?: number | null
  safety_mode: 'controlled_validation' | 'live_fire_poc'
  stop_authority: {
    primary: string
    deputies?: string[]
  }
  active_operator?: string | null
  observe_first?: boolean
  observe_waiver_reason?: string
  agreements?: {
    fail_mode?: 'fail_open' | 'fail_closed' | null
    agreed_by?: string[]
    bypass_test?: {
      path: string
      induced_failure: string
      expected: 'fail_open' | 'fail_closed'
    } | null
  }
  vendor?: {
    max_access_seconds?: number
    operators?: string[]
  }
  notes?: string
}

export interface CharterCreatePayload {
  charter: Omit<CharterDocumentData, 'id' | 'tenant' | 'topology'>
  topology_revision_id?: string | null
}

export interface CharterView {
  id: string
  tenant: string
  title: string
  control_class: ControlClassValue
  safety_mode: SafetyClassValue
  charter_hash: string
  created_by: string
  created_at: string
  approval_request_id: string | null
  approved: boolean
  reasons: string[]
  required_approver_roles: string[]
  charter: CharterDocumentData
}

export interface CharterListQuery extends ListParams {
  control_class?: string
}

export type CharterListResponse = ListResponse<CharterView>

export interface BaselineReadingInput {
  check: string
  passed: boolean
  detail?: string
}

export interface ObservationsInput {
  bypass_test?: {
    path: string
    induced_failure: string
    traffic_forwarded_when_failed: boolean
  } | null
  business_baseline?: {
    flows_validated: string[]
    healthy: boolean
  } | null
}

export interface SessionRunEntry {
  run_id: string
  enforcement_mode: string
  negative: boolean
  validity?: EvidenceValidityValue | null
  package_verified: boolean
  requested_at: string
}

export interface PocSessionDocument {
  reservation_id: string
  charter_id: string
  charter_hash: string
  tenant: string
  control_class: string
  correlation_id: string
  topology: {
    id: string
    number: number
    content_hash: string
  }
  range_id: string | null
  opened_by: string
  opened_at: string
  updated_at: string
  baseline?: {
    readings: Array<{ check: string; passed: boolean; detail: string }>
    healthy: boolean
    failed: string[]
    recorded_by: string
    recorded_at: string
  } | null
  observations?: {
    bypass_test?: {
      path: string
      induced_failure: string
      traffic_forwarded_when_failed: boolean
      observed_at: string
    } | null
    business_baseline?: {
      flows_validated: string[]
      healthy: boolean
      observed_at: string
    } | null
  }
  observations_by?: string | null
  enforcement_request_id?: string | null
  enforcement?: {
    enabled_by: string
    enabled_at: string
    approval_request_id: string
    subject_hash: string
    observe_run_ids: string[]
    observe_waived: boolean
  } | null
  runs?: SessionRunEntry[]
}

export interface PocSessionView {
  reservation_id: string
  charter_id: string
  range_id: string | null
  baseline_healthy: boolean
  enforcement_enabled: boolean
  observe_run_ids: string[]
  session: PocSessionDocument
}

export type GateStageValue = 'design' | 'negative_stimulus' | 'enforcement'

export interface GateFindingData {
  code: string
  passed: boolean
  message?: string
  detail?: string
  [key: string]: unknown
}

export interface GateView {
  reservation_id: string
  stage: GateStageValue | (string & {})
  passed: boolean
  failed: string[]
  findings: GateFindingData[]
}

export interface EnforcementRequestView {
  reservation_id: string
  approval_request_id: string
  subject_hash: string
  required_roles: string[]
}

export interface VendorMemberView {
  id: string
  reservation_id: string
  principal: string
  targets: string[]
  recorded_by: string
  recorded_at: string
  revoked_at: string | null
}

export type VendorMemberListResponse = ListResponse<VendorMemberView>

export interface VendorGrantView {
  id: string
  reservation_id: string
  charter_id: string
  principal: string
  targets: string[]
  status: string
  requested_seconds: number
  expires_at: string | null
  approval_request_id: string | null
  grant: Record<string, unknown>
}

export type VendorGrantListResponse = ListResponse<VendorGrantView>

export interface CloseoutEntryData {
  step: string
  done_by: string
  done_at: string
  detail: string
  refs: string[]
}

export interface CloseoutView {
  reservation_id: string
  charter_id: string
  done_steps: string[]
  open_steps: string[]
  complete: boolean
  closeout: {
    reservation_id: string
    charter_id: string
    tenant: string
    correlation_id: string
    started_at: string
    entries: CloseoutEntryData[]
    completed_at: string | null
  }
}

export interface BakeOffCandidateInput {
  id: string
  vendor: string
  product: string
  version: string
  reservation_id: string
  starts_at?: string | null
}

export interface BakeOffCreatePayload {
  charter_id: string
  candidates: BakeOffCandidateInput[]
  test_case_id: string
  seed?: number
  starts_at?: string | null
  variant_id?: string | null
  enforcement_mode?: EnforcementModeValue
}

export interface BakeOffView {
  id: string
  charter_id: string
  tenant: string
  test_case_id: string
  candidates: Array<{
    id: string
    vendor: string
    product: string
    version: string
    reservation_id: string
  }>
  runs: Record<string, string>
  spec: {
    id: string
    charter_id: string
    charter_hash: string
    content_hash: string
    test_case_id: string
    variant_id: string
    stimulus_plan_hash: string
    topology: {
      id: string
      number: number
      content_hash: string
    }
    seed: number
    measures: ScoreMeasureValue[]
    created_by: string
    created_at: string
  }
}

export interface BakeOffCandidateResultData {
  candidate_id: string
  vendor: string
  product: string
  version: string
  run_id: string
  scorecard_id: string
  validity: EvidenceValidityValue
  values: Record<string, number | null>
}

export interface BakeOffReportView {
  bakeoff_id: string
  report: {
    bakeoff_id: string
    charter_id: string
    pinned: {
      safety_class: string
      control_class: string | null
      topology: { id: string; number: number; content_hash: string }
      test_case: { id: string; number: number; content_hash: string }
      test_case_variant: string | null
      stimulus_plan_hash: string
      targets: string[]
      seed: number
    }
    pinned_hash: string
    measures: ScoreMeasureValue[]
    candidates: BakeOffCandidateResultData[]
    leaders: Record<string, string[]>
  }
}
