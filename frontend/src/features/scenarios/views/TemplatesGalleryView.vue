<script setup lang="ts">
import { computed, onMounted, ref, useId } from 'vue'
import { useRouter } from 'vue-router'
import {
  ApiError,
  EmptyState,
  ErrorBanner,
  LoadingState,
  SchemaForm,
  type SchemaValidationIssue,
  ShellIcon,
  SlideDrawer,
  StatusBadge,
  extractSchemaDefaults,
  useAuth,
  useToasts,
} from '../../../shell'
import { scenariosApi } from '../api'
import CustomNodeCreatorDrawer from '../components/CustomNodeCreatorDrawer.vue'
import CustomNodeInspectorDrawer from '../components/CustomNodeInspectorDrawer.vue'
import ScenariosSubnav from '../components/ScenariosSubnav.vue'
import type {
  CustomNodeDetailView,
  CustomNodeEntryView,
  OsCustomizationMode,
  TemplateGalleryEntry,
  TemplatePreviewView,
} from '../types'
import {
  canCreateOrImportScenario,
  formatBoundaryHint,
  formatCategoryLabel,
  parseTagsInput,
  templateParamsToJsonSchema,
} from '../utils'

const auth = useAuth()
const router = useRouter()
const toasts = useToasts()

const uid = useId()
const searchId = `cr-tpl-search-${uid}`
const categoryId = `cr-tpl-cat-${uid}`
const nodeSearchId = `cr-node-search-${uid}`
const nodeCategoryId = `cr-node-cat-${uid}`
const nodeModeId = `cr-node-mode-${uid}`
const titleId = `cr-tpl-title-${uid}`
const summaryId = `cr-tpl-summary-${uid}`
const tagsId = `cr-tpl-tags-${uid}`

type GalleryTab = 'scenarios' | 'nodes'
const activeTab = ref<GalleryTab>('scenarios')

const templates = ref<TemplateGalleryEntry[]>([])
const loading = ref(false)
const pageError = ref<ApiError | { code: string; message: string } | null>(null)
const searchQuery = ref('')
const categoryFilter = ref('')

// Nodes & Custom Nodes gallery state
const customNodes = ref<CustomNodeEntryView[]>([])
const nodesLoading = ref(false)
const nodesError = ref<ApiError | { code: string; message: string } | null>(null)
const nodeSearchQuery = ref('')
const nodeCategoryFilter = ref('')
const nodeModeFilter = ref<OsCustomizationMode | ''>('')
const creatorOpen = ref(false)
const inspectedNode = ref<CustomNodeEntryView | null>(null)
const nodeInspectorOpen = ref(false)

// Selected template drawer state
const selectedTemplate = ref<TemplateGalleryEntry | null>(null)
const drawerOpen = ref(false)
const scenarioTitle = ref('')
const scenarioSummary = ref('')
const scenarioTags = ref('')
const variablesModel = ref<Record<string, unknown>>({})
const variablesValid = ref(true)
const validationIssues = ref<SchemaValidationIssue[]>([])
const previewResult = ref<TemplatePreviewView | null>(null)
const previewBusy = ref(false)
const createBusy = ref(false)
const drawerError = ref<ApiError | { code: string; message: string } | null>(null)

const canInstantiate = computed(() => canCreateOrImportScenario(auth))
const canCreateCustomNode = computed(() => auth.hasPermission('definition.manage'))

const nodeCategories = computed(() => {
  const unique = new Set(customNodes.value.map((n) => n.category))
  return Array.from(unique).sort()
})

const filteredCustomNodes = computed(() => {
  const q = nodeSearchQuery.value.trim().toLowerCase()
  return customNodes.value.filter((node) => {
    if (nodeCategoryFilter.value && node.category !== nodeCategoryFilter.value) return false
    if (nodeModeFilter.value && node.os_customization.mode !== nodeModeFilter.value) return false
    if (!q) return true
    const haystack = [
      node.definition_id,
      node.display_name,
      node.category,
      node.kind,
      node.description,
      node.os_customization.mode,
      node.os_customization.os_family,
    ]
      .join(' ')
      .toLowerCase()
    return haystack.includes(q)
  })
})

