<script setup lang="ts">
import { computed, onMounted, ref, useId, watch } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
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
} from '../../../shell'
import { knowledgeApi } from '../api/knowledgeApi'
import PublishScenarioModal from '../components/PublishScenarioModal.vue'
import type { EntrySummary, EntryView } from '../model/types'
import '../styles/knowledge.css'

const auth = useAuth()
const router = useRouter()
const filterId = useId()

const items = ref<EntrySummary[]>([])
const total = ref(0)
const loading = ref(false)
const error = ref<ApiError | { code?: string; message?: string } | null>(null)

const searchQuery = ref('')
const categoryFilter = ref('')
const productFilter = ref('')
const tagFilter = ref('')
const difficultyFilter = ref('')
const statusFilter = ref<'published' | 'unpublished'>('published')
const sortField = ref('title')
const viewMode = ref<'cards' | 'table'>('cards')
const publishModalOpen = ref(false)

const knownCategories = ref<string[]>([])
const knownProducts = ref<string[]>([])
const knownTags = ref<string[]>([])

const canPublish = computed(() => auth.hasPermission('knowledge.publish'))
const canSeeUnpublished = computed(
  () => auth.hasPermission('knowledge.publish') || auth.hasPermission('knowledge.manage'),
)

function collectFacets(entries: readonly EntrySummary[]) {
  const cats = new Set(knownCategories.value)
  const prods = new Set(knownProducts.value)
  const tags = new Set(knownTags.value)
  for (const e of entries) {
    if (e.category) cats.add(e.category)
    for (const p of e.products) prods.add(p)
    for (const t of e.tags) tags.add(t)
  }
  knownCategories.value = Array.from(cats).sort()
  knownProducts.value = Array.from(prods).sort()
  knownTags.value = Array.from(tags).sort()
}

let loadSeq = 0

async function loadEntries() {
  const reqSeq = ++loadSeq
  loading.value = true
  error.value = null
  try {
    const res = await knowledgeApi.listEntries({
      q: searchQuery.value,
      category: categoryFilter.value || undefined,
      product: productFilter.value || undefined,
      tag: tagFilter.value || undefined,
      status: statusFilter.value,
      sort: sortField.value,
      limit: 100,
      offset: 0,
    })
    if (reqSeq !== loadSeq) return
    items.value = res.items
    total.value = res.total
    collectFacets(res.items)
  } catch (err) {
    if (reqSeq !== loadSeq) return
    error.value =
      err instanceof ApiError
        ? err
        : { code: 'load_failed', message: err instanceof Error ? err.message : String(err) }
  } finally {
    if (reqSeq === loadSeq) {
      loading.value = false
    }
  }
}

const filteredItems = computed<EntrySummary[]>(() => {
  if (!difficultyFilter.value) return items.value
  return items.value.filter((item) => item.difficulty === difficultyFilter.value)
})

let searchDebounceTimer: ReturnType<typeof setTimeout> | null = null
watch(searchQuery, () => {
  if (searchDebounceTimer) clearTimeout(searchDebounceTimer)
  searchDebounceTimer = setTimeout(() => {
    void loadEntries()
  }, 150)
})

watch([categoryFilter, productFilter, tagFilter, statusFilter, sortField], () => {
  void loadEntries()
})

watch(
  () => auth.state.activeTenant,
  () => {
    knownCategories.value = []
    knownProducts.value = []
    knownTags.value = []
    void loadEntries()
  },
)

onMounted(() => {
  void loadEntries()
})

function clearFilters() {
  searchQuery.value = ''
  categoryFilter.value = ''
  productFilter.value = ''
  tagFilter.value = ''
  difficultyFilter.value = ''
  statusFilter.value = 'published'
  sortField.value = 'title'
}

function difficultyTone(diff: string): 'success' | 'info' | 'warning' | 'danger' {
  if (diff === 'beginner') return 'success'
  if (diff === 'intermediate') return 'info'
  if (diff === 'advanced') return 'warning'
  return 'danger'
}

function audienceTone(aud: string): 'neutral' | 'info' | 'success' | 'warning' {
  if (aud === 'private') return 'neutral'
  if (aud === 'users') return 'warning'
  if (aud === 'tenant') return 'info'
  return 'success'
}

function formatAudienceLabel(entry: EntrySummary): string {
  const aud = entry.sharing.audience
  if (aud === 'private') return 'Private'
  if (aud === 'users') return `Users (${entry.sharing.users.length}) · ${entry.sharing.right}`
  if (aud === 'tenant') return `Tenant · ${entry.sharing.right}`
  return `Platform · ${entry.sharing.right}`
}

function formatResourcesSummary(entry: EntrySummary): string {
  const r = entry.estimated_resources
  const memGb = r.memory_mb >= 1024 ? `${(r.memory_mb / 1024).toFixed(r.memory_mb % 1024 === 0 ? 0 : 1)} GB` : `${r.memory_mb} MB`
  return `${r.vcpu} vCPU · ${memGb} RAM · ${r.storage_gb} GB`
}

