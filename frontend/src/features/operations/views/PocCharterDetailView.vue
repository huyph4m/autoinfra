<script setup lang="ts">
import { computed, onMounted, ref, useId, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import {
  ApiError,
  EmptyState,
  ErrorBanner,
  LoadingState,
  ShellIcon,
  StatusBadge,
  useAuth,
  useConfirm,
  useToasts,
} from '../../../shell'
import { operationsApi } from '../api'
import type {
  BakeOffCandidateInput,
  BakeOffReportView,
  BakeOffView,
  CharterView,
  CloseoutView,
  EnforcementRequestView,
  GateView,
  PocSessionView,
  ReservationSummaryView,
  VendorGrantView,
  VendorMemberView,
} from '../types'
import {
  ALL_BASELINE_CHECKS,
  ALL_SCORE_MEASURES,
  CLOSEOUT_STEPS_META,
  TOPOLOGY_MODE_LABELS,
  canApproveCharter,
  canAttestPocSession,
  canCreateCharter,
  canCreateRun,
  canEmergencyDisconnect,
  canManageCloseout,
  canRequestVendorAccess,
  canStartRun,
  charterApprovalDisabledReason,
  eligibleCharterApproverRoles,
  formatMeasureValue,
  formatOpsDuration,
  formatOpsTimestamp,
  parseCsvTokens,
  parseSecretRefInput,
  sanitizeOperationsText,
  shortHash,
  vendorGrantApprovalDisabledReason,
} from '../utils'

type PocTab = 'overview' | 'session' | 'bakeoff' | 'governance'

const route = useRoute()
const auth = useAuth()
const { confirm } = useConfirm()
const toasts = useToasts()
const uid = useId()

const approveRoleId = `cr-poc-app-role-${uid}`
const resSelectId = `cr-poc-sess-res-sel-${uid}`
const resInputId = `cr-poc-sess-res-inp-${uid}`
const flowsInputId = `cr-poc-obs-flows-${uid}`
const bypassPathId = `cr-poc-obs-bpath-${uid}`
const bypassFailId = `cr-poc-obs-bfail-${uid}`
const enfRoleId = `cr-poc-enf-role-${uid}`
const enfHashId = `cr-poc-enf-hash-${uid}`
const runTcSelectId = `cr-poc-run-tc-${uid}`
const runPlanInputId = `cr-poc-run-plan-${uid}`
const runSeedInputId = `cr-poc-run-seed-${uid}`
const boTcSelectId = `cr-poc-bo-tc-${uid}`
const boSeedInputId = `cr-poc-bo-seed-${uid}`
const boModeSelectId = `cr-poc-bo-mode-${uid}`
const boLookupInputId = `cr-poc-bo-lookup-${uid}`
const vmPrincipalId = `cr-poc-vm-prin-${uid}`
const vmTargetsId = `cr-poc-vm-tgts-${uid}`
const vgTargetsId = `cr-poc-vg-tgts-${uid}`
const vgDurId = `cr-poc-vg-dur-${uid}`
const coSecretsId = `cr-poc-co-sec-${uid}`
const coLicencesId = `cr-poc-co-lic-${uid}`

const charterId = computed(() => String(route.params.id ?? ''))

const activeTab = ref<PocTab>('overview')
const loading = ref(true)
const notFound = ref(false)
const pageError = ref<ApiError | { code: string; message: string } | null>(null)
const actionError = ref<ApiError | { code: string; message: string } | null>(null)
const busy = ref<string | null>(null)

// Charter state
const charter = ref<CharterView | null>(null)
const selectedCharterApproveRole = ref('')

// Session & Gates state
const reservations = ref<ReservationSummaryView[]>([])
const sessionReservationId = ref('')
const sessionView = ref<PocSessionView | null>(null)
const sessionNotOpened = ref(false)
const gates = ref<Record<string, GateView>>({})

// Baseline & Observations form state
const baselineChecksState = ref<Record<string, boolean>>(
  Object.fromEntries(ALL_BASELINE_CHECKS.map((c) => [c.check, true])),
)
const obsFlows = ref('business-traffic')
const obsBusinessHealthy = ref(true)
const obsIncludeBypass = ref(true)
const obsBypassPath = ref('hw-bypass')
const obsBypassFailure = ref('power_loss')
const obsBypassForwarded = ref(false)

// Enforcement approval state
const enforcementRequest = ref<EnforcementRequestView | null>(null)
const enforcementApproveRole = ref('security_approver')
const enforcementHashInput = ref('')

// Session Run state
const sessionRunTestCase = ref('')
const sessionPlanId = ref('')
const sessionRunSeed = ref(3)

// Bake-off state
const bakeoffTestCase = ref('')
const bakeoffSeed = ref(5)
const bakeoffMode = ref<'observation' | 'enforcement'>('observation')
const bakeoffCandidates = ref<BakeOffCandidateInput[]>([
  { id: 'cand-a', vendor: 'acme-sec', product: 'shield-a', version: '7.2.1', reservation_id: '' },
  { id: 'cand-b', vendor: 'beta-sec', product: 'guard-b', version: '4.0.0', reservation_id: '' },
])
const knownBakeoffIds = ref<string[]>([])
const activeBakeoffId = ref('')
const activeBakeoff = ref<BakeOffView | null>(null)
const bakeoffReport = ref<BakeOffReportView | null>(null)
const bakeoffRefusedError = ref<ApiError | { code: string; message: string } | null>(null)

// Vendor JIT Access state
const vendorMembers = ref<VendorMemberView[]>([])
const vendorGrants = ref<VendorGrantView[]>([])
const newVendorMemberPrincipal = ref('')
const newVendorMemberTargets = ref('dut')
const reqVendorTargets = ref('dut')
const reqVendorDuration = ref(600)

// Closeout state
const closeout = ref<CloseoutView | null>(null)
const closeoutSecretsInput = ref('')
const closeoutLicencesInput = ref('')

// Computed permissions & helpers
const maySubmitCharter = computed(() => canCreateCharter(auth))
const mayApproveCharter = computed(() => canApproveCharter(auth))
const mayAttest = computed(() => canAttestPocSession(auth, charter.value))
const mayCreateSessionRun = computed(() => canCreateRun(auth))
const mayStartSessionRun = computed(() => canStartRun(auth))
const mayCloseout = computed(() => canManageCloseout(auth))
const mayRevokeAccess = computed(() => canEmergencyDisconnect(auth))
const mayAskVendorAccess = computed(() => canRequestVendorAccess(auth))

const charterEligibleRoles = computed(() =>
  charter.value ? eligibleCharterApproverRoles(auth, charter.value) : [],
)
const charterApproveDisabled = computed(() =>
  charter.value ? charterApprovalDisabledReason(auth, charter.value) : null,
)

function storageKey(kind: 'res' | 'bo'): string {
  return `cyberrange.poc.${charterId.value}.${kind}`
}

function saveSessionContext() {
  try {
    if (typeof sessionStorage === 'undefined' || !charterId.value) return
    if (sessionReservationId.value) {
      sessionStorage.setItem(storageKey('res'), sessionReservationId.value)
    }
    if (knownBakeoffIds.value.length > 0) {
      sessionStorage.setItem(storageKey('bo'), JSON.stringify(knownBakeoffIds.value))
    }
  } catch {
    /* ignore storage limits */
  }
}

function restoreSessionContext() {
  try {
    if (typeof sessionStorage === 'undefined' || !charterId.value) return
    const savedRes = sessionStorage.getItem(storageKey('res'))
    if (savedRes && !sessionReservationId.value) {
      sessionReservationId.value = savedRes
    }
    const savedBo = sessionStorage.getItem(storageKey('bo'))
    if (savedBo) {
      const parsed = JSON.parse(savedBo) as unknown
      if (Array.isArray(parsed)) {
        knownBakeoffIds.value = parsed.filter((x): x is string => typeof x === 'string')
        if (!activeBakeoffId.value && knownBakeoffIds.value.length > 0) {
          activeBakeoffId.value = knownBakeoffIds.value[0]
        }
      }
    }
  } catch {
    /* ignore malformed storage */
  }
}

function hydrateCharterDefaults(c: CharterView) {
  if (charterEligibleRoles.value.length > 0) {
    selectedCharterApproveRole.value = charterEligibleRoles.value[0]
  } else if (c.required_approver_roles.length > 0 && !selectedCharterApproveRole.value) {
    selectedCharterApproveRole.value = c.required_approver_roles[0]
  }
  const permitted = c.charter.permitted_test_cases
  if (permitted.length > 0) {
    if (!sessionRunTestCase.value) sessionRunTestCase.value = permitted[0]
    if (!bakeoffTestCase.value) bakeoffTestCase.value = permitted[0]
  }
  const dutCsv = c.charter.scope.dut_nodes.join(', ')
  if (dutCsv) {
    newVendorMemberTargets.value = dutCsv
    reqVendorTargets.value = dutCsv
  }
  if (c.charter.vendor?.operators?.length && !newVendorMemberPrincipal.value) {
    newVendorMemberPrincipal.value = c.charter.vendor.operators[0]
  }
  if (c.charter.agreements?.bypass_test) {
    obsBypassPath.value = c.charter.agreements.bypass_test.path
    obsBypassFailure.value = c.charter.agreements.bypass_test.induced_failure
    obsBypassForwarded.value = c.charter.agreements.bypass_test.expected === 'fail_open'
  }
  closeoutSecretsInput.value = (c.charter.data_handling.temporary_secret_refs ?? [])
    .map((r) => r.ref)
    .join(', ')
  closeoutLicencesInput.value = (c.charter.data_handling.temporary_licences ?? []).join(', ')
}

async function loadCharterWorkspace() {
  if (!charterId.value) return
  loading.value = true
  pageError.value = null
  notFound.value = false
  try {
    const c = await operationsApi.getCharter(charterId.value)
    charter.value = c
    hydrateCharterDefaults(c)

    try {
      const resList = await operationsApi.listReservations({ limit: 100 })
      reservations.value = resList.items
      if (!sessionReservationId.value && resList.items.length > 0) {
        sessionReservationId.value = resList.items[0].id
      }
      if (!bakeoffCandidates.value[0].reservation_id && resList.items.length >= 1) {
        bakeoffCandidates.value[0].reservation_id = resList.items[0].id
      }
      if (!bakeoffCandidates.value[1].reservation_id && resList.items.length >= 2) {
        bakeoffCandidates.value[1].reservation_id = resList.items[1].id
      }
    } catch {
      reservations.value = []
    }

    if (sessionReservationId.value) {
      await loadSessionDetails(sessionReservationId.value)
    }
    if (activeBakeoffId.value) {
      await loadBakeOff(activeBakeoffId.value)
    }
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) {
      notFound.value = true
    } else if (err instanceof ApiError) {
      pageError.value = err
    } else {
      pageError.value = { code: 'charter_load_failed', message: 'Unable to load POC charter.' }
    }
  } finally {
    loading.value = false
  }
}

