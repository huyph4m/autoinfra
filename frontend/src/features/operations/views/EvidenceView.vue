<script setup lang="ts">
import { computed, onMounted, ref, useId, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import {
  ApiError,
  type DataTableColumn,
  DataTable,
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
  EvidenceRecoverView,
  EvidenceView as EvidenceManifestView,
  RunView,
  ScorecardView,
} from '../types'
import {
  canExportEvidence,
  canRecoverEvidence,
  downloadBlobFile,
  explainEvidenceValidity,
  formatLatencyMs,
  formatOpsTimestamp,
  formatRatioPercent,
  sanitizeOperationsText,
  shortHash,
} from '../utils'

const route = useRoute()
const router = useRouter()
const auth = useAuth()
const { confirm } = useConfirm()
const toasts = useToasts()
const uid = useId()

const lookupRunInputId = `cr-ev-lookup-${uid}`
const validityFilterId = `cr-ev-val-filter-${uid}`

// Closed runs browser state
const closedRuns = ref<RunView[]>([])
const runsLoading = ref(true)
const runsError = ref<ApiError | { code: string; message: string } | null>(null)
const searchQuery = ref('')
const validityFilter = ref('')
const sortToken = ref('-created_at')
const pageLimit = ref(10)
const pageOffset = ref(0)
const manualRunId = ref('')

// Selected run evidence & scorecard state
const selectedRunId = computed(() =>
  typeof route.params.runId === 'string' ? route.params.runId.trim() : '',
)

const detailLoading = ref(false)
const notFound = ref(false)
const evidence = ref<EvidenceManifestView | null>(null)
const evidenceError = ref<ApiError | { code: string; message: string } | null>(null)
const scorecard = ref<ScorecardView | null>(null)
const scorecardError = ref<ApiError | { code: string; message: string } | null>(null)

const exporting = ref(false)
const recovering = ref(false)
const recoverError = ref<ApiError | { code: string; message: string } | null>(null)
const recoverResult = ref<EvidenceRecoverView | null>(null)
const lastRecoverReason = ref('')

const mayExport = computed(() => canExportEvidence(auth))
const mayRecover = computed(() => canRecoverEvidence(auth))

const runColumns: DataTableColumn<RunView>[] = [
  { key: 'id', label: 'Run / Test Case', sortable: true },
  { key: 'safety_class', label: 'Safety Class', sortable: true, width: '165px' },
  { key: 'validity', label: 'Qualification', sortable: false, width: '150px' },
  { key: 'package', label: 'Package Digest', sortable: false, width: '200px' },
  { key: 'created_at', label: 'Completed', sortable: true, width: '175px' },
]

const filteredRuns = computed(() => {
  const vf = validityFilter.value.trim().toLowerCase()
  if (!vf) return closedRuns.value
  return closedRuns.value.filter((r) => (r.result?.validity ?? '').toLowerCase() === vf)
})

const qualificationSummary = computed(() => {
  if (evidenceError.value && evidenceError.value.code === 'evidence_integrity_failed') {
    const detailsProbs =
      evidenceError.value instanceof ApiError &&
      Array.isArray(evidenceError.value.details?.problems)
        ? (evidenceError.value.details.problems as string[])
        : []
    return explainEvidenceValidity('invalid', false, detailsProbs)
  }
  if (!evidence.value) return null
  return explainEvidenceValidity(
    evidence.value.validity,
    evidence.value.verified,
    evidence.value.problems,
  )
})

const exportDisabledReason = computed(() => {
  if (!evidence.value) return 'Load a verified evidence package first.'
  if (!evidence.value.verified) {
    return 'Export withheld: package failed hash integrity verification (Invariant 5).'
  }
  if (!mayExport.value) {
    return 'Requires evidence.export permission (evaluator on own reservation, auditor, or admin).'
  }
  return null
})

function phaseQualificationReasons(phaseName: string): string[] {
  const found = scorecard.value?.scorecard.qualification?.phases?.find(
    (p) => p.phase === phaseName,
  )
  return found?.reasons ?? []
}

async function loadClosedRuns() {
  runsLoading.value = true
  runsError.value = null
  try {
    const res = await operationsApi.listRuns({ state: 'closed', limit: 100 })
    closedRuns.value = res.items
  } catch (err) {
    runsError.value =
      err instanceof ApiError
        ? err
        : { code: 'evidence_runs_failed', message: 'Unable to list closed evaluation runs.' }
  } finally {
    runsLoading.value = false
  }
}

async function loadEvidenceInspector(targetRunId: string, preserveRecoverResult = false) {
  if (!targetRunId) {
    evidence.value = null
    scorecard.value = null
    evidenceError.value = null
    scorecardError.value = null
    notFound.value = false
    return
  }
  detailLoading.value = true
  notFound.value = false
  evidence.value = null
  scorecard.value = null
  evidenceError.value = null
  scorecardError.value = null
  recoverError.value = null
  if (!preserveRecoverResult) {
    recoverResult.value = null
  }

  try {
    const ev = await operationsApi.getEvidence(targetRunId)
    evidence.value = ev
    if (ev.verified) {
      try {
        scorecard.value = await operationsApi.getScorecard(targetRunId)
      } catch (sErr) {
        if (sErr instanceof ApiError && sErr.status === 404) {
          scorecard.value = null
        } else {
          scorecardError.value =
            sErr instanceof ApiError
              ? sErr
              : { code: 'scorecard_load_failed', message: 'Failed to load scorecard.' }
        }
      }
    }
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) {
      notFound.value = true
    } else if (err instanceof ApiError) {
      evidenceError.value = err
    } else {
      evidenceError.value = {
        code: 'evidence_load_failed',
        message: 'Unable to load evidence package.',
      }
    }
  } finally {
    detailLoading.value = false
  }
}

