<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute } from 'vue-router'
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
import {
  fetchParsedInventorySites,
  fetchSettingsCatalog,
  fetchSettingsStatus,
  resetSettingItem,
  updateSettingItem,
} from '../api'
import SettingRow from '../components/SettingRow.vue'
import SettingsBreadcrumb from '../components/SettingsBreadcrumb.vue'
import SettingsRestartBanner from '../components/SettingsRestartBanner.vue'
import type {
  ParsedInventorySiteSummary,
  SettingItemView,
  SettingsStatusView,
} from '../types'
import {
  type SettingDiffItem,
  applyBadgeMeta,
  createDraftValue,
  formatSettingValue,
  initialSettingValue,
  validateSettingDraft,
  valuesEqual,
} from '../validation'

const route = useRoute()
const auth = useAuth()
const { confirm } = useConfirm()
const toasts = useToasts()

const pageId = computed(() => String(route.params.pageId ?? ''))
const canManage = computed(() => auth.hasPermission('settings.manage'))

const loading = ref(true)
const saving = ref(false)
const loadError = ref<ApiError | Error | null>(null)
const submitError = ref<ApiError | { code: string; message: string } | null>(null)
const liveAppliedMessage = ref('')

const items = ref<SettingItemView[]>([])
const status = ref<SettingsStatusView | null>(null)
const parsedSites = ref<ParsedInventorySiteSummary[] | null>(null)

const drafts = reactive<Record<string, unknown>>({})
const fieldErrors = reactive<Record<string, { code: string; message: string } | undefined>>({})
const confirmModalOpen = ref(false)
const pendingDiffs = ref<SettingDiffItem[]>([])

const pageTitle = computed(() => items.value[0]?.page ?? pageId.value)
const pageSection = computed(() => items.value[0]?.section ?? '')

const hasEditableItems = computed(() =>
  items.value.some((i) => i.editable && i.apply !== 'deployment'),
)

function initializeDrafts(loadedItems: readonly SettingItemView[]) {
  for (const k of Object.keys(drafts)) {
    delete drafts[k]
  }
  for (const k of Object.keys(fieldErrors)) {
    delete fieldErrors[k]
  }
  for (const item of loadedItems) {
    drafts[item.key] = createDraftValue(item)
  }
}

const dirtyItems = computed<SettingItemView[]>(() => {
  if (!canManage.value) return []
  const result: SettingItemView[] = []
  for (const item of items.value) {
    if (!item.can_edit || !item.editable || item.apply === 'deployment') continue
    const draft = drafts[item.key]
    const baseline = createDraftValue(item)
    if (!valuesEqual(draft, baseline)) {
      result.push(item)
    }
  }
  return result
})

const isDirty = computed(() => dirtyItems.value.length > 0)

const hasValidationErrors = computed(() =>
  dirtyItems.value.some((item) => Boolean(fieldErrors[item.key])),
)

function onUpdateDraft(item: SettingItemView, nextDraft: unknown) {
  drafts[item.key] = nextDraft
  liveAppliedMessage.value = ''
  submitError.value = null
  const baseline = createDraftValue(item)
  if (valuesEqual(nextDraft, baseline)) {
    delete fieldErrors[item.key]
    return
  }
  const check = validateSettingDraft(item, nextDraft)
  if (!check.valid) {
    fieldErrors[item.key] = {
      code: check.code ?? 'invalid_setting_value',
      message: check.message ?? 'Invalid value.',
    }
  } else {
    delete fieldErrors[item.key]
  }
}

function discardChanges() {
  submitError.value = null
  liveAppliedMessage.value = ''
  initializeDrafts(items.value)
}

async function loadPage(targetPageId: string) {
  loading.value = true
  loadError.value = null
  submitError.value = null
  try {
    const promises: [
      ReturnType<typeof fetchSettingsCatalog>,
      ReturnType<typeof fetchSettingsStatus>,
      Promise<ParsedInventorySiteSummary[] | null>,
    ] = [
      fetchSettingsCatalog({ page_id: targetPageId }),
      fetchSettingsStatus(),
      targetPageId === 'inventory-sites' ? fetchParsedInventorySites() : Promise.resolve(null),
    ]
    const [cat, st, sites] = await Promise.all(promises)
    items.value = cat.items
    status.value = st
    parsedSites.value = sites
    initializeDrafts(cat.items)
    if (cat.items[0]?.page && typeof document !== 'undefined') {
      document.title = `${cat.items[0].page} — Settings`
    }
  } catch (err) {
    loadError.value = err instanceof Error ? err : new Error('Failed to load settings page.')
  } finally {
    loading.value = false
  }
}