async function loadSessionDetails(resId: string) {
  const clean = resId.trim()
  if (!clean) return
  sessionNotOpened.value = false
  saveSessionContext()
  try {
    const sess = await operationsApi.getPocSession(clean)
    sessionView.value = sess
    if (sess.session.enforcement_request_id && !enforcementHashInput.value && sess.session.enforcement) {
      enforcementHashInput.value = sess.session.enforcement.subject_hash
    }
    const [gDesign, gNeg, gEnf, co, vMem, vGrants] = await Promise.all([
      operationsApi.getPocGate(clean, 'design').catch(() => null),
      operationsApi.getPocGate(clean, 'negative_stimulus').catch(() => null),
      operationsApi.getPocGate(clean, 'enforcement').catch(() => null),
      operationsApi.getCloseout(clean).catch(() => null),
      operationsApi.listVendorMembers(clean).catch(() => null),
      operationsApi.listVendorGrants(clean).catch(() => null),
    ])
    const nextGates: Record<string, GateView> = {}
    if (gDesign) nextGates.design = gDesign
    if (gNeg) nextGates.negative_stimulus = gNeg
    if (gEnf) nextGates.enforcement = gEnf
    gates.value = nextGates
    closeout.value = co
    vendorMembers.value = vMem?.items ?? []
    vendorGrants.value = vGrants?.items ?? []
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) {
      sessionView.value = null
      gates.value = {}
      closeout.value = null
      vendorMembers.value = []
      vendorGrants.value = []
      sessionNotOpened.value = true
    } else if (err instanceof ApiError) {
      actionError.value = err
    }
  }
}

// ---- Charter Approval Actions ----
async function onSubmitCharter() {
  if (!charter.value) return
  busy.value = 'submit-charter'
  actionError.value = null
  try {
    charter.value = await operationsApi.submitCharter(charter.value.id)
    hydrateCharterDefaults(charter.value)
    toasts.success('Submitted POC charter for dual security/network approval.')
  } catch (err) {
    actionError.value = err instanceof ApiError ? err : { code: 'submit_failed', message: 'Failed to submit charter.' }
  } finally {
    busy.value = null
  }
}

async function onApproveCharter() {
  if (!charter.value || charterApproveDisabled.value) return
  const role = selectedCharterApproveRole.value || charterEligibleRoles.value[0]
  if (!role) return
  busy.value = 'approve-charter'
  actionError.value = null
  try {
    charter.value = await operationsApi.approveCharter(charter.value.id, role)
    hydrateCharterDefaults(charter.value)
    toasts.success(
      charter.value.approved
        ? `Charter ${charter.value.id} is now Dual-Approved!`
        : `Recorded ${role} approval on charter.`,
    )
  } catch (err) {
    actionError.value = err instanceof ApiError ? err : { code: 'approve_failed', message: 'Failed to approve charter.' }
  } finally {
    busy.value = null
  }
}

async function onRevokeCharter() {
  if (!charter.value) return
  const decision = await confirm({
    title: `Revoke Approval on Charter ${charter.value.id}?`,
    message:
      'Withdrawing charter approval immediately invalidates authorization for all bound sessions, stage gates, and future runs.',
    confirmLabel: 'Revoke Charter Approval',
    tone: 'danger',
    requireReason: true,
    reasonLabel: 'Revocation reason',
    reasonPlaceholder: 'State why charter approval is being withdrawn…',
  })
  if (!decision.confirmed) return
  busy.value = 'revoke-charter'
  actionError.value = null
  try {
    charter.value = await operationsApi.revokeCharter(charter.value.id, decision.reason)
    toasts.warning('Charter approval revoked.')
  } catch (err) {
    actionError.value = err instanceof ApiError ? err : { code: 'revoke_failed', message: 'Failed to revoke charter.' }
  } finally {
    busy.value = null
  }
}

// ---- POC Session, Baseline, Observations, Enforcement & Session Runs ----
async function onProvisionSession() {
  if (!charter.value) return
  const resId = sessionReservationId.value.trim()
  if (!resId) {
    actionError.value = { code: 'reservation_required', message: 'Select or enter a held reservation ID.' }
    return
  }
  busy.value = 'provision-session'
  actionError.value = null
  try {
    const job = await operationsApi.provisionPocSession(resId, charter.value.id)
    if (job.status === 'failed' && job.error) {
      actionError.value = { code: job.error.code, message: job.error.detail || job.error.title }
    } else {
      toasts.success(`POC session opened on reservation ${resId}.`)
      await loadSessionDetails(resId)
    }
  } catch (err) {
    actionError.value = err instanceof ApiError ? err : { code: 'provision_failed', message: 'Failed to provision POC session.' }
  } finally {
    busy.value = null
  }
}

async function onRecordBaseline() {
  const resId = sessionReservationId.value.trim()
  if (!resId) return
  busy.value = 'record-baseline'
  actionError.value = null
  try {
    const readings = ALL_BASELINE_CHECKS.map((c) => ({
      check: c.check,
      passed: Boolean(baselineChecksState.value[c.check]),
    }))
    await operationsApi.recordBaseline(resId, readings)
    toasts.success('Recorded POC baseline attestation.')
    await loadSessionDetails(resId)
  } catch (err) {
    actionError.value = err instanceof ApiError ? err : { code: 'baseline_failed', message: 'Failed to record baseline.' }
  } finally {
    busy.value = null
  }
}

async function onRevokeBaseline() {
  const resId = sessionReservationId.value.trim()
  if (!resId) return
  const decision = await confirm({
    title: `Revoke Baseline Health on ${resId}?`,
    message: 'Clears the baseline attestation and immediately disables enforcement mode on the session.',
    confirmLabel: 'Revoke Baseline',
    tone: 'danger',
    requireReason: true,
  })
  if (!decision.confirmed) return
  busy.value = 'revoke-baseline'
  actionError.value = null
  try {
    await operationsApi.revokeBaseline(resId, decision.reason)
    toasts.warning('Baseline attestation revoked.')
    await loadSessionDetails(resId)
  } catch (err) {
    actionError.value = err instanceof ApiError ? err : { code: 'baseline_revoke_failed', message: 'Failed to revoke baseline.' }
  } finally {
    busy.value = null
  }
}

async function onRecordObservations() {
  const resId = sessionReservationId.value.trim()
  if (!resId) return
  busy.value = 'record-obs'
  actionError.value = null
  try {
    const flows = parseCsvTokens(obsFlows.value)
    await operationsApi.recordObservations(resId, {
      business_baseline:
        flows.length > 0
          ? { flows_validated: flows, healthy: obsBusinessHealthy.value }
          : null,
      bypass_test:
        obsIncludeBypass.value && obsBypassPath.value.trim()
          ? {
              path: obsBypassPath.value.trim(),
              induced_failure: obsBypassFailure.value.trim() || 'power_loss',
              traffic_forwarded_when_failed: obsBypassForwarded.value,
            }
          : null,
    })
    toasts.success('Recorded stage-gate observations (business baseline & bypass test).')
    await loadSessionDetails(resId)
  } catch (err) {
    actionError.value = err instanceof ApiError ? err : { code: 'observations_failed', message: 'Failed to record observations.' }
  } finally {
    busy.value = null
  }
}

async function onRequestEnforcement() {
  const resId = sessionReservationId.value.trim()
  if (!resId) return
  busy.value = 'req-enforcement'
  actionError.value = null
  try {
    const req = await operationsApi.requestEnforcement(resId)
    enforcementRequest.value = req
    enforcementHashInput.value = req.subject_hash
    if (req.required_roles.length > 0) {
      enforcementApproveRole.value = req.required_roles[0]
    }
    toasts.success('Requested observe → enforce gate approval.')
    await loadSessionDetails(resId)
  } catch (err) {
    actionError.value = err instanceof ApiError ? err : { code: 'enforcement_req_failed', message: 'Enforcement gate check failed.' }
  } finally {
    busy.value = null
  }
}

async function onApproveEnforcement() {
  const resId = sessionReservationId.value.trim()
  if (!resId || !enforcementHashInput.value.trim()) return
  busy.value = 'app-enforcement'
  actionError.value = null
  try {
    await operationsApi.approveEnforcement(
      resId,
      enforcementApproveRole.value,
      enforcementHashInput.value.trim(),
    )
    toasts.success(`Approved enforcement transition as ${enforcementApproveRole.value}.`)
    await loadSessionDetails(resId)
  } catch (err) {
    actionError.value = err instanceof ApiError ? err : { code: 'enforcement_app_failed', message: 'Failed to approve enforcement.' }
  } finally {
    busy.value = null
  }
}

async function onEnableEnforcement() {
  const resId = sessionReservationId.value.trim()
  if (!resId) return
  busy.value = 'enable-enforcement'
  actionError.value = null
  try {
    await operationsApi.enableEnforcement(resId)
    toasts.success('Enforcement mode enabled on POC session!')
    await loadSessionDetails(resId)
  } catch (err) {
    actionError.value = err instanceof ApiError ? err : { code: 'enforcement_enable_failed', message: 'Failed to enable enforcement.' }
  } finally {
    busy.value = null
  }
}

async function onDisableEnforcement() {
  const resId = sessionReservationId.value.trim()
  if (!resId) return
  const decision = await confirm({
    title: `Disable Enforcement on ${resId}?`,
    message: 'Returns the POC session from inline enforcement back to observe-only mode.',
    confirmLabel: 'Disable Enforcement',
    tone: 'danger',
    requireReason: true,
  })
  if (!decision.confirmed) return
  busy.value = 'disable-enforcement'
  actionError.value = null
  try {
    await operationsApi.disableEnforcement(resId, decision.reason)
    toasts.info('Enforcement disabled.')
    await loadSessionDetails(resId)
  } catch (err) {
    actionError.value = err instanceof ApiError ? err : { code: 'enforcement_disable_failed', message: 'Failed to disable enforcement.' }
  } finally {
    busy.value = null
  }
}

async function onResolveSessionCase() {
  const resId = sessionReservationId.value.trim()
  if (!resId || !sessionRunTestCase.value) return
  busy.value = 'resolve-session-plan'
  actionError.value = null
  try {
    const res = await operationsApi.resolveTestCase(sessionRunTestCase.value, {
      reservation_id: resId,
      variant_id: 'short',
      enforcement_mode: sessionView.value?.enforcement_enabled ? 'enforcement' : 'observation',
    }).catch(() =>
      operationsApi.resolveTestCase(sessionRunTestCase.value, {
        reservation_id: resId,
        enforcement_mode: sessionView.value?.enforcement_enabled ? 'enforcement' : 'observation',
      }),
    )
    if (res.status === 'resolved' && res.plan_id) {
      sessionPlanId.value = res.plan_id
      toasts.success(`Resolved stimulus plan ${res.plan_id} for POC session.`)
    } else {
      actionError.value = {
        code: res.status,
        message: `Test case did not resolve cleanly (${res.status}). Inspect in Test Cases & Resolver.`,
      }
    }
  } catch (err) {
    actionError.value = err instanceof ApiError ? err : { code: 'resolve_failed', message: 'Failed to resolve test case.' }
  } finally {
    busy.value = null
  }
}

