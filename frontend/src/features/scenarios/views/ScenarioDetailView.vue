<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import {
  ApiError,
  EmptyState,
  ErrorBanner,
  LoadingState,
  ModalDialog,
  ShellIcon,
  StatusBadge,
  useAuth,
  useConfirm,
  useToasts,
} from '../../../shell'
import { scenariosApi } from '../api'
import LaunchInstanceModal from '../components/LaunchInstanceModal.vue'
import type {
  DiagnosticsView,
  DiffView,
  ExportView,
  LaunchInstanceResponse,
  RelatedInstanceSummary,
  RevisionView,
  ScenarioAudience,
  ScenarioRight,
  ScenarioView,
} from '../types'
import {
  canApproveScenario,
  canEditScenario,
  canLaunchScenario,
  canManageScenarioLifecycle,
  canSubmitScenario,
  downloadTextFile,
  formatDiffChanges,
  formatTimestamp,
  parseTagsInput,
} from '../utils'

const route = useRoute()
const router = useRouter()
const auth = useAuth()
const { confirm } = useConfirm()
const toasts = useToasts()

const uid = useId()
const editTitleId = `cr-scn-ed-title-${uid}`
const editSummaryId = `cr-scn-ed-sum-${uid}`
const editTagsId = `cr-scn-ed-tags-${uid}`
const editAudId = `cr-scn-ed-aud-${uid}`
const editRightId = `cr-scn-ed-right-${uid}`
const oldRevSelectId = `cr-scn-diff-old-${uid}`
const newRevSelectId = `cr-scn-diff-new-${uid}`
const decisionCommentId = `cr-scn-dec-comment-${uid}`
const exportYamlId = `cr-scn-det-exp-${uid}`

const scenario = ref<ScenarioView | null>(null)
const revisions = ref<RevisionView[]>([])
const relatedInstances = ref<RelatedInstanceSummary[]>([])
const loading = ref(true)
const notFound = ref(false)
const pageError = ref<ApiError | { code: string; message: string } | null>(null)
const actionError = ref<ApiError | { code: string; message: string } | null>(null)

// Metadata editing state
const editOpen = ref(false)
const editTitle = ref('')
const editSummary = ref('')
const editTagsRaw = ref('')
const editAudience = ref<ScenarioAudience>('tenant')
const editRight = ref<ScenarioRight>('use')
const editBusy = ref(false)

// Governance / Submit / Approve / Reject modal
const decisionModalOpen = ref(false)
const decisionKind = ref<'submit' | 'approve' | 'reject'>('submit')
const decisionComment = ref('')
const decisionBusy = ref(false)

// Validation
const liveDiagnostics = ref<DiagnosticsView | null>(null)
const validating = ref(false)

// Diff viewer state
const diffOldRev = ref<string>('')
const diffNewRev = ref<string>('')
const diffResult = ref<DiffView | null>(null)
const diffLoading = ref(false)
const diffError = ref<ApiError | { code: string; message: string } | null>(null)

// Launch modal
const launchModalOpen = ref(false)
const launchModalRef = ref<InstanceType<typeof LaunchInstanceModal> | null>(null)

// Export modal
const exportOpen = ref(false)
const exportedPackage = ref<ExportView | null>(null)

const scenarioId = computed(() => String(route.params.id ?? ''))

const canEdit = computed(() => (scenario.value ? canEditScenario(auth, scenario.value) : false))
const canManage = computed(() =>
  scenario.value ? canManageScenarioLifecycle(auth, scenario.value) : false,
)
const canSubmit = computed(() =>
  scenario.value ? canSubmitScenario(auth, scenario.value) : false,
)
const canApprove = computed(() => canApproveScenario(auth))
const canLaunch = computed(() =>
  scenario.value ? canLaunchScenario(auth, scenario.value) : false,
)

const effectiveDiagnostics = computed(
  () => liveDiagnostics.value ?? scenario.value?.validation ?? null,
)

const formattedDiffRows = computed(() =>
  diffResult.value ? formatDiffChanges(diffResult.value.changes) : [],
)

