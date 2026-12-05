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
import ScenariosSubnav from '../components/ScenariosSubnav.vue'
import type { TemplateGalleryEntry, TemplatePreviewView } from '../types'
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
const titleId = `cr-tpl-title-${uid}`
const summaryId = `cr-tpl-summary-${uid}`
const tagsId = `cr-tpl-tags-${uid}`

const templates = ref<TemplateGalleryEntry[]>([])
const loading = ref(false)
const pageError = ref<ApiError | { code: string; message: string } | null>(null)
const searchQuery = ref('')
const categoryFilter = ref('')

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
})
</script>

<template>
  <div data-testid="templates-gallery-view">
    <ScenariosSubnav />

    <div class="cr-page-header">
      <div>
        <h1>Templates Gallery</h1>
        <p>
          Browse starter scenarios built on approved node definitions and evaluation topology templates with bounded variable schemas.
        </p>
      </div>
    </div>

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
</style>