async function onCreateSessionRun() {
  const resId = sessionReservationId.value.trim()
  const pid = sessionPlanId.value.trim()
  if (!resId || !pid) {
    actionError.value = {
      code: 'plan_required',
      message: 'Resolve or enter a Stimulus Plan ID for this POC reservation.',
    }
    return
  }
  busy.value = 'create-poc-run'
  actionError.value = null
  try {
    const created = await operationsApi.createPocRun(resId, {
      stimulus_plan_id: pid,
      seed: sessionRunSeed.value,
    })
    toasts.success(`Requested POC session run ${created.id}.`)
    await loadSessionDetails(resId)
  } catch (err) {
    actionError.value = err instanceof ApiError ? err : { code: 'poc_run_failed', message: 'Failed to request POC run.' }
  } finally {
    busy.value = null
  }
}

async function onStartPocRunInline(targetRunId: string) {
  busy.value = `start-${targetRunId}`
  actionError.value = null
  try {
    const job = await operationsApi.startPocRun(targetRunId)
    if (job.status === 'failed' && job.error) {
      actionError.value = { code: job.error.code, message: job.error.detail || job.error.title }
    } else {
      toasts.success(`Completed/started POC run ${targetRunId}.`)
    }
    if (sessionReservationId.value) {
      await loadSessionDetails(sessionReservationId.value)
    }
  } catch (err) {
    actionError.value = err instanceof ApiError ? err : { code: 'poc_start_failed', message: 'Failed to start POC run.' }
  } finally {
    busy.value = null
  }
}

// ---- Bake-off Preparation & Comparison ----
function addBakeoffCandidate() {
  const nextIdx = bakeoffCandidates.value.length + 1
  bakeoffCandidates.value.push({
    id: `cand-${String.fromCharCode(96 + nextIdx)}`,
    vendor: 'vendor',
    product: 'product',
    version: '1.0',
    reservation_id: '',
  })
}

function removeBakeoffCandidate(idx: number) {
  if (bakeoffCandidates.value.length <= 2) return
  bakeoffCandidates.value.splice(idx, 1)
}

async function loadBakeOff(id: string) {
  const clean = id.trim()
  if (!clean) return
  try {
    activeBakeoff.value = await operationsApi.getBakeOff(clean)
    activeBakeoffId.value = clean
    if (!knownBakeoffIds.value.includes(clean)) {
      knownBakeoffIds.value = [clean, ...knownBakeoffIds.value]
      saveSessionContext()
    }
  } catch (err) {
    actionError.value = err instanceof ApiError ? err : { code: 'bakeoff_load_failed', message: 'Unable to load bake-off.' }
  }
}

async function onCreateBakeOff() {
  if (!charter.value) return
  busy.value = 'create-bakeoff'
  actionError.value = null
  bakeoffRefusedError.value = null
  bakeoffReport.value = null
  try {
    const created = await operationsApi.createBakeOff({
      charter_id: charter.value.id,
      test_case_id: bakeoffTestCase.value,
      seed: bakeoffSeed.value,
      enforcement_mode: bakeoffMode.value,
      candidates: bakeoffCandidates.value,
    })
    activeBakeoff.value = created
    activeBakeoffId.value = created.id
    if (!knownBakeoffIds.value.includes(created.id)) {
      knownBakeoffIds.value = [created.id, ...knownBakeoffIds.value]
      saveSessionContext()
    }
    toasts.success(`Prepared bake-off ${created.id} across ${created.candidates.length} candidates.`)
  } catch (err) {
    bakeoffRefusedError.value =
      err instanceof ApiError
        ? err
        : { code: 'bakeoff_prepare_failed', message: 'Failed to prepare bake-off.' }
  } finally {
    busy.value = null
  }
}

async function onCompareBakeOff() {
  if (!activeBakeoff.value) return
  busy.value = 'compare-bakeoff'
  bakeoffRefusedError.value = null
  bakeoffReport.value = null
  try {
    bakeoffReport.value = await operationsApi.compareBakeOff(activeBakeoff.value.id)
    toasts.success(`Generated verified bake-off comparison matrix for ${activeBakeoff.value.id}.`)
  } catch (err) {
    bakeoffRefusedError.value =
      err instanceof ApiError
        ? err
        : { code: 'bakeoff_compare_refused', message: 'Bake-off comparison refused.' }
  } finally {
    busy.value = null
  }
}

// ---- Vendor JIT Access Actions ----
async function onRecordVendorMember() {
  const resId = sessionReservationId.value.trim()
  if (!resId || !newVendorMemberPrincipal.value.trim()) return
  busy.value = 'record-vmember'
  actionError.value = null
  try {
    await operationsApi.recordVendorMember(
      resId,
      newVendorMemberPrincipal.value.trim(),
      parseCsvTokens(newVendorMemberTargets.value),
    )
    toasts.success(`Recorded vendor member ${newVendorMemberPrincipal.value.trim()}.`)
    await loadSessionDetails(resId)
  } catch (err) {
    actionError.value = err instanceof ApiError ? err : { code: 'vendor_member_failed', message: 'Failed to record vendor member.' }
  } finally {
    busy.value = null
  }
}

async function onRequestVendorGrant() {
  const resId = sessionReservationId.value.trim()
  if (!resId) return
  busy.value = 'req-vgrant'
  actionError.value = null
  try {
    const grant = await operationsApi.requestVendorAccess(
      resId,
      parseCsvTokens(reqVendorTargets.value),
      reqVendorDuration.value,
    )
    toasts.success(`Requested JIT vendor access grant ${grant.id}.`)
    await loadSessionDetails(resId)
  } catch (err) {
    actionError.value = err instanceof ApiError ? err : { code: 'vendor_req_failed', message: 'Vendor access request refused.' }
  } finally {
    busy.value = null
  }
}

async function onApproveVendorGrant(grant: VendorGrantView) {
  busy.value = `vapp-${grant.id}`
  actionError.value = null
  try {
    await operationsApi.approveVendorGrant(grant.id, 'security_approver')
    toasts.success(`Approved vendor grant ${grant.id}.`)
    if (sessionReservationId.value) await loadSessionDetails(sessionReservationId.value)
  } catch (err) {
    actionError.value = err instanceof ApiError ? err : { code: 'vendor_approve_failed', message: 'Failed to approve vendor grant.' }
  } finally {
    busy.value = null
  }
}

async function onActivateVendorGrant(grant: VendorGrantView) {
  busy.value = `vact-${grant.id}`
  actionError.value = null
  try {
    await operationsApi.activateVendorGrant(grant.id)
    toasts.success(`Activated vendor grant ${grant.id}.`)
    if (sessionReservationId.value) await loadSessionDetails(sessionReservationId.value)
  } catch (err) {
    actionError.value = err instanceof ApiError ? err : { code: 'vendor_activate_failed', message: 'Failed to activate vendor grant.' }
  } finally {
    busy.value = null
  }
}

async function onRevokeVendorGrant(grant: VendorGrantView) {
  const decision = await confirm({
    title: `Revoke Vendor Access Grant ${grant.id}?`,
    message: `Immediately terminates vendor management access for ${grant.principal} on [${grant.targets.join(', ')}].`,
    confirmLabel: 'Revoke Vendor Access',
    tone: 'danger',
    requireReason: true,
    reasonLabel: 'Revocation reason',
    reasonPlaceholder: 'e.g. Vendor troubleshooting session finished…',
  })
  if (!decision.confirmed) return
  busy.value = `vrev-${grant.id}`
  actionError.value = null
  try {
    await operationsApi.revokeVendorGrant(grant.id, decision.reason)
    toasts.warning(`Revoked vendor grant ${grant.id}.`)
    if (sessionReservationId.value) await loadSessionDetails(sessionReservationId.value)
  } catch (err) {
    actionError.value = err instanceof ApiError ? err : { code: 'vendor_revoke_failed', message: 'Failed to revoke vendor grant.' }
  } finally {
    busy.value = null
  }
}

// ---- Six-Step Closeout Actions ----
async function onCloseoutStep1RevokeVendor() {
  const resId = sessionReservationId.value.trim()
  if (!resId) return
  const decision = await confirm({
    title: `Closeout Step 1 — Revoke All Vendor Access on ${resId}?`,
    message:
      'Ends every live or requested vendor management grant and closes vendor membership on this POC reservation (Safety Invariant 7).',
    confirmLabel: 'Revoke All Vendor Access',
    tone: 'danger',
    requireReason: false,
  })
  if (!decision.confirmed) return
  busy.value = 'co-1'
  actionError.value = null
  try {
    closeout.value = await operationsApi.closeoutRevokeVendorAccess(resId)
    toasts.success('Closeout Step 1 recorded: vendor access revoked.')
    await loadSessionDetails(resId)
  } catch (err) {
    actionError.value = err instanceof ApiError ? err : { code: 'closeout_1_failed', message: 'Step 1 failed.' }
  } finally {
    busy.value = null
  }
}

async function onCloseoutStep2Evidence() {
  const resId = sessionReservationId.value.trim()
  if (!resId) return
  busy.value = 'co-2'
  actionError.value = null
  try {
    closeout.value = await operationsApi.closeoutEvidenceRetained(resId)
    toasts.success('Closeout Step 2 recorded: verified evidence retained.')
  } catch (err) {
    actionError.value = err instanceof ApiError ? err : { code: 'closeout_2_failed', message: 'Step 2 failed.' }
  } finally {
    busy.value = null
  }
}

async function onResetRangeForCloseout() {
  const rngId = sessionView.value?.range_id
  if (!rngId) return
  const decision = await confirm({
    title: `Reset Range ${rngId} to Baseline Checkpoint?`,
    message:
      'Reverts every range workload to its baseline snapshot so compute revert receipts are recorded for Closeout Step 3.',
    confirmLabel: 'Reset Range Now',
    tone: 'primary',
  })
  if (!decision.confirmed) return
  busy.value = 'co-reset'
  actionError.value = null
  try {
    const job = await operationsApi.resetRange(rngId)
    if (job.status === 'failed' && job.error) {
      actionError.value = { code: job.error.code, message: job.error.detail || job.error.title }
    } else {
      toasts.success(`Range ${rngId} reverted to baseline checkpoint.`)
    }
  } catch (err) {
    actionError.value = err instanceof ApiError ? err : { code: 'range_reset_failed', message: 'Range reset failed.' }
  } finally {
    busy.value = null
  }
}

async function onCloseoutStep3Restore() {
  const resId = sessionReservationId.value.trim()
  if (!resId) return
  busy.value = 'co-3'
  actionError.value = null
  try {
    const hashes: Record<string, string> = {}
    if (charter.value?.charter.product.policy_hash) {
      for (const dut of charter.value.charter.scope.dut_nodes) {
        hashes[dut] = charter.value.charter.product.policy_hash
      }
    }
    closeout.value = await operationsApi.closeoutRestore(resId, hashes)
    toasts.success('Closeout Step 3 recorded: DUT & target restore verified.')
  } catch (err) {
    actionError.value = err instanceof ApiError ? err : { code: 'closeout_3_failed', message: 'Step 3 failed.' }
  } finally {
    busy.value = null
  }
}