async function loadAll() {
  const id = scenarioId.value
  if (!id) return
  loading.value = true
  notFound.value = false
  pageError.value = null
  actionError.value = null
  liveDiagnostics.value = null

  try {
    const detail = await scenariosApi.getScenario(id)
    scenario.value = detail
    const [revRes, insRes] = await Promise.all([
      scenariosApi.listRevisions(id, { limit: 100 }),
      scenariosApi.listRelatedInstances(id).catch(() => ({ items: [] as RelatedInstanceSummary[] })),
    ])
    revisions.value = revRes.items
    relatedInstances.value = insRes.items

    if (revRes.items.length >= 2) {
      diffOldRev.value = revRes.items[revRes.items.length - 2].id
      diffNewRev.value = revRes.items[revRes.items.length - 1].id
    } else if (revRes.items.length === 1) {
      diffOldRev.value = revRes.items[0].id
      diffNewRev.value = revRes.items[0].id
    } else {
      diffOldRev.value = ''
      diffNewRev.value = ''
    }
    if (diffOldRev.value && diffNewRev.value) {
      await fetchDiff()
    } else {
      diffResult.value = null
    }
  } catch (err) {
    scenario.value = null
    if (err instanceof ApiError && err.status === 404) {
      notFound.value = true
    } else if (err instanceof ApiError) {
      pageError.value = err
    } else if (err instanceof Error) {
      pageError.value = { code: 'scenario_load_failed', message: err.message }
    }
  } finally {
    loading.value = false
  }
}

async function fetchDiff() {
  if (!scenario.value || !diffOldRev.value || !diffNewRev.value) return
  diffLoading.value = true
  diffError.value = null
  try {
    diffResult.value = await scenariosApi.diffRevisions(
      scenario.value.id,
      diffOldRev.value,
      diffNewRev.value,
    )
  } catch (err) {
    if (err instanceof ApiError) diffError.value = err
    else if (err instanceof Error) diffError.value = { code: 'diff_failed', message: err.message }
  } finally {
    diffLoading.value = false
  }
}

function openEditModal() {
  if (!scenario.value) return
  editTitle.value = scenario.value.title
  editSummary.value = scenario.value.summary
  editTagsRaw.value = scenario.value.tags.join(', ')
  editAudience.value = scenario.value.sharing.audience
  editRight.value = scenario.value.sharing.right
  editOpen.value = true
}

async function onSaveMetadata() {
  if (!scenario.value) return
  const trimmedTitle = editTitle.value.trim()
  if (!trimmedTitle) {
    actionError.value = { code: 'title_required', message: 'Scenario title cannot be empty.' }
    return
  }
  editBusy.value = true
  actionError.value = null
  try {
    await scenariosApi.updateScenarioMetadata(scenario.value.id, {
      title: trimmedTitle,
      summary: editSummary.value.trim(),
      tags: parseTagsInput(editTagsRaw.value),
      expected_version: scenario.value.version,
    })
    if (canManage.value) {
      await scenariosApi.updateScenarioSharing(scenario.value.id, {
        audience: editAudience.value,
        right: editAudience.value === 'private' ? 'view' : editRight.value,
        users: scenario.value.sharing.users,
      })
    }
    editOpen.value = false
    toasts.success('Updated scenario metadata.')
    await loadAll()
  } catch (err) {
    if (err instanceof ApiError) actionError.value = err
    toasts.fromError(err, 'Could not update scenario metadata.')
  } finally {
    editBusy.value = false
  }
}

async function onValidateNow() {
  if (!scenario.value) return
  validating.value = true
  actionError.value = null
  try {
    const diag = await scenariosApi.validateScenario(scenario.value.id)
    liveDiagnostics.value = diag
    if (diag.ok) {
      toasts.success(`Validation passed with 0 errors (${diag.warning_count} warnings).`)
    } else {
      toasts.warning(`Validation reported ${diag.error_count} error(s).`)
    }
  } catch (err) {
    if (err instanceof ApiError) actionError.value = err
    toasts.fromError(err, 'Validation failed.')
  } finally {
    validating.value = false
  }
}

function openDecisionModal(kind: 'submit' | 'approve' | 'reject') {
  decisionKind.value = kind
  decisionComment.value = ''
  decisionModalOpen.value = true
}

async function onConfirmDecision() {
  if (!scenario.value) return
  decisionBusy.value = true
  actionError.value = null
  try {
    const id = scenario.value.id
    const comment = decisionComment.value.trim()
    if (decisionKind.value === 'submit') {
      await scenariosApi.submitScenario(id, comment)
      toasts.success('Submitted scenario draft for review.')
    } else if (decisionKind.value === 'approve') {
      await scenariosApi.approveScenario(id, comment)
      toasts.success('Approved scenario revision.')
    } else {
      await scenariosApi.rejectScenario(id, comment)
      toasts.info('Returned scenario revision to draft.')
    }
    decisionModalOpen.value = false
    await loadAll()
  } catch (err) {
    decisionModalOpen.value = false
    if (err instanceof ApiError) actionError.value = err
    toasts.fromError(err, 'Governance transition failed.')
  } finally {
    decisionBusy.value = false
  }
}

async function onWithdraw() {
  if (!scenario.value) return
  const decision = await confirm({
    title: 'Withdraw submitted draft?',
    message: 'Withdrawing returns the submitted revision back to editable draft state.',
    confirmLabel: 'Withdraw to draft',
    tone: 'primary',
  })
  if (!decision.confirmed) return
  actionError.value = null
  try {
    await scenariosApi.withdrawScenario(scenario.value.id)
    toasts.info('Withdrew scenario back to draft.')
    await loadAll()
  } catch (err) {
    if (err instanceof ApiError) actionError.value = err
    toasts.fromError(err, 'Could not withdraw scenario.')
  }
}

