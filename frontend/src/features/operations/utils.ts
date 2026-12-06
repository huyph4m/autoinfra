import {
  ApiError,
  type AuthStore,
  isSecretRefString,
  looksLikeSecretMaterial,
} from '../../shell'
import type {
  CharterView,
  ControlClassValue,
  EvidenceValidityValue,
  RunView,
  ScoreMeasureValue,
  TopologyModeValue,
  VendorGrantView,
} from './types'

// ---------------------------------------------------------------------------
// Constants & Domain Metadata
// ---------------------------------------------------------------------------

export const CONTROL_CLASS_OPTIONS: ReadonlyArray<{ value: string; label: string }> = [
  { value: 'ids', label: 'IDS' },
  { value: 'ips', label: 'IPS' },
  { value: 'firewall_ngfw', label: 'Firewall / NGFW' },
  { value: 'database_firewall', label: 'Database Firewall' },
  { value: 'edr', label: 'EDR' },
]

export const SAFETY_CLASS_OPTIONS: ReadonlyArray<{ value: string; label: string }> = [
  { value: 'standard_training', label: 'Standard Training' },
  { value: 'controlled_validation', label: 'Controlled Validation' },
  { value: 'live_fire_poc', label: 'Live Fire POC' },
  { value: 'prohibited', label: 'Prohibited' },
]

export const SCENARIO_FAMILY_OPTIONS: ReadonlyArray<{ value: string; label: string }> = [
  { value: 'ips_ngfw', label: 'IPS / NGFW' },
  { value: 'ids', label: 'Passive IDS' },
  { value: 'edr', label: 'Endpoint EDR' },
  { value: 'database_firewall', label: 'Database Firewall' },
]

export const RUN_STATE_OPTIONS: ReadonlyArray<{ value: string; label: string }> = [
  { value: 'draft', label: 'Draft' },
  { value: 'approved', label: 'Approved' },
  { value: 'planned', label: 'Planned' },
  { value: 'provisioning', label: 'Provisioning' },
  { value: 'ready', label: 'Ready' },
  { value: 'executing', label: 'Executing' },
  { value: 'degraded', label: 'Degraded' },
  { value: 'collecting', label: 'Collecting' },
  { value: 'scoring', label: 'Scoring' },
  { value: 'cleaning', label: 'Cleaning' },
  { value: 'stopped', label: 'Stopped' },
  { value: 'invalid', label: 'Invalid' },
  { value: 'closed', label: 'Closed' },
]

export const CANONICAL_RUN_PHASES: ReadonlyArray<{
  phase: string
  label: string
  description: string
}> = [
  {
    phase: 'health_check',
    label: 'Dry Check',
    description: 'Pre-stimulus adapter health, target reachability, and telemetry check',
  },
  {
    phase: 'baseline',
    label: 'Baseline',
    description: 'Steady-state baseline traffic and clock-drift observation',
  },
  {
    phase: 'stimulus',
    label: 'Stimulus',
    description: 'Synchronized traffic/endpoint stimulus execution with safety monitors',
  },
  {
    phase: 'recovery',
    label: 'Recovery',
    description: 'Post-stimulus target health stabilization and late alert settling',
  },
  {
    phase: 'cooldown',
    label: 'Cooldown',
    description: 'Final telemetry flush before evidence collection and cleanup',
  },
]

export const ALLOWED_TOPOLOGY_MODES_BY_CONTROL: Readonly<
  Record<string, readonly TopologyModeValue[]>
> = {
  ids: ['passive_tap'],
  ips: ['inline_transparent', 'inline_routed'],
  firewall_ngfw: ['inline_transparent', 'inline_routed'],
  database_firewall: ['inline_transparent', 'inline_routed', 'proxy', 'agent', 'passive_tap'],
  edr: ['agent'],
}

export const TOPOLOGY_MODE_LABELS: Readonly<Record<string, string>> = {
  passive_tap: 'Passive TAP / Mirror',
  inline_transparent: 'Inline Transparent (L2)',
  inline_routed: 'Inline Routed (L3)',
  proxy: 'Explicit Proxy',
  agent: 'Host Agent',
}