async function onCloseoutStep4Secrets() {
  const resId = sessionReservationId.value.trim()
  if (!resId) return
  const parsed = parseSecretRefInput(closeoutSecretsInput.value)
  if (parsed.error) {
    actionError.value = { code: 'invalid_secret_ref', message: parsed.error }
    return
  }
  busy.value = 'co-4'
  actionError.value = null
  try {
    closeout.value = await operationsApi.closeoutSecretsRemoved(resId, parsed.refs)
    toasts.success('Closeout Step 4 recorded: temporary secret references removed.')
  } catch (err) {
    actionError.value = err instanceof ApiError ? err : { code: 'closeout_4_failed', message: 'Step 4 failed.' }
  } finally {
    busy.value = null
  }
}

async function onCloseoutStep5Licences() {
  const resId = sessionReservationId.value.trim()
  if (!resId) return
  busy.value = 'co-5'
  actionError.value = null
  try {
    closeout.value = await operationsApi.closeoutLicencesRemoved(
      resId,
      parseCsvTokens(closeoutLicencesInput.value),
    )
    toasts.success('Closeout Step 5 recorded: temporary licences removed.')
  } catch (err) {
    actionError.value = err instanceof ApiError ? err : { code: 'closeout_5_failed', message: 'Step 5 failed.' }
  } finally {
    busy.value = null
  }
}

async function onCloseoutStep6Release() {
  const resId = sessionReservationId.value.trim()
  if (!resId) return
  const decision = await confirm({
    title: `Closeout Step 6 — Tear Down Range & Release Reservation ${resId}?`,
    message:
      'Archives the POC range, releases all IPAM/VLAN/compute allocations, and marks the six-step POC closeout complete. Retained evidence packages remain intact (Invariant 5).',
    confirmLabel: 'Tear Down & Complete Closeout',
    tone: 'danger',
  })
  if (!decision.confirmed) return
  busy.value = 'co-6'
  actionError.value = null
  try {
    const job = await operationsApi.closeoutReleaseRange(resId)
    if (job.status === 'failed' && job.error) {
      actionError.value = { code: job.error.code, message: job.error.detail || job.error.title }
    } else {
      toasts.success(`POC closeout completed and range archived for ${resId}!`)
      await loadSessionDetails(resId)
    }
  } catch (err) {
    actionError.value = err instanceof ApiError ? err : { code: 'closeout_6_failed', message: 'Step 6 failed.' }
  } finally {
    busy.value = null
  }
}

function closeoutEntryFor(step: string) {
  return closeout.value?.closeout.entries.find((e) => e.step === step) ?? null
}

watch(charterId, () => {
  restoreSessionContext()
  void loadCharterWorkspace()
})

onMounted(() => {
  const qRes = typeof route.query.reservationId === 'string' ? route.query.reservationId.trim() : ''
  const qPlan = typeof route.query.planId === 'string' ? route.query.planId.trim() : ''
  const qTab = typeof route.query.tab === 'string' ? route.query.tab.trim() : ''
  if (qRes) sessionReservationId.value = qRes
  if (qPlan) sessionPlanId.value = qPlan
  if (qTab === 'session' || qTab === 'bakeoff' || qTab === 'governance') {
    activeTab.value = qTab
  } else if (qRes || qPlan) {
    activeTab.value = 'session'
  }
  restoreSessionContext()
  void loadCharterWorkspace()
})
</script>