async function onDuplicate() {
  if (!scenario.value) return
  actionError.value = null
  try {
    const copy = await scenariosApi.duplicateScenario(
      scenario.value.id,
      `${scenario.value.title} (Copy)`,
    )
    toasts.success(`Created duplicate "${copy.title}".`)
    await router.push(`/scenarios/${copy.id}`)
  } catch (err) {
    if (err instanceof ApiError) actionError.value = err
    toasts.fromError(err, 'Could not duplicate scenario.')
  }
}

async function onExport() {
  if (!scenario.value) return
  actionError.value = null
  try {
    exportedPackage.value = await scenariosApi.exportScenarioPackage(scenario.value.id)
    exportOpen.value = true
  } catch (err) {
    if (err instanceof ApiError) actionError.value = err
    toasts.fromError(err, 'Could not export scenario package.')
  }
}

function downloadExported() {
  if (!exportedPackage.value) return
  downloadTextFile(exportedPackage.value.filename, exportedPackage.value.package)
  toasts.success(`Downloaded ${exportedPackage.value.filename}.`)
}

async function onArchiveOrRestore() {
  if (!scenario.value) return
  const isArchived = scenario.value.status === 'archived'
  const decision = await confirm({
    title: isArchived
      ? `Restore scenario "${scenario.value.title}"?`
      : `Archive scenario "${scenario.value.title}"?`,
    message: isArchived
      ? 'Restoring returns the scenario to active workspace lists.'
      : 'Archiving hides the scenario from default lists while retaining revisions and audit records.',
    confirmLabel: isArchived ? 'Restore' : 'Archive',
    tone: isArchived ? 'primary' : 'danger',
  })
  if (!decision.confirmed) return
  actionError.value = null
  try {
    if (isArchived) {
      await scenariosApi.restoreScenario(scenario.value.id)
      toasts.success('Scenario restored.')
    } else {
      await scenariosApi.archiveScenario(scenario.value.id)
      toasts.success('Scenario archived.')
    }
    await loadAll()
  } catch (err) {
    if (err instanceof ApiError) actionError.value = err
    toasts.fromError(err, 'Lifecycle update failed.')
  }
}

async function onDelete() {
  if (!scenario.value) return
  const decision = await confirm({
    title: `Delete scenario "${scenario.value.title}"?`,
    message: 'Permanent deletion succeeds only when no unarchived instances reference this scenario.',
    confirmLabel: 'Delete scenario',
    tone: 'danger',
  })
  if (!decision.confirmed) return
  actionError.value = null
  try {
    await scenariosApi.deleteScenario(scenario.value.id)
    toasts.success('Deleted scenario.')
    await router.push('/scenarios')
  } catch (err) {
    if (err instanceof ApiError) actionError.value = err
    toasts.fromError(err, 'Could not delete scenario.')
  }
}

async function onInstanceLaunched(payload: LaunchInstanceResponse) {
  launchModalOpen.value = false
  const destination = launchModalRef.value?.openAfterLaunch ?? 'instances'
  if (destination === 'detail') {
    await router.push(`/instances/${payload.instance.id}`)
  } else {
    await router.push('/instances')
  }
}

function formatRevisionOption(rev: RevisionView): string {
  const numPart = rev.number !== null ? `Rev #${rev.number}` : 'Working Draft'
  return `${numPart} (${rev.status} · ${rev.id.slice(0, 14)})`
}

watch(scenarioId, () => {
  void loadAll()
}, { immediate: true })
</script>

