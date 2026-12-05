<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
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
import { knowledgeApi } from '../api/knowledgeApi'
import DemoScriptWorkspace from '../components/DemoScriptWorkspace.vue'
import DemoVideoAndAssetsPanel from '../components/DemoVideoAndAssetsPanel.vue'
import LaunchEntryModal from '../components/LaunchEntryModal.vue'
import NewVersionModal from '../components/NewVersionModal.vue'
import ShareEntryModal from '../components/ShareEntryModal.vue'
import TopologyPreviewCard from '../components/TopologyPreviewCard.vue'
import type { EntryView, LaunchEntryResponse, VersionView } from '../model/types'
import '../styles/knowledge.css'

const route = useRoute()
const router = useRouter()
const auth = useAuth()
const { confirm } = useConfirm()
const toasts = useToasts()
const baseId = useId()

const entry = ref<EntryView | null>(null)
const versions = ref<VersionView[]>([])
const selectedVersionNumber = ref<number>(1)
const selectedVersionData = ref<VersionView | null>(null)

const loading = ref(true)
const notFound = ref(false)
const pageError = ref<ApiError | { code?: string; message?: string } | null>(null)
const actionError = ref<ApiError | { code?: string; message?: string } | null>(null)
const usingScenario = ref(false)
const statusMutating = ref(false)

const activeTab = ref<'overview' | 'script' | 'media'>('overview')
const shareModalOpen = ref(false)
const launchModalOpen = ref(false)
const newVersionModalOpen = ref(false)
const launchedResult = ref<LaunchEntryResponse | null>(null)

const entryId = computed(() => String(route.params.id ?? ''))

const canEdit = computed(
  () => Boolean(entry.value && entry.value.right === 'edit' && auth.hasPermission('knowledge.publish')),
)
const canManage = computed(() => Boolean(entry.value?.manage))
const canUse = computed(
  () =>
    Boolean(
      entry.value &&
        entry.value.status === 'published' &&
        (entry.value.right === 'use' || entry.value.right === 'edit') &&
        auth.hasPermission('topology.edit'),
    ),
)
const canLaunch = computed(
  () =>
    Boolean(
      entry.value &&
        entry.value.status === 'published' &&
        (entry.value.right === 'use' || entry.value.right === 'edit') &&
        auth.hasPermission('reservation.create'),
    ),
)

const displayedTitle = computed(() => selectedVersionData.value?.title ?? entry.value?.title ?? '')
const displayedSummary = computed(
  () => selectedVersionData.value?.summary ?? entry.value?.summary ?? '',
)
const displayedCategory = computed(
  () => selectedVersionData.value?.category ?? entry.value?.category ?? '',
)
const displayedDifficulty = computed(() =>
  String(selectedVersionData.value?.difficulty ?? entry.value?.difficulty ?? 'intermediate'),
)
const displayedTags = computed(() => selectedVersionData.value?.tags ?? entry.value?.tags ?? [])
const displayedProducts = computed(
  () => selectedVersionData.value?.products ?? entry.value?.products ?? [],
)
const displayedChangeNote = computed(
  () => selectedVersionData.value?.change_note ?? entry.value?.change_note ?? '',
)
const displayedAuthor = computed(
  () => selectedVersionData.value?.author ?? entry.value?.author ?? '',
)
const displayedPublishedAt = computed(
  () => selectedVersionData.value?.published_at ?? entry.value?.published_at ?? '',
)
const displayedDigest = computed(
  () => selectedVersionData.value?.revision_digest ?? entry.value?.revision_digest ?? '',
)

const hasInstancesRoute = computed(() =>
  router.getRoutes().some((r) => r.path === '/instances/:id' || r.path.startsWith('/instances')),
)

async function loadEntryDetail() {
  const id = entryId.value
  if (!id) return
  loading.value = true
  notFound.value = false
  pageError.value = null
  actionError.value = null
  try {
    const [detail, verRes] = await Promise.all([
      knowledgeApi.getEntry(id),
      knowledgeApi.listVersions(id),
    ])
    entry.value = detail
    versions.value = verRes.items
    selectedVersionNumber.value = detail.version
    selectedVersionData.value =
      verRes.items.find((v) => v.number === detail.version) ?? null
  } catch (err) {
    entry.value = null
    versions.value = []
    if (err instanceof ApiError && err.status === 404) {
      notFound.value = true
    } else {
      pageError.value =
        err instanceof ApiError
          ? err
          : { code: 'entry_load_failed', message: err instanceof Error ? err.message : String(err) }
    }
  } finally {
    loading.value = false
  }
}