<template>
  <div class="cr-ops-page" data-testid="poc-charter-detail-view">
    <div style="margin-bottom: 12px">
      <RouterLink
        to="/operations/poc"
        class="cr-btn cr-btn-sm cr-btn-ghost"
        data-testid="poc-back-link"
      >
        <ShellIcon name="chevron-left" :size="15" />
        <span>Back to POC Charters</span>
      </RouterLink>
    </div>

    <LoadingState v-if="loading" label="Loading POC charter and session state…" />

    <EmptyState
      v-else-if="notFound"
      title="POC charter not found"
      description="The requested POC charter does not exist or belongs to another tenant."
      data-testid="charter-not-found"
    >
      <RouterLink to="/operations/poc" class="cr-btn cr-btn-primary">
        Return to POC Charters
      </RouterLink>
    </EmptyState>

    <ErrorBanner
      v-else-if="pageError"
      :error="pageError"
      retryable
      @retry="loadCharterWorkspace"
    />

    <template v-else-if="charter">
      <div class="cr-page-header">
        <div>
          <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap">
            <h1 style="margin: 0" data-testid="charter-detail-title">{{ charter.title }}</h1>
            <code class="cr-format-tag">{{ charter.id }}</code>
            <StatusBadge :status="charter.control_class" :dot="false" />
            <StatusBadge :status="charter.safety_mode" />
            <StatusBadge
              v-if="charter.approved"
              status="approved"
              label="Dual Approved"
              data-testid="charter-approval-badge"
            />
            <StatusBadge
              v-else-if="charter.approval_request_id"
              status="waiting_for_approval"
              label="Pending Dual Approval"
              data-testid="charter-approval-badge"
            />
            <StatusBadge
              v-else
              status="draft"
              label="Draft (Unsubmitted)"
              data-testid="charter-approval-badge"
            />
          </div>
          <p style="margin-top: 6px">
            Baseline:
            <strong>
              {{ charter.charter.product.vendor }} {{ charter.charter.product.product }}
              {{ charter.charter.product.version }}
            </strong>
            · Placement:
            <code>{{ TOPOLOGY_MODE_LABELS[charter.charter.topology_mode] ?? charter.charter.topology_mode }}</code>
            · Hash: <code :title="charter.charter_hash">{{ shortHash(charter.charter_hash) }}</code>
          </p>
        </div>

        <button
          type="button"
          class="cr-btn"
          data-testid="charter-refresh-btn"
          @click="loadCharterWorkspace"
        >
          <ShellIcon name="refresh" :size="15" />
          <span>Refresh</span>
        </button>
      </div>

      <ErrorBanner
        v-if="actionError"
        :error="actionError"
        dismissible
        style="margin-bottom: 16px"
        @dismiss="actionError = null"
      />

      <!-- Accessible Workspace Tablist -->
      <div
        role="tablist"
        aria-label="POC Charter Workspace Sections"
        class="cr-ops-tablist"
        style="margin-bottom: 18px"
      >
        <button
          type="button"
          role="tab"
          class="cr-ops-tab"
          :class="{ active: activeTab === 'overview' }"
          :aria-selected="activeTab === 'overview'"
          data-testid="poc-tab-overview"
          @click="activeTab = 'overview'"
        >
          1. Charter &amp; Dual Approval
        </button>
        <button
          type="button"
          role="tab"
          class="cr-ops-tab"
          :class="{ active: activeTab === 'session' }"
          :aria-selected="activeTab === 'session'"
          data-testid="poc-tab-session"
          @click="activeTab = 'session'"
        >
          2. POC Session &amp; Stage Gates
        </button>
        <button
          type="button"
          role="tab"
          class="cr-ops-tab"
          :class="{ active: activeTab === 'bakeoff' }"
          :aria-selected="activeTab === 'bakeoff'"
          data-testid="poc-tab-bakeoff"
          @click="activeTab = 'bakeoff'"
        >
          3. Bake-off Comparison Matrix
        </button>
        <button
          type="button"
          role="tab"
          class="cr-ops-tab"
          :class="{ active: activeTab === 'governance' }"
          :aria-selected="activeTab === 'governance'"
          data-testid="poc-tab-governance"
          @click="activeTab = 'governance'"
        >
          4. Vendor JIT Access &amp; Closeout
        </button>
      </div>

      <!-- =================================================================== -->
      <!-- TAB 1: CHARTER & DUAL APPROVAL                                      -->
      <!-- =================================================================== -->
      <div v-if="activeTab === 'overview'" class="cr-ops-two-col" data-testid="poc-panel-overview">
        <section class="cr-card">
          <h2 class="cr-ops-card-h2">Charter Specification &amp; Pinned Scope</h2>
          <dl class="cr-ops-kv-grid">
            <div>
              <dt>Product Baseline</dt>
              <dd>
                {{ charter.charter.product.vendor }} {{ charter.charter.product.product }}
                {{ charter.charter.product.version }} (FW {{ charter.charter.product.firmware_version }}
                · Policy {{ charter.charter.product.policy_version }})
              </dd>
            </div>
            <div>
              <dt>Pinned Topology Revision</dt>
              <dd>
                <span v-if="charter.charter.topology">
                  <code>{{ charter.charter.topology.id }}</code>
                  (v{{ charter.charter.topology.number }})
                </span>
                <span v-else>Unpinned</span>
              </dd>
            </div>
            <div>
              <dt>DUT &amp; Target Nodes</dt>
              <dd>
                DUTs: <code>{{ charter.charter.scope.dut_nodes.join(', ') }}</code> · Targets:
                <code>{{ charter.charter.scope.target_nodes.join(', ') }}</code>
              </dd>
            </div>
            <div>
              <dt>Sponsor / Evaluator</dt>
              <dd>
                <code>{{ charter.charter.sponsor }}</code> /
                <code>{{ charter.charter.evaluator }}</code>
              </dd>
            </div>
            <div>
              <dt>Stop Authority</dt>
              <dd>
                Primary: <code>{{ charter.charter.stop_authority.primary }}</code>
                <span v-if="charter.charter.stop_authority.deputies?.length">
                  (Deputies: {{ charter.charter.stop_authority.deputies.join(', ') }})
                </span>
              </dd>
            </div>
            <div>
              <dt>DUT Fail Mode &amp; Bypass Agreement</dt>
              <dd>
                <code>{{ charter.charter.agreements?.fail_mode ?? '—' }}</code>
                <span v-if="charter.charter.agreements?.bypass_test">
                  · Bypass: <code>{{ charter.charter.agreements.bypass_test.path }}</code> on
                  <code>{{ charter.charter.agreements.bypass_test.induced_failure }}</code>
                </span>
              </dd>
            </div>
            <div style="grid-column: 1 / -1">
              <dt>Permitted Test Cases</dt>
              <dd style="display: flex; flex-wrap: wrap; gap: 6px; margin-top: 4px">
                <code
                  v-for="tc in charter.charter.permitted_test_cases"
                  :key="tc"
                  class="cr-format-tag"
                >
                  {{ tc }}
                </code>
              </dd>
            </div>
            <div style="grid-column: 1 / -1">
              <dt>Agreed Scorecard Measures ({{ charter.charter.scorecard.version }})</dt>
              <dd style="display: flex; flex-wrap: wrap; gap: 6px; margin-top: 4px">
                <span
                  v-for="m in charter.charter.scorecard.measures"
                  :key="m"
                  class="cr-format-tag"
                >
                  {{ m }}
                </span>
              </dd>
            </div>
            <div style="grid-column: 1 / -1">
              <dt>Data Handling &amp; Opaque Credential References (Invariants 8 &amp; 13)</dt>
              <dd>
                Data class: <strong>{{ charter.charter.data_handling.data_class }}</strong> ·
                Retention: {{ charter.charter.data_handling.evidence_retention_days }}d
                <div
                  v-if="charter.charter.data_handling.temporary_secret_refs?.length"
                  style="display: flex; flex-wrap: wrap; gap: 6px; margin-top: 4px"
                >
                  <code
                    v-for="sr in charter.charter.data_handling.temporary_secret_refs"
                    :key="sr.ref"
                    class="cr-format-tag"
                    data-testid="charter-secret-ref-chip"
                  >
                    {{ sr.ref }} (write-only reference)
                  </code>
                </div>
                <div
                  v-if="charter.charter.data_handling.temporary_licences?.length"
                  style="margin-top: 4px; font-size: 12.5px"
                >
                  Temporary licences:
                  <code>{{ charter.charter.data_handling.temporary_licences.join(', ') }}</code>
                </div>
              </dd>
            </div>
          </dl>
        </section>

        <section class="cr-card" data-testid="charter-approval-card">
          <h2 class="cr-ops-card-h2">Dual Security &amp; Network Approval Gate</h2>
          <p class="cr-field-desc" style="margin-bottom: 12px">
            POC charters require both <code>security_approver</code> and
            <code>network_approver</code> bound to exact charter hash
            <code>{{ charter.charter_hash }}</code>.
          </p>

          <div class="cr-ops-subcard" style="margin-bottom: 12px">
            <div>
              <strong>Status:</strong>
              {{ charter.approved ? 'Approved' : charter.approval_request_id ? 'Awaiting Approvers' : 'Draft' }}
            </div>
            <div v-if="charter.required_approver_roles.length > 0" style="margin-top: 4px">
              <strong>Remaining Required Roles:</strong>
              <code>{{ charter.required_approver_roles.join(', ') }}</code>
            </div>
            <ul v-if="charter.reasons.length > 0" class="cr-ops-compact-list">
              <li v-for="(r, idx) in charter.reasons" :key="idx">
                {{ sanitizeOperationsText(r) }}
              </li>
            </ul>
          </div>

          <div style="display: flex; flex-direction: column; gap: 10px">
            <button
              v-if="!charter.approval_request_id && maySubmitCharter"
              type="button"
              class="cr-btn cr-btn-primary"
              :disabled="busy !== null"
              data-testid="charter-submit-btn"
              @click="onSubmitCharter"
            >
              {{ busy === 'submit-charter' ? 'Submitting…' : 'Submit Charter for Dual Approval' }}
            </button>

            <div v-if="charter.approval_request_id && !charter.approved" class="cr-ops-subcard">
              <div style="display: flex; flex-wrap: wrap; align-items: flex-end; gap: 10px">
                <div style="flex: 1; min-width: 170px">
                  <label class="cr-field-label" :for="approveRoleId">Approve As Role</label>
                  <select
                    :id="approveRoleId"
                    v-model="selectedCharterApproveRole"
                    class="cr-select"
                    :disabled="charterEligibleRoles.length === 0"
                    data-testid="charter-approve-role-select"
                  >
                    <option
                      v-for="r in charterEligibleRoles.length > 0
                        ? charterEligibleRoles
                        : charter.required_approver_roles"
                      :key="r"
                      :value="r"
                    >
                      {{ r }}
                    </option>
                  </select>
                </div>
                <button
                  type="button"
                  class="cr-btn cr-btn-primary"
                  :disabled="Boolean(charterApproveDisabled) || busy !== null"
                  data-testid="charter-approve-btn"
                  @click="onApproveCharter"
                >
                  {{ busy === 'approve-charter' ? 'Approving…' : 'Approve Charter Hash' }}
                </button>
              </div>
              <p
                v-if="charterApproveDisabled"
                class="cr-field-desc"
                style="margin-top: 6px; color: var(--cr-warning-ink)"
                data-testid="charter-approve-disabled-reason"
              >
                {{ charterApproveDisabled }}
              </p>
            </div>

            <button
              v-if="charter.approval_request_id && mayApproveCharter"
              type="button"
              class="cr-btn cr-btn-danger"
              :disabled="busy !== null"
              data-testid="charter-revoke-btn"
              @click="onRevokeCharter"
            >
              Revoke Charter Approval
            </button>
          </div>
        </section>
      </div>

      <!-- =================================================================== -->
      <!-- TAB 2: POC SESSION, STAGE GATES & RUNS                              -->
      <!-- =================================================================== -->
      <div v-else-if="activeTab === 'session'" style="display: flex; flex-direction: column; gap: 16px" data-testid="poc-panel-session">
        <!-- Reservation Selector & Provision Session -->
        <section class="cr-card">
          <h2 class="cr-ops-card-h2">POC Session Binding &amp; Range Provisioning</h2>
          <div style="display: flex; flex-wrap: wrap; align-items: flex-end; gap: 12px">
            <div v-if="reservations.length > 0" style="min-width: 240px; flex: 1">
              <label class="cr-field-label" :for="resSelectId">Select Reservation</label>
              <select
                :id="resSelectId"
                v-model="sessionReservationId"
                class="cr-select"
                data-testid="poc-session-reservation-select"
                @change="loadSessionDetails(sessionReservationId)"
              >
                <option v-for="r in reservations" :key="r.id" :value="r.id">
                  {{ r.id }} ({{ r.state }} · {{ r.approval_status }} · {{ r.site ?? 'site' }})
                </option>
              </select>
            </div>

            <div style="min-width: 220px; flex: 1">
              <label class="cr-field-label" :for="resInputId">Reservation ID</label>
              <input
                :id="resInputId"
                v-model="sessionReservationId"
                type="text"
                class="cr-input"
                placeholder="res_..."
                data-testid="poc-session-reservation-input"
              />
            </div>

            <button
              type="button"
              class="cr-btn"
              data-testid="poc-load-session-btn"
              @click="loadSessionDetails(sessionReservationId)"
            >
              Load Session
            </button>

            <button
              type="button"
              class="cr-btn cr-btn-primary"
              :disabled="!charter.approved || busy !== null"
              data-testid="poc-provision-session-btn"
              @click="onProvisionSession"
            >
              {{ busy === 'provision-session' ? 'Provisioning…' : 'Open & Provision POC Session' }}
            </button>
          </div>
          <p v-if="!charter.approved" class="cr-field-desc" style="margin-top: 6px">
            Complete dual approval on Tab 1 before provisioning a POC session under this charter.
          </p>
          <p v-else-if="sessionNotOpened" class="cr-field-desc" style="margin-top: 6px">
            No POC session is open yet for <code>{{ sessionReservationId }}</code>. Click
            <strong>Open &amp; Provision POC Session</strong> to bind the reservation and provision
            its range under this charter.
          </p>
        </section>

        <template v-if="sessionView">
          <!-- Session Summary & Stage Gate Status -->
          <section class="cr-card" data-testid="poc-session-status-card">
            <div style="display: flex; flex-wrap: wrap; justify-content: space-between; gap: 10px; margin-bottom: 12px">
              <div>
                <h2 class="cr-ops-card-h2" style="margin-bottom: 4px">
                  Active POC Session — {{ sessionView.reservation_id }}
                </h2>
                <span class="cr-field-desc">
                  Range: <code>{{ sessionView.range_id ?? 'unattached' }}</code> · Observe runs
                  qualified: <strong>{{ sessionView.observe_run_ids.length }}</strong>
                </span>
              </div>
              <div style="display: flex; gap: 8px; align-items: center; flex-wrap: wrap">
                <StatusBadge
                  :status="sessionView.baseline_healthy ? 'healthy' : 'warning'"
                  :label="sessionView.baseline_healthy ? 'Baseline Healthy' : 'Baseline Unattested'"
                  data-testid="poc-baseline-badge"
                />
                <StatusBadge
                  :status="sessionView.enforcement_enabled ? 'active' : 'neutral'"
                  :label="sessionView.enforcement_enabled ? 'Enforcement Enabled' : 'Observe-Only Mode'"
                  data-testid="poc-enforcement-badge"
                />
              </div>
            </div>

            <!-- Blueprint & Stage-Gate Progression Cards -->
            <div class="cr-ops-three-col">
              <div
                v-for="stageKey in ['design', 'negative_stimulus', 'enforcement']"
                :key="stageKey"
                class="cr-ops-subcard"
                :data-testid="`poc-gate-${stageKey}`"
              >
                <div style="display: flex; justify-content: space-between; align-items: center; gap: 6px">
                  <strong style="text-transform: capitalize">
                    Stage: {{ stageKey.replace('_', ' ') }}
                  </strong>
                  <StatusBadge
                    v-if="gates[stageKey]"
                    :status="gates[stageKey].passed ? 'approved' : 'warning'"
                    :label="gates[stageKey].passed ? 'Gate Passed' : 'Gate Blocked'"
                  />
                </div>
                <div
                  v-if="gates[stageKey]?.failed.length"
                  style="margin-top: 6px; font-size: 12px"
                >
                  <strong>Blocking checks:</strong>
                  <div style="display: flex; flex-wrap: wrap; gap: 4px; margin-top: 4px">
                    <code
                      v-for="fc in gates[stageKey].failed"
                      :key="fc"
                      class="cr-format-tag"
                    >
                      {{ fc }}
                    </code>
                  </div>
                </div>
                <p v-else-if="gates[stageKey]?.passed" class="cr-field-desc" style="margin-top: 6px">
                  All control-class blueprint checks satisfied.
                </p>
              </div>
            </div>
          </section>

          <!-- Attestations & Observe -> Enforce Gate -->
          <div class="cr-ops-two-col">
            <section class="cr-card" data-testid="poc-attestations-card">
              <h2 class="cr-ops-card-h2">Stage-Gate Attestations</h2>
              <div class="cr-ops-subcard" style="margin-bottom: 12px">
                <strong style="font-size: 13px">Baseline Health Readings</strong>
                <div
                  style="
                    display: grid;
                    grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
                    gap: 6px;
                    margin: 8px 0;
                  "
                >
                  <label
                    v-for="chk in ALL_BASELINE_CHECKS"
                    :key="chk.check"
                    class="cr-checkbox-row"
                    style="font-size: 12.5px"
                  >
                    <input v-model="baselineChecksState[chk.check]" type="checkbox" />
                    <span>{{ chk.label }}</span>
                  </label>
                </div>
                <div style="display: flex; gap: 8px; flex-wrap: wrap">
                  <button
                    v-if="mayAttest"
                    type="button"
                    class="cr-btn cr-btn-sm cr-btn-primary"
                    :disabled="busy !== null"
                    data-testid="poc-record-baseline-btn"
                    @click="onRecordBaseline"
                  >
                    Attest Baseline Healthy
                  </button>
                  <button
                    v-if="mayAttest && sessionView.baseline_healthy"
                    type="button"
                    class="cr-btn cr-btn-sm cr-btn-danger"
                    :disabled="busy !== null"
                    data-testid="poc-revoke-baseline-btn"
                    @click="onRevokeBaseline"
                  >
                    Revoke Baseline
                  </button>
                </div>
              </div>

              <div class="cr-ops-subcard">
                <strong style="font-size: 13px">Business Baseline &amp; Bypass Test Observations</strong>
                <div class="cr-ops-form-grid" style="margin-top: 8px">
                  <div class="cr-field">
                    <label class="cr-field-label" :for="flowsInputId">Validated Business Flows</label>
                    <input
                      :id="flowsInputId"
                      v-model="obsFlows"
                      type="text"
                      class="cr-input"
                      data-testid="poc-obs-flows-input"
                    />
                  </div>
                  <div class="cr-field">
                    <label class="cr-checkbox-row" style="margin-top: 24px">
                      <input v-model="obsBusinessHealthy" type="checkbox" />
                      <span>Business Flows Healthy</span>
                    </label>
                  </div>
                  <div class="cr-field">
                    <label class="cr-field-label" :for="bypassPathId">Bypass Path</label>
                    <input
                      :id="bypassPathId"
                      v-model="obsBypassPath"
                      type="text"
                      class="cr-input"
                      data-testid="poc-obs-bypass-path"
                    />
                  </div>
                  <div class="cr-field">
                    <label class="cr-field-label" :for="bypassFailId">Induced Failure</label>
                    <input
                      :id="bypassFailId"
                      v-model="obsBypassFailure"
                      type="text"
                      class="cr-input"
                      data-testid="poc-obs-bypass-failure"
                    />
                  </div>
                </div>
                <label class="cr-checkbox-row" style="font-size: 12.5px; margin-bottom: 8px">
                  <input v-model="obsBypassForwarded" type="checkbox" />
                  <span>Traffic forwarded when failed (Fail-Open observed)</span>
                </label>
                <button
                  v-if="mayAttest"
                  type="button"
                  class="cr-btn cr-btn-sm cr-btn-primary"
                  :disabled="busy !== null"
                  data-testid="poc-record-observations-btn"
                  @click="onRecordObservations"
                >
                  Record Stage-Gate Observations
                </button>
              </div>
            </section>

            <!-- Observe -> Enforce Transition & Session Runs -->
            <section class="cr-card" data-testid="poc-session-runs-card">
              <h2 class="cr-ops-card-h2">Observe → Enforce Gate &amp; Session Runs</h2>

              <div class="cr-ops-subcard" style="margin-bottom: 12px">
                <strong style="font-size: 13px">Observe → Enforce Gate Controls</strong>
                <div style="display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px">
                  <button
                    v-if="mayAttest"
                    type="button"
                    class="cr-btn cr-btn-sm"
                    :disabled="busy !== null"
                    data-testid="poc-request-enforcement-btn"
                    @click="onRequestEnforcement"
                  >
                    1. Request Enforcement
                  </button>
                  <button
                    v-if="mayAttest"
                    type="button"
                    class="cr-btn cr-btn-sm cr-btn-primary"
                    :disabled="busy !== null"
                    data-testid="poc-enable-enforcement-btn"
                    @click="onEnableEnforcement"
                  >
                    3. Enable Enforcement
                  </button>
                  <button
                    v-if="mayAttest && sessionView.enforcement_enabled"
                    type="button"
                    class="cr-btn cr-btn-sm cr-btn-danger"
                    :disabled="busy !== null"
                    data-testid="poc-disable-enforcement-btn"
                    @click="onDisableEnforcement"
                  >
                    Disable Enforcement
                  </button>
                </div>

                <div
                  v-if="enforcementRequest || sessionView.session.enforcement_request_id"
                  style="display: flex; flex-wrap: wrap; gap: 8px; align-items: flex-end; margin-top: 8px"
                >
                  <div style="flex: 1; min-width: 140px">
                    <label class="cr-field-label" :for="enfRoleId">Role</label>
                    <input :id="enfRoleId" v-model="enforcementApproveRole" type="text" class="cr-input" />
                  </div>
                  <div style="flex: 2; min-width: 180px">
                    <label class="cr-field-label" :for="enfHashId">Subject Hash</label>
                    <input
                      :id="enfHashId"
                      v-model="enforcementHashInput"
                      type="text"
                      class="cr-input"
                      placeholder="sha256:..."
                    />
                  </div>
                  <button
                    type="button"
                    class="cr-btn cr-btn-sm"
                    :disabled="busy !== null"
                    data-testid="poc-approve-enforcement-btn"
                    @click="onApproveEnforcement"
                  >
                    2. Approve
                  </button>
                </div>
              </div>

              <!-- POC Session Run Launcher -->
              <div class="cr-ops-subcard">
                <strong style="font-size: 13px">Execute Run Through POC Session</strong>
                <div class="cr-ops-form-grid" style="margin-top: 8px">
                  <div class="cr-field">
                    <label class="cr-field-label" :for="runTcSelectId">Permitted Test Case</label>
                    <div style="display: flex; gap: 6px">
                      <select
                        :id="runTcSelectId"
                        v-model="sessionRunTestCase"
                        class="cr-select"
                        data-testid="poc-run-testcase-select"
                      >
                        <option
                          v-for="tc in charter.charter.permitted_test_cases"
                          :key="tc"
                          :value="tc"
                        >
                          {{ tc }}
                        </option>
                      </select>
                      <button
                        type="button"
                        class="cr-btn cr-btn-sm"
                        :disabled="busy !== null"
                        data-testid="poc-resolve-inline-btn"
                        @click="onResolveSessionCase"
                      >
                        Resolve
                      </button>
                    </div>
                  </div>

                  <div class="cr-field">
                    <label class="cr-field-label" :for="runPlanInputId">Stimulus Plan ID</label>
                    <input
                      :id="runPlanInputId"
                      v-model="sessionPlanId"
                      type="text"
                      class="cr-input"
                      placeholder="spl_..."
                      data-testid="poc-run-plan-input"
                    />
                  </div>

                  <div class="cr-field">
                    <label class="cr-field-label" :for="runSeedInputId">Seed</label>
                    <input
                      :id="runSeedInputId"
                      v-model.number="sessionRunSeed"
                      type="number"
                      min="0"
                      class="cr-input"
                    />
                  </div>
                </div>

                <button
                  v-if="mayCreateSessionRun"
                  type="button"
                  class="cr-btn cr-btn-sm cr-btn-primary"
                  :disabled="busy !== null"
                  data-testid="poc-create-run-btn"
                  @click="onCreateSessionRun"
                >
                  Request POC Session Run
                </button>

                <div v-if="sessionView.session.runs?.length" style="margin-top: 10px">
                  <strong style="font-size: 12px">Session Runs ({{ sessionView.session.runs.length }}):</strong>
                  <div style="display: flex; flex-direction: column; gap: 6px; margin-top: 6px">
                    <div
                      v-for="sr in sessionView.session.runs"
                      :key="sr.run_id"
                      style="display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; padding: 6px 8px; border: 1px solid var(--cr-border); border-radius: 6px; background: var(--cr-surface)"
                      :data-testid="`poc-session-run-${sr.run_id}`"
                    >
                      <div style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap">
                        <RouterLink :to="`/operations/runs/${sr.run_id}`">
                          <code>{{ sr.run_id }}</code>
                        </RouterLink>
                        <code class="cr-format-tag">{{ sr.enforcement_mode }}</code>
                        <StatusBadge
                          v-if="sr.validity"
                          :status="sr.validity"
                          :label="sr.validity.toUpperCase()"
                        />
                      </div>
                      <div style="display: flex; gap: 6px">
                        <button
                          v-if="mayStartSessionRun && !sr.validity"
                          type="button"
                          class="cr-btn cr-btn-sm cr-btn-primary"
                          :disabled="busy !== null"
                          :data-testid="`poc-start-run-${sr.run_id}`"
                          @click="onStartPocRunInline(sr.run_id)"
                        >
                          Start POC Run
                        </button>
                        <RouterLink
                          v-if="sr.validity"
                          :to="`/operations/evidence/${sr.run_id}`"
                          class="cr-btn cr-btn-sm"
                        >
                          Evidence
                        </RouterLink>
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </section>
          </div>
        </template>
      </div>

      <!-- =================================================================== -->
      <!-- TAB 3: BAKE-OFF COMPARISON MATRIX                                   -->
      <!-- =================================================================== -->
      <div v-else-if="activeTab === 'bakeoff'" style="display: flex; flex-direction: column; gap: 16px" data-testid="poc-panel-bakeoff">
        <section class="cr-card">
          <div style="display: flex; flex-wrap: wrap; justify-content: space-between; gap: 10px; margin-bottom: 12px">
            <div>
              <h2 class="cr-ops-card-h2" style="margin-bottom: 4px">
                Prepare Multi-Candidate Bake-off (Identical Pinned Inputs, Separate Ranges)
              </h2>
              <p class="cr-field-desc">
                Competing products must run in separate POC reservations under this charter with
                identical topology, test case, seed, and stimulus-plan hash.
              </p>
            </div>
            <form
              style="display: inline-flex; gap: 6px; align-items: center"
              @submit.prevent="loadBakeOff(activeBakeoffId)"
            >
              <label :for="boLookupInputId" class="cr-ops-sr-only">Bake-off ID</label>
              <input
                :id="boLookupInputId"
                v-model="activeBakeoffId"
                type="search"
                class="cr-input"
                style="width: 190px; padding: 6px 10px; font-size: 13px"
                placeholder="poc_... bake-off ID"
                data-testid="bakeoff-lookup-input"
              />
              <button type="submit" class="cr-btn cr-btn-sm" data-testid="bakeoff-lookup-btn">
                Load Bake-off
              </button>
            </form>
          </div>

          <div class="cr-ops-form-grid" style="margin-bottom: 12px">
            <div class="cr-field">
              <label class="cr-field-label" :for="boTcSelectId">Permitted Test Case</label>
              <select
                :id="boTcSelectId"
                v-model="bakeoffTestCase"
                class="cr-select"
                data-testid="bakeoff-testcase-select"
              >
                <option v-for="tc in charter.charter.permitted_test_cases" :key="tc" :value="tc">
                  {{ tc }}
                </option>
              </select>
            </div>
            <div class="cr-field">
              <label class="cr-field-label" :for="boSeedInputId">Pinned Seed</label>
              <input
                :id="boSeedInputId"
                v-model.number="bakeoffSeed"
                type="number"
                min="0"
                class="cr-input"
                data-testid="bakeoff-seed-input"
              />
            </div>
            <div class="cr-field">
              <label class="cr-field-label" :for="boModeSelectId">Enforcement Mode</label>
              <select :id="boModeSelectId" v-model="bakeoffMode" class="cr-select">
                <option value="observation">Observation</option>
                <option value="enforcement">Enforcement</option>
              </select>
            </div>
          </div>

          <div style="display: flex; flex-direction: column; gap: 8px; margin-bottom: 12px">
            <div
              v-for="(cand, idx) in bakeoffCandidates"
              :key="idx"
              class="cr-ops-subcard"
              style="display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 8px; align-items: end"
              :data-testid="`bakeoff-candidate-row-${idx}`"
            >
              <div>
                <label class="cr-field-label" :for="`bo-cid-${idx}`">Candidate ID</label>
                <input
                  :id="`bo-cid-${idx}`"
                  v-model="cand.id"
                  type="text"
                  class="cr-input"
                  :data-testid="`bakeoff-cand-id-${idx}`"
                />
              </div>
              <div>
                <label class="cr-field-label" :for="`bo-ven-${idx}`">Vendor</label>
                <input
                  :id="`bo-ven-${idx}`"
                  v-model="cand.vendor"
                  type="text"
                  class="cr-input"
                  :data-testid="`bakeoff-cand-vendor-${idx}`"
                />
              </div>
              <div>
                <label class="cr-field-label" :for="`bo-prd-${idx}`">Product</label>
                <input
                  :id="`bo-prd-${idx}`"
                  v-model="cand.product"
                  type="text"
                  class="cr-input"
                  :data-testid="`bakeoff-cand-product-${idx}`"
                />
              </div>
              <div>
                <label class="cr-field-label" :for="`bo-ver-${idx}`">Version</label>
                <input
                  :id="`bo-ver-${idx}`"
                  v-model="cand.version"
                  type="text"
                  class="cr-input"
                  :data-testid="`bakeoff-cand-version-${idx}`"
                />
              </div>
              <div>
                <label class="cr-field-label" :for="`bo-res-${idx}`">Own Reservation ID</label>
                <input
                  :id="`bo-res-${idx}`"
                  v-model="cand.reservation_id"
                  type="text"
                  class="cr-input"
                  placeholder="res_..."
                  :data-testid="`bakeoff-cand-res-${idx}`"
                />
              </div>
              <div v-if="bakeoffCandidates.length > 2">
                <button
                  type="button"
                  class="cr-btn cr-btn-sm cr-btn-danger"
                  @click="removeBakeoffCandidate(idx)"
                >
                  Remove
                </button>
              </div>
            </div>
          </div>

          <div style="display: flex; gap: 8px; flex-wrap: wrap">
            <button type="button" class="cr-btn cr-btn-sm" @click="addBakeoffCandidate">
              + Add Candidate
            </button>
            <button
              v-if="mayCreateSessionRun"
              type="button"
              class="cr-btn cr-btn-primary"
              :disabled="busy !== null"
              data-testid="bakeoff-prepare-btn"
              @click="onCreateBakeOff"
            >
              {{ busy === 'create-bakeoff' ? 'Preparing…' : 'Prepare Bake-off & Draft Runs' }}
            </button>
          </div>
        </section>

        <!-- Refusal Banner when Pins Differ or Evidence Validity != VALID -->
        <div
          v-if="bakeoffRefusedError"
          class="cr-banner cr-banner-danger"
          role="alert"
          data-testid="bakeoff-refused-banner"
        >
          <ShellIcon name="error" :size="20" />
          <div style="flex: 1">
            <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
              <code class="cr-error-code" data-testid="bakeoff-refused-code">
                {{ bakeoffRefusedError.code }}
              </code>
              <strong>Bake-off Comparison Refused (Pin Mismatch or Unqualified Evidence)</strong>
            </div>
            <p style="margin: 6px 0 0; font-size: 13px">
              {{ sanitizeOperationsText(bakeoffRefusedError.message) }} — A bake-off never compares
              candidates when pinned manifest inputs differ, when candidates share a range, or when
              any candidate's evidence validity is not <code>VALID</code>.
            </p>
          </div>
        </div>

        <!-- Prepared Bake-off Spec & Candidate Run Controls -->
        <section v-if="activeBakeoff" class="cr-card" data-testid="bakeoff-spec-card">
          <div style="display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 12px">
            <div>
              <h2 class="cr-ops-card-h2" style="margin-bottom: 4px">
                Bake-off {{ activeBakeoff.id }} — Test Case <code>{{ activeBakeoff.test_case_id }}</code>
              </h2>
              <span class="cr-field-desc">
                Pinned Stimulus Plan Hash:
                <code data-testid="bakeoff-stimulus-hash">
                  {{ activeBakeoff.spec.stimulus_plan_hash }}
                </code>
                · Topology: <code>{{ activeBakeoff.spec.topology.id }}</code> · Seed:
                <strong>{{ activeBakeoff.spec.seed }}</strong>
              </span>
            </div>
            <button
              type="button"
              class="cr-btn cr-btn-primary"
              :disabled="busy !== null"
              data-testid="bakeoff-compare-btn"
              @click="onCompareBakeOff"
            >
              {{ busy === 'compare-bakeoff' ? 'Comparing…' : 'Compare Candidate Scorecards' }}
            </button>
          </div>

          <div class="cr-table-scroll">
            <table class="cr-table">
              <caption>Bake-off candidates and pinned run IDs</caption>
              <thead>
                <tr>
                  <th scope="col">Candidate</th>
                  <th scope="col">Product Baseline</th>
                  <th scope="col">Reservation</th>
                  <th scope="col">Pinned Run</th>
                  <th scope="col" style="text-align: right">Run Actions</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="c in activeBakeoff.candidates" :key="c.id">
                  <td><code>{{ c.id }}</code></td>
                  <td>{{ c.vendor }} {{ c.product }} {{ c.version }}</td>
                  <td><code>{{ c.reservation_id }}</code></td>
                  <td>
                    <RouterLink
                      v-if="activeBakeoff.runs[c.id]"
                      :to="`/operations/runs/${activeBakeoff.runs[c.id]}`"
                      :data-testid="`bakeoff-run-link-${c.id}`"
                    >
                      <code>{{ activeBakeoff.runs[c.id] }}</code>
                    </RouterLink>
                    <span v-else>—</span>
                  </td>
                  <td style="text-align: right">
                    <div v-if="activeBakeoff.runs[c.id]" style="display: inline-flex; gap: 6px">
                      <RouterLink
                        :to="`/operations/runs/${activeBakeoff.runs[c.id]}`"
                        class="cr-btn cr-btn-sm"
                      >
                        Approve / Inspect
                      </RouterLink>
                      <button
                        v-if="mayStartSessionRun"
                        type="button"
                        class="cr-btn cr-btn-sm cr-btn-primary"
                        :disabled="busy !== null"
                        :data-testid="`bakeoff-start-run-${c.id}`"
                        @click="onStartPocRunInline(activeBakeoff.runs[c.id])"
                      >
                        Start POC Run
                      </button>
                    </div>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <!-- Side-by-Side Bake-off Comparison Matrix -->
        <section
          v-if="bakeoffReport"
          class="cr-card"
          data-testid="bakeoff-matrix-card"
        >
          <div style="margin-bottom: 12px">
            <h2 class="cr-ops-card-h2" style="margin-bottom: 4px">
              Verified Bake-off Comparison Matrix
            </h2>
            <div class="cr-field-desc">
              Verified Pinned Manifest Inputs Hash:
              <code class="cr-format-tag" data-testid="bakeoff-pinned-hash">
                {{ bakeoffReport.report.pinned_hash }}
              </code>
              · Stimulus Plan Hash:
              <code>{{ shortHash(bakeoffReport.report.pinned.stimulus_plan_hash) }}</code> · All
              candidates verified <strong>VALID</strong> (no overall winner invented; per-measure
              leaders highlighted).
            </div>
          </div>

          <div class="cr-table-scroll">
            <table class="cr-table" data-testid="bakeoff-matrix-table">
              <caption>Side-by-side multi-candidate bake-off scorecard matrix</caption>
              <thead>
                <tr>
                  <th scope="col">Measure</th>
                  <th
                    v-for="cand in bakeoffReport.report.candidates"
                    :key="cand.candidate_id"
                    scope="col"
                  >
                    <div>{{ cand.vendor }} {{ cand.product }} {{ cand.version }}</div>
                    <div style="font-weight: 500; font-size: 11px">
                      <code>{{ cand.candidate_id }}</code> ·
                      <StatusBadge :status="cand.validity" :label="cand.validity.toUpperCase()" :dot="false" />
                    </div>
                  </th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="m in bakeoffReport.report.measures" :key="m">
                  <td>
                    <strong>{{ ALL_SCORE_MEASURES.find((x) => x.value === m)?.label ?? m }}</strong>
                  </td>
                  <td v-for="cand in bakeoffReport.report.candidates" :key="cand.candidate_id">
                    <div style="display: inline-flex; align-items: center; gap: 6px">
                      <span>{{ formatMeasureValue(m, cand.values[m]) }}</span>
                      <StatusBadge
                        v-if="(bakeoffReport.report.leaders[m] ?? []).includes(cand.candidate_id)"
                        status="approved"
                        label="Leader"
                        :dot="false"
                      />
                    </div>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>
      </div>

      <!-- =================================================================== -->
      <!-- TAB 4: VENDOR JIT ACCESS & SIX-STEP CLOSEOUT                        -->
      <!-- =================================================================== -->
      <div v-else-if="activeTab === 'governance'" class="cr-ops-two-col" data-testid="poc-panel-governance">
        <!-- Vendor JIT Management Access -->
        <section class="cr-card" data-testid="poc-vendor-card">
          <h2 class="cr-ops-card-h2">Vendor JIT Management Access ({{ sessionReservationId || 'select session' }})</h2>
          <p class="cr-field-desc" style="margin-bottom: 12px">
            Named charter operators:
            <code>{{ charter.charter.vendor?.operators?.join(', ') || 'none named' }}</code> · Max
            duration: {{ formatOpsDuration(charter.charter.vendor?.max_access_seconds) }} · Scope
            restricted strictly to DUT management boundary.
          </p>

          <div v-if="mayApproveCharter" class="cr-ops-subcard" style="margin-bottom: 12px">
            <strong style="font-size: 13px">Record Approved Vendor Member on Reservation</strong>
            <div style="display: flex; flex-wrap: wrap; gap: 8px; align-items: flex-end; margin-top: 8px">
              <div style="flex: 1; min-width: 140px">
                <label class="cr-field-label" :for="vmPrincipalId">Vendor Principal</label>
                <input
                  :id="vmPrincipalId"
                  v-model="newVendorMemberPrincipal"
                  type="text"
                  class="cr-input"
                  data-testid="vendor-member-principal-input"
                />
              </div>
              <div style="flex: 1; min-width: 120px">
                <label class="cr-field-label" :for="vmTargetsId">DUT Nodes</label>
                <input
                  :id="vmTargetsId"
                  v-model="newVendorMemberTargets"
                  type="text"
                  class="cr-input"
                  data-testid="vendor-member-targets-input"
                />
              </div>
              <button
                type="button"
                class="cr-btn cr-btn-sm cr-btn-primary"
                :disabled="busy !== null || !sessionReservationId"
                data-testid="vendor-record-member-btn"
                @click="onRecordVendorMember"
              >
                Record Member
              </button>
            </div>
          </div>

          <div v-if="mayAskVendorAccess" class="cr-ops-subcard" style="margin-bottom: 12px">
            <strong style="font-size: 13px">Request Just-in-Time Vendor Access</strong>
            <div style="display: flex; flex-wrap: wrap; gap: 8px; align-items: flex-end; margin-top: 8px">
              <div style="flex: 1; min-width: 120px">
                <label class="cr-field-label" :for="vgTargetsId">Target DUTs</label>
                <input :id="vgTargetsId" v-model="reqVendorTargets" type="text" class="cr-input" />
              </div>
              <div style="flex: 1; min-width: 110px">
                <label class="cr-field-label" :for="vgDurId">Seconds</label>
                <input
                  :id="vgDurId"
                  v-model.number="reqVendorDuration"
                  type="number"
                  min="60"
                  class="cr-input"
                />
              </div>
              <button
                type="button"
                class="cr-btn cr-btn-sm cr-btn-primary"
                :disabled="busy !== null || !sessionReservationId"
                data-testid="vendor-request-grant-btn"
                @click="onRequestVendorGrant"
              >
                Request JIT Grant
              </button>
            </div>
          </div>

          <div v-if="vendorMembers.length > 0" style="margin-bottom: 10px; font-size: 12.5px">
            <strong>Recorded Vendor Members:</strong>
            <span v-for="vm in vendorMembers" :key="vm.id" class="cr-format-tag" style="margin-left: 6px">
              {{ vm.principal }} ({{ vm.targets.join(',') }}{{ vm.revoked_at ? ' · ended' : '' }})
            </span>
          </div>

          <div>
            <strong style="font-size: 12.5px">Vendor Access Grants ({{ vendorGrants.length }}):</strong>
            <p v-if="vendorGrants.length === 0" class="cr-field-desc" style="margin-top: 4px">
              No vendor grants issued on this reservation.
            </p>
            <div v-else style="display: flex; flex-direction: column; gap: 8px; margin-top: 6px">
              <div
                v-for="vg in vendorGrants"
                :key="vg.id"
                class="cr-ops-subcard"
                :data-testid="`vendor-grant-${vg.id}`"
              >
                <div style="display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap">
                  <div>
                    <code>{{ vg.id }}</code> · Principal: <code>{{ vg.principal }}</code> · DUTs:
                    <code>{{ vg.targets.join(', ') }}</code>
                  </div>
                  <StatusBadge :status="vg.status" />
                </div>
                <div style="display: flex; gap: 6px; flex-wrap: wrap; margin-top: 8px">
                  <button
                    v-if="vg.status === 'requested'"
                    type="button"
                    class="cr-btn cr-btn-sm cr-btn-primary"
                    :disabled="Boolean(vendorGrantApprovalDisabledReason(auth, vg)) || busy !== null"
                    :title="vendorGrantApprovalDisabledReason(auth, vg) ?? 'Approve as security_approver'"
                    :data-testid="`vendor-grant-approve-${vg.id}`"
                    @click="onApproveVendorGrant(vg)"
                  >
                    Approve (Security)
                  </button>
                  <button
                    v-if="vg.status === 'requested' && mayAskVendorAccess"
                    type="button"
                    class="cr-btn cr-btn-sm"
                    :disabled="busy !== null"
                    :data-testid="`vendor-grant-activate-${vg.id}`"
                    @click="onActivateVendorGrant(vg)"
                  >
                    Activate
                  </button>
                  <button
                    v-if="mayRevokeAccess && (vg.status === 'requested' || vg.status === 'active')"
                    type="button"
                    class="cr-btn cr-btn-sm cr-btn-danger"
                    :disabled="busy !== null"
                    :data-testid="`vendor-grant-revoke-${vg.id}`"
                    @click="onRevokeVendorGrant(vg)"
                  >
                    Revoke
                  </button>
                </div>
              </div>
            </div>
          </div>
        </section>

        <!-- Six-Step Structured Closeout Checklist -->
        <section class="cr-card" data-testid="poc-closeout-card">
          <div style="display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 12px">
            <h2 class="cr-ops-card-h2" style="margin: 0">Six-Step POC Closeout Checklist</h2>
            <StatusBadge
              :status="closeout?.complete ? 'approved' : 'warning'"
              :label="closeout?.complete ? 'Closeout Complete' : `${closeout?.done_steps.length ?? 0} / 6 Complete`"
              data-testid="closeout-overall-badge"
            />
          </div>

          <div style="display: flex; flex-direction: column; gap: 10px">
            <div
              v-for="meta in CLOSEOUT_STEPS_META"
              :key="meta.step"
              class="cr-ops-subcard"
              :data-testid="`closeout-step-${meta.step}`"
            >
              <div style="display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap">
                <strong style="font-size: 13px">
                  {{ meta.order }}. {{ meta.title }}
                </strong>
                <StatusBadge
                  :status="closeout?.done_steps.includes(meta.step) ? 'approved' : 'pending'"
                  :label="closeout?.done_steps.includes(meta.step) ? 'Recorded Done' : 'Open'"
                  :dot="false"
                />
              </div>
              <p class="cr-field-desc" style="margin-top: 4px">{{ meta.description }}</p>

              <div
                v-if="closeoutEntryFor(meta.step)"
                class="cr-field-desc"
                style="margin-top: 6px; color: var(--cr-success-ink)"
              >
                Completed by <code>{{ closeoutEntryFor(meta.step)?.done_by }}</code> at
                {{ formatOpsTimestamp(closeoutEntryFor(meta.step)?.done_at) }} —
                {{ sanitizeOperationsText(closeoutEntryFor(meta.step)?.detail) }}
              </div>

              <!-- Action controls for open steps -->
              <div
                v-if="mayCloseout && sessionReservationId && !closeout?.done_steps.includes(meta.step)"
                style="margin-top: 8px; display: flex; flex-wrap: wrap; gap: 8px; align-items: flex-end"
              >
                <button
                  v-if="meta.step === 'vendor_access_revoked'"
                  type="button"
                  class="cr-btn cr-btn-sm cr-btn-danger"
                  :disabled="busy !== null"
                  data-testid="closeout-btn-revoke-vendor"
                  @click="onCloseoutStep1RevokeVendor"
                >
                  Revoke All Vendor Access
                </button>

                <button
                  v-else-if="meta.step === 'evidence_retained'"
                  type="button"
                  class="cr-btn cr-btn-sm cr-btn-primary"
                  :disabled="busy !== null"
                  data-testid="closeout-btn-evidence"
                  @click="onCloseoutStep2Evidence"
                >
                  Confirm Evidence Retained
                </button>

                <template v-else-if="meta.step === 'dut_restored'">
                  <button
                    v-if="sessionView?.range_id"
                    type="button"
                    class="cr-btn cr-btn-sm"
                    :disabled="busy !== null"
                    data-testid="closeout-btn-reset-range"
                    @click="onResetRangeForCloseout"
                  >
                    Reset Range to Baseline
                  </button>
                  <button
                    type="button"
                    class="cr-btn cr-btn-sm cr-btn-primary"
                    :disabled="busy !== null"
                    data-testid="closeout-btn-restore"
                    @click="onCloseoutStep3Restore"
                  >
                    Record Restore Receipts
                  </button>
                </template>

                <template v-else-if="meta.step === 'secrets_removed'">
                  <div style="flex: 1; min-width: 190px">
                    <label class="cr-field-label" :for="coSecretsId">
                      Removed <code>secret://</code> Refs
                    </label>
                    <input
                      :id="coSecretsId"
                      v-model="closeoutSecretsInput"
                      type="text"
                      class="cr-input"
                      data-testid="closeout-secrets-input"
                    />
                  </div>
                  <button
                    type="button"
                    class="cr-btn cr-btn-sm cr-btn-primary"
                    :disabled="busy !== null"
                    data-testid="closeout-btn-secrets"
                    @click="onCloseoutStep4Secrets"
                  >
                    Record Secrets Removed
                  </button>
                </template>

                <template v-else-if="meta.step === 'licences_removed'">
                  <div style="flex: 1; min-width: 190px">
                    <label class="cr-field-label" :for="coLicencesId">Removed Licences</label>
                    <input
                      :id="coLicencesId"
                      v-model="closeoutLicencesInput"
                      type="text"
                      class="cr-input"
                      data-testid="closeout-licences-input"
                    />
                  </div>
                  <button
                    type="button"
                    class="cr-btn cr-btn-sm cr-btn-primary"
                    :disabled="busy !== null"
                    data-testid="closeout-btn-licences"
                    @click="onCloseoutStep5Licences"
                  >
                    Record Licences Removed
                  </button>
                </template>

                <button
                  v-else-if="meta.step === 'range_released'"
                  type="button"
                  class="cr-btn cr-btn-sm cr-btn-danger"
                  :disabled="busy !== null"
                  data-testid="closeout-btn-release"
                  @click="onCloseoutStep6Release"
                >
                  Tear Down Range &amp; Complete Closeout
                </button>
              </div>
            </div>
          </div>
        </section>
      </div>
    </template>
  </div>