<template>
  <div data-testid="scenario-detail-view">
    <div style="margin-bottom: 14px">
      <RouterLink to="/scenarios" class="cr-btn cr-btn-sm cr-btn-ghost" data-testid="scenario-back-link">
        <ShellIcon name="chevron-left" :size="15" />
        <span>Back to Scenarios</span>
      </RouterLink>
    </div>

    <LoadingState v-if="loading" label="Loading scenario workspace…" />

    <EmptyState
      v-else-if="notFound"
      title="Scenario not found"
      description="This scenario does not exist or is outside your tenant and sharing visibility."
      icon="scenarios"
      data-testid="scenario-not-found"
    >
      <template #actions>
        <RouterLink to="/scenarios" class="cr-btn cr-btn-primary">Return to Scenarios</RouterLink>
      </template>
    </EmptyState>

    <ErrorBanner
      v-else-if="pageError"
      :error="pageError"
      retryable
      @retry="loadAll"
    />

    <template v-else-if="scenario">
      <!-- Page Header -->
      <div class="cr-page-header">
        <div>
          <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap">
            <h1 style="margin: 0" data-testid="scenario-detail-title">{{ scenario.title }}</h1>
            <StatusBadge :status="scenario.status" data-testid="scenario-detail-status" />
            <span class="cr-meta-code">v{{ scenario.version }}</span>
            <span v-if="scenario.approved_number !== null" class="cr-meta-code">
              Approved #{{ scenario.approved_number }}
            </span>
          </div>
          <p style="margin-top: 6px">
            {{ scenario.summary || 'No summary description set.' }}
          </p>
        </div>

        <div style="display: flex; flex-wrap: wrap; gap: 8px">
          <RouterLink
            :to="`/designer/${scenario.id}`"
            class="cr-btn"
            data-testid="scenario-open-designer-btn"
          >
            <ShellIcon name="designer" :size="16" />
            <span>Open in Designer</span>
          </RouterLink>
          <button
            v-if="canEdit"
            type="button"
            class="cr-btn"
            data-testid="scenario-edit-metadata-btn"
            @click="openEditModal"
          >
            Edit Metadata
          </button>
          <button
            v-if="canLaunch"
            type="button"
            class="cr-btn cr-btn-primary"
            data-testid="scenario-launch-btn"
            @click="launchModalOpen = true"
          >
            <ShellIcon name="runs" :size="15" />
            <span>Launch Instance</span>
          </button>
        </div>
      </div>

      <ErrorBanner
        v-if="actionError"
        :error="actionError"
        style="margin-bottom: 16px"
        dismissible
        @dismiss="actionError = null"
      />

      <!-- Governance, Validation & Role-Gated Approval Bar -->
      <section class="cr-card" style="margin-bottom: 18px" aria-label="Governance and approval controls" data-testid="scenario-governance-bar">
        <div style="display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px">
          <div style="display: flex; flex-direction: column; gap: 4px">
            <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
              <strong style="font-size: 13.5px">Lifecycle &amp; Content Integrity</strong>
              <code class="cr-meta-code" data-testid="scenario-topology-hash">{{ scenario.topology_hash }}</code>
            </div>
            <div style="font-size: 12.5px; color: var(--cr-ink-secondary)">
              <span v-if="scenario.latest_approved_revision_id">
                Latest approved revision: <code>{{ scenario.latest_approved_revision_id }}</code>
              </span>
              <span v-else>
                Not yet approved — submit and approve a valid revision before launching instances.
              </span>
            </div>
          </div>

          <div style="display: flex; flex-wrap: wrap; gap: 8px">
            <button
              type="button"
              class="cr-btn cr-btn-sm"
              :disabled="validating"
              data-testid="scenario-validate-btn"
              @click="onValidateNow"
            >
              {{ validating ? 'Validating…' : 'Validate Topology' }}
            </button>

            <button
              v-if="canSubmit"
              type="button"
              class="cr-btn cr-btn-sm cr-btn-primary"
              data-testid="scenario-submit-btn"
              @click="openDecisionModal('submit')"
            >
              Submit for Review
            </button>

            <button
              v-if="scenario.status === 'in_review' && canEdit"
              type="button"
              class="cr-btn cr-btn-sm"
              data-testid="scenario-withdraw-btn"
              @click="onWithdraw"
            >
              Withdraw
            </button>

            <!-- Strictly hidden unless caller holds `topology.approve` (T60 Criterion 2) -->
            <template v-if="canApprove && scenario.status === 'in_review'">
              <button
                type="button"
                class="cr-btn cr-btn-sm cr-btn-primary"
                data-testid="scenario-approve-btn"
                @click="openDecisionModal('approve')"
              >
                <ShellIcon name="check" :size="14" />
                <span>Approve Revision</span>
              </button>
              <button
                type="button"
                class="cr-btn cr-btn-sm cr-btn-danger"
                data-testid="scenario-reject-btn"
                @click="openDecisionModal('reject')"
              >
                Reject to Draft
              </button>
            </template>
          </div>
        </div>
      </section>

      <!-- Summary, Tags, Lineage & Package Actions Grid -->
      <div class="cr-detail-grid" style="margin-bottom: 18px">
        <section class="cr-card" aria-label="Scenario metadata">
          <h2 class="cr-section-title">Metadata &amp; Sharing</h2>
          <dl class="cr-kv-list">
            <div>
              <dt>Scenario ID</dt>
              <dd><code>{{ scenario.id }}</code></dd>
            </div>
            <div>
              <dt>Owner</dt>
              <dd><code>{{ scenario.owner }}</code> (Your right: <strong>{{ scenario.right }}</strong>)</dd>
            </div>
            <div>
              <dt>Sharing</dt>
              <dd>{{ scenario.sharing.audience }} ({{ scenario.sharing.right }})</dd>
            </div>
            <div>
              <dt>Origin</dt>
              <dd data-testid="scenario-detail-origin">
                <template v-if="scenario.origin">
                  {{ scenario.origin.kind }}{{ scenario.origin.id ? `: ${scenario.origin.id}` : '' }}
                </template>
                <template v-else>Authored directly</template>
              </dd>
            </div>
            <div>
              <dt>Tags</dt>
              <dd data-testid="scenario-detail-tags">
                <span v-if="scenario.tags.length === 0" style="color: var(--cr-ink-muted)">None</span>
                <div v-else style="display: flex; flex-wrap: wrap; gap: 5px">
                  <span v-for="tag in scenario.tags" :key="tag" class="cr-meta-code">#{{ tag }}</span>
                </div>
              </dd>
            </div>
            <div>
              <dt>Updated</dt>
              <dd>{{ formatTimestamp(scenario.updated_at) }}</dd>
            </div>
          </dl>

          <div style="display: flex; flex-wrap: wrap; gap: 8px; margin-top: 14px; padding-top: 12px; border-top: 1px solid var(--cr-border)">
            <button type="button" class="cr-btn cr-btn-sm" data-testid="scenario-detail-duplicate" @click="onDuplicate">
              Duplicate
            </button>
            <button type="button" class="cr-btn cr-btn-sm" data-testid="scenario-detail-export" @click="onExport">
              Export Package
            </button>
            <button
              v-if="canManage"
              type="button"
              class="cr-btn cr-btn-sm"
              data-testid="scenario-detail-archive-toggle"
              @click="onArchiveOrRestore"
            >
              {{ scenario.status === 'archived' ? 'Restore' : 'Archive' }}
            </button>
            <button
              v-if="canManage"
              type="button"
              class="cr-btn cr-btn-sm cr-btn-danger"
              data-testid="scenario-detail-delete"
              @click="onDelete"
            >
              Delete
            </button>
          </div>
        </section>

        <!-- Topology Structure & Diagnostics -->
        <section class="cr-card" aria-label="Topology structure and diagnostics">
          <h2 class="cr-section-title">Topology Elements &amp; Validation</h2>
          <div style="display: flex; gap: 12px; flex-wrap: wrap; margin-bottom: 12px">
            <StatusBadge
              :status="effectiveDiagnostics?.ok === false ? 'failed' : 'valid'"
              :label="
                effectiveDiagnostics
                  ? `${effectiveDiagnostics.error_count} errors · ${effectiveDiagnostics.warning_count} warnings`
                  : 'Validated on save'
              "
            />
            <span class="cr-meta-code">{{ scenario.topology.nodes?.length ?? 0 }} nodes</span>
            <span class="cr-meta-code">{{ scenario.topology.links?.length ?? 0 }} links</span>
          </div>

          <div
            v-if="effectiveDiagnostics && effectiveDiagnostics.diagnostics.length > 0"
            style="display: flex; flex-direction: column; gap: 6px; margin-bottom: 12px"
            data-testid="scenario-diagnostics-list"
          >
            <div
              v-for="(d, idx) in effectiveDiagnostics.diagnostics"
              :key="idx"
              class="cr-banner"
              :class="d.severity === 'error' ? 'cr-banner-danger' : 'cr-banner-warning'"
            >
              <code class="cr-error-code">{{ d.code ?? d.severity }}</code>
              <span>{{ d.message }}</span>
            </div>
          </div>

          <div v-if="(scenario.topology.nodes?.length ?? 0) > 0" class="cr-mini-list">
            <div
              v-for="node in scenario.topology.nodes"
              :key="node.id"
              class="cr-mini-item"
            >
              <code>{{ node.id }}</code>
              <span>{{ node.label ?? node.id }}</span>
              <span style="color: var(--cr-ink-muted); font-size: 12px">
                {{ node.type }} · {{ node.role }}
              </span>
            </div>
          </div>
          <p v-else class="cr-field-desc">
            Blank topology draft — open in Designer to add approved node definitions and links.
          </p>
        </section>
      </div>

      <!-- Revision History & Structural / Graph Diff Viewer -->
      <section class="cr-card" style="margin-bottom: 18px" aria-label="Revision history and graph diff" data-testid="scenario-revisions-section">
        <div style="display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 14px">
          <div>
            <h2 class="cr-section-title" style="margin-bottom: 2px">Revision History &amp; Graph Diff</h2>
            <p class="cr-field-desc">
              Immutable revision snapshots and structural diff (canvas layout positions excluded from content hash).
            </p>
          </div>
        </div>

        <!-- Revisions list -->
        <div class="cr-table-scroll" style="margin-bottom: 18px" tabindex="0" role="region" aria-label="Revision history table">
          <table class="cr-table" data-testid="scenario-revisions-table">
            <caption>Scenario revisions history</caption>
            <thead>
              <tr>
                <th scope="col">Revision</th>
                <th scope="col">Status</th>
                <th scope="col">Content Hash</th>
                <th scope="col">Author</th>
                <th scope="col">Submitted</th>
                <th scope="col">Notes</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="rev in revisions"
                :key="rev.id"
                :data-testid="`revision-row-${rev.id}`"
              >
                <td>
                  <div style="display: flex; flex-direction: column">
                    <strong>{{ rev.number !== null ? `Revision #${rev.number}` : 'Working Draft' }}</strong>
                    <code style="font-size: 11.5px; color: var(--cr-ink-muted)">{{ rev.id }}</code>
                  </div>
                </td>
                <td><StatusBadge :status="rev.status" /></td>
                <td><code style="font-size: 11.5px">{{ rev.content_hash.slice(0, 22) }}…</code></td>
                <td><code style="font-size: 12px">{{ rev.submitted_by }}</code></td>
                <td style="font-size: 12.5px">{{ formatTimestamp(rev.submitted_at) }}</td>
                <td style="font-size: 12.5px">
                  <span>{{ rev.comment || '—' }}</span>
                  <span v-if="rev.decision_comment" style="display: block; color: var(--cr-ink-muted)">
                    Decision: {{ rev.decision_comment }}
                  </span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <!-- Graph Diff Viewer -->
        <div v-if="revisions.length > 0" class="cr-diff-panel" data-testid="scenario-diff-viewer">
          <div style="display: flex; flex-wrap: wrap; align-items: flex-end; gap: 12px; margin-bottom: 12px">
            <div style="flex: 1; min-width: 210px">
              <label class="cr-field-label" :for="oldRevSelectId">Base revision (older)</label>
              <select
                :id="oldRevSelectId"
                v-model="diffOldRev"
                class="cr-select"
                data-testid="diff-old-select"
                @change="fetchDiff"
              >
                <option v-for="rev in revisions" :key="rev.id" :value="rev.id">
                  {{ formatRevisionOption(rev) }}
                </option>
              </select>
            </div>
            <div style="flex: 1; min-width: 210px">
              <label class="cr-field-label" :for="newRevSelectId">Target revision (newer)</label>
              <select
                :id="newRevSelectId"
                v-model="diffNewRev"
                class="cr-select"
                data-testid="diff-new-select"
                @change="fetchDiff"
              >
                <option v-for="rev in revisions" :key="rev.id" :value="rev.id">
                  {{ formatRevisionOption(rev) }}
                </option>
              </select>
            </div>
            <button
              type="button"
              class="cr-btn"
              :disabled="diffLoading"
              data-testid="diff-refresh-btn"
              @click="fetchDiff"
            >
              Compare
            </button>
          </div>

          <ErrorBanner v-if="diffError" :error="diffError" />
          <LoadingState v-else-if="diffLoading" label="Computing topology graph diff…" />
          <div v-else-if="diffResult">
            <div style="display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 10px" data-testid="diff-summary-badges">
              <StatusBadge
                v-if="diffResult.is_empty"
                status="valid"
                label="No structural differences (identical topology hash)"
              />
              <template v-else>
                <StatusBadge
                  status="approved"
                  :label="`+${diffResult.summary.added ?? 0} Added`"
                  :dot="false"
                />
                <StatusBadge
                  status="failed"
                  :label="`-${diffResult.summary.removed ?? 0} Removed`"
                  :dot="false"
                />
                <StatusBadge
                  status="warning"
                  :label="`~${diffResult.summary.changed ?? 0} Changed`"
                  :dot="false"
                />
              </template>
            </div>

            <div v-if="!diffResult.is_empty" class="cr-diff-list" data-testid="diff-changes-list">
              <div
                v-for="row in formattedDiffRows"
                :key="row.key"
                class="cr-diff-row"
                :data-testid="`diff-change-${row.symbol}`"
              >
                <StatusBadge :status="row.kindLabel" :tone="row.tone" :label="`${row.symbol} ${row.kindLabel}`" :dot="false" />
                <span class="cr-meta-code">{{ row.entityLabel }}</span>
                <code style="font-weight: 650">{{ row.refLabel }}</code>
                <span style="color: var(--cr-ink-secondary); font-family: var(--cr-mono); font-size: 12px">
                  {{ row.detail }}
                </span>
              </div>
            </div>
          </div>
        </div>
      </section>

      <!-- Related Instances Table -->
      <section class="cr-card" aria-label="Related scenario instances" data-testid="scenario-related-instances">
        <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 12px">
          <h2 class="cr-section-title" style="margin: 0">Related Instances</h2>
          <RouterLink
            v-if="auth.hasPermission('range.view')"
            :to="`/instances?scenario_id=${scenario.id}`"
            class="cr-btn cr-btn-sm"
          >
            View in Fleet List
          </RouterLink>
        </div>

        <p v-if="relatedInstances.length === 0" class="cr-field-desc">
          No instances have been launched for this scenario yet.
        </p>
        <div v-else class="cr-table-scroll" tabindex="0" role="region" aria-label="Related instances table">
          <table class="cr-table">
            <caption>Instances launched from this scenario</caption>
            <thead>
              <tr>
                <th scope="col">Instance</th>
                <th scope="col">State</th>
                <th scope="col">Owner</th>
                <th scope="col">Revision</th>
                <th scope="col">Expires</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="ins in relatedInstances" :key="ins.id" :data-testid="`related-instance-${ins.id}`">
                <td>
                  <RouterLink :to="`/instances/${ins.id}`" class="cr-scenario-link">
                    {{ ins.title }}
                  </RouterLink>
                  <div style="font-family: var(--cr-mono); font-size: 11.5px; color: var(--cr-ink-muted)">
                    {{ ins.id }}
                  </div>
                </td>
                <td><StatusBadge :status="ins.state" /></td>
                <td><code style="font-size: 12px">{{ ins.owner }}</code></td>
                <td><code style="font-size: 12px">{{ ins.revision_id }}</code></td>
                <td style="font-size: 12.5px">{{ formatTimestamp(ins.expires_at) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <!-- Edit Metadata Modal -->
      <ModalDialog
        :open="editOpen"
        title="Edit Scenario Metadata & Sharing"
        test-id="edit-scenario-dialog"
        @close="editOpen = false"
      >
        <form id="cr-edit-scenario-form" novalidate @submit.prevent="onSaveMetadata">
          <div class="cr-field">
            <label class="cr-field-label" :for="editTitleId">
              Title <span class="cr-required-star" aria-hidden="true">*</span>
            </label>
            <input
              :id="editTitleId"
              v-model="editTitle"
              type="text"
              class="cr-input"
              maxlength="200"
              required
              data-testid="edit-scenario-title"
            />
          </div>
          <div class="cr-field">
            <label class="cr-field-label" :for="editSummaryId">Summary</label>
            <textarea
              :id="editSummaryId"
              v-model="editSummary"
              class="cr-textarea"
              rows="3"
              maxlength="2000"
              data-testid="edit-scenario-summary"
            />
          </div>
          <div class="cr-field">
            <label class="cr-field-label" :for="editTagsId">Tags (comma-separated)</label>
            <input
              :id="editTagsId"
              v-model="editTagsRaw"
              type="text"
              class="cr-input"
              data-testid="edit-scenario-tags"
            />
          </div>
          <div v-if="canManage" style="display: grid; grid-template-columns: 1fr 1fr; gap: 12px">
            <div class="cr-field" style="margin-bottom: 0">
              <label class="cr-field-label" :for="editAudId">Audience</label>
              <select
                :id="editAudId"
                v-model="editAudience"
                class="cr-select"
                data-testid="edit-scenario-audience"
              >
                <option value="private">Private</option>
                <option value="tenant">Tenant</option>
                <option value="platform">Platform</option>
              </select>
            </div>
            <div class="cr-field" style="margin-bottom: 0">
              <label class="cr-field-label" :for="editRightId">Right</label>
              <select
                :id="editRightId"
                v-model="editRight"
                class="cr-select"
                :disabled="editAudience === 'private'"
                data-testid="edit-scenario-right"
              >
                <option value="view">View</option>
                <option value="use">Use</option>
                <option value="edit">Edit</option>
              </select>
            </div>
          </div>
        </form>
        <template #footer>
          <button type="button" class="cr-btn" :disabled="editBusy" @click="editOpen = false">
            Cancel
          </button>
          <button
            type="submit"
            form="cr-edit-scenario-form"
            class="cr-btn cr-btn-primary"
            :disabled="editBusy"
            data-testid="edit-scenario-save"
          >
            {{ editBusy ? 'Saving…' : 'Save Changes' }}
          </button>
        </template>
      </ModalDialog>

      <!-- Submit / Approve / Reject Decision Modal -->
      <ModalDialog
        :open="decisionModalOpen"
        :title="
          decisionKind === 'submit'
            ? 'Submit Scenario for Review'
            : decisionKind === 'approve'
              ? 'Approve Scenario Revision'
              : 'Reject Submitted Revision'
        "
        test-id="scenario-decision-dialog"
        @close="decisionModalOpen = false"
      >
        <form id="cr-scenario-decision-form" novalidate @submit.prevent="onConfirmDecision">
          <p style="margin: 0 0 12px; font-size: 13.5px; color: var(--cr-ink-secondary)">
            <template v-if="decisionKind === 'submit'">
              Submitting validates the topology against approved definitions and locks it for reviewer approval.
            </template>
            <template v-else-if="decisionKind === 'approve'">
              Approving freezes this revision immutably with content hash <code>{{ scenario.topology_hash }}</code> so instances can be launched.
            </template>
            <template v-else>
              Rejecting records your review comment and returns the scenario to editable draft status.
            </template>
          </p>
          <div class="cr-field" style="margin-bottom: 0">
            <label class="cr-field-label" :for="decisionCommentId">Review / submission comment</label>
            <textarea
              :id="decisionCommentId"
              v-model="decisionComment"
              class="cr-textarea"
              rows="3"
              maxlength="2000"
              placeholder="Optional change note or approval rationale…"
              data-testid="scenario-decision-comment"
            />
          </div>
        </form>
        <template #footer>
          <button
            type="button"
            class="cr-btn"
            :disabled="decisionBusy"
            @click="decisionModalOpen = false"
          >
            Cancel
          </button>
          <button
            type="submit"
            form="cr-scenario-decision-form"
            class="cr-btn"
            :class="decisionKind === 'reject' ? 'cr-btn-danger' : 'cr-btn-primary'"
            :disabled="decisionBusy"
            data-testid="scenario-decision-confirm"
          >
            {{
              decisionBusy
                ? 'Processing…'
                : decisionKind === 'submit'
                  ? 'Submit for Review'
                  : decisionKind === 'approve'
                    ? 'Approve Revision'
                    : 'Reject to Draft'
            }}
          </button>
        </template>
      </ModalDialog>

      <!-- Launch Instance Dialog -->
      <LaunchInstanceModal
        ref="launchModalRef"
        :open="launchModalOpen"
        :scenario="scenario"
        @close="launchModalOpen = false"
        @launched="onInstanceLaunched"
      />

      <!-- Export Package Dialog -->
      <ModalDialog
        :open="exportOpen"
        title="Export Scenario Package"
        wide
        test-id="scenario-detail-export-dialog"
        @close="exportOpen = false"
      >
        <div v-if="exportedPackage" style="display: flex; flex-direction: column; gap: 10px">
          <div style="font-size: 12.5px; color: var(--cr-ink-secondary)">
            File: <code>{{ exportedPackage.filename }}</code> · Hash: <code>{{ exportedPackage.content_hash }}</code>
          </div>
          <div class="cr-field" style="margin-bottom: 0">
            <label class="cr-field-label" :for="exportYamlId">Scenario YAML</label>
            <textarea
              :id="exportYamlId"
              :value="exportedPackage.package"
              readonly
              class="cr-textarea"
              style="font-family: var(--cr-mono); font-size: 12px"
              rows="10"
              data-testid="scenario-detail-export-yaml"
            />
          </div>
        </div>
        <template #footer>
          <button type="button" class="cr-btn" @click="exportOpen = false">Close</button>
          <button
            type="button"
            class="cr-btn cr-btn-primary"
            data-testid="scenario-detail-export-download"
            @click="downloadExported"
          >
            Download YAML
          </button>
        </template>
      </ModalDialog>
    </template>
  </div>
</template>

<style scoped>
.cr-detail-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(340px, 1fr));
  gap: 16px;
}
.cr-section-title {
  font-size: 15.5px;
  font-weight: 700;
  margin: 0 0 12px;
  color: var(--cr-ink);
}
.cr-meta-code {
  font-family: var(--cr-mono);
  font-size: 11.5px;
  padding: 2px 7px;
  border-radius: 6px;
  background: var(--cr-neutral-bg);
  color: var(--cr-neutral-ink);
  border: 1px solid var(--cr-neutral-border);
}
.cr-kv-list {
  margin: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.cr-kv-list > div {
  display: grid;
  grid-template-columns: 120px 1fr;
  gap: 8px;
  font-size: 13px;
}
.cr-kv-list dt {
  color: var(--cr-ink-muted);
  font-weight: 600;
}
.cr-kv-list dd {
  margin: 0;
  color: var(--cr-ink);
}
.cr-mini-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.cr-mini-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 10px;
  border-radius: 7px;
  background: var(--cr-surface-subtle);
  border: 1px solid var(--cr-border);
  font-size: 12.5px;
}
.cr-diff-panel {
  padding: 14px;
  border-radius: 10px;
  background: var(--cr-surface-subtle);
  border: 1px solid var(--cr-border);
}
.cr-diff-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.cr-diff-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--cr-surface);
  border: 1px solid var(--cr-border);
  font-size: 13px;
}
.cr-scenario-link {
  font-weight: 650;
  color: var(--cr-ink);
  text-decoration: none;
}
.cr-scenario-link:hover {
  color: var(--cr-primary);
  text-decoration: underline;
}
</style>
