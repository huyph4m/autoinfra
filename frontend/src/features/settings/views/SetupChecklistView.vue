<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import {
  ApiError,
  ErrorBanner,
  LoadingState,
  ShellIcon,
  StatusBadge,
  useAuth,
} from '../../../shell'
import { fetchSettingsStatus } from '../api'
import SettingsBreadcrumb from '../components/SettingsBreadcrumb.vue'
import SettingsRestartBanner from '../components/SettingsRestartBanner.vue'
import { buildSetupChecklistItems } from '../directory'
import type { SettingsStatusView } from '../types'

const auth = useAuth()
const loading = ref(true)
const loadError = ref<ApiError | Error | null>(null)
const status = ref<SettingsStatusView | null>(null)

const checklistItems = computed(() => {
  if (!status.value) return []
  return buildSetupChecklistItems(status.value, (perms, mode) => auth.hasPermissions(perms, mode))
})

const readyCount = computed(() => checklistItems.value.filter((i) => i.ready).length)

async function loadChecklist() {
  loading.value = true
  loadError.value = null
  try {
    status.value = await fetchSettingsStatus()
  } catch (err) {
    loadError.value = err instanceof Error ? err : new Error('Failed to load setup checklist.')
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  void loadChecklist()
})
</script>

<template>
  <div class="cr-setup-checklist" data-testid="setup-checklist-view">
    <SettingsBreadcrumb section="GETTING STARTED" current="Setup checklist" />

    <div class="cr-page-header">
      <div>
        <h1>Setup checklist</h1>
        <p>
          Read-only operational readiness checks across administrators, durable storage, quotas,
          virtualization polling, schedulers, and secret resolution.
        </p>
      </div>
      <StatusBadge
        v-if="!loading && status"
        :status="readyCount === checklistItems.length ? 'ready' : 'pending'"
        :tone="readyCount === checklistItems.length ? 'success' : 'warning'"
        :label="`${readyCount} of ${checklistItems.length} ready`"
        :dot="true"
        data-testid="checklist-summary-badge"
      />
    </div>

    <SettingsRestartBanner :pending-restarts="status?.pending_restarts ?? []" />

    <ErrorBanner v-if="loadError" :error="loadError" retryable @retry="loadChecklist" />

    <LoadingState v-else-if="loading" label="Checking platform setup status..." />

    <section
      v-else
      class="cr-card cr-checklist-card"
      aria-label="Platform setup readiness checklist"
      data-testid="setup-checklist-list"
    >
      <ul class="cr-checklist-rows" role="list">
        <li
          v-for="item in checklistItems"
          :key="item.id"
          class="cr-checklist-row"
          :data-testid="`checklist-item-${item.id}`"
        >
          <span
            class="cr-checklist-icon"
            :class="item.ready ? 'is-ready' : 'is-pending'"
            aria-hidden="true"
          >
            <ShellIcon :name="item.ready ? 'check' : 'warning'" :size="16" />
          </span>

          <div class="cr-checklist-content">
            <div class="cr-checklist-title-row">
              <h2 class="cr-checklist-title">{{ item.title }}</h2>
              <span :data-testid="`checklist-status-${item.id}`">
                <StatusBadge
                  :status="item.ready ? 'ready' : 'attention'"
                  :tone="item.ready ? 'success' : 'warning'"
                  :label="item.statusLabel"
                  :dot="false"
                />
              </span>
            </div>
            <p class="cr-checklist-desc">{{ item.description }}</p>
          </div>

          <router-link
            :to="item.fixTo"
            class="cr-btn cr-btn-sm cr-checklist-action"
            :data-testid="`checklist-fix-${item.id}`"
          >
            <span>Open {{ item.fixLabel }}</span>
            <ShellIcon name="chevron-right" :size="14" />
          </router-link>
        </li>
      </ul>
    </section>
  </div>
</template>

<style scoped>
.cr-setup-checklist {
  display: flex;
  flex-direction: column;
}
.cr-checklist-card {
  padding: 8px 20px;
}
.cr-checklist-rows {
  list-style: none;
  margin: 0;
  padding: 0;
}
.cr-checklist-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 14px;
  padding: 16px 0;
  border-bottom: 1px solid var(--cr-border);
}
.cr-checklist-row:last-child {
  border-bottom: 0;
}
.cr-checklist-icon {
  width: 32px;
  height: 32px;
  border-radius: 50%;
  display: grid;
  place-items: center;
  flex-shrink: 0;
}
.cr-checklist-icon.is-ready {
  background: var(--cr-success-bg);
  color: var(--cr-success-ink);
  border: 1px solid var(--cr-success-border);
}
.cr-checklist-icon.is-pending {
  background: var(--cr-warning-bg);
  color: var(--cr-warning-ink);
  border: 1px solid var(--cr-warning-border);
}
.cr-checklist-content {
  flex: 1;
  min-width: 240px;
}
.cr-checklist-title-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.cr-checklist-title {
  margin: 0;
  font-size: 14.5px;
  font-weight: 650;
  color: var(--cr-ink);
}
.cr-checklist-desc {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--cr-ink-secondary);
}
.cr-checklist-action {
  margin-left: auto;
}
</style>