export const ALL_SCORE_MEASURES: ReadonlyArray<{
  value: ScoreMeasureValue
  label: string
  higherIsBetter: boolean
  unit: 'ratio' | 'count' | 'ms'
}> = [
  { value: 'detection_rate', label: 'Detection Rate', higherIsBetter: true, unit: 'ratio' },
  { value: 'precision', label: 'Precision', higherIsBetter: true, unit: 'ratio' },
  { value: 'false_positives', label: 'False Positives', higherIsBetter: false, unit: 'count' },
  { value: 'false_negatives', label: 'False Negatives', higherIsBetter: false, unit: 'count' },
  {
    value: 'alert_latency_p95_ms',
    label: 'Alert Latency (p95)',
    higherIsBetter: false,
    unit: 'ms',
  },
  {
    value: 'enforcement_latency_p95_ms',
    label: 'Enforcement Latency (p95)',
    higherIsBetter: false,
    unit: 'ms',
  },
  { value: 'packet_loss_ratio', label: 'Packet Loss Ratio', higherIsBetter: false, unit: 'ratio' },
  {
    value: 'target_availability',
    label: 'Target Availability',
    higherIsBetter: true,
    unit: 'ratio',
  },
]

export const DEFAULT_SCORECARD_MEASURES_BY_CONTROL: Readonly<
  Record<string, readonly ScoreMeasureValue[]>
> = {
  ids: ['detection_rate', 'alert_latency_p95_ms', 'false_positives'],
  ips: [
    'detection_rate',
    'enforcement_latency_p95_ms',
    'packet_loss_ratio',
    'target_availability',
  ],
  firewall_ngfw: ['detection_rate', 'enforcement_latency_p95_ms', 'target_availability'],
  database_firewall: ['detection_rate', 'target_availability'],
  edr: ['detection_rate', 'alert_latency_p95_ms'],
}

export function defaultScorecardMeasuresForControl(
  controlClass: ControlClassValue | string,
): ScoreMeasureValue[] {
  return [...(DEFAULT_SCORECARD_MEASURES_BY_CONTROL[controlClass] ?? ['detection_rate'])]
}

export const RUN_APPROVER_ROLES: readonly string[] = [
  'template_owner',
  'test_owner',
  'range_operator',
  'security_approver',
  'network_approver',
]

export const ALL_BASELINE_CHECKS: ReadonlyArray<{ check: string; label: string }> = [
  { check: 'forwarding', label: 'Data-plane forwarding verified' },
  { check: 'routing', label: 'Routing & segment isolation verified' },
  { check: 'time_sync', label: 'NTP / clock drift within bounds' },
  { check: 'application_behavior', label: 'Baseline application behavior healthy' },
  { check: 'capture_quality', label: 'Packet capture / SPAN quality verified' },
  { check: 'telemetry', label: 'Collector telemetry ingestion active' },
  { check: 'product_log_delivery', label: 'DUT product log delivery verified' },
  { check: 'policy_state_clean', label: 'DUT baseline policy state clean' },
]

export const CLOSEOUT_STEPS_META: ReadonlyArray<{
  step: string
  order: number
  title: string
  description: string
}> = [
  {
    step: 'vendor_access_revoked',
    order: 1,
    title: 'Revoke Vendor Access',
    description:
      'Immediately revoke all vendor management grants and end vendor reservation memberships (Invariant 7).',
  },
  {
    step: 'evidence_retained',
    order: 2,
    title: 'Confirm Evidence Retained',
    description:
      'Verify every session run is closed with an intact, hash-verified evidence package (Invariant 5).',
  },
  {
    step: 'dut_restored',
    order: 3,
    title: 'Verify DUT & Target Restore',
    description:
      'Confirm revert receipts from the receipt store for every charter DUT and target node (plus policy hash match).',
  },
  {
    step: 'secrets_removed',
    order: 4,
    title: 'Remove Temporary Secret References',
    description:
      'Record disposal of every temporary secret:// credential reference named in the charter.',
  },
  {
    step: 'licences_removed',
    order: 5,
    title: 'Remove Temporary Licences',
    description: 'Record removal of every temporary product evaluation licence named in the charter.',
  },
  {
    step: 'range_released',
    order: 6,
    title: 'Tear Down Range & Release Reservation',
    description:
      'Archive the POC range and release its reservation once steps 1–5 are recorded complete.',
  },
]

// ---------------------------------------------------------------------------
// Permission & RBAC Helpers (Outright + Conditional Range Access)
// ---------------------------------------------------------------------------

export function holdsOutrightOrConditional(auth: AuthStore, permission: string): boolean {
  if (auth.hasPermission(permission)) return true
  return auth.state.conditionalPermissions.includes(permission)
}

export function canViewTestCases(auth: AuthStore): boolean {
  return auth.hasPermission('testcase.view')
}

