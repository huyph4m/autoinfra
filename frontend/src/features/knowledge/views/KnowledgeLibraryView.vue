<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, useId, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import {
  ApiError,
  type DataTableColumn,
  DataTable,
  EmptyState,
  ErrorBanner,
  LoadingState,
  ShellIcon,
  type SplitAction,
  SplitButton,
  StatusBadge,
  type TabItem,
  Tabs,
  useAuth,
} from '../../../shell'
import { knowledgeApi } from '../api/knowledgeApi'
import {
  type KnowledgeKindModule,
  discoverKnowledgeKinds,
  getKnowledgeKindModule,
} from '../kinds/registry'
import {
  type LibraryQueryState,
  libraryQueriesEqual,
  parseLibraryQuery,
  serializeLibraryQuery,
} from '../model/libraryQuery'
import type {
  DifficultyLevel,
  EntryStatus,
  EntrySummary,
  EntryView,
  KnowledgeKind,
} from '../model/types'
import '../styles/knowledge.css'

const auth = useAuth()
const route = useRoute()
const router = useRouter()
const filterId = useId()

const registeredKinds = computed<KnowledgeKindModule[]>(() => discoverKnowledgeKinds())

const canSeeNonPublished = computed(
  () => auth.hasPermission('knowledge.publish') || auth.hasPermission('knowledge.manage'),
)

const initialParsed = parseLibraryQuery(route.query, {
  allowNonPublished: canSeeNonPublished.value,
})

const activeKindTab = ref<string>(initialParsed.kind)
const searchQuery = ref<string>(initialParsed.q)
const categoryFilter = ref<string>(initialParsed.category)
const productFilter = ref<string>(initialParsed.product)
const tagFilter = ref<string>(initialParsed.tag)
const difficultyFilter = ref<'' | DifficultyLevel>(initialParsed.difficulty)
const statusFilter = ref<EntryStatus>(initialParsed.status)
const sortField = ref<string>(initialParsed.sort)
const viewMode = ref<'cards' | 'table'>(initialParsed.view)

const items = ref<EntrySummary[]>([])
const total = ref(0)
const countsByKind = ref<Record<string, number>>({})
const loading = ref(false)
const creatingDraft = ref(false)
const error = ref<ApiError | { code?: string; message?: string } | null>(null)
const activeModalKind = ref<KnowledgeKindModule | null>(null)

const knownCategories = ref<string[]>([])
const knownProducts = ref<string[]>([])
const knownTags = ref<string[]>([])

const creatableKinds = computed<KnowledgeKindModule[]>(() =>
  registeredKinds.value.filter((k) =>
    k.createPermissions.every((perm) => auth.hasPermission(perm)),
  ),
)

const newMenuActions = computed<SplitAction[]>(() =>
  creatableKinds.value.map((k) => ({
    id: k.kind,
    label: k.label,
    disabled: creatingDraft.value,
  })),
)

const totalAcrossKinds = computed(() =>
  Object.values(countsByKind.value).reduce((acc, n) => acc + (Number(n) || 0), 0),
)

const kindTabs = computed<TabItem[]>(() => [
  { id: 'all', label: 'All', count: totalAcrossKinds.value },
  ...registeredKinds.value.map((k) => ({
    id: k.kind,
    label: k.pluralLabel,
    count: countsByKind.value[k.kind] ?? 0,
  })),
])

function currentQueryState(): LibraryQueryState {
  return {
    kind: activeKindTab.value || 'all',
    q: searchQuery.value,
    category: categoryFilter.value,
    product: productFilter.value,
    tag: tagFilter.value,
    difficulty: difficultyFilter.value,
    status: statusFilter.value,
    sort: sortField.value,
    view: viewMode.value,
  }
}

function applyQueryState(parsed: LibraryQueryState) {
  activeKindTab.value = parsed.kind
  searchQuery.value = parsed.q
  categoryFilter.value = parsed.category
  productFilter.value = parsed.product
  tagFilter.value = parsed.tag
  difficultyFilter.value = parsed.difficulty
  statusFilter.value = parsed.status
  sortField.value = parsed.sort
  viewMode.value = parsed.view
}

let syncingFromRoute = false