</template>

<style scoped>
.cr-ops-sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  border: 0;
}
.cr-ops-tablist {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  border-bottom: 1px solid var(--cr-border);
  padding-bottom: 8px;
}
.cr-ops-tab {
  border: 1px solid var(--cr-border);
  background: var(--cr-surface);
  color: var(--cr-ink-secondary);
  padding: 7px 14px;
  border-radius: 8px;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
}
.cr-ops-tab.active {
  background: var(--cr-primary);
  border-color: var(--cr-primary);
  color: var(--cr-primary-ink);
}
.cr-ops-two-col {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(380px, 1fr));
  gap: 16px;
}
.cr-ops-three-col {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 10px;
}
.cr-ops-card-h2 {
  font-size: 15.5px;
  font-weight: 700;
  margin: 0 0 12px;
  color: var(--cr-ink);
}
.cr-ops-subcard {
  border: 1px solid var(--cr-border);
  border-radius: var(--cr-radius);
  background: var(--cr-surface-subtle);
  padding: 11px 13px;
}
.cr-ops-kv-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: 10px 14px;
  margin: 0;
}
.cr-ops-kv-grid dt {
  font-size: 11.5px;
  font-weight: 650;
  color: var(--cr-ink-secondary);
}
.cr-ops-kv-grid dd {
  margin: 3px 0 0;
  font-size: 13px;
  color: var(--cr-ink);
}
.cr-ops-compact-list {
  margin: 4px 0 0;
  padding-left: 18px;
  font-size: 12.5px;
  color: var(--cr-ink);
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.cr-ops-form-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 10px 12px;
}
.cr-field-desc,
.cr-field-label,
label {
  color: var(--cr-ink-secondary);
}
</style>