export function canResolveTestCase(auth: AuthStore): boolean {
  return holdsOutrightOrConditional(auth, 'testcase.resolve')
}

export function canViewRuns(auth: AuthStore): boolean {
  return auth.hasPermission('run.view')
}

export function canApproveRun(auth: AuthStore): boolean {
  return auth.hasPermission('run.approve')
}

export function canCreateRun(auth: AuthStore): boolean {
  return holdsOutrightOrConditional(auth, 'run.create')
}

export function canStartRun(auth: AuthStore): boolean {
  return holdsOutrightOrConditional(auth, 'run.start')
}

export function canEmergencyStopRun(auth: AuthStore): boolean {
  return auth.hasPermission('run.emergency_stop')
}

export function canRecoverEvidence(auth: AuthStore): boolean {
  return auth.hasPermission('evidence.recover')
}

export function canViewEvidence(auth: AuthStore): boolean {
  return auth.hasPermission('evidence.view')
}

export function canExportEvidence(auth: AuthStore): boolean {
  return auth.hasPermission('evidence.export')
}

export function canEmergencyDisconnect(auth: AuthStore): boolean {
  return auth.hasPermission('access.revoke')
}

export function canLiftQuarantine(auth: AuthStore): boolean {
  return auth.hasPermission('access.quarantine.lift')
}

export function canCreateCharter(auth: AuthStore): boolean {
  return auth.hasPermission('poc.charter_create')
}

export function canApproveCharter(auth: AuthStore): boolean {
  return auth.hasPermission('poc.charter_approve')
}

export function canAttestPocSession(auth: AuthStore, charter?: CharterView | null): boolean {
  if (auth.hasPermission('poc.session_attest')) return true
  const uid = auth.state.user?.id
  if (!uid || !charter) return false
  if (auth.hasRole('vendor_operator')) return false
  const doc = charter.charter
  const stopNames = [doc.stop_authority?.primary, ...(doc.stop_authority?.deputies ?? [])].filter(
    Boolean,
  )
  return doc.evaluator === uid || stopNames.includes(uid)
}

export function canManageCloseout(auth: AuthStore): boolean {
  return auth.hasPermission('range.teardown') || auth.hasPermission('access.revoke')
}

export function canRequestVendorAccess(auth: AuthStore): boolean {
  return (
    holdsOutrightOrConditional(auth, 'vendor.management_access') ||
    auth.hasRole('vendor_operator')
  )
}

/**
 * Determine which of a draft run's missing approver roles the current user holds.
 */
export function eligibleRunApproverRoles(auth: AuthStore, run: RunView): string[] {
  if (run.state !== 'draft' || run.approval_required_roles.length === 0) return []
  return run.approval_required_roles.filter((role) => auth.hasRole(role))
}

/**
 * Explain why the current user cannot approve `run`, or return `null` when eligible.
 * Enforces two-person non-self-approval and built-in role checks (Invariants 11 & 15).
 */
export function runApprovalDisabledReason(auth: AuthStore, run: RunView): string | null {
  if (run.state !== 'draft') {
    return 'Run is no longer awaiting approval.'
  }
  if (run.approval_required_roles.length === 0) {
    return 'All required approvals are already satisfied.'
  }
  const userId = auth.state.user?.id
  if (userId && userId === run.requested_by) {
    return 'Self-approval forbidden: a distinct second user must approve the manifest hash.'
  }
  const alreadyApprovedByMe = run.approvals.some((a) => a.approver_id === userId)
  if (alreadyApprovedByMe) {
    return 'You have already recorded an approval on this manifest; each required role needs a distinct approver.'
  }
  if (!auth.hasPermission('run.approve')) {
    return `Missing run.approve permission (requires built-in role: ${run.approval_required_roles.join(', ')}).`
  }
  const eligible = eligibleRunApproverRoles(auth, run)
  if (eligible.length === 0) {
    return `Your active roles do not include the remaining required approver role(s): ${run.approval_required_roles.join(', ')}.`
  }
  return null
}

export function eligibleCharterApproverRoles(auth: AuthStore, charter: CharterView): string[] {
  if (!charter.approval_request_id || charter.approved) return []
  return charter.required_approver_roles.filter((role) => auth.hasRole(role))
}