function pushUrlQuery(mode: 'push' | 'replace' = 'push') {
  if (syncingFromRoute || route.path !== '/knowledge') return
  const desired = currentQueryState()
  const inUrl = parseLibraryQuery(route.query, { allowNonPublished: canSeeNonPublished.value })
  if (libraryQueriesEqual(desired, inUrl)) return
  const query = serializeLibraryQuery(desired)
  if (mode === 'replace') {
    void router.replace({ path: '/knowledge', query })
  } else {
    void router.push({ path: '/knowledge', query })
  }
}

watch(
  () => route.query,
  (nextQuery) => {
    if (route.path !== '/knowledge') return
    const parsed = parseLibraryQuery(nextQuery, { allowNonPublished: canSeeNonPublished.value })
    if (libraryQueriesEqual(parsed, currentQueryState())) return
    syncingFromRoute = true
    applyQueryState(parsed)
    syncingFromRoute = false
    void loadEntries()
  },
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
  if (categoryFilter.value) cats.add(categoryFilter.value)
  if (productFilter.value) prods.add(productFilter.value)
  if (tagFilter.value) tags.add(tagFilter.value)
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
      kind: activeKindTab.value !== 'all' ? activeKindTab.value : undefined,
      q: searchQuery.value,
      category: categoryFilter.value || undefined,
      product: productFilter.value || undefined,
      tag: tagFilter.value || undefined,
      difficulty: difficultyFilter.value || undefined,
      status: statusFilter.value,
      sort: sortField.value,
      limit: 100,
      offset: 0,
    })
    if (reqSeq !== loadSeq) return
    items.value = res.items
    total.value = res.total
    countsByKind.value = res.counts_by_kind ?? {}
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

let searchDebounceTimer: ReturnType<typeof setTimeout> | null = null
watch(searchQuery, () => {
  if (syncingFromRoute) return
  if (searchDebounceTimer) clearTimeout(searchDebounceTimer)
  searchDebounceTimer = setTimeout(() => {
    pushUrlQuery('replace')
    void loadEntries()
  }, 150)
})

watch(
  [activeKindTab, categoryFilter, productFilter, tagFilter, difficultyFilter, statusFilter, sortField],
  () => {
    if (syncingFromRoute) return
    pushUrlQuery('push')
    void loadEntries()
  },
)

