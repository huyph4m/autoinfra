<script setup lang="ts">
import { computed, onMounted, ref, useId, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import {
  ApiError,
  type DataTableColumn,
  DataTable,
  ErrorBanner,
  ModalDialog,
  ShellIcon,
  StatusBadge,
  useAuth,
  useToasts,
} from '../../../shell'
import { operationsApi } from '../api'
import type {
  CharterView,
  ControlClassValue,
  ScenarioSummaryRef,
  ScoreMeasureValue,
  TestCaseSummary,
  TopologyModeValue,
} from '../types'
import {
  ALL_SCORE_MEASURES,
  CONTROL_CLASS_OPTIONS,
  TOPOLOGY_MODE_LABELS,
  allowedTopologyModesForControl,
  canCreateCharter,
  defaultScorecardMeasuresForControl,
  defaultWindowLocalPair,
  formatOpsTimestamp,
  parseCsvTokens,
  parseSecretRefInput,
  shortHash,
  toIsoFromLocalInput,
} from '../utils'

const auth = useAuth()
const route = useRoute()
const router = useRouter()
const toasts = useToasts()
const uid = useId()

const controlFilterId = `cr-poc-ctrl-flt-${uid}`
const fTitleId = `cr-poc-title-${uid}`
const fSponsorId = `cr-poc-sponsor-${uid}`
const fEvaluatorId = `cr-poc-eval-${uid}`
const fControlId = `cr-poc-ctrl-${uid}`
const fTopoModeId = `cr-poc-tmode-${uid}`
const fSafetyId = `cr-poc-safe-${uid}`
const fRevisionId = `cr-poc-rev-${uid}`
const fVendorId = `cr-poc-prod-v-${uid}`
const fProductId = `cr-poc-prod-p-${uid}`
const fProdVerId = `cr-poc-prod-ver-${uid}`
const fFwVerId = `cr-poc-prod-fw-${uid}`
const fPolVerId = `cr-poc-prod-pol-${uid}`
const fDutNodesId = `cr-poc-duts-${uid}`
const fTargetNodesId = `cr-poc-tgts-${uid}`
const fStartId = `cr-poc-start-${uid}`
const fEndId = `cr-poc-end-${uid}`
const fMaxDurId = `cr-poc-maxdur-${uid}`
const fDataClassId = `cr-poc-dclass-${uid}`
const fSanAttestId = `cr-poc-san-${uid}`
const fRetDaysId = `cr-poc-ret-${uid}`
const fEvAccessId = `cr-poc-evacc-${uid}`
const fSecretRefsId = `cr-poc-secref-${uid}`
const fLicencesId = `cr-poc-lic-${uid}`
const fStopPrimaryId = `cr-poc-stop-p-${uid}`
const fStopDeputiesId = `cr-poc-stop-d-${uid}`
const fFailModeId = `cr-poc-failm-${uid}`
const fBypassPathId = `cr-poc-byp-p-${uid}`
const fBypassFailId = `cr-poc-byp-f-${uid}`
const fVendorOpsId = `cr-poc-vops-${uid}`
const fVendorMaxSecId = `cr-poc-vmax-${uid}`

// List state
const charters = ref<CharterView[]>([])
const total = ref(0)
const limit = ref(25)
const offset = ref(0)
const sortToken = ref('-created_at')
const searchQuery = ref('')
const controlFilter = ref('')
const loading = ref(true)
const listError = ref<ApiError | { code: string; message: string } | null>(null)

// Incoming query context (e.g. from poc_session_required guidance on /operations/runs)
const queryReservationId = computed(() =>
  typeof route.query.reservationId === 'string' ? route.query.reservationId.trim() : '',
)
const queryPlanId = computed(() =>
  typeof route.query.planId === 'string' ? route.query.planId.trim() : '',
)

// Create Charter Dialog state
const createOpen = ref(false)
const creating = ref(false)
const createError = ref<ApiError | { code: string; message: string } | null>(null)
const availableTestCases = ref<TestCaseSummary[]>([])
const approvedScenarios = ref<ScenarioSummaryRef[]>([])

const formTitle = ref('')
const formSponsor = ref('security-sponsor')
const formEvaluator = ref('')
const formControlClass = ref<ControlClassValue>('ips')
const formTopologyMode = ref<TopologyModeValue>('inline_transparent')
const formSafetyMode = ref<'controlled_validation' | 'live_fire_poc'>('controlled_validation')
const formRevisionId = ref('')
const formProdVendor = ref('acme-sec')
const formProdName = ref('shield-ips')
const formProdVersion = ref('7.2.1')
const formFwVersion = ref('fw-3.1')
const formPolicyVersion = ref('pol-baseline-1')
const formDutNodes = ref('dut')
const formTargetNodes = ref('target')
const formPermittedTestCases = ref<string[]>(['tcs_ipsBaselineHttp', 'tcs_ipsMalformedHeader'])
const formMeasures = ref<ScoreMeasureValue[]>(defaultScorecardMeasuresForControl('ips'))
const formWindowStart = ref('')
const formWindowEnd = ref('')
const formMaxDurationSeconds = ref(3600)
const formDataClass = ref<'synthetic' | 'sanitized'>('synthetic')
const formSanitizationAttestor = ref('')
const formRetentionDays = ref(90)
const formEvidenceAccess = ref('')
const formTempSecretRefs = ref('secret://tenants/acme/poc/dut-eval-token')
const formTempLicences = ref('shield-eval-30d')
const formStopPrimary = ref('')
const formStopDeputies = ref('')
const formFailMode = ref<'fail_closed' | 'fail_open'>('fail_closed')
const formIncludeBypass = ref(true)
const formBypassPath = ref('hw-bypass')
const formBypassFailure = ref('power_loss')
const formVendorOperators = ref('')
const formVendorMaxSeconds = ref(3600)

const mayCreate = computed(() => canCreateCharter(auth))

const allowedModes = computed(() => allowedTopologyModesForControl(formControlClass.value))

const matchingTestCasesForControl = computed(() =>
  availableTestCases.value.filter((tc) => tc.control_class === formControlClass.value),
)

const columns: DataTableColumn<CharterView>[] = [
  { key: 'title', label: 'Charter / Product Baseline', sortable: true },
  { key: 'control_class', label: 'Control', sortable: true, width: '145px' },
  { key: 'safety_mode', label: 'Safety Mode', sortable: true, width: '175px' },
  { key: 'approved', label: 'Dual-Approver Status', sortable: false, width: '210px' },
  { key: 'charter_hash', label: 'Charter Hash', sortable: false, width: '180px' },
  { key: 'created_at', label: 'Created', sortable: true, width: '175px' },
]

watch(formControlClass, (nextCtrl) => {
  const validModes = allowedTopologyModesForControl(nextCtrl)
  if (!validModes.includes(formTopologyMode.value)) {
    formTopologyMode.value = validModes[0]
  }
  formMeasures.value = defaultScorecardMeasuresForControl(nextCtrl)
  const matchingIds = availableTestCases.value
    .filter((tc) => tc.control_class === nextCtrl)
    .slice(0, 2)
    .map((tc) => tc.id)
  if (matchingIds.length > 0) {
    formPermittedTestCases.value = matchingIds
  }
})

async function loadCharters() {
  loading.value = true
  listError.value = null
  try {
    const res = await operationsApi.listCharters({
      limit: limit.value,
      offset: offset.value,
      sort: sortToken.value || undefined,
      q: searchQuery.value || undefined,
      control_class: controlFilter.value || undefined,
    })
    charters.value = res.items
    total.value = res.total
  } catch (err) {
    listError.value =
      err instanceof ApiError
        ? err
        : { code: 'charters_load_failed', message: 'Unable to load POC charters.' }
  } finally {
    loading.value = false
  }
}

async function openCreateDialog() {
  const win = defaultWindowLocalPair(72)
  formWindowStart.value = win.start
  formWindowEnd.value = win.end
  const currentUserId = auth.state.user?.id ?? 'evaluator'
  if (!formEvaluator.value) formEvaluator.value = currentUserId
  if (!formStopPrimary.value) formStopPrimary.value = currentUserId
  if (!formEvidenceAccess.value) formEvidenceAccess.value = currentUserId
  createError.value = null
  createOpen.value = true

  await Promise.all([
    operationsApi
      .listTestCases({ limit: 200 })
      .then((r) => {
        availableTestCases.value = r.items
      })
      .catch(() => undefined),
    operationsApi
      .listApprovedScenarios(100)
      .then(async (r) => {
        const detailed: ScenarioSummaryRef[] = []
        for (const item of r.items.slice(0, 15)) {
          try {
            detailed.push(await operationsApi.getScenario(item.id))
          } catch {
            detailed.push(item)
          }
        }
        approvedScenarios.value = detailed.filter((s) => Boolean(s.latest_approved_revision_id))
      })
      .catch(() => {
        approvedScenarios.value = []
      }),
  ])
}

function togglePermittedCase(tcId: string) {
  const set = new Set(formPermittedTestCases.value)
  if (set.has(tcId)) set.delete(tcId)
  else set.add(tcId)
  formPermittedTestCases.value = Array.from(set).sort()
}

function toggleMeasure(m: ScoreMeasureValue) {
  const set = new Set(formMeasures.value)
  if (set.has(m)) set.delete(m)
  else set.add(m)
  formMeasures.value = Array.from(set)
}

async function onSubmitCreateCharter() {
  if (!formTitle.value.trim()) {
    createError.value = { code: 'title_required', message: 'Enter a charter title.' }
    return
  }
  const duts = parseCsvTokens(formDutNodes.value)
  const targets = parseCsvTokens(formTargetNodes.value)
  if (duts.length === 0 || targets.length === 0) {
    createError.value = {
      code: 'scope_required',
      message: 'Specify at least one DUT node and one range-owned target node.',
    }
    return
  }
  if (formPermittedTestCases.value.length === 0) {
    createError.value = {
      code: 'test_cases_required',
      message: 'Select at least one permitted test case.',
    }
    return
  }
  if (formMeasures.value.length === 0) {
    createError.value = {
      code: 'measures_required',
      message: 'Select at least one scorecard measure.',
    }
    return
  }
  const startIso = toIsoFromLocalInput(formWindowStart.value)
  const endIso = toIsoFromLocalInput(formWindowEnd.value)
  if (!startIso || !endIso) {
    createError.value = {
      code: 'window_invalid',
      message: 'Provide valid engagement window start and end timestamps.',
    }
    return
  }
  const parsedSecrets = parseSecretRefInput(formTempSecretRefs.value)
  if (parsedSecrets.error) {
    createError.value = { code: 'invalid_secret_ref', message: parsedSecrets.error }
    return
  }

  creating.value = true
  createError.value = null
  try {
    const evAccess = parseCsvTokens(formEvidenceAccess.value)
    const deputies = parseCsvTokens(formStopDeputies.value)
    const vendorOps = parseCsvTokens(formVendorOperators.value)
    const tempLicences = parseCsvTokens(formTempLicences.value)

    const created = await operationsApi.createCharter({
      topology_revision_id: formRevisionId.value.trim() || null,
      charter: {
        title: formTitle.value.trim(),
        sponsor: formSponsor.value.trim() || 'sponsor',
        evaluator: formEvaluator.value.trim() || (auth.state.user?.id ?? 'evaluator'),
        control_class: formControlClass.value,
        product: {
          vendor: formProdVendor.value.trim(),
          product: formProdName.value.trim(),
          version: formProdVersion.value.trim(),
          firmware_version: formFwVersion.value.trim(),
          policy_version: formPolicyVersion.value.trim(),
        },
        topology_mode: formTopologyMode.value,
        scope: {
          dut_nodes: duts,
          target_nodes: targets,
          non_destructive_only: true,
        },
        permitted_test_cases: [...formPermittedTestCases.value],
        scorecard: {
          version: 'sc-1',
          measures: [...formMeasures.value],
        },
        data_handling: {
          data_class: formDataClass.value,
          sanitization_attested_by:
            formDataClass.value === 'sanitized'
              ? formSanitizationAttestor.value.trim() || null
              : null,
          evidence_retention_days: Math.max(1, Math.floor(formRetentionDays.value)),
          evidence_access: evAccess.length > 0 ? evAccess : [auth.state.user?.id ?? 'evaluator'],
          temporary_secret_refs: parsedSecrets.refs.map((ref) => ({ ref })),
          temporary_licences: tempLicences,
        },
        window: {
          start: startIso,
          end: endIso,
        },
        max_run_duration_seconds: Math.max(60, Math.floor(formMaxDurationSeconds.value)),
        safety_mode: formSafetyMode.value,
        stop_authority: {
          primary: formStopPrimary.value.trim() || (auth.state.user?.id ?? 'operator'),
          deputies,
        },
        observe_first: true,
        agreements: {
          fail_mode: formFailMode.value,
          agreed_by: [formStopPrimary.value.trim() || (auth.state.user?.id ?? 'operator')],
          bypass_test:
            formIncludeBypass.value && formBypassPath.value.trim()
              ? {
                  path: formBypassPath.value.trim(),
                  induced_failure: formBypassFailure.value.trim() || 'power_loss',
                  expected: formFailMode.value,
                }
              : null,
        },
        vendor: {
          max_access_seconds: Math.max(60, Math.min(28800, Math.floor(formVendorMaxSeconds.value))),
          operators: vendorOps,
        },
      },
    })

    createOpen.value = false
    toasts.success(`Created POC charter ${created.id}.`)
    await router.push({
      path: `/operations/poc/charters/${created.id}`,
      query: {
        reservationId: queryReservationId.value || undefined,
        planId: queryPlanId.value || undefined,
      },
    })
  } catch (err) {
    createError.value =
      err instanceof ApiError
        ? err
        : { code: 'charter_create_failed', message: 'Failed to create POC charter.' }
  } finally {
    creating.value = false
  }
}

function charterTargetRoute(charterId: string) {
  return {
    path: `/operations/poc/charters/${charterId}`,
    query: {
      reservationId: queryReservationId.value || undefined,
      planId: queryPlanId.value || undefined,
    },
  }
}

function openCharterRow(row: CharterView) {
  void router.push(charterTargetRoute(row.id))
}

watch(
  () => [offset.value, limit.value, sortToken.value, searchQuery.value, controlFilter.value],
  () => {
    void loadCharters()
  },
)

onMounted(() => {
  void loadCharters()
})
</script>

<template>
  <div class="cr-ops-page" data-testid="poc-view">
    <div class="cr-page-header">
      <div>
        <h1>POC Charters, Sessions &amp; Bake-offs</h1>
        <p>
          Immutable POC charters with dual security/network approval, stage-gated sessions
          (observe-before-enforce), JIT vendor DUT access, pinned multi-candidate bake-offs, and
          six-step closeout checklists.
        </p>
      </div>
      <div style="display: flex; gap: 8px; align-items: center">
        <button
          type="button"
          class="cr-btn"
          data-testid="poc-refresh-btn"
          @click="loadCharters"
        >
          <ShellIcon name="refresh" :size="15" />
          <span>Refresh</span>
        </button>
        <button
          v-if="mayCreate"
          type="button"
          class="cr-btn cr-btn-primary"
          data-testid="poc-open-create-btn"
          @click="openCreateDialog"
        >
          <ShellIcon name="plus" :size="15" />
          <span>New POC Charter</span>
        </button>
      </div>
    </div>

    <!-- Context Handoff Banner when redirected from /operations/runs or Resolver -->
    <div
      v-if="queryReservationId || queryPlanId"
      class="cr-banner cr-banner-info"
      style="margin-bottom: 16px"
      data-testid="poc-context-banner"
    >
      <ShellIcon name="info" :size="18" />
      <div style="flex: 1">
        <strong>POC Session Context Active:</strong>
        <span v-if="queryReservationId">
          Reservation <code>{{ queryReservationId }}</code>
        </span>
        <span v-if="queryPlanId">
          · Resolved Stimulus Plan <code>{{ queryPlanId }}</code>
        </span>
        — Select an approved charter below (or create one) to manage its POC session, stage gates,
        and runs.
      </div>
    </div>

    <DataTable
      v-model:search="searchQuery"
      v-model:sort="sortToken"
      v-model:limit="limit"
      v-model:offset="offset"
      :columns="columns"
      :items="charters"
      :total="total"
      clickable-rows
      :loading="loading"
      :error="listError"
      search-placeholder="Search POC charters by ID, title, or creator…"
      empty-title="No POC charters yet"
      empty-description="Create a POC charter defining product baseline, topology placement mode, permitted test cases, and stop authority."
      caption="POC charters table"
      @row-click="openCharterRow"
      @retry="loadCharters"
    >
      <template #filters>
        <div style="display: inline-flex; align-items: center; gap: 6px">
          <label
            :for="controlFilterId"
            style="font-size: 12.5px; font-weight: 600; color: var(--cr-ink-secondary)"
          >
            Control:
          </label>
          <select
            :id="controlFilterId"
            v-model="controlFilter"
            class="cr-select"
            style="width: auto; min-width: 145px; padding: 5px 8px; font-size: 12.5px"
            data-testid="poc-control-filter"
            @change="offset = 0"
          >
            <option value="">All controls</option>
            <option v-for="opt in CONTROL_CLASS_OPTIONS" :key="opt.value" :value="opt.value">
              {{ opt.label }}
            </option>
          </select>
        </div>
      </template>

      <template #cell-title="{ row }">
        <div style="display: flex; flex-direction: column; gap: 3px">
          <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
            <RouterLink
              :to="charterTargetRoute(row.id)"
              style="font-weight: 650; color: var(--cr-ink); text-decoration: underline"
              :data-testid="`charter-link-${row.id}`"
              @click.stop
            >
              {{ row.title }}
            </RouterLink>
            <code class="cr-format-tag">{{ row.id }}</code>
          </div>
          <span class="cr-field-desc">
            {{ row.charter.product.vendor }} {{ row.charter.product.product }}
            {{ row.charter.product.version }} · Mode:
            <code>{{ row.charter.topology_mode }}</code> · Stop:
            <code>{{ row.charter.stop_authority.primary }}</code>
          </span>
        </div>
      </template>

      <template #cell-control_class="{ row }">
        <StatusBadge :status="row.control_class" :dot="false" />
      </template>

      <template #cell-safety_mode="{ row }">
        <StatusBadge :status="row.safety_mode" />
      </template>

      <template #cell-approved="{ row }">
        <div style="display: flex; flex-wrap: wrap; gap: 4px">
          <StatusBadge v-if="row.approved" status="approved" label="Dual Approved" />
          <StatusBadge
            v-else-if="!row.approval_request_id"
            status="draft"
            label="Draft (Unsubmitted)"
          />
          <template v-else>
            <StatusBadge
              v-for="r in row.required_approver_roles"
              :key="r"
              status="waiting_for_approval"
              :label="`Needs: ${r}`"
              :dot="false"
            />
          </template>
        </div>
      </template>

      <template #cell-charter_hash="{ row }">
        <code class="cr-format-tag" :title="row.charter_hash">
          {{ shortHash(row.charter_hash, 12) }}
        </code>
      </template>

      <template #cell-created_at="{ row }">
        <span style="font-size: 12.5px">{{ formatOpsTimestamp(row.created_at) }}</span>
      </template>

      <template #row-actions="{ row }">
        <RouterLink
          :to="charterTargetRoute(row.id)"
          class="cr-btn cr-btn-sm"
          :data-testid="`charter-open-${row.id}`"
        >
          Workspace
        </RouterLink>
      </template>
    </DataTable>

    <!-- Create POC Charter Dialog -->
    <ModalDialog
      :open="createOpen"
      title="Create Immutable POC Charter"
      wide
      test-id="create-charter-dialog"
      @close="createOpen = false"
    >
      <ErrorBanner
        v-if="createError"
        :error="createError"
        dismissible
        style="margin-bottom: 14px"
        @dismiss="createError = null"
      />

      <form id="cr-create-charter-form" novalidate @submit.prevent="onSubmitCreateCharter">
        <fieldset class="cr-fieldset">
          <legend>1. Charter Identity &amp; Control Placement</legend>
          <div class="cr-ops-form-grid">
            <div class="cr-field" style="grid-column: 1 / -1">
              <label class="cr-field-label" :for="fTitleId">
                Charter Title <span class="cr-required-star" aria-hidden="true">*</span>
              </label>
              <input
                :id="fTitleId"
                v-model="formTitle"
                type="text"
                class="cr-input"
                placeholder="e.g. Enterprise Inline IPS Q4 Bake-off"
                data-testid="charter-title-input"
              />
            </div>

            <div class="cr-field">
              <label class="cr-field-label" :for="fControlId">Control Class</label>
              <select
                :id="fControlId"
                v-model="formControlClass"
                class="cr-select"
                data-testid="charter-control-select"
              >
                <option v-for="opt in CONTROL_CLASS_OPTIONS" :key="opt.value" :value="opt.value">
                  {{ opt.label }}
                </option>
              </select>
            </div>

            <div class="cr-field">
              <label class="cr-field-label" :for="fTopoModeId">Topology Placement Mode</label>
              <select
                :id="fTopoModeId"
                v-model="formTopologyMode"
                class="cr-select"
                data-testid="charter-topology-mode-select"
              >
                <option v-for="m in allowedModes" :key="m" :value="m">
                  {{ TOPOLOGY_MODE_LABELS[m] ?? m }}
                </option>
              </select>
            </div>

            <div class="cr-field">
              <label class="cr-field-label" :for="fSafetyId">Safety Mode</label>
              <select
                :id="fSafetyId"
                v-model="formSafetyMode"
                class="cr-select"
                data-testid="charter-safety-select"
              >
                <option value="controlled_validation">Controlled Validation</option>
                <option value="live_fire_poc">Live Fire POC</option>
              </select>
            </div>

            <div class="cr-field">
              <label class="cr-field-label" :for="fRevisionId">
                Pinned Approved Topology Revision (optional)
              </label>
              <select
                v-if="approvedScenarios.length > 0"
                :id="fRevisionId"
                v-model="formRevisionId"
                class="cr-select"
                data-testid="charter-revision-select"
              >
                <option value="">Unpinned (any approved matching topology)</option>
                <option
                  v-for="sc in approvedScenarios"
                  :key="sc.id"
                  :value="sc.latest_approved_revision_id ?? ''"
                >
                  {{ sc.title }} ({{ sc.latest_approved_revision_id }})
                </option>
              </select>
              <input
                v-else
                :id="fRevisionId"
                v-model="formRevisionId"
                type="text"
                class="cr-input"
                placeholder="rev_... (optional)"
                data-testid="charter-revision-input"
              />
            </div>

            <div class="cr-field">
              <label class="cr-field-label" :for="fSponsorId">Sponsor ID</label>
              <input
                :id="fSponsorId"
                v-model="formSponsor"
                type="text"
                class="cr-input"
                data-testid="charter-sponsor-input"
              />
            </div>

            <div class="cr-field">
              <label class="cr-field-label" :for="fEvaluatorId">Named Evaluator User ID</label>
              <input
                :id="fEvaluatorId"
                v-model="formEvaluator"
                type="text"
                class="cr-input"
                data-testid="charter-evaluator-input"
              />
            </div>
          </div>
        </fieldset>

        <fieldset class="cr-fieldset">
          <legend>2. Product Baseline &amp; Topology Scope</legend>
          <div class="cr-ops-form-grid">
            <div class="cr-field">
              <label class="cr-field-label" :for="fVendorId">Vendor</label>
              <input
                :id="fVendorId"
                v-model="formProdVendor"
                type="text"
                class="cr-input"
                data-testid="charter-vendor-input"
              />
            </div>
            <div class="cr-field">
              <label class="cr-field-label" :for="fProductId">Product</label>
              <input
                :id="fProductId"
                v-model="formProdName"
                type="text"
                class="cr-input"
                data-testid="charter-product-input"
              />
            </div>
            <div class="cr-field">
              <label class="cr-field-label" :for="fProdVerId">Software Version</label>
              <input
                :id="fProdVerId"
                v-model="formProdVersion"
                type="text"
                class="cr-input"
                data-testid="charter-version-input"
              />
            </div>
            <div class="cr-field">
              <label class="cr-field-label" :for="fFwVerId">Firmware Version</label>
              <input :id="fFwVerId" v-model="formFwVersion" type="text" class="cr-input" />
            </div>
            <div class="cr-field">
              <label class="cr-field-label" :for="fPolVerId">Policy Baseline Version</label>
              <input :id="fPolVerId" v-model="formPolicyVersion" type="text" class="cr-input" />
            </div>
            <div class="cr-field">
              <label class="cr-field-label" :for="fMaxDurId">Max Run Duration (seconds)</label>
              <input
                :id="fMaxDurId"
                v-model.number="formMaxDurationSeconds"
                type="number"
                min="60"
                class="cr-input"
              />
            </div>
            <div class="cr-field">
              <label class="cr-field-label" :for="fDutNodesId">DUT Node IDs (CSV)</label>
              <input
                :id="fDutNodesId"
                v-model="formDutNodes"
                type="text"
                class="cr-input"
                data-testid="charter-dut-nodes-input"
              />
            </div>
            <div class="cr-field">
              <label class="cr-field-label" :for="fTargetNodesId">Target Node IDs (CSV)</label>
              <input
                :id="fTargetNodesId"
                v-model="formTargetNodes"
                type="text"
                class="cr-input"
                data-testid="charter-target-nodes-input"
              />
            </div>
            <div class="cr-field">
              <label class="cr-field-label" :for="fStartId">Engagement Window Start</label>
              <input
                :id="fStartId"
                v-model="formWindowStart"
                type="datetime-local"
                class="cr-input"
              />
            </div>
            <div class="cr-field">
              <label class="cr-field-label" :for="fEndId">Engagement Window End</label>
              <input
                :id="fEndId"
                v-model="formWindowEnd"
                type="datetime-local"
                class="cr-input"
              />
            </div>
          </div>
        </fieldset>

        <fieldset class="cr-fieldset">
          <legend>3. Permitted Test Cases &amp; Agreed Scorecard</legend>
          <div class="cr-field">
            <span class="cr-field-label">Permitted Test Cases ({{ formControlClass }}):</span>
            <div style="display: flex; flex-wrap: wrap; gap: 8px; margin-top: 4px">
              <label
                v-for="tc in matchingTestCasesForControl.length > 0
                  ? matchingTestCasesForControl
                  : availableTestCases"
                :key="tc.id"
                class="cr-checkbox-row"
                style="
                  border: 1px solid var(--cr-border);
                  padding: 5px 10px;
                  border-radius: 8px;
                  background: var(--cr-surface);
                "
              >
                <input
                  type="checkbox"
                  :checked="formPermittedTestCases.includes(tc.id)"
                  :data-testid="`charter-tc-check-${tc.id}`"
                  @change="togglePermittedCase(tc.id)"
                />
                <span>{{ tc.title }} (<code>{{ tc.id }}</code>)</span>
              </label>
            </div>
          </div>

          <div class="cr-field">
            <span class="cr-field-label">Scorecard Comparison Measures:</span>
            <div style="display: flex; flex-wrap: wrap; gap: 8px; margin-top: 4px">
              <label
                v-for="m in ALL_SCORE_MEASURES"
                :key="m.value"
                class="cr-checkbox-row"
                style="
                  border: 1px solid var(--cr-border);
                  padding: 5px 10px;
                  border-radius: 8px;
                  background: var(--cr-surface);
                "
              >
                <input
                  type="checkbox"
                  :checked="formMeasures.includes(m.value)"
                  @change="toggleMeasure(m.value)"
                />
                <span>{{ m.label }}</span>
              </label>
            </div>
          </div>
        </fieldset>

        <fieldset class="cr-fieldset">
          <legend>4. Data Handling, Stop Authority, Agreements &amp; Vendor Terms</legend>
          <div class="cr-ops-form-grid">
            <div class="cr-field">
              <label class="cr-field-label" :for="fDataClassId">
                Data Classification (Production Forbidden)
              </label>
              <select :id="fDataClassId" v-model="formDataClass" class="cr-select">
                <option value="synthetic">Synthetic Only</option>
                <option value="sanitized">Sanitized (Requires Attestor)</option>
              </select>
            </div>

            <div v-if="formDataClass === 'sanitized'" class="cr-field">
              <label class="cr-field-label" :for="fSanAttestId">Sanitization Attested By</label>
              <input :id="fSanAttestId" v-model="formSanitizationAttestor" type="text" class="cr-input" />
            </div>

            <div class="cr-field">
              <label class="cr-field-label" :for="fRetDaysId">Evidence Retention (Days)</label>
              <input
                :id="fRetDaysId"
                v-model.number="formRetentionDays"
                type="number"
                min="1"
                max="3650"
                class="cr-input"
              />
            </div>

            <div class="cr-field">
              <label class="cr-field-label" :for="fEvAccessId">Evidence Access Principals (CSV)</label>
              <input :id="fEvAccessId" v-model="formEvidenceAccess" type="text" class="cr-input" />
            </div>

            <div class="cr-field">
              <label class="cr-field-label" :for="fSecretRefsId">
                Temporary Credential Refs (<code>secret://</code> only)
              </label>
              <input
                :id="fSecretRefsId"
                v-model="formTempSecretRefs"
                type="text"
                class="cr-input"
                placeholder="secret://tenants/acme/poc/..."
                data-testid="charter-secret-refs-input"
              />
            </div>

            <div class="cr-field">
              <label class="cr-field-label" :for="fLicencesId">Temporary Licences (CSV)</label>
              <input
                :id="fLicencesId"
                v-model="formTempLicences"
                type="text"
                class="cr-input"
                data-testid="charter-licences-input"
              />
            </div>

            <div class="cr-field">
              <label class="cr-field-label" :for="fStopPrimaryId">Primary Stop Authority</label>
              <input
                :id="fStopPrimaryId"
                v-model="formStopPrimary"
                type="text"
                class="cr-input"
                data-testid="charter-stop-primary-input"
              />
            </div>

            <div class="cr-field">
              <label class="cr-field-label" :for="fStopDeputiesId">Stop Deputies (CSV)</label>
              <input :id="fStopDeputiesId" v-model="formStopDeputies" type="text" class="cr-input" />
            </div>

            <div class="cr-field">
              <label class="cr-field-label" :for="fFailModeId">Agreed DUT Fail Mode</label>
              <select :id="fFailModeId" v-model="formFailMode" class="cr-select">
                <option value="fail_closed">Fail Closed</option>
                <option value="fail_open">Fail Open</option>
              </select>
            </div>

            <div class="cr-field">
              <label class="cr-checkbox-row" style="margin-top: 24px">
                <input v-model="formIncludeBypass" type="checkbox" />
                <span>Require Bypass Test Agreement</span>
              </label>
            </div>

            <div v-if="formIncludeBypass" class="cr-field">
              <label class="cr-field-label" :for="fBypassPathId">Bypass Path Label</label>
              <input :id="fBypassPathId" v-model="formBypassPath" type="text" class="cr-input" />
            </div>

            <div v-if="formIncludeBypass" class="cr-field">
              <label class="cr-field-label" :for="fBypassFailId">Induced Failure</label>
              <input :id="fBypassFailId" v-model="formBypassFailure" type="text" class="cr-input" />
            </div>

            <div class="cr-field">
              <label class="cr-field-label" :for="fVendorOpsId">
                Named Vendor Operator User IDs (CSV)
              </label>
              <input
                :id="fVendorOpsId"
                v-model="formVendorOperators"
                type="text"
                class="cr-input"
                placeholder="usr_..."
                data-testid="charter-vendor-ops-input"
              />
            </div>

            <div class="cr-field">
              <label class="cr-field-label" :for="fVendorMaxSecId">Max Vendor JIT Access (s)</label>
              <input
                :id="fVendorMaxSecId"
                v-model.number="formVendorMaxSeconds"
                type="number"
                min="60"
                max="28800"
                class="cr-input"
              />
            </div>
          </div>
        </fieldset>
      </form>

      <template #footer>
        <button type="button" class="cr-btn" @click="createOpen = false">Cancel</button>
        <button
          type="submit"
          form="cr-create-charter-form"
          class="cr-btn cr-btn-primary"
          :disabled="creating"
          data-testid="charter-create-submit-btn"
        >
          {{ creating ? 'Creating Charter…' : 'Create Charter' }}
        </button>
      </template>
    </ModalDialog>
  </div>
</template>

<style scoped>
.cr-ops-form-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: 10px 14px;
}
:deep(.cr-table-footer),
:deep(.cr-table-footer label),
.cr-field-desc,
.cr-field-label,
label {
  color: var(--cr-ink-secondary);
}
</style>