export function charterApprovalDisabledReason(
  auth: AuthStore,
  charter: CharterView,
): string | null {
  if (!charter.approval_request_id) {
    return 'Submit the charter first to open an approval request.'
  }
  if (charter.approved) {
    return 'Charter is already approved for its current content hash.'
  }
  const userId = auth.state.user?.id
  if (userId && userId === charter.created_by) {
    return 'Self-approval forbidden: the charter author cannot approve their own charter.'
  }
  if (!auth.hasPermission('poc.charter_approve')) {
    return `Missing poc.charter_approve permission (requires: ${charter.required_approver_roles.join(', ')}).`
  }
  const eligible = eligibleCharterApproverRoles(auth, charter)
  if (eligible.length === 0) {
    return `Requires remaining approver role(s): ${charter.required_approver_roles.join(', ')}.`
  }
  return null
}

export function vendorGrantApprovalDisabledReason(
  auth: AuthStore,
  grant: VendorGrantView,
): string | null {
  if (grant.status !== 'requested') {
    return `Grant is ${grant.status}, not awaiting approval.`
  }
  const userId = auth.state.user?.id
  if (userId && userId === grant.principal) {
    return 'Self-approval forbidden: the requester cannot approve their own vendor access grant.'
  }
  if (!auth.hasPermission('poc.charter_approve') || !auth.hasRole('security_approver')) {
    return 'Requires built-in security_approver role.'
  }
  return null
}

// ---------------------------------------------------------------------------
// Safety Invariants (5, 8, 13, POC Session Guard)
// ---------------------------------------------------------------------------

export interface EvidenceQualificationSummary {
  tone: 'success' | 'warning' | 'danger'
  headline: string
  explanation: string
  canTreatAsScoredResult: boolean
}

/**
 * Safety Invariant 5:
 * An incomplete, halted, or hash-mismatched evidence chain is `INVALID` / `PARTIAL` / `FAILED` —
 * NEVER displayed as a pass or fail result.
 */
export function explainEvidenceValidity(
  validity: EvidenceValidityValue | null | undefined,
  verified: boolean,
  problems: readonly string[] = [],
): EvidenceQualificationSummary {
  if (!verified) {
    const detail = problems.length > 0 ? ` Detected problems: ${problems.join(', ')}.` : ''
    return {
      tone: 'danger',
      headline: 'Integrity Verification Failed — Disqualified (Never Pass/Fail)',
      explanation:
        'Re-verification against the package manifest detected missing or altered artifact bytes. ' +
        'Per Safety Invariant 5, scorecards and exports are withheld and this package is never treated as a pass or fail.' +
        detail,
      canTreatAsScoredResult: false,
    }
  }
  const norm = String(validity ?? 'invalid').toLowerCase()
  if (norm === 'valid') {
    return {
      tone: 'success',
      headline: 'Qualified VALID — Hash-Verified Evidence Chain',
      explanation:
        'Every required phase, ground-truth export, telemetry source, target health sample, clock-drift bound, and SHA-256 artifact digest verified cleanly.',
      canTreatAsScoredResult: true,
    }
  }
  if (norm === 'partial') {
    return {
      tone: 'warning',
      headline: 'Qualified PARTIAL — Incomplete Evidence (Never Pass/Fail)',
      explanation:
        'One or more execution phases lacked complete telemetry or were interrupted. Per Safety Invariant 5, unqualified phases carry no pass/fail score.',
      canTreatAsScoredResult: false,
    }
  }
  if (norm === 'failed') {
    return {
      tone: 'danger',
      headline: 'Qualified FAILED — Run Execution Failed (Never Pass/Fail)',
      explanation:
        'Stimulus execution or collection failed before completing a qualified timeline. Retained artifacts are preserved for forensics, never scored as DUT pass/fail.',
      canTreatAsScoredResult: false,
    }
  }
  return {
    tone: 'danger',
    headline: 'Qualified INVALID — Unqualified Run (Never Pass/Fail)',
    explanation:
      'This run ended via emergency stop, safety-monitor trigger, clock/config drift, or evidence-store refusal. ' +
      'Per Safety Invariant 5, evidence is preserved intact and is never interpreted as a pass or fail.',
    canTreatAsScoredResult: false,
  }
}

/**
 * Detect whether a `/runs` error indicates the range/plan belongs to a POC charter/session
 * (`poc_session_required` or `poc_run_requires_session_service` — T67 Criterion 4).
 */
export function isPocCharterBoundError(error: unknown): error is ApiError {
  return (
    error instanceof ApiError &&
    (error.code === 'poc_session_required' || error.code === 'poc_run_requires_session_service')
  )
}