watch(viewMode, () => {
  if (syncingFromRoute) return
  pushUrlQuery('push')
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

onBeforeUnmount(() => {
  if (searchDebounceTimer) clearTimeout(searchDebounceTimer)
})

function clearFilters() {
  activeKindTab.value = 'all'
  searchQuery.value = ''
  categoryFilter.value = ''
  productFilter.value = ''
  tagFilter.value = ''
  difficultyFilter.value = ''
  statusFilter.value = 'published'
  sortField.value = 'title'
  pushUrlQuery('push')
  void loadEntries()
}

async function handleCreateKind(kindId: string) {
  const mod = creatableKinds.value.find((k) => k.kind === kindId)
  if (!mod) return
  if (mod.createMode === 'modal' && mod.createModal) {
    activeModalKind.value = mod
    return
  }
  if (creatingDraft.value) return
  creatingDraft.value = true
  error.value = null
  try {
    const created = await knowledgeApi.createDraft({
      kind: mod.kind as Exclude<KnowledgeKind, 'scenario'>,
      title: `Untitled ${mod.label.toLowerCase()}`,
      summary: '',
      category: knownCategories.value[0] ?? 'general',
      tags: [],
      products: [],
      difficulty: 'intermediate',
      estimated_duration_minutes: null,
      estimated_resources: { vcpu: 0, memory_mb: 0, storage_gb: 0 },
      change_note: 'Initial draft',
      sharing: { audience: 'private', right: 'view', users: [] },
    })
    await router.push(`/knowledge/${created.id}/edit`)
  } catch (err) {
    error.value =
      err instanceof ApiError
        ? err
        : { code: 'draft_create_failed', message: err instanceof Error ? err.message : String(err) }
  } finally {
    creatingDraft.value = false
  }
}

function onPrimaryNewClick() {
  const first = creatableKinds.value[0]
  if (first) void handleCreateKind(first.kind)
}

function kindMetaFor(kind: string): KnowledgeKindModule {
  return getKnowledgeKindModule(kind, registeredKinds.value)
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

const tableColumns: DataTableColumn<EntrySummary>[] = [
  { key: 'kind', label: 'Kind', sortable: true },
  { key: 'title', label: 'Title', sortable: true },
  { key: 'category', label: 'Category', sortable: true },
  { key: 'difficulty', label: 'Difficulty', sortable: true },
  { key: 'products', label: 'Products' },
  { key: 'status', label: 'Status' },
  { key: 'version', label: 'Version', sortable: true },
  { key: 'audience', label: 'Audience' },
]

function onPublished(created: EntryView) {
  activeModalKind.value = null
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
          Library of published scenarios, walkthrough blogs, presentations, and video demos scoped
          to your audience and tenant.
        </p>
      </div>
      <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap">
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

        <div v-if="creatableKinds.length > 0" data-testid="kc-new-entry-menu">
          <SplitButton
            label="+ New"
            menu-label="Create Knowledge Center entry"
            :actions="newMenuActions"
            :disabled="creatingDraft"
            @primary="onPrimaryNewClick"
            @select="handleCreateKind"
          />
        </div>
      </div>
    </header>

    <Tabs v-model="activeKindTab" :tabs="kindTabs" label="Knowledge Center entry kinds">
      <template #[activeKindTab]>
        <div style="display: flex; flex-direction: column; gap: 16px">
          <section class="kc-filter-bar" aria-label="Search and filter library entries">
            <div class="kc-filter-group kc-search-group">
              <label class="kc-filter-label" :for="`${filterId}-q`">
                Search title, tags, summary &amp; body text
              </label>
              <input
                :id="`${filterId}-q`"
                v-model="searchQuery"
                type="search"
                maxlength="200"
                class="cr-input"
                placeholder="Search entries, products, tags, or walkthrough text…"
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

            <div v-if="canSeeNonPublished" class="kc-filter-group">
              <label class="kc-filter-label" :for="`${filterId}-status`">Status</label>
              <select
                :id="`${filterId}-status`"
                v-model="statusFilter"
                class="cr-select"
                data-testid="kc-status-filter"
              >
                <option value="published">Published</option>
                <option value="draft">Draft</option>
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
                <option value="kind">Kind</option>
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

          <LoadingState v-else-if="loading && items.length === 0" />

          <EmptyState
            v-else-if="items.length === 0"
            title="No matching library entries"
            description="No entries match your current kind tab, search, filters, or visibility scope."
            data-testid="kc-empty-state"
          >
            <button
              v-if="creatableKinds.length > 0"
              type="button"
              class="cr-btn cr-btn-primary"
              style="margin-top: 8px"
              data-testid="kc-empty-new-btn"
              @click="onPrimaryNewClick"
            >
              <ShellIcon name="plus" :size="15" />
              New {{ creatableKinds[0]?.label }}
            </button>
          </EmptyState>

          <div v-else-if="viewMode === 'cards'" class="kc-card-grid" data-testid="kc-card-grid">
            <component
              :is="kindMetaFor(entry.kind).card"
              v-for="entry in items"
              :key="entry.id"
              :entry="entry"
            />
          </div>

          <DataTable
            v-else
            :columns="tableColumns"
            :items="items"
            :total="items.length"
            :searchable="false"
            :sort="sortField"
            clickable-rows
            caption="Knowledge Center entries"
            @update:sort="(s) => (sortField = s)"
            @row-click="onRowClick"
          >
            <template #cell-kind="{ row }">
              <span class="kc-kind-badge" :data-testid="`kc-table-kind-${row.id}`">
                <ShellIcon :name="kindMetaFor(row.kind).icon" :size="13" />
                {{ kindMetaFor(row.kind).badgeLabel }}
              </span>
            </template>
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
            <template #cell-status="{ row }">
              <StatusBadge
                :status="row.status"
                :tone="row.status === 'published' ? 'success' : row.status === 'draft' ? 'neutral' : 'warning'"
              />
            </template>
            <template #cell-version="{ row }">
              <span class="kc-mono">{{ row.version > 0 ? `v${row.version}` : 'Draft' }}</span>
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
        </div>
      </template>
    </Tabs>

    <component
      :is="activeModalKind.createModal"
      v-if="activeModalKind?.createModal"
      :open="true"
      :known-categories="knownCategories"
      :known-tags="knownTags"
      :known-products="knownProducts"
      @close="activeModalKind = null"
      @published="onPublished"
    />
  </div>
</template>