watch(
  () => [entryId.value, auth.state.activeTenant] as const,
  () => {
    launchedResult.value = null
    void loadEntryDetail()
  },
  { immediate: true },
)

async function onVersionSelect(event: Event) {
  if (!entry.value) return
  const num = Number.parseInt((event.target as HTMLSelectElement).value, 10)
  if (!Number.isFinite(num) || num < 1) return
  selectedVersionNumber.value = num
  const cached = versions.value.find((v) => v.number === num)
  if (cached) {
    selectedVersionData.value = cached
    return
  }
  try {
    selectedVersionData.value = await knowledgeApi.getVersion(entry.value.id, num)
  } catch (err) {
    actionError.value =
      err instanceof ApiError
        ? err
        : { code: 'version_load_failed', message: err instanceof Error ? err.message : String(err) }
  }
}

async function handleUseScenario() {
  if (!entry.value || usingScenario.value) return
  usingScenario.value = true
  actionError.value = null
  try {
    const used = await knowledgeApi.useEntry(entry.value.id, {})
    toasts.success(`Scenario copy "${used.title}" (${used.scenario_id}) created.`)
    await router.push(`/designer/${used.scenario_id}`)
  } catch (err) {
    actionError.value =
      err instanceof ApiError
        ? err
        : { code: 'use_failed', message: err instanceof Error ? err.message : String(err) }
  } finally {
    usingScenario.value = false
  }
}

async function handleUnpublish() {
  if (!entry.value || statusMutating.value) return
  const decision = await confirm({
    title: 'Unpublish Knowledge Center Entry',
    message: `Unpublish "${entry.value.title}"? It will be hidden from readers and new use; existing scenario copies and their recorded origin remain intact.`,
    confirmLabel: 'Unpublish Entry',
    tone: 'danger',
  })
  if (!decision.confirmed) return

  statusMutating.value = true
  actionError.value = null
  try {
    const updated = await knowledgeApi.unpublishEntry(entry.value.id)
    entry.value = updated
    toasts.warning(`"${updated.title}" is now unpublished.`)
  } catch (err) {
    actionError.value =
      err instanceof ApiError
        ? err
        : { code: 'unpublish_failed', message: err instanceof Error ? err.message : String(err) }
  } finally {
    statusMutating.value = false
  }
}

async function handleRepublish() {
  if (!entry.value || statusMutating.value) return
  statusMutating.value = true
  actionError.value = null
  try {
    const updated = await knowledgeApi.republishEntry(entry.value.id)
    entry.value = updated
    toasts.success(`"${updated.title}" is republished.`)
  } catch (err) {
    actionError.value =
      err instanceof ApiError
        ? err
        : { code: 'republish_failed', message: err instanceof Error ? err.message : String(err) }
  } finally {
    statusMutating.value = false
  }
}

function onSharingUpdated(updated: EntryView) {
  entry.value = updated
  shareModalOpen.value = false
}

async function onNewVersionPublished(updated: EntryView) {
  entry.value = updated
  newVersionModalOpen.value = false
  await loadEntryDetail()
}

function onLaunched(res: LaunchEntryResponse) {
  launchedResult.value = res
  launchModalOpen.value = false
}

function onNeedsApproval(scenarioId: string) {
  launchModalOpen.value = false
  void router.push(`/designer/${scenarioId}`)
}

function formatAudienceSummary(e: EntryView): string {
  if (e.sharing.audience === 'private') return 'Private'
  if (e.sharing.audience === 'users') {
    return `Users (${e.sharing.users.join(', ')}) · ${e.sharing.right}`
  }
  return `${e.sharing.audience} · ${e.sharing.right}`
}

function formatDate(iso: string): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toISOString().replace('T', ' ').slice(0, 19) + ' UTC'
}

const tabs = ['overview', 'script', 'media'] as const
function onTabKeyDown(e: KeyboardEvent, currentIdx: number) {
  if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return
  e.preventDefault()
  const delta = e.key === 'ArrowRight' ? 1 : -1
  const nextIdx = (currentIdx + delta + tabs.length) % tabs.length
  const nextTab = tabs[nextIdx]
  if (nextTab) {
    activeTab.value = nextTab
    const el = document.getElementById(`${baseId}-tab-${nextTab}`)
    el?.focus()
  }
}
</script>