/**
 * Validate a comma/newline-separated list of `secret://` references (Invariants 8 & 13).
 * Rejects any entry that is not a valid `secret://` reference so raw secrets never enter requests.
 */
export function parseSecretRefInput(raw: string): { refs: string[]; error: string | null } {
  const tokens = raw
    .split(/[\n,]+/)
    .map((s) => s.trim())
    .filter(Boolean)
  const seen = new Set<string>()
  const refs: string[] = []
  for (const tok of tokens) {
    if (!isSecretRefString(tok)) {
      return {
        refs: [],
        error:
          'Only opaque secret:// references (e.g. secret://tenants/acme/poc/key) are permitted; never enter raw credentials.',
      }
    }
    if (!seen.has(tok)) {
      seen.add(tok)
      refs.push(tok)
    }
  }
  return { refs: refs.sort(), error: null }
}

/**
 * Sanitize display text against accidental credential leakage (Invariants 8 & 13).
 */
export function sanitizeOperationsText(raw: unknown): string {
  const str = typeof raw === 'string' ? raw : raw === null || raw === undefined ? '' : String(raw)
  if (!str) return ''
  if (isSecretRefString(str)) return str
  if (looksLikeSecretMaterial(str)) {
    return '[REDACTED CREDENTIAL MATERIAL]'
  }
  return str
}

export function allowedTopologyModesForControl(
  controlClass: ControlClassValue,
): readonly TopologyModeValue[] {
  return ALLOWED_TOPOLOGY_MODES_BY_CONTROL[controlClass] ?? ['inline_transparent']
}

// ---------------------------------------------------------------------------
// Formatting & Download Helpers
// ---------------------------------------------------------------------------

export function shortHash(hash: string | null | undefined, chars = 14): string {
  if (!hash) return '—'
  if (hash.startsWith('sha256:')) {
    const hex = hash.slice(7)
    return `sha256:${hex.slice(0, chars)}…`
  }
  return hash.length > chars + 4 ? `${hash.slice(0, chars)}…` : hash
}

export function formatOpsTimestamp(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toISOString().replace('T', ' ').replace(/\.\d+Z$/, ' UTC')
}

export function formatOpsDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return '—'
  if (seconds < 60) return `${seconds}s`
  const mins = Math.floor(seconds / 60)
  const rem = seconds % 60
  if (mins < 60) return rem > 0 ? `${mins}m ${rem}s` : `${mins}m`
  const hours = Math.floor(mins / 60)
  const remMins = mins % 60
  return remMins > 0 ? `${hours}h ${remMins}m` : `${hours}h`
}

export function formatRatioPercent(ratio: number | null | undefined): string {
  if (ratio === null || ratio === undefined || !Number.isFinite(ratio)) return '—'
  return `${(ratio * 100).toFixed(1)}%`
}

export function formatLatencyMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) return '—'
  return `${ms.toFixed(1)} ms`
}

export function formatMeasureValue(measure: string, val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return '—'
  const meta = ALL_SCORE_MEASURES.find((m) => m.value === measure)
  if (!meta) return String(val)
  if (meta.unit === 'ratio') return formatRatioPercent(val)
  if (meta.unit === 'ms') return formatLatencyMs(val)
  return String(Math.round(val))
}

export function parseCsvTokens(raw: string): string[] {
  return Array.from(
    new Set(
      raw
        .split(/[\n,]+/)
        .map((s) => s.trim())
        .filter(Boolean),
    ),
  ).sort()
}

export function toIsoFromLocalInput(localVal: string): string | null {
  if (!localVal || !localVal.trim()) return null
  const parsed = new Date(localVal)
  if (Number.isNaN(parsed.getTime())) return null
  return parsed.toISOString()
}

export function defaultWindowLocalPair(hoursAhead = 24): { start: string; end: string } {
  const now = new Date()
  const start = new Date(now.getTime() - 60_000)
  const end = new Date(now.getTime() + hoursAhead * 3600_000)
  const fmt = (d: Date) => {
    const pad = (n: number) => String(n).padStart(2, '0')
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`
  }
  return { start: fmt(start), end: fmt(end) }
}

export function downloadBlobFile(blob: Blob, filename: string): void {
  if (typeof document === 'undefined' || typeof URL === 'undefined') return
  const url = URL.createObjectURL(blob)
  try {
    const a = document.createElement('a')
    a.href = url
    a.download = filename
    a.rel = 'noopener'
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
  } finally {
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }
}