function openSaveConfirmation() {
  if (!canManage.value || dirtyItems.value.length === 0) return
  submitError.value = null
  const diffs: SettingDiffItem[] = []
  let failed = false

  for (const item of dirtyItems.value) {
    const check = validateSettingDraft(item, drafts[item.key])
    if (!check.valid) {
      fieldErrors[item.key] = {
        code: check.code ?? 'invalid_setting_value',
        message: check.message ?? 'Invalid value.',
      }
      failed = true
      continue
    }
    delete fieldErrors[item.key]
    const beforeVal = initialSettingValue(item)
    if (valuesEqual(beforeVal, check.normalized)) {
      continue
    }
    diffs.push({
      key: item.key,
      label: item.label,
      apply: item.apply,
      beforeText: formatSettingValue(item, beforeVal),
      afterText: formatSettingValue(item, check.normalized),
      value: check.normalized,
      revision: item.revision,
    })
  }

  if (failed || diffs.length === 0) return
  pendingDiffs.value = diffs
  confirmModalOpen.value = true
}

async function confirmAndSave() {
  if (saving.value || pendingDiffs.value.length === 0) return
  saving.value = true
  submitError.value = null
  liveAppliedMessage.value = ''

  const savedLiveLabels: string[] = []
  const savedRestartLabels: string[] = []
  let activeKey = ''

  try {
    for (const diff of pendingDiffs.value) {
      activeKey = diff.key
      const updated = await updateSettingItem(diff.key, diff.value, diff.revision)
      if (!updated.pending_restart && updated.apply === 'live') {
        savedLiveLabels.push(updated.label)
      } else if (updated.pending_restart) {
        savedRestartLabels.push(updated.label)
      } else {
        savedLiveLabels.push(updated.label)
      }
    }

    confirmModalOpen.value = false
    pendingDiffs.value = []
    await loadPage(pageId.value)

    if (savedLiveLabels.length > 0 && savedRestartLabels.length === 0) {
      liveAppliedMessage.value = `Applied live: ${savedLiveLabels.join(', ')}.`
      toasts.success(liveAppliedMessage.value)
    } else if (savedLiveLabels.length > 0 && savedRestartLabels.length > 0) {
      liveAppliedMessage.value = `Applied live: ${savedLiveLabels.join(', ')}. Waiting for restart: ${savedRestartLabels.join(', ')}.`
      toasts.info(liveAppliedMessage.value)
    } else if (savedRestartLabels.length > 0) {
      toasts.warning(`Saved ${savedRestartLabels.join(', ')} (takes effect on next restart).`)
    }
  } catch (err) {
    confirmModalOpen.value = false
    if (err instanceof ApiError) {
      submitError.value = err
      if (activeKey) {
        fieldErrors[activeKey] = {
          code: err.code,
          message: err.message,
        }
      }
    } else if (err instanceof Error) {
      submitError.value = { code: 'settings_update_failed', message: err.message }
    }
  } finally {
    saving.value = false
  }
}

async function onResetItem(item: SettingItemView) {
  if (!canManage.value || !item.can_edit) return
  const decision = await confirm({
    title: `Reset "${item.label}"?`,
    message:
      `Remove the stored Settings override for ${item.key} and restore its environment or default value.` +
      (item.apply === 'restart'
        ? ' Changes to restart-class settings take effect at the next server start.'
        : ''),
    confirmLabel: 'Reset setting',
    cancelLabel: 'Cancel',
    tone: 'danger',
  })
  if (!decision.confirmed) return

  submitError.value = null
  liveAppliedMessage.value = ''
  try {
    const updated = await resetSettingItem(item.key, item.revision)
    await loadPage(pageId.value)
    if (!updated.pending_restart && updated.apply === 'live') {
      liveAppliedMessage.value = `Reset ${item.label} to ${updated.source} value (applied live).`
      toasts.success(liveAppliedMessage.value)
    } else {
      toasts.info(`Reset ${item.label} to ${updated.source} value.`)
    }
  } catch (err) {
    if (err instanceof ApiError) {
      submitError.value = err
      fieldErrors[item.key] = { code: err.code, message: err.message }
    } else if (err instanceof Error) {
      submitError.value = { code: 'settings_reset_failed', message: err.message }
    }
  }
}

async function confirmLeaveWithUnsaved(): Promise<boolean> {
  if (!isDirty.value) return true
  const decision = await confirm({
    title: 'Discard unsaved changes?',
    message: 'You have unsaved setting changes on this page. Leave without saving?',
    confirmLabel: 'Leave without saving',
    cancelLabel: 'Stay on page',
    tone: 'danger',
  })
  return decision.confirmed
}