<template>
  <div class="kc-page" data-testid="knowledge-entry-view">
    <div>
      <RouterLink to="/knowledge" class="kc-breadcrumb" data-testid="kc-back-link">
        <ShellIcon name="chevron-left" :size="15" />
        Back to Knowledge Center
      </RouterLink>
    </div>

    <LoadingState v-if="loading" />

    <!-- Identical 404 screen for missing OR out-of-audience/out-of-tenant entries (Invariant 16) -->
    <div v-else-if="notFound" class="cr-card" data-testid="kc-entry-not-found">
      <EmptyState
        title="Library entry not found"
        description="The requested Knowledge Center entry does not exist or is not available in your scope."
      >
        <RouterLink to="/knowledge" class="cr-btn cr-btn-primary" style="margin-top: 8px">
          Return to Knowledge Center
        </RouterLink>
      </EmptyState>
    </div>

    <ErrorBanner v-else-if="pageError" :error="pageError" retryable @retry="loadEntryDetail" />

    <template v-else-if="entry">
      <ErrorBanner
        v-if="actionError"
        :error="actionError"
        dismissible
        @dismiss="actionError = null"
      />

      <!-- Launched instance confirmation banner -->
      <div
        v-if="launchedResult"
        class="cr-banner cr-banner-info"
        style="align-items: center; justify-content: space-between; flex-wrap: wrap"
        data-testid="launched-instance-banner"
      >
        <div style="display: flex; flex-direction: column; gap: 3px">
          <strong>
            Instance launched:
            <code class="kc-mono">{{ launchedResult.instance.id }}</code>
          </strong>
          <span>
            State: <strong>{{ launchedResult.instance.state }}</strong> · Scenario copy:
            <code class="kc-mono">{{ launchedResult.instance.scenario_id }}</code> · Job:
            <code class="kc-mono">{{ launchedResult.job.id }}</code>
          </span>
        </div>
        <div style="display: flex; gap: 8px">
          <RouterLink
            v-if="hasInstancesRoute"
            :to="`/instances/${launchedResult.instance.id}`"
            class="cr-btn cr-btn-sm cr-btn-primary"
            data-testid="launched-view-instance-link"
          >
            Open Instance
          </RouterLink>
          <RouterLink
            :to="`/designer/${launchedResult.instance.scenario_id}`"
            class="cr-btn cr-btn-sm"
            data-testid="launched-open-copy-link"
          >
            Open Copy in Designer
          </RouterLink>
        </div>
      </div>

      <!-- Hero Header -->
      <header class="kc-detail-hero">
        <div class="kc-hero-top">
          <div style="min-width: 0; flex: 1">
            <div style="display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 6px">
              <StatusBadge
                :status="entry.status"
                :tone="entry.status === 'published' ? 'success' : 'warning'"
              />
              <span class="kc-chip kc-chip-category">{{ displayedCategory }}</span>
              <StatusBadge :status="displayedDifficulty" tone="info" :dot="false" />
              <StatusBadge
                :status="entry.sharing.audience"
                tone="neutral"
                :label="formatAudienceSummary(entry)"
                :dot="false"
                data-testid="entry-audience-badge"
              />
              <span class="kc-chip" data-testid="entry-caller-right">
                Your right: {{ entry.right }}
              </span>
            </div>

            <h1 style="margin: 0 0 6px; font-size: 23px; font-weight: 700" data-testid="entry-title">
              {{ displayedTitle }}
            </h1>
            <p v-if="displayedSummary" style="margin: 0; color: var(--cr-ink-secondary); font-size: 14px; line-height: 1.5">
              {{ displayedSummary }}
            </p>
          </div>

          <div class="kc-hero-actions">
            <div style="display: inline-flex; align-items: center; gap: 6px">
              <label class="kc-filter-label" :for="`${baseId}-ver-select`">Version</label>
              <select
                :id="`${baseId}-ver-select`"
                :value="selectedVersionNumber"
                class="cr-select"
                style="width: auto; padding: 6px 10px"
                data-testid="entry-version-select"
                @change="onVersionSelect"
              >
                <option v-for="v in versions" :key="v.number" :value="v.number">
                  v{{ v.number }}{{ v.number === entry.version ? ' (current)' : '' }}
                </option>
              </select>
            </div>

            <button
              v-if="canUse"
              type="button"
              class="cr-btn cr-btn-primary"
              :disabled="usingScenario"
              data-testid="entry-use-btn"
              @click="handleUseScenario"
            >
              <ShellIcon name="designer" :size="15" />
              {{ usingScenario ? 'Copying…' : 'Use this scenario' }}
            </button>

            <button
              v-if="canLaunch"
              type="button"
              class="cr-btn cr-btn-primary"
              data-testid="entry-launch-btn"
              @click="launchModalOpen = true"
            >
              <ShellIcon name="runs" :size="15" />
              Launch
            </button>

            <button
              v-if="canManage"
              type="button"
              class="cr-btn"
              data-testid="entry-share-btn"
              @click="shareModalOpen = true"
            >
              <ShellIcon name="users" :size="15" />
              Share
            </button>

            <button
              v-if="canEdit"
              type="button"
              class="cr-btn"
              data-testid="entry-new-version-btn"
              @click="newVersionModalOpen = true"
            >
              <ShellIcon name="plus" :size="15" />
              New Version
            </button>

            <button
              v-if="canManage && entry.status === 'published'"
              type="button"
              class="cr-btn cr-btn-danger"
              :disabled="statusMutating"
              data-testid="entry-unpublish-btn"
              @click="handleUnpublish"
            >
              Unpublish
            </button>

            <button
              v-if="canManage && entry.status === 'unpublished'"
              type="button"
              class="cr-btn"
              :disabled="statusMutating"
              data-testid="entry-republish-btn"
              @click="handleRepublish"
            >
              Republish
            </button>
          </div>
        </div>

        <div v-if="displayedProducts.length > 0 || displayedTags.length > 0" class="kc-chip-row">
          <span
            v-for="prod in displayedProducts"
            :key="`p-${prod}`"
            class="kc-chip kc-chip-product"
          >
            Product: {{ prod }}
          </span>
          <span v-for="tg in displayedTags" :key="`t-${tg}`" class="kc-chip">#{{ tg }}</span>
        </div>

        <!-- Origin & Lineage Grid -->
        <div class="kc-meta-grid" data-testid="entry-origin-lineage">
          <div class="kc-meta-cell">
            <span class="kc-meta-label">Entry ID &amp; Tenant</span>
            <span class="kc-meta-value kc-mono">{{ entry.id }} · {{ entry.tenant }}</span>
          </div>

          <div class="kc-meta-cell">
            <span class="kc-meta-label">Owner &amp; Version Author</span>
            <span class="kc-meta-value">{{ entry.owner }} (v{{ selectedVersionNumber }} by {{ displayedAuthor }})</span>
          </div>

          <div class="kc-meta-cell">
            <span class="kc-meta-label">Pinned Revision Digest</span>
            <span class="kc-meta-value kc-mono" :title="displayedDigest" data-testid="entry-revision-digest">
              {{ displayedDigest }}
            </span>
          </div>

          <div v-if="entry.source_scenario_id" class="kc-meta-cell" data-testid="entry-source-provenance">
            <span class="kc-meta-label">Origin Scenario &amp; Revision</span>
            <span class="kc-meta-value kc-mono">
              {{ entry.source_scenario_id }} / {{ entry.source_revision_id ?? '—' }}
            </span>
          </div>

          <div class="kc-meta-cell">
            <span class="kc-meta-label">Estimated Resources</span>
            <span class="kc-meta-value">
              {{ entry.estimated_resources.vcpu }} vCPU ·
              {{ entry.estimated_resources.memory_mb }} MB ·
              {{ entry.estimated_resources.storage_gb }} GB
              <template v-if="entry.estimated_duration_minutes">
                · {{ entry.estimated_duration_minutes }} min
              </template>
            </span>
          </div>

          <div class="kc-meta-cell">
            <span class="kc-meta-label">Version Note &amp; Published</span>
            <span class="kc-meta-value">
              {{ displayedChangeNote || '—' }} ({{ formatDate(displayedPublishedAt) }})
            </span>
          </div>
        </div>
      </header>

      <!-- Workspace Tabs -->
      <div class="kc-tabs" role="tablist" aria-label="Knowledge entry sections">
        <button
          :id="`${baseId}-tab-overview`"
          type="button"
          role="tab"
          class="kc-tab-btn"
          :class="{ active: activeTab === 'overview' }"
          :aria-selected="activeTab === 'overview'"
          :aria-controls="`${baseId}-panel-overview`"
          :tabindex="activeTab === 'overview' ? 0 : -1"
          data-testid="tab-overview"
          @click="activeTab = 'overview'"
          @keydown="onTabKeyDown($event, 0)"
        >
          Overview &amp; Topology
        </button>

        <button
          :id="`${baseId}-tab-script`"
          type="button"
          role="tab"
          class="kc-tab-btn"
          :class="{ active: activeTab === 'script' }"
          :aria-selected="activeTab === 'script'"
          :aria-controls="`${baseId}-panel-script`"
          :tabindex="activeTab === 'script' ? 0 : -1"
          data-testid="tab-script"
          @click="activeTab = 'script'"
          @keydown="onTabKeyDown($event, 1)"
        >
          Demo Script
          <span v-if="entry.script_version !== null" class="kc-chip kc-mono">
            v{{ entry.script_version }}
          </span>
        </button>

        <button
          :id="`${baseId}-tab-media`"
          type="button"
          role="tab"
          class="kc-tab-btn"
          :class="{ active: activeTab === 'media' }"
          :aria-selected="activeTab === 'media'"
          :aria-controls="`${baseId}-panel-media`"
          :tabindex="activeTab === 'media' ? 0 : -1"
          data-testid="tab-media"
          @click="activeTab = 'media'"
          @keydown="onTabKeyDown($event, 2)"
        >
          Video &amp; Attachments
          <span class="kc-chip kc-mono">{{ entry.assets.length + (entry.video?.kind === 'link' ? 1 : 0) }}</span>
        </button>
      </div>

      <!-- Tab Panel 1: Overview, Topology Preview & Version History -->
      <div
        v-show="activeTab === 'overview'"
        :id="`${baseId}-panel-overview`"
        role="tabpanel"
        :aria-labelledby="`${baseId}-tab-overview`"
        style="display: flex; flex-direction: column; gap: 20px"
      >
        <TopologyPreviewCard :entry="entry" :displayed-digest="displayedDigest" />

        <section class="cr-card" aria-labelledby="kc-ver-history-heading" data-testid="entry-versions-card">
          <h2 id="kc-ver-history-heading" style="margin: 0 0 12px; font-size: 16px; font-weight: 700">
            Published Version Lineage ({{ versions.length }})
          </h2>
          <div class="cr-table-scroll">
            <table class="cr-table">
              <caption>Published versions of this Knowledge Center entry</caption>
              <thead>
                <tr>
                  <th scope="col">Version</th>
                  <th scope="col">Title</th>
                  <th scope="col">Author</th>
                  <th scope="col">Change Note</th>
                  <th scope="col">Pinned Digest</th>
                  <th scope="col">Published At</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="ver in versions"
                  :key="ver.number"
                  :data-testid="`entry-version-row-${ver.number}`"
                >
                  <td class="kc-mono">
                    <strong>v{{ ver.number }}</strong>
                  </td>
                  <td>{{ ver.title }}</td>
                  <td>{{ ver.author }}</td>
                  <td>{{ ver.change_note || '—' }}</td>
                  <td class="kc-mono">{{ ver.revision_digest.slice(0, 22) }}…</td>
                  <td>{{ formatDate(ver.published_at) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>
      </div>

      <!-- Tab Panel 2: Demo Script Reader & Split-Pane Editor -->
      <div
        v-show="activeTab === 'script'"
        :id="`${baseId}-panel-script`"
        role="tabpanel"
        :aria-labelledby="`${baseId}-tab-script`"
      >
        <DemoScriptWorkspace
          :entry-id="entry.id"
          :initial-script-version="entry.script_version"
          :can-edit="canEdit"
          @script-saved="(ver) => { if (entry) entry = { ...entry, script_version: ver } }"
        />
      </div>

      <!-- Tab Panel 3: Demo Video & Attachments -->
      <div
        v-show="activeTab === 'media'"
        :id="`${baseId}-panel-media`"
        role="tabpanel"
        :aria-labelledby="`${baseId}-tab-media`"
      >
        <DemoVideoAndAssetsPanel
          :entry="entry"
          :can-edit="canEdit"
          @refresh="loadEntryDetail"
          @entry-updated="(updated) => (entry = updated)"
        />
      </div>

      <ShareEntryModal
        :open="shareModalOpen"
        :entry="entry"
        @close="shareModalOpen = false"
        @updated="onSharingUpdated"
      />

      <LaunchEntryModal
        :open="launchModalOpen"
        :entry="entry"
        @close="launchModalOpen = false"
        @launched="onLaunched"
        @needs-approval="onNeedsApproval"
      />

      <NewVersionModal
        :open="newVersionModalOpen"
        :entry="entry"
        @close="newVersionModalOpen = false"
        @published="onNewVersionPublished"
      />
    </template>
  </div>
</template>