const categories = computed(() => {
  const unique = new Set(templates.value.map((t) => t.category))
  return Array.from(unique).sort()
})

const filteredTemplates = computed(() => {
  const q = searchQuery.value.trim().toLowerCase()
  return templates.value.filter((tpl) => {
    if (categoryFilter.value && tpl.category !== categoryFilter.value) return false
    if (!q) return true
    const haystack = [
      tpl.id,
      tpl.display_name,
      tpl.category,
      tpl.description,
      ...(tpl.definitions ?? []),
    ]
      .join(' ')
      .toLowerCase()
    return haystack.includes(q)
  })
})

const selectedVariableEntries = computed(() => {
  if (!selectedTemplate.value) return []
  return Object.entries(selectedTemplate.value.variables).sort(([a], [b]) => a.localeCompare(b))
})

const selectedSchema = computed(() => {
  if (!selectedTemplate.value) {
    return { type: 'object' as const, properties: {}, additionalProperties: false }
  }
  return templateParamsToJsonSchema(selectedTemplate.value.variables)
})

const hasVariables = computed(() => selectedVariableEntries.value.length > 0)

async function fetchTemplates() {
  loading.value = true
  pageError.value = null
  try {
    const res = await scenariosApi.listTemplates({ limit: 100 })
    templates.value = res.items
  } catch (err) {
    if (err instanceof ApiError) pageError.value = err
    else if (err instanceof Error) pageError.value = { code: 'templates_load_failed', message: err.message }
  } finally {
    loading.value = false
  }
}

async function fetchCustomNodes() {
  nodesLoading.value = true
  nodesError.value = null
  try {
    const res = await scenariosApi.listCustomNodes({ limit: 100 })
    customNodes.value = res.items
  } catch (err) {
    if (err instanceof ApiError) nodesError.value = err
    else if (err instanceof Error) nodesError.value = { code: 'nodes_load_failed', message: err.message }
  } finally {
    nodesLoading.value = false
  }
}

function openCreateCustomNode() {
  activeTab.value = 'nodes'
  creatorOpen.value = true
}

function openNodeInspector(node: CustomNodeEntryView) {
  inspectedNode.value = node
  nodeInspectorOpen.value = true
}

async function onCustomNodeCreated(created: CustomNodeDetailView) {
  creatorOpen.value = false
  activeTab.value = 'nodes'
  toasts.success(
    `Created custom node "${created.display_name}" (${created.os_customization.mode.replace('_', ' ')}).`,
  )
  await fetchCustomNodes()
  const match = customNodes.value.find((n) => n.id === created.id) ?? created
  openNodeInspector(match)
}

function formatCustomizationBadge(node: CustomNodeEntryView): string {
  const cust = node.os_customization
  if (cust.mode === 'pre_script') {
    return `Pre-Script · ${cust.interpreter ?? 'script'}`
  }
  if (cust.mode === 'ai_agent') {
    return `AI Agent · ${cust.planned_step_count} steps`
  }
  return 'Base Image'
}

function openTemplateDrawer(tpl: TemplateGalleryEntry) {
  selectedTemplate.value = tpl
  scenarioTitle.value = tpl.display_name
  scenarioSummary.value = tpl.description
  scenarioTags.value = tpl.category === 'starter' ? 'starter' : tpl.category
  const schema = templateParamsToJsonSchema(tpl.variables)
  variablesModel.value = extractSchemaDefaults(schema)
  variablesValid.value = true
  validationIssues.value = []
  previewResult.value = null
  drawerError.value = null
  drawerOpen.value = true
}

function closeDrawer() {
  drawerOpen.value = false
}