function selectRun(row: RunView) {
  void router.push(`/operations/evidence/${row.id}`)
}

function onLookupRunSubmit() {
  const id = manualRunId.value.trim()
  if (!id) return
  void router.push(`/operations/evidence/${encodeURIComponent(id)}`)
}

async function onExportZip() {
  if (!evidence.value || exportDisabledReason.value) return
  exporting.value = true
  try {
    const blob = await operationsApi.exportEvidenceZip(evidence.value.run_id)
    downloadBlobFile(blob, `evidence-${evidence.value.run_id}.zip`)
    toasts.success(`Downloaded verified evidence archive evidence-${evidence.value.run_id}.zip.`)
  } catch (err) {
    toasts.fromError(err, 'Failed to export evidence ZIP.')
  } finally {
    exporting.value = false
  }
}

async function runRecovery(reason: string) {
  if (!selectedRunId.value) return
  recovering.value = true
  recoverError.value = null
  lastRecoverReason.value = reason
  try {
    const out = await operationsApi.recoverEvidence(selectedRunId.value, reason)
    recoverResult.value = out
    toasts.success(
      `Recovered ${out.recovered.length} artifact(s) into store (${out.already_present.length} already stored).`,
    )
    await loadEvidenceInspector(selectedRunId.value, true)
  } catch (err) {
    recoverError.value =
      err instanceof ApiError
        ? err
        : { code: 'evidence_recover_failed', message: 'Evidence recovery failed.' }
  } finally {
    recovering.value = false
  }
}

async function onConfirmRecover() {
  if (!selectedRunId.value) return
  const decision = await confirm({
    title: `Recover Evidence Store Artifacts for ${selectedRunId.value}?`,
    message:
      'Re-ingests verified package artifacts into the evidence store after an outage. Recovery restores storage durability only — it never turns an INVALID run into valid (Invariant 5).',
    confirmLabel: 'Recover Evidence',
    tone: 'primary',
    requireReason: true,
    reasonLabel: 'Operational recovery reason',
    reasonPlaceholder: 'e.g. Re-ingest artifacts following evidence store maintenance…',
  })
  if (!decision.confirmed) return
  await runRecovery(decision.reason)
}