const tableColumns: DataTableColumn<EntrySummary>[] = [
  { key: 'title', label: 'Title', sortable: true },
  { key: 'category', label: 'Category', sortable: true },
  { key: 'difficulty', label: 'Difficulty', sortable: true },
  { key: 'products', label: 'Products' },
  { key: 'version', label: 'Version', sortable: true },
  { key: 'audience', label: 'Audience' },
]

function onPublished(created: EntryView) {
  publishModalOpen.value = false
  void router.push(`/knowledge/${created.id}`)
}

function onRowClick(row: EntrySummary) {
  void router.push(`/knowledge/${row.id}`)
}
</script>

<template>
  <div class="kc-page" data-testid="knowledge-library-view">
    <header class="cr-page-header">
      <div>
        <h1>Knowledge Center</h1>
        <p>
          Curated cyber range scenarios with immutable topology snapshots, safe Markdown demo
          scripts, range-streamed walkthrough videos, and verified attachments.
        </p>
      </div>
      <div style="display: flex; align-items: center; gap: 10px">
        <div class="kc-view-toggle" role="group" aria-label="Library layout mode">
          <button
            type="button"
            :class="{ active: viewMode === 'cards' }"
            :aria-pressed="viewMode === 'cards'"
            data-testid="kc-view-cards"
            @click="viewMode = 'cards'"
          >
            Cards
          </button>
          <button
            type="button"
            :class="{ active: viewMode === 'table' }"
            :aria-pressed="viewMode === 'table'"
            data-testid="kc-view-table"
            @click="viewMode = 'table'"
          >
            Table
          </button>
        </div>

        <button
          v-if="canPublish"
          type="button"
          class="cr-btn cr-btn-primary"
          data-testid="open-publish-modal-btn"
          @click="publishModalOpen = true"
        >
          <ShellIcon name="plus" :size="15" />
          Publish Scenario
        </button>
      </div>
    </header>

    <section class="kc-filter-bar" aria-label="Search and filter library entries">
      <div class="kc-filter-group kc-search-group">
        <label class="kc-filter-label" :for="`${filterId}-q`">
          Search title, tags, summary &amp; demo script
        </label>
        <input
          :id="`${filterId}-q`"
          v-model="searchQuery"
          type="search"
          maxlength="100"
          class="cr-input"
          placeholder="Search scenarios, products, tags, or walkthrough text…"
          data-testid="kc-search-input"
        />
      </div>

      <div class="kc-filter-group">
        <label class="kc-filter-label" :for="`${filterId}-cat`">Category</label>
        <select
          :id="`${filterId}-cat`"
          v-model="categoryFilter"
          class="cr-select"
          data-testid="kc-category-filter"
        >
          <option value="">All categories</option>
          <option v-for="cat in knownCategories" :key="cat" :value="cat">{{ cat }}</option>
        </select>
      </div>

      <div class="kc-filter-group">
        <label class="kc-filter-label" :for="`${filterId}-prod`">Product</label>
        <select
          :id="`${filterId}-prod`"
          v-model="productFilter"
          class="cr-select"
          data-testid="kc-product-filter"
        >
          <option value="">All products</option>
          <option v-for="prod in knownProducts" :key="prod" :value="prod">{{ prod }}</option>
        </select>
      </div>

      <div class="kc-filter-group">
        <label class="kc-filter-label" :for="`${filterId}-tag`">Tag</label>
        <select
          :id="`${filterId}-tag`"
          v-model="tagFilter"
          class="cr-select"
          data-testid="kc-tag-filter"
        >
          <option value="">All tags</option>
          <option v-for="tg in knownTags" :key="tg" :value="tg">{{ tg }}</option>
        </select>
      </div>

      <div class="kc-filter-group">
        <label class="kc-filter-label" :for="`${filterId}-diff`">Difficulty</label>
        <select
          :id="`${filterId}-diff`"
          v-model="difficultyFilter"
          class="cr-select"
          data-testid="kc-difficulty-filter"
        >
          <option value="">All levels</option>
          <option value="beginner">Beginner</option>
          <option value="intermediate">Intermediate</option>
          <option value="advanced">Advanced</option>
          <option value="expert">Expert</option>
        </select>
      </div>

      <div v-if="canSeeUnpublished" class="kc-filter-group">
        <label class="kc-filter-label" :for="`${filterId}-status`">Status</label>
        <select
          :id="`${filterId}-status`"
          v-model="statusFilter"
          class="cr-select"
          data-testid="kc-status-filter"
        >
          <option value="published">Published</option>
          <option value="unpublished">Unpublished</option>
        </select>
      </div>

      <div class="kc-filter-group">
        <label class="kc-filter-label" :for="`${filterId}-sort`">Sort by</label>
        <select
          :id="`${filterId}-sort`"
          v-model="sortField"
          class="cr-select"
          data-testid="kc-sort-select"
        >
          <option value="title">Title (A–Z)</option>
          <option value="-title">Title (Z–A)</option>
          <option value="-published_at">Newest published</option>
          <option value="-updated_at">Recently updated</option>
          <option value="difficulty">Difficulty</option>
          <option value="-version">Version</option>
        </select>
      </div>

      <button
        type="button"
        class="cr-btn"
        data-testid="kc-clear-filters-btn"
        @click="clearFilters"
      >
        Reset
      </button>
    </section>

    <ErrorBanner v-if="error" :error="error" retryable @retry="loadEntries" />

    <LoadingState v-else-if="loading && filteredItems.length === 0" />

    <EmptyState
      v-else-if="filteredItems.length === 0"
      title="No matching library entries"
      description="No published scenarios match your current search, filters, or visibility scope."
      data-testid="kc-empty-state"
    >
      <button
        v-if="canPublish"
        type="button"
        class="cr-btn cr-btn-primary"
        style="margin-top: 8px"
        @click="publishModalOpen = true"
      >
        <ShellIcon name="plus" :size="15" />
        Publish Scenario
      </button>
    </EmptyState>

    <div v-else-if="viewMode === 'cards'" class="kc-card-grid" data-testid="kc-card-grid">
      <article
        v-for="entry in filteredItems"
        :key="entry.id"
        class="kc-entry-card"
        :data-testid="`kc-card-${entry.id}`"
      >
        <div class="kc-card-top">
          <div style="min-width: 0; flex: 1">
            <RouterLink
              :to="`/knowledge/${entry.id}`"
              class="kc-card-title-link"
              :data-testid="`kc-card-link-${entry.id}`"
            >
              {{ entry.title }}
            </RouterLink>
            <div style="margin-top: 4px; display: flex; flex-wrap: wrap; gap: 6px; align-items: center">
              <span class="kc-chip kc-chip-category">{{ entry.category }}</span>
              <span class="kc-chip kc-mono">v{{ entry.version }}</span>
              <StatusBadge
                v-if="entry.status === 'unpublished'"
                status="unpublished"
                tone="warning"
                label="Unpublished"
              />
            </div>
          </div>

          <StatusBadge
            :status="String(entry.difficulty)"
            :tone="difficultyTone(String(entry.difficulty))"
            :dot="false"
          />
        </div>

        <p v-if="entry.summary" class="kc-card-summary">{{ entry.summary }}</p>
        <p v-else class="kc-card-summary" style="font-style: italic">No summary provided.</p>

        <div v-if="entry.products.length > 0 || entry.tags.length > 0" class="kc-chip-row">
          <span
            v-for="prod in entry.products"
            :key="`prod-${prod}`"
            class="kc-chip kc-chip-product"
          >
            {{ prod }}
          </span>
          <span v-for="tag in entry.tags" :key="`tag-${tag}`" class="kc-chip">
            #{{ tag }}
          </span>
        </div>

        <div class="kc-chip-row">
          <StatusBadge
            :status="entry.sharing.audience"
            :tone="audienceTone(entry.sharing.audience)"
            :label="formatAudienceLabel(entry)"
            :dot="false"
          />
          <span class="kc-chip">Your right: {{ entry.right }}</span>
          <span v-if="entry.has_video" class="kc-chip">Video demo</span>
        </div>

        <div class="kc-card-metrics">
          <span class="kc-metric-item">
            <strong>Resources:</strong>
            {{ formatResourcesSummary(entry) }}
          </span>
          <span v-if="entry.estimated_duration_minutes" class="kc-metric-item">
            <strong>Duration:</strong>
            {{ entry.estimated_duration_minutes }} min
          </span>
        </div>
      </article>
    </div>

    <DataTable
      v-else
      :columns="tableColumns"
      :items="filteredItems"
      :total="filteredItems.length"
      :searchable="false"
      :sort="sortField"
      clickable-rows
      caption="Published Knowledge Center scenarios"
      @update:sort="(s) => (sortField = s)"
      @row-click="onRowClick"
    >
      <template #cell-title="{ row }">
        <RouterLink :to="`/knowledge/${row.id}`" class="kc-card-title-link">
          {{ row.title }}
        </RouterLink>
      </template>
      <template #cell-difficulty="{ row }">
        <StatusBadge
          :status="String(row.difficulty)"
          :tone="difficultyTone(String(row.difficulty))"
          :dot="false"
        />
      </template>
      <template #cell-products="{ row }">
        <div class="kc-chip-row">
          <span v-for="p in row.products" :key="p" class="kc-chip kc-chip-product">{{ p }}</span>
          <span v-if="row.products.length === 0">—</span>
        </div>
      </template>
      <template #cell-version="{ row }">
        <span class="kc-mono">v{{ row.version }}</span>
      </template>
      <template #cell-audience="{ row }">
        <StatusBadge
          :status="row.sharing.audience"
          :tone="audienceTone(row.sharing.audience)"
          :label="formatAudienceLabel(row)"
          :dot="false"
        />
      </template>
    </DataTable>

    <PublishScenarioModal
      :open="publishModalOpen"
      @close="publishModalOpen = false"
      @published="onPublished"
    />
  </div>
</template>