async function onPreviewTemplate() {
  if (!selectedTemplate.value) return
  if (!variablesValid.value) {
    drawerError.value = {
      code: 'variable_validation_failed',
      message: 'Fix invalid template variables before previewing.',
    }
    return
  }
  previewBusy.value = true
  drawerError.value = null
  try {
    previewResult.value = await scenariosApi.previewTemplate(
      selectedTemplate.value.id,
      variablesModel.value,
      scenarioTitle.value.trim() || undefined,
    )
  } catch (err) {
    if (err instanceof ApiError) drawerError.value = err
    else if (err instanceof Error) drawerError.value = { code: 'preview_failed', message: err.message }
  } finally {
    previewBusy.value = false
  }
}

async function onInstantiateScenario() {
  if (!selectedTemplate.value) return
  if (!variablesValid.value) {
    drawerError.value = {
      code: 'variable_validation_failed',
      message: 'All template variables must satisfy their declared bounds and types.',
    }
    return
  }
  createBusy.value = true
  drawerError.value = null
  try {
    const created = await scenariosApi.instantiateTemplate(selectedTemplate.value.id, {
      variables: variablesModel.value,
      title: scenarioTitle.value.trim() || selectedTemplate.value.display_name,
      summary: scenarioSummary.value.trim(),
      tags: parseTagsInput(scenarioTags.value),
    })
    drawerOpen.value = false
    toasts.success(
      `Created draft scenario "${created.title}" from template ${created.template_id} (v${created.template_version}).`,
    )
    await router.push(`/scenarios/${created.id}`)
  } catch (err) {
    if (err instanceof ApiError) drawerError.value = err
    else if (err instanceof Error) drawerError.value = { code: 'instantiate_failed', message: err.message }
  } finally {
    createBusy.value = false
  }
}

onMounted(() => {
  void fetchTemplates()
  void fetchCustomNodes()
})
</script>