onBeforeRouteLeave(async () => {
  return confirmLeaveWithUnsaved()
})

onBeforeRouteUpdate(async (to, from) => {
  if (to.params.pageId !== from.params.pageId) {
    const ok = await confirmLeaveWithUnsaved()
    if (!ok) return false
  }
  return true
})

function onWindowBeforeUnload(e: BeforeUnloadEvent) {
  if (!isDirty.value) return
  e.preventDefault()
  e.returnValue = ''
}

watch(
  pageId,
  (nextId, prevId) => {
    if (nextId && nextId !== prevId) {
      liveAppliedMessage.value = ''
      void loadPage(nextId)
    }
  },
)

onMounted(() => {
  if (typeof window !== 'undefined') {
    window.addEventListener('beforeunload', onWindowBeforeUnload)
  }
  void loadPage(pageId.value)
})

onBeforeUnmount(() => {
  if (typeof window !== 'undefined') {
    window.removeEventListener('beforeunload', onWindowBeforeUnload)
  }
})
</script>

<template>
  <div class="cr-settings-page" :data-testid="`settings-page-${pageId}`">
    <SettingsBreadcrumb :section="pageSection" :current="pageTitle" />

    <div class="cr-page-header">
      <div>
        <h1>{{ pageTitle }}</h1>
        <p v-if="pageSection">{{ pageSection }}</p>
      </div>
    </div>

    <SettingsRestartBanner :pending-restarts="status?.pending_restarts ?? []" />

    <!-- Read-only viewer notice (settings.view without settings.manage) -->
    <div
      v-if="!loading && items.length > 0 && !canManage"
      class="cr-banner cr-banner-info"
      style="margin-bottom: 16px"
      data-testid="settings-readonly-viewer-banner"
    >
      <ShellIcon name="info" :size="18" />
      <span>
        Read-only access: your account holds <code>settings.view</code> without
        <code>settings.manage</code>. Every control on this page is read-only.
      </span>
    </div>

    <!-- Live application feedback banner -->
    <div
      v-if="liveAppliedMessage"
      class="cr-banner cr-settings-live-banner"
      role="status"
      data-testid="settings-live-banner"
    >
      <ShellIcon name="check" :size="18" />
      <span>{{ liveAppliedMessage }}</span>
    </div>

    <!-- Server / API error banner -->
    <ErrorBanner
      v-if="submitError"
      :error="submitError"
      style="margin-bottom: 16px"
      dismissible
      @dismiss="submitError = null"
    />

    <ErrorBanner v-if="loadError" :error="loadError" retryable @retry="loadPage(pageId)" />

    <LoadingState v-else-if="loading" label="Loading configuration items..." />

    <EmptyState
      v-else-if="items.length === 0"
      title="Settings page not found"
      description="No configuration items exist for this Settings page."
      icon="settings"
      data-testid="settings-page-not-found"
    >
      <router-link to="/settings" class="cr-btn cr-btn-primary">
        Back to Settings &amp; Administration
      </router-link>
    </EmptyState>

    <template v-else>
      <form
        class="cr-card cr-settings-form-card"
        novalidate
        data-testid="settings-catalog-form"
        @submit.prevent="openSaveConfirmation"
      >
        <SettingRow
          v-for="item in items"
          :key="item.key"
          :item="item"
          :draft="drafts[item.key]"
          :can-manage="canManage"
          :error-message="fieldErrors[item.key]?.message"
          :error-code="fieldErrors[item.key]?.code"
          :bootstrap-status="status?.bootstrap ?? null"
          :secret-references="status?.secret_references ?? []"
          :encrypted-secret-store-available="status?.encrypted_secret_store_available ?? false"
          @update:draft="onUpdateDraft(item, $event)"
          @reset="onResetItem"
        />

        <div
          v-if="hasEditableItems && canManage"
          class="cr-settings-form-actions"
          data-testid="settings-form-actions"
        >
          <button
            type="button"
            class="cr-btn"
            :disabled="!isDirty || saving"
            data-testid="settings-discard"
            @click="discardChanges"
          >
            Discard
          </button>
          <button
            type="submit"
            class="cr-btn cr-btn-primary"
            :disabled="!isDirty || hasValidationErrors || saving"
            data-testid="settings-save"
          >
            Save...
          </button>
        </div>
      </form>

      <!-- Read-only parsed inventory sites summary on Inventory sites page (Amendment A4.2) -->
      <section
        v-if="pageId === 'inventory-sites'"
        class="cr-card cr-settings-extra-card"
        aria-labelledby="cr-parsed-sites-heading"
        data-testid="inventory-parsed-sites"
      >
        <h2 id="cr-parsed-sites-heading" class="cr-settings-subhead">
          Parsed inventory sites (read-only)
        </h2>
        <p class="cr-field-desc" style="margin-bottom: 12px">
          Provisioning sites currently loaded from the active inventory configuration.
        </p>

        <p v-if="parsedSites === null" class="cr-field-desc">
          Site capacity breakdown requires <code>dashboard.view</code>.
        </p>
        <p v-else-if="parsedSites.length === 0" class="cr-field-desc">
          No provisioning sites are currently registered in the active inventory.
        </p>
        <div v-else class="cr-table-scroll">
          <table class="cr-table">
            <caption>Parsed inventory provisioning sites</caption>
            <thead>
              <tr>
                <th scope="col">Site</th>
                <th scope="col">Provider</th>
                <th scope="col">vCPU capacity</th>
                <th scope="col">Memory capacity (MB)</th>
                <th scope="col">Storage capacity (GB)</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="s in parsedSites" :key="s.site" :data-testid="`parsed-site-${s.site}`">
                <td><code>{{ s.site }}</code></td>
                <td>
                  <StatusBadge
                    :status="s.provider"
                    :tone="s.provider === 'mock' ? 'neutral' : 'info'"
                    :label="s.provider"
                    :dot="false"
                  />
                </td>
                <td>{{ s.capacity_vcpu }}</td>
                <td>{{ s.capacity_memory_mb.toLocaleString('en-US') }}</td>
                <td>{{ s.capacity_storage_gb.toLocaleString('en-US') }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
    </template>

    <!-- Before-and-after confirmation modal -->
    <ModalDialog
      :open="confirmModalOpen"
      title="Confirm configuration changes"
      wide
      :close-on-backdrop="!saving"
      test-id="settings-confirm-modal"
      @close="!saving && (confirmModalOpen = false)"
    >
      <p style="margin: 0 0 12px; font-size: 13.5px; color: var(--cr-ink-secondary)">
        Review the before and after values below before saving. Every accepted change is recorded in
        the audit trail.
      </p>

      <div class="cr-table-scroll">
        <table class="cr-table" data-testid="settings-confirm-diff-table">
          <caption>Before and after setting changes</caption>
          <thead>
            <tr>
              <th scope="col">Setting</th>
              <th scope="col">Before</th>
              <th scope="col">After</th>
              <th scope="col">Takes effect</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="diff in pendingDiffs"
              :key="diff.key"
              :data-testid="`confirm-diff-row-${diff.key}`"
            >
              <td>
                <div style="font-weight: 600">{{ diff.label }}</div>
                <code style="font-family: var(--cr-mono); font-size: 11.5px">{{ diff.key }}</code>
              </td>
              <td :data-testid="`confirm-before-${diff.key}`">
                <code class="cr-confirm-val">{{ diff.beforeText }}</code>
              </td>
              <td :data-testid="`confirm-after-${diff.key}`">
                <code class="cr-confirm-val">{{ diff.afterText }}</code>
              </td>
              <td>
                <StatusBadge
                  :status="applyBadgeMeta(diff.apply).status"
                  :tone="applyBadgeMeta(diff.apply).tone"
                  :label="applyBadgeMeta(diff.apply).label"
                  :dot="true"
                />
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <template #footer>
        <button
          type="button"
          class="cr-btn"
          :disabled="saving"
          data-testid="settings-confirm-cancel"
          @click="confirmModalOpen = false"
        >
          Cancel
        </button>
        <button
          type="button"
          class="cr-btn cr-btn-primary"
          :disabled="saving"
          data-testid="settings-confirm-accept"
          @click="confirmAndSave"
        >
          {{ saving ? 'Saving...' : 'Confirm & save' }}
        </button>
      </template>
    </ModalDialog>
  </div>
</template>

<style scoped>
.cr-settings-page {
  display: flex;
  flex-direction: column;
}
.cr-settings-live-banner {
  margin-bottom: 16px;
  background: var(--cr-success-bg);
  color: var(--cr-success-ink);
  border-color: var(--cr-success-border);
}
.cr-settings-form-card {
  display: flex;
  flex-direction: column;
}
.cr-settings-form-actions {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  padding-top: 16px;
  margin-top: 8px;
  border-top: 1px solid var(--cr-border);
}
.cr-settings-extra-card {
  margin-top: 16px;
}
.cr-settings-subhead {
  margin: 0 0 4px;
  font-size: 16px;
  font-weight: 700;
  color: var(--cr-ink);
}
.cr-confirm-val {
  font-family: var(--cr-mono);
  font-size: 12px;
  word-break: break-word;
}
</style>
