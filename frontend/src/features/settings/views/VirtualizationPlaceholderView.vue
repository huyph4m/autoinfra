<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import { EmptyState } from '../../../shell'
import { fetchSettingsStatus } from '../api'
import SettingsBreadcrumb from '../components/SettingsBreadcrumb.vue'
import SettingsRestartBanner from '../components/SettingsRestartBanner.vue'
import type { SettingsStatusView } from '../types'

const route = useRoute()
const status = ref<SettingsStatusView | null>(null)

const isWizardRoute = computed(() => route.path.endsWith('/new'))
const heading = computed(() =>
  isWizardRoute.value ? 'Add a virtualization platform' : 'Virtualization platforms',
)

onMounted(async () => {
  try {
    status.value = await fetchSettingsStatus()
  } catch {
    /* ignore banner load errors on placeholder */
  }
})
</script>

<template>
  <div
    class="cr-virt-placeholder"
    :data-testid="
      isWizardRoute
        ? 'settings-virtualization-wizard-placeholder'
        : 'settings-virtualization-list-placeholder'
    "
  >
    <SettingsBreadcrumb section="VIRTUALIZATION & INFRASTRUCTURE" :current="heading" />

    <div class="cr-page-header">
      <div>
        <h1>{{ heading }}</h1>
        <p>
          Read-only vCenter virtualization platform registration and monitoring configuration.
        </p>
      </div>
    </div>

    <SettingsRestartBanner :pending-restarts="status?.pending_restarts ?? []" />

    <div class="cr-card">
      <EmptyState
        :title="heading"
        description="Virtualization platform registration and polling management connects through the virtualization monitoring API. Configure default collector intervals and thresholds under Monitoring & polling."
        icon="virtualization"
      >
        <div style="display: flex; flex-wrap: wrap; gap: 10px; justify-content: center">
          <router-link to="/settings/monitoring-polling" class="cr-btn cr-btn-primary">
            Monitoring &amp; polling settings
          </router-link>
          <router-link to="/settings" class="cr-btn">
            Back to Settings &amp; Administration
          </router-link>
        </div>
      </EmptyState>
    </div>
  </div>
</template>