<template>
  <div data-testid="templates-gallery-view">
    <ScenariosSubnav />

    <div class="cr-page-header">
      <div>
        <h1>Templates Gallery</h1>
        <p>
          Browse starter scenario templates and reusable node templates, or create custom nodes with
          post-creation in-OS customization (Pre-Script or AI Agent).
        </p>
      </div>
      <div style="display: flex; align-items: center; gap: 10px">
        <button
          v-if="canCreateCustomNode"
          type="button"
          class="cr-btn cr-btn-primary"
          data-testid="open-create-custom-node-btn"
          @click="openCreateCustomNode"
        >
          + Create Custom Node
        </button>
      </div>
    </div>

    <!-- Gallery Tab Switcher: Scenario Templates | Node Templates & Custom Nodes -->
    <div class="cr-gallery-tabs" role="tablist" aria-label="Templates gallery sections">
      <button
        type="button"
        role="tab"
        class="cr-gallery-tab"
        :class="{ 'is-active': activeTab === 'scenarios' }"
        :aria-selected="activeTab === 'scenarios'"
        data-testid="templates-tab-scenarios"
        @click="activeTab = 'scenarios'"
      >
        Scenario Templates
        <span class="cr-tab-count">{{ templates.length }}</span>
      </button>
      <button
        type="button"
        role="tab"
        class="cr-gallery-tab"
        :class="{ 'is-active': activeTab === 'nodes' }"
        :aria-selected="activeTab === 'nodes'"
        data-testid="templates-tab-nodes"
        @click="activeTab = 'nodes'"
      >
        Node Templates &amp; Custom Nodes
        <span class="cr-tab-count">{{ customNodes.length }}</span>
      </button>
    </div>

    <template v-if="activeTab === 'scenarios'">
    <!-- Search & Category Filter Bar -->
    <div class="cr-card" style="margin-bottom: 18px; padding: 14px 16px">
      <div style="display: flex; flex-wrap: wrap; align-items: center; gap: 12px">
        <div style="flex: 1; min-width: 240px">
          <label :for="searchId" class="cr-sr-only">Search templates</label>
          <input
            :id="searchId"
            v-model="searchQuery"
            type="search"
            class="cr-input"
            placeholder="Search templates by name, category, description, or node definition…"
            aria-label="Search templates"
            data-testid="templates-search-input"
          />
        </div>
        <div style="min-width: 200px">
          <label :for="categoryId" class="cr-sr-only">Filter by category</label>
          <select
            :id="categoryId"
            v-model="categoryFilter"
            class="cr-select"
            aria-label="Filter by category"
            data-testid="templates-category-select"
          >
            <option value="">All template categories</option>
            <option v-for="cat in categories" :key="cat" :value="cat">
              {{ formatCategoryLabel(cat) }}
            </option>
          </select>
        </div>
      </div>
    </div>

    <ErrorBanner
      v-if="pageError"
      :error="pageError"
      retryable
      style="margin-bottom: 16px"
      @retry="fetchTemplates"
    />

    <LoadingState v-if="loading && templates.length === 0" label="Loading templates gallery…" />

    <EmptyState
      v-else-if="filteredTemplates.length === 0"
      title="No templates match your search"
      description="Clear the search filter or select another template category."
      icon="definitions"
    />

    <div v-else class="cr-templates-grid" data-testid="templates-grid">
      <article
        v-for="tpl in filteredTemplates"
        :key="tpl.id"
        class="cr-card cr-template-card"
        :data-testid="`template-card-${tpl.id}`"
      >
        <div style="display: flex; align-items: flex-start; justify-content: space-between; gap: 10px">
          <div style="display: flex; align-items: center; gap: 10px">
            <div class="cr-module-icon" aria-hidden="true">
              <ShellIcon :name="tpl.category === 'starter' ? 'definitions' : 'scenarios'" :size="19" />
            </div>
            <div>
              <h2 class="cr-template-title">{{ tpl.display_name }}</h2>
              <span style="font-family: var(--cr-mono); font-size: 11.5px; color: var(--cr-ink-muted)">
                {{ tpl.id }} · v{{ tpl.version }}
              </span>
            </div>
          </div>
          <StatusBadge :status="tpl.safety_class" :dot="false" />
        </div>

        <p class="cr-template-desc">{{ tpl.description }}</p>

        <div style="display: flex; flex-wrap: wrap; gap: 6px; margin-top: auto">
          <StatusBadge
            :status="tpl.category === 'starter' ? 'approved' : 'info'"
            :label="formatCategoryLabel(tpl.category)"
            :dot="false"
          />
          <StatusBadge
            v-if="tpl.control_class"
            status="info"
            :label="tpl.control_class.toUpperCase()"
            :dot="false"
          />
          <span class="cr-var-pill">
            {{ Object.keys(tpl.variables).length }} variable{{ Object.keys(tpl.variables).length === 1 ? '' : 's' }}
          </span>
        </div>

        <div
          v-if="tpl.definitions.length > 0"
          style="font-size: 12px; color: var(--cr-ink-secondary)"
          :data-testid="`template-defs-${tpl.id}`"
        >
          <strong>Definitions:</strong>
          <span style="font-family: var(--cr-mono); margin-left: 4px">
            {{ tpl.definitions.join(', ') }}
          </span>
        </div>

        <div style="display: flex; justify-content: flex-end; padding-top: 8px; border-top: 1px solid var(--cr-border)">
          <button
            type="button"
            class="cr-btn cr-btn-primary cr-btn-sm"
            :data-testid="`template-open-${tpl.id}`"
            @click="openTemplateDrawer(tpl)"
          >
            Inspect &amp; Instantiate
          </button>
        </div>
      </article>
    </div>
    </template>

    <!-- Nodes & Custom Nodes Gallery Tab -->
    <template v-else>
      <div class="cr-card" style="margin-bottom: 18px; padding: 14px 16px">
        <div style="display: flex; flex-wrap: wrap; align-items: center; gap: 12px">
          <div style="flex: 1; min-width: 220px">
            <label :for="nodeSearchId" class="cr-sr-only">Search node templates</label>
            <input
              :id="nodeSearchId"
              v-model="nodeSearchQuery"
              type="search"
              class="cr-input"
              placeholder="Search nodes by name, ID, category, OS, or customization mode…"
              aria-label="Search node templates"
              data-testid="nodes-search-input"
            />
          </div>
          <div style="min-width: 170px">
            <label :for="nodeCategoryId" class="cr-sr-only">Filter nodes by category</label>
            <select
              :id="nodeCategoryId"
              v-model="nodeCategoryFilter"
              class="cr-select"
              aria-label="Filter nodes by category"
              data-testid="nodes-category-select"
            >
              <option value="">All node categories</option>
              <option v-for="cat in nodeCategories" :key="cat" :value="cat">
                {{ formatCategoryLabel(cat) }}
              </option>
            </select>
          </div>
          <div style="min-width: 210px">
            <label :for="nodeModeId" class="cr-sr-only">Filter by OS customization mode</label>
            <select
              :id="nodeModeId"
              v-model="nodeModeFilter"
              class="cr-select"
              aria-label="Filter by OS customization mode"
              data-testid="nodes-mode-select"
            >
              <option value="">All OS customization modes</option>
              <option value="pre_script">Option 1: Pre-Script</option>
              <option value="ai_agent">Option 2: AI Agent</option>
              <option value="none">Base Image Only</option>
            </select>
          </div>
        </div>
      </div>

      <ErrorBanner
        v-if="nodesError"
        :error="nodesError"
        retryable
        style="margin-bottom: 16px"
        @retry="fetchCustomNodes"
      />

      <LoadingState v-if="nodesLoading && customNodes.length === 0" label="Loading node templates…" />

      <EmptyState
        v-else-if="filteredCustomNodes.length === 0"
        title="No node templates match your filter"
        description="Clear your filters or create a new custom node with Pre-Script or AI Agent OS customization."
        icon="definitions"
      />

      <div v-else class="cr-templates-grid" data-testid="custom-nodes-grid">
        <article
          v-for="node in filteredCustomNodes"
          :key="node.id"
          class="cr-card cr-template-card"
          :data-testid="`custom-node-card-${node.definition_id}`"
        >
          <div style="display: flex; align-items: flex-start; justify-content: space-between; gap: 10px">
            <div style="display: flex; align-items: center; gap: 10px">
              <div class="cr-module-icon" aria-hidden="true">
                <ShellIcon name="definitions" :size="19" />
              </div>
              <div>
                <h2 class="cr-template-title">{{ node.display_name }}</h2>
                <span style="font-family: var(--cr-mono); font-size: 11.5px; color: var(--cr-ink-muted)">
                  {{ node.definition_id }} · v{{ node.version }}
                </span>
              </div>
            </div>
            <StatusBadge :status="node.status" />
          </div>

          <p class="cr-template-desc">{{ node.description || 'Reusable node template.' }}</p>

          <div style="display: flex; flex-wrap: wrap; gap: 6px; margin-top: auto">
            <StatusBadge
              :status="
                node.os_customization.mode === 'ai_agent'
                  ? 'info'
                  : node.os_customization.mode === 'pre_script'
                    ? 'approved'
                    : 'pending'
              "
              :label="formatCustomizationBadge(node)"
              :dot="false"
            />
            <StatusBadge
              status="info"
              :label="node.os_customization.os_family.toUpperCase()"
              :dot="false"
            />
            <span class="cr-var-pill">{{ formatCategoryLabel(node.category) }}</span>
            <span class="cr-var-pill">{{ node.scope }}</span>
          </div>

          <div style="font-size: 12px; color: var(--cr-ink-secondary)">
            <span>
              <strong>Resources:</strong>
              {{ node.default_resources.vcpu ?? '—' }} vCPU ·
              {{ node.default_resources.memory_mb ?? '—' }} MB ·
              {{ node.default_resources.storage_gb ?? '—' }} GB
            </span>
          </div>

          <div
            style="display: flex; justify-content: flex-end; padding-top: 8px; border-top: 1px solid var(--cr-border)"
          >
            <button
              type="button"
              class="cr-btn cr-btn-primary cr-btn-sm"
              :data-testid="`custom-node-inspect-${node.definition_id}`"
              @click="openNodeInspector(node)"
            >
              Inspect &amp; Simulate
            </button>
          </div>
        </article>
      </div>
    </template>

    <CustomNodeCreatorDrawer
      :open="creatorOpen"
      @close="creatorOpen = false"
      @created="onCustomNodeCreated"
    />

    <CustomNodeInspectorDrawer
      :open="nodeInspectorOpen"
      :node="inspectedNode"
      @close="nodeInspectorOpen = false"
      @updated="fetchCustomNodes"
    />

    <!-- Template Inspector & SchemaForm Instantiation Drawer -->
    <SlideDrawer
      :open="drawerOpen"
      :title="selectedTemplate ? selectedTemplate.display_name : 'Template Details'"
      :subtitle="selectedTemplate ? `${selectedTemplate.id} · v${selectedTemplate.version}` : ''"
      test-id="template-instantiate-drawer"
      @close="closeDrawer"
    >
      <div v-if="selectedTemplate" style="display: flex; flex-direction: column; gap: 16px">
        <div style="display: flex; flex-wrap: wrap; gap: 8px">
          <StatusBadge :status="selectedTemplate.safety_class" />
          <StatusBadge
            :status="selectedTemplate.category === 'starter' ? 'approved' : 'info'"
            :label="formatCategoryLabel(selectedTemplate.category)"
            :dot="false"
          />
          <StatusBadge
            v-if="selectedTemplate.control_class"
            status="info"
            :label="selectedTemplate.control_class.toUpperCase()"
            :dot="false"
          />
        </div>

        <p style="margin: 0; font-size: 13.5px; color: var(--cr-ink-secondary); line-height: 1.5">
          {{ selectedTemplate.description }}
        </p>

        <div v-if="selectedTemplate.definitions.length > 0" class="cr-card" style="padding: 12px 14px">
          <div style="font-size: 12.5px; font-weight: 650; margin-bottom: 6px">
            Pinned Starter Node Definitions
          </div>
          <div style="display: flex; flex-wrap: wrap; gap: 6px">
            <code
              v-for="defId in selectedTemplate.definitions"
              :key="defId"
              class="cr-error-code"
            >
              {{ defId }}
            </code>
          </div>
        </div>

        <!-- Declared Variable Schema Inspection Table -->
        <div class="cr-card" style="padding: 12px 14px" data-testid="template-schema-table">
          <div style="font-size: 13px; font-weight: 650; margin-bottom: 8px">
            Variable Schema &amp; Boundary Constraints
          </div>
          <p v-if="!hasVariables" class="cr-field-desc">
            This template declares no configurable variables and instantiates deterministically with fixed topology parameters.
          </p>
          <div v-else style="display: flex; flex-direction: column; gap: 8px">
            <div
              v-for="[varName, spec] in selectedVariableEntries"
              :key="varName"
              class="cr-schema-row"
              :data-testid="`template-var-spec-${varName}`"
            >
              <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px">
                <code style="font-weight: 650; font-size: 12.5px">{{ varName }}</code>
                <span class="cr-format-tag">{{ spec.type }}</span>
              </div>
              <div style="font-size: 12px; color: var(--cr-ink-secondary)">
                {{ formatBoundaryHint(spec) }}
              </div>
              <div v-if="spec.description" style="font-size: 12px; color: var(--cr-ink-muted)">
                {{ spec.description }}
              </div>
            </div>
          </div>
        </div>

        <ErrorBanner
          v-if="drawerError"
          :error="drawerError"
          dismissible
          @dismiss="drawerError = null"
        />

        <!-- Variable Inputs via Shared SchemaForm -->
        <fieldset v-if="hasVariables" class="cr-fieldset" data-testid="template-variables-form">
          <legend>Configure Template Variables</legend>
          <SchemaForm
            v-model="variablesModel"
            :schema="selectedSchema"
            :disabled="!canInstantiate || createBusy"
            @update:valid="(v) => (variablesValid = v)"
            @validation="(issues) => (validationIssues = issues)"
          />
        </fieldset>

        <!-- Draft Scenario Metadata -->
        <div v-if="canInstantiate" class="cr-card" style="padding: 14px">
          <div style="font-size: 13px; font-weight: 650; margin-bottom: 10px">
            New Draft Scenario Metadata
          </div>
          <div class="cr-field">
            <label class="cr-field-label" :for="titleId">
              Scenario title <span class="cr-required-star" aria-hidden="true">*</span>
            </label>
            <input
              :id="titleId"
              v-model="scenarioTitle"
              type="text"
              class="cr-input"
              maxlength="200"
              data-testid="template-scenario-title"
            />
          </div>
          <div class="cr-field">
            <label class="cr-field-label" :for="summaryId">Summary</label>
            <textarea
              :id="summaryId"
              v-model="scenarioSummary"
              class="cr-textarea"
              rows="2"
              maxlength="2000"
              data-testid="template-scenario-summary"
            />
          </div>
          <div class="cr-field" style="margin-bottom: 0">
            <label class="cr-field-label" :for="tagsId">Tags (comma-separated)</label>
            <input
              :id="tagsId"
              v-model="scenarioTags"
              type="text"
              class="cr-input"
              data-testid="template-scenario-tags"
            />
          </div>
        </div>

        <!-- Preview Banner -->
        <div
          v-if="previewResult"
          class="cr-banner"
          :class="previewResult.validation.ok ? 'cr-banner-info' : 'cr-banner-danger'"
          data-testid="template-preview-banner"
        >
          <div style="display: flex; flex-direction: column; gap: 4px">
            <strong>
              Preview: {{ previewResult.node_count }} nodes · {{ previewResult.link_count }} links
            </strong>
            <span style="font-size: 12px">
              Validation: {{ previewResult.validation.error_count }} errors,
              {{ previewResult.validation.warning_count }} warnings · Hash
              <code>{{ previewResult.topology_hash.slice(0, 24) }}…</code>
            </span>
          </div>
        </div>

        <div v-if="!canInstantiate" class="cr-banner cr-banner-warning">
          You hold read-only catalog access. Creating a scenario requires <code>topology.edit</code>.
        </div>
      </div>

      <template #footer>
        <button type="button" class="cr-btn" @click="closeDrawer">Close</button>
        <button
          v-if="canInstantiate"
          type="button"
          class="cr-btn"
          :disabled="previewBusy || createBusy || !variablesValid"
          data-testid="template-preview-btn"
          @click="onPreviewTemplate"
        >
          {{ previewBusy ? 'Validating…' : 'Preview Topology' }}
        </button>
        <button
          v-if="canInstantiate"
          type="button"
          class="cr-btn cr-btn-primary"
          :disabled="createBusy || !variablesValid"
          data-testid="template-create-scenario-btn"
          @click="onInstantiateScenario"
        >
          {{ createBusy ? 'Creating Draft…' : 'Create Draft Scenario' }}
        </button>
      </template>
    </SlideDrawer>
  </div>