async function onRetryRecover() {
  if (lastRecoverReason.value) {
    await runRecovery(lastRecoverReason.value)
  } else {
    await onConfirmRecover()
  }
}

watch(selectedRunId, (nextId) => {
  manualRunId.value = nextId
  void loadEvidenceInspector(nextId)
})

onMounted(() => {
  void loadClosedRuns()
  if (selectedRunId.value) {
    manualRunId.value = selectedRunId.value
    void loadEvidenceInspector(selectedRunId.value)
  }
})
</script>

<template>
  <div class="cr-ops-page" data-testid="evidence-view">
    <div class="cr-page-header">
      <div>
        <h1>Evidence Packages &amp; Scorecards</h1>
        <p>
          Every read re-verifies package artifact hashes against its signed manifest. Tampered or
          incomplete evidence chains are reported <code>INVALID</code> / <code>PARTIAL</code> —
          never as pass or fail (Safety Invariant 5).
        </p>
      </div>
      <div style="display: flex; gap: 8px; align-items: center; flex-wrap: wrap">
        <form
          style="display: inline-flex; gap: 6px; align-items: center"
          @submit.prevent="onLookupRunSubmit"
        >
          <label :for="lookupRunInputId" class="cr-ops-sr-only">Inspect Run ID</label>
          <input
            :id="lookupRunInputId"
            v-model="manualRunId"
            type="search"
            class="cr-input"
            style="width: 200px; padding: 6px 10px; font-size: 13px"
            placeholder="Inspect run_..."
            data-testid="evidence-lookup-input"
          />
          <button
            type="submit"
            class="cr-btn"
            data-testid="evidence-lookup-btn"
          >
            Inspect Run
          </button>
        </form>
        <button
          type="button"
          class="cr-btn"
          data-testid="evidence-refresh-btn"
          @click="
            loadClosedRuns();
            selectedRunId ? loadEvidenceInspector(selectedRunId) : undefined
          "
        >
          <ShellIcon name="refresh" :size="15" />
          <span>Refresh</span>
        </button>
      </div>
    </div>

    <!-- Closed Runs Evidence Browser -->
    <div style="margin-bottom: 20px">
      <DataTable
        v-model:search="searchQuery"
        v-model:sort="sortToken"
        v-model:limit="pageLimit"
        v-model:offset="pageOffset"
        :columns="runColumns"
        :items="filteredRuns"
        client-side
        clickable-rows
        :loading="runsLoading"
        :error="runsError"
        search-placeholder="Filter closed runs by run ID, requester, or reservation…"
        empty-title="No closed evaluation runs"
        empty-description="Complete or stop an evaluation run to inspect its retained evidence package and scorecard."
        caption="Closed evaluation runs with evidence packages"
        @row-click="selectRun"
        @retry="loadClosedRuns"
      >
        <template #filters>
          <div style="display: inline-flex; align-items: center; gap: 6px">
            <label
              :for="validityFilterId"
              style="font-size: 12.5px; font-weight: 600; color: var(--cr-ink-secondary)"
            >
              Qualification:
            </label>
            <select
              :id="validityFilterId"
              v-model="validityFilter"
              class="cr-select"
              style="width: auto; min-width: 140px; padding: 5px 8px; font-size: 12.5px"
              data-testid="evidence-validity-filter"
              @change="pageOffset = 0"
            >
              <option value="">All qualifications</option>
              <option value="valid">VALID</option>
              <option value="partial">PARTIAL</option>
              <option value="invalid">INVALID</option>
              <option value="failed">FAILED</option>
            </select>
          </div>
        </template>

        <template #cell-id="{ row }">
          <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
            <RouterLink
              :to="`/operations/evidence/${row.id}`"
              style="font-weight: 650; color: var(--cr-ink); text-decoration: underline"
              :data-testid="`evidence-run-link-${row.id}`"
              @click.stop
            >
              {{ row.id }}
            </RouterLink>
            <code class="cr-format-tag">{{ row.test_case.test_case_id ?? 'test_case' }}</code>
          </div>
        </template>

        <template #cell-safety_class="{ row }">
          <StatusBadge :status="row.safety_class" />
        </template>

        <template #cell-validity="{ row }">
          <StatusBadge
            v-if="row.result?.validity"
            :status="row.result.validity"
            :label="row.result.validity.toUpperCase()"
          />
          <span v-else>—</span>
        </template>

        <template #cell-package="{ row }">
          <code class="cr-format-tag" :title="row.result?.package_digest ?? ''">
            {{ shortHash(row.result?.package_digest, 12) }}
          </code>
        </template>

        <template #cell-created_at="{ row }">
          <span style="font-size: 12.5px">{{ formatOpsTimestamp(row.updated_at) }}</span>
        </template>

        <template #row-actions="{ row }">
          <RouterLink
            :to="`/operations/evidence/${row.id}`"
            class="cr-btn cr-btn-sm"
            :class="{ 'cr-btn-primary': selectedRunId === row.id }"
            :data-testid="`evidence-inspect-btn-${row.id}`"
          >
            {{ selectedRunId === row.id ? 'Inspecting' : 'Inspect' }}
          </RouterLink>
        </template>
      </DataTable>
    </div>

    <!-- Selected Evidence & Scorecard Inspector -->
    <template v-if="selectedRunId">
      <LoadingState
        v-if="detailLoading"
        label="Re-verifying evidence package hashes and loading scorecard…"
      />

      <EmptyState
        v-else-if="notFound"
        title="Evidence package not found"
        description="The requested run does not exist or belongs to another tenant/scope."
        data-testid="evidence-not-found"
      />

      <div v-else style="display: flex; flex-direction: column; gap: 18px" data-testid="evidence-inspector">
        <!-- Integrity / Readiness Error Banner (e.g. 409 evidence_integrity_failed or evidence_not_ready) -->
        <ErrorBanner
          v-if="evidenceError"
          :error="evidenceError"
          retryable
          @retry="loadEvidenceInspector(selectedRunId)"
        />

        <!-- Safety Invariant 5 Qualification Callout -->
        <div
          v-if="qualificationSummary"
          class="cr-banner"
          :class="{
            'cr-banner-warning': qualificationSummary.tone === 'warning',
            'cr-banner-danger': qualificationSummary.tone === 'danger',
          }"
          :style="
            qualificationSummary.tone === 'success'
              ? {
                  background: 'var(--cr-success-bg)',
                  color: 'var(--cr-success-ink)',
                  borderColor: 'var(--cr-success-border)',
                }
              : undefined
          "
          role="status"
          data-testid="evidence-validity-callout"
        >
          <ShellIcon
            :name="
              qualificationSummary.tone === 'success'
                ? 'check'
                : qualificationSummary.tone === 'warning'
                  ? 'warning'
                  : 'error'
            "
            :size="20"
          />
          <div style="flex: 1">
            <div style="display: flex; flex-wrap: wrap; align-items: center; gap: 8px">
              <StatusBadge
                :status="evidence?.validity ?? 'invalid'"
                :label="(evidence?.validity ?? 'INVALID').toUpperCase()"
                data-testid="evidence-validity-badge"
              />
              <StatusBadge
                :status="evidence?.verified ? 'approved' : 'invalid'"
                :label="evidence?.verified ? 'Hashes Verified' : 'Integrity Verification Failed'"
                :dot="false"
                data-testid="evidence-verified-badge"
              />
              <strong>{{ qualificationSummary.headline }}</strong>
            </div>
            <p style="margin: 6px 0 0; font-size: 13px">
              {{ qualificationSummary.explanation }}
            </p>
            <ul
              v-if="evidence?.problems.length"
              class="cr-ops-compact-list"
              data-testid="evidence-problems-list"
            >
              <li v-for="(prob, idx) in evidence.problems" :key="idx">
                <code>{{ sanitizeOperationsText(prob) }}</code>
              </li>
            </ul>
          </div>
        </div>

        <!-- Package Header, Export & Store Recovery Controls -->
        <section v-if="evidence" class="cr-card" data-testid="evidence-manifest-card">
          <div
            style="
              display: flex;
              flex-wrap: wrap;
              justify-content: space-between;
              align-items: flex-start;
              gap: 12px;
              margin-bottom: 14px;
            "
          >
            <div>
              <h2 class="cr-ops-card-h2" style="margin-bottom: 4px">
                Package Manifest — {{ evidence.package_id }}
              </h2>
              <div style="font-size: 13px; color: var(--cr-ink-secondary)">
                Run:
                <RouterLink :to="`/operations/runs/${evidence.run_id}`">
                  <code>{{ evidence.run_id }}</code>
                </RouterLink>
                · Digest:
                <code class="cr-format-tag" data-testid="evidence-package-digest">
                  {{ evidence.package_digest }}
                </code>
                <span v-if="evidence.end_condition">
                  · End condition: <code>{{ evidence.end_condition }}</code>
                </span>
              </div>
            </div>

            <div style="display: flex; flex-wrap: wrap; gap: 8px; align-items: center">
              <button
                v-if="mayRecover"
                type="button"
                class="cr-btn cr-btn-sm"
                :disabled="recovering"
                data-testid="evidence-inspector-recover-btn"
                @click="onConfirmRecover"
              >
                {{ recovering ? 'Recovering…' : 'Recover Store Artifacts' }}
              </button>

              <button
                type="button"
                class="cr-btn cr-btn-sm cr-btn-primary"
                :disabled="Boolean(exportDisabledReason) || exporting"
                :title="exportDisabledReason ?? 'Download verified evidence package ZIP'"
                data-testid="evidence-export-zip-btn"
                @click="onExportZip"
              >
                {{ exporting ? 'Exporting ZIP…' : 'Download Verified ZIP' }}
              </button>
            </div>
          </div>

          <p
            v-if="exportDisabledReason"
            class="cr-field-desc"
            style="margin-bottom: 12px"
            data-testid="evidence-export-disabled-reason"
          >
            {{ exportDisabledReason }}
          </p>

          <ErrorBanner
            v-if="recoverError"
            :error="recoverError"
            retryable
            dismissible
            style="margin-bottom: 12px"
            @retry="onRetryRecover"
            @dismiss="recoverError = null"
          />

          <div
            v-if="recoverResult"
            class="cr-banner cr-banner-info"
            style="margin-bottom: 12px"
            data-testid="evidence-inspector-recover-result"
          >
            <ShellIcon name="info" :size="17" />
            <div>
              Store recovery completed for <code>{{ recoverResult.package_id }}</code>:
              <strong>{{ recoverResult.recovered.length }}</strong> recovered,
              <strong>{{ recoverResult.already_present.length }}</strong> already present.
            </div>
          </div>

          <!-- Artifact Manifest Table -->
          <div class="cr-table-scroll">
            <table class="cr-table" data-testid="evidence-entries-table">
              <caption>Verified evidence package manifest entries</caption>
              <thead>
                <tr>
                  <th scope="col">Artifact Name</th>
                  <th scope="col">Kind</th>
                  <th scope="col" style="text-align: right">Size (Bytes)</th>
                  <th scope="col">SHA-256 Content Hash</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="entry in evidence.entries" :key="entry.name">
                  <td><code>{{ entry.name }}</code></td>
                  <td>
                    <span class="cr-format-tag">{{ entry.kind ?? 'artifact' }}</span>
                  </td>
                  <td style="text-align: right">
                    {{ entry.size_bytes !== undefined ? entry.size_bytes.toLocaleString() : '—' }}
                  </td>
                  <td>
                    <code class="cr-format-tag" style="word-break: break-all">
                      {{ entry.content_hash }}
                    </code>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <!-- Scorecard Refusal or Breakdown -->
        <ErrorBanner
          v-if="scorecardError"
          :error="scorecardError"
          data-testid="scorecard-error-banner"
        />

        <section
          v-if="scorecard"
          class="cr-card"
          data-testid="scorecard-card"
        >
          <div
            style="
              display: flex;
              justify-content: space-between;
              align-items: center;
              flex-wrap: wrap;
              gap: 10px;
              margin-bottom: 14px;
            "
          >
            <div>
              <h2 class="cr-ops-card-h2" style="margin-bottom: 4px">
                Correlated Scorecard — {{ scorecard.scorecard.id }}
              </h2>
              <span class="cr-field-desc">
                Overall Qualification:
                <strong>{{ scorecard.validity.toUpperCase() }}</strong> · Correlation ID:
                <code>{{ scorecard.scorecard.correlation_id }}</code>
              </span>
            </div>
            <StatusBadge
              :status="scorecard.validity"
              :label="`Scorecard: ${scorecard.validity.toUpperCase()}`"
            />
          </div>

          <div style="display: flex; flex-direction: column; gap: 14px">
            <div
              v-for="ph in scorecard.scorecard.phases"
              :key="ph.phase"
              class="cr-ops-subcard"
              :data-testid="`scorecard-phase-${ph.phase}`"
            >
              <div
                style="
                  display: flex;
                  justify-content: space-between;
                  align-items: center;
                  gap: 8px;
                  flex-wrap: wrap;
                  margin-bottom: 10px;
                "
              >
                <div style="display: flex; align-items: center; gap: 8px">
                  <strong style="font-size: 14px; text-transform: capitalize">
                    Phase: {{ ph.phase.replace('_', ' ') }}
                  </strong>
                  <StatusBadge
                    :status="ph.validity"
                    :label="ph.validity.toUpperCase()"
                  />
                  <StatusBadge
                    :status="ph.scored ? 'approved' : 'warning'"
                    :label="ph.scored ? 'Scored' : 'Not Scored (Unqualified)'"
                    :dot="false"
                  />
                </div>
                <code v-if="ph.note" class="cr-format-tag">{{ ph.note }}</code>
              </div>

              <!-- Unqualified Phase Notice (Invariant 5: Never Pass/Fail) -->
              <div
                v-if="!ph.scored"
                class="cr-banner cr-banner-warning"
                :data-testid="`unscored-phase-${ph.phase}`"
              >
                <ShellIcon name="warning" :size="17" />
                <div>
                  <strong>Phase Not Scored (Safety Invariant 5):</strong>
                  Because this phase qualified <code>{{ ph.validity }}</code>, no pass/fail metrics
                  are computed.
                  <ul v-if="phaseQualificationReasons(ph.phase).length" class="cr-ops-compact-list">
                    <li v-for="(r, idx) in phaseQualificationReasons(ph.phase)" :key="idx">
                      {{ sanitizeOperationsText(r) }}
                    </li>
                  </ul>
                </div>
              </div>

              <!-- Qualified Phase Metrics & Expected-vs-Observed Table -->
              <template v-else>
                <div class="cr-ops-metrics-grid">
                  <!-- Detection -->
                  <div v-if="ph.detection" class="cr-ops-metric-tile">
                    <span class="cr-ops-metric-label">Detection &amp; Precision</span>
                    <strong class="cr-ops-metric-val" :data-testid="`metric-detection-${ph.phase}`">
                      {{ formatRatioPercent(ph.detection.detection_rate) }}
                    </strong>
                    <span class="cr-field-desc">
                      Precision: {{ formatRatioPercent(ph.detection.precision) }} · TP:
                      {{ ph.detection.true_positives }} · FN: {{ ph.detection.false_negatives }} ·
                      FP: {{ ph.detection.false_positives }} · TN:
                      {{ ph.detection.true_negatives }}
                    </span>
                  </div>

                  <!-- Alert & Enforcement Latency -->
                  <div class="cr-ops-metric-tile">
                    <span class="cr-ops-metric-label">Alert / Enforcement Latency (p95)</span>
                    <strong class="cr-ops-metric-val">
                      {{ formatLatencyMs(ph.alert_latency?.p95_ms) }} /
                      {{ formatLatencyMs(ph.enforcement_latency?.p95_ms) }}
                    </strong>
                    <span class="cr-field-desc">
                      Alert p50: {{ formatLatencyMs(ph.alert_latency?.p50_ms) }} · max:
                      {{ formatLatencyMs(ph.alert_latency?.max_ms) }} ({{ ph.alert_latency?.count ?? 0 }}
                      samples)
                    </span>
                  </div>

                  <!-- Throughput & Loss -->
                  <div v-if="ph.throughput" class="cr-ops-metric-tile">
                    <span class="cr-ops-metric-label">Throughput &amp; Packet Loss</span>
                    <strong class="cr-ops-metric-val">
                      Loss: {{ formatRatioPercent(ph.throughput.packet_loss_ratio) }}
                    </strong>
                    <span class="cr-field-desc">
                      Packets: {{ ph.throughput.packets_received.toLocaleString() }} /
                      {{ ph.throughput.packets_sent.toLocaleString() }} · Bytes:
                      {{ ph.throughput.bytes_received.toLocaleString() }} /
                      {{ ph.throughput.bytes_sent.toLocaleString() }}
                    </span>
                  </div>

                  <!-- Target Availability -->
                  <div v-if="ph.availability" class="cr-ops-metric-tile">
                    <span class="cr-ops-metric-label">Target Availability</span>
                    <strong class="cr-ops-metric-val">
                      {{ formatRatioPercent(ph.availability.availability) }}
                    </strong>
                    <span class="cr-field-desc">
                      {{ ph.availability.healthy_samples }} / {{ ph.availability.samples }} healthy
                      samples
                    </span>
                  </div>
                </div>

                <!-- Expected vs Observed Correlation Table -->
                <div
                  v-if="ph.rows && ph.rows.length > 0"
                  class="cr-table-scroll"
                  style="margin-top: 12px"
                >
                  <table class="cr-table" :data-testid="`expected-observed-table-${ph.phase}`">
                    <caption>Expected vs observed stimulus decisions for {{ ph.phase }}</caption>
                    <thead>
                      <tr>
                        <th scope="col">Stimulus ID</th>
                        <th scope="col">Expected</th>
                        <th scope="col">Observed</th>
                        <th scope="col">Correlation Outcome</th>
                        <th scope="col" style="text-align: right">Latency</th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr v-for="row in ph.rows" :key="row.stimulus_id">
                        <td><code>{{ row.stimulus_id }}</code></td>
                        <td><code class="cr-format-tag">{{ row.expected }}</code></td>
                        <td><code class="cr-format-tag">{{ row.observed }}</code></td>
                        <td>
                          <StatusBadge
                            :status="row.correct ? 'valid' : 'failed'"
                            :label="row.correct ? 'Matched' : 'Mismatch'"
                            :dot="false"
                          />
                        </td>
                        <td style="text-align: right">{{ formatLatencyMs(row.latency_ms) }}</td>
                      </tr>
                    </tbody>
                  </table>
                </div>
              </template>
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
.cr-ops-card-h2 {
  font-size: 16px;
  font-weight: 700;
  margin: 0;
  color: var(--cr-ink);
}
.cr-ops-subcard {
  border: 1px solid var(--cr-border);
  border-radius: var(--cr-radius);
  background: var(--cr-surface-subtle);
  padding: 12px 14px;
}
.cr-ops-compact-list {
  margin: 4px 0 0;
  padding-left: 18px;
  font-size: 12.5px;
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.cr-ops-metrics-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
  gap: 10px;
}
.cr-ops-metric-tile {
  border: 1px solid var(--cr-border);
  border-radius: var(--cr-radius-sm);
  background: var(--cr-surface);
  padding: 10px 12px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.cr-ops-metric-label {
  font-size: 11.5px;
  font-weight: 650;
  color: var(--cr-ink-secondary);
}
.cr-ops-metric-val {
  font-size: 17px;
  font-weight: 700;
  color: var(--cr-ink);
}
:deep(.cr-table-footer),
:deep(.cr-table-footer label),
.cr-field-desc,
.cr-field-label,
label {
  color: var(--cr-ink-secondary);
}
</style>
