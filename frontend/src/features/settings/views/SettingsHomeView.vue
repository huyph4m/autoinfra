<script setup lang="ts">
import { computed, onMounted, ref, useId } from 'vue'
import {
  ApiError,
  EmptyState,
  ErrorBanner,
  LoadingState,
  SettingsDirectory,
  ShellIcon,
  StatusBadge,
  useAuth,
} from '../../../shell'
import { fetchSettingsCatalog, fetchSettingsStatus } from '../api'
import SettingsRestartBanner from '../components/SettingsRestartBanner.vue'
import { resolveDirectorySections } from '../directory'
import type { SettingsPageGroupView, SettingsStatusView } from '../types'

const auth = useAuth()
const filterInputId = `cr-settings-filter-${useId()}`

const filterQuery = ref('')
const loading = ref(true)
const loadError = ref<ApiError | Error | null>(null)
const catalogPages = ref<SettingsPageGroupView[]>([])
const status = ref<SettingsStatusView | null>(null)

const canManage = computed(() => auth.hasPermission('settings.manage'))

const visibleSections = computed(() =>
  resolveDirectorySections(
    (perms, mode) => auth.hasPermissions(perms, mode),
    filterQuery.value,
    catalogPages.value,
  ),
)

async function loadHub() {
  loading.value = true
  loadError.value = null
  try {
    const [cat, st] = await Promise.all([fetchSettingsCatalog(), fetchSettingsStatus()])
    catalogPages.value = cat.pages
    status.value = st
  } catch (err) {
    loadError.value = err instanceof Error ? err : new Error('Failed to load Settings hub.')
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  void loadHub()
})
</script>

<template>
  <div class="cr-settings-home" data-testid="settings-home-view">
    <div class="cr-page-header cr-settings-home-header">
      <div>
        <h1>Settings &amp; Administration</h1>
        <p>
          Platform setup, configuration variables, virtualization infrastructure, accounts,
          Knowledge Center limits, and security controls.
        </p>
      </div>

      <div class="cr-settings-home-controls">
        <StatusBadge
          v-if="!canManage"
          status="readonly"
          tone="info"
          label="Read-only (settings.view)"
          :dot="false"
        />

        <div class="cr-settings-filter-box">
          <label :for="filterInputId" class="cr-sr-only">Filter settings</label>
          <span class="cr-settings-filter-icon" aria-hidden="true">
            <ShellIcon name="search" :size="15" />
          </span>
          <input
            :id="filterInputId"
            v-model="filterQuery"
            type="search"
            class="cr-input cr-settings-filter-input"
            placeholder="Filter settings..."
            autocomplete="off"
            data-testid="settings-filter-input"
          />
          <button
            v-if="filterQuery.length > 0"
            type="button"
            class="cr-btn cr-btn-sm cr-btn-ghost cr-settings-filter-clear"
            aria-label="Clear settings filter"
            data-testid="settings-filter-clear"
            @click="filterQuery = ''"
          >
            <ShellIcon name="close" :size="14" />
          </button>
        </div>
      </div>
    </div>

    <SettingsRestartBanner :pending-restarts="status?.pending_restarts ?? []" />

    <ErrorBanner v-if="loadError" :error="loadError" retryable @retry="loadHub" />

    <LoadingState v-else-if="loading" label="Loading platform settings directory..." />

    <EmptyState
      v-else-if="visibleSections.length === 0"
      title="No matching settings"
      description="No Settings or Administration links match your current filter."
      icon="search"
      data-testid="settings-filter-empty"
    >
      <button type="button" class="cr-btn" @click="filterQuery = ''">Clear filter</button>
    </EmptyState>

    <div v-else class="cr-settings-sections" data-testid="settings-sections-list">
      <div
        v-for="sec in visibleSections"
        :key="sec.id"
        :data-testid="`settings-section-${sec.id}`"
      >
        <SettingsDirectory
          :title="sec.title"
          :description="sec.description"
          :icon="sec.icon"
          :links="sec.links"
        />
      </div>
    </div>
  </div>
</template>

<style scoped>
.cr-settings-home {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.cr-settings-home-header {
  flex-wrap: wrap;
  align-items: center;
}
.cr-settings-home-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}
.cr-settings-filter-box {
  position: relative;
  display: flex;
  align-items: center;
  width: 300px;
  max-width: 100%;
}
.cr-settings-filter-icon {
  position: absolute;
  left: 10px;
  color: var(--cr-ink-muted);
  pointer-events: none;
  display: inline-grid;
  place-items: center;
}
.cr-settings-filter-input {
  padding-left: 34px;
  padding-right: 34px;
}
.cr-settings-filter-clear {
  position: absolute;
  right: 4px;
  padding: 4px;
}
.cr-settings-sections {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
</style>