</template>

<style scoped>
.cr-sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  overflow: hidden;
  clip: rect(0 0 0 0);
  white-space: nowrap;
}
.cr-templates-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(320px, 1fr));
  gap: 16px;
}
.cr-template-card {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.cr-template-title {
  margin: 0;
  font-size: 15.5px;
  font-weight: 700;
  color: var(--cr-ink);
}
.cr-template-desc {
  margin: 0;
  font-size: 13px;
  line-height: 1.5;
  color: var(--cr-ink-secondary);
}
.cr-var-pill {
  font-size: 11.5px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 999px;
  background: var(--cr-surface-subtle);
  border: 1px solid var(--cr-border);
  color: var(--cr-ink-secondary);
}
.cr-schema-row {
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--cr-surface-subtle);
  border: 1px solid var(--cr-border);
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.cr-gallery-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 16px;
}
.cr-gallery-tab {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 8px 14px;
  border-radius: 999px;
  border: 1px solid var(--cr-border);
  background: var(--cr-surface);
  color: var(--cr-ink-secondary);
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
}
.cr-gallery-tab.is-active {
  border-color: var(--cr-accent);
  background: var(--cr-accent-soft);
  color: var(--cr-ink);
}
.cr-tab-count {
  font-size: 11px;
  font-family: var(--cr-mono);
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--cr-surface-subtle);
  border: 1px solid var(--cr-border);
}
</style>
