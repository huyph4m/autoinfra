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
import { fetchSettingsCatalog, fetchSettingsStatus } from '../api'
import SettingRow from '../components/SettingRow.vue'
import SettingsBreadcrumb from '../components/SettingsBreadcrumb.vue'
import SettingsRestartBanner from '../components/SettingsRestartBanner.vue'
import type { SettingItemView, SettingsStatusView } from '../types'
import { createDraftValue } from '../validation'

const auth = useAuth()
const canManage = computed(() => auth.hasPermission('settings.manage'))

const loading = ref(true)
const loadError = ref<ApiError | Error | null>(null)
const status = ref<SettingsStatusView | null>(null)
const envPageCatalogItems = ref<SettingItemView[]>([])
const allByKey = ref<Record<string, SettingItemView>>({})

function formatValueCell(val: unknown): string {
  if (val === null || val === undefined) return 'unset'
  if (typeof val === 'boolean') return val ? 'On' : 'Off'
  if (typeof val === 'string' || typeof val === 'number') return String(val)
  return JSON.stringify(val)
}

async function loadStatus() {
  loading.value = true
  loadError.value = null
  try {
    const [cat, st] = await Promise.all([fetchSettingsCatalog(), fetchSettingsStatus()])
    status.value = st
    const map: Record<string, SettingItemView> = {}
    for (const item of cat.items) {
      map[item.key] = item
    }
    allByKey.value = map
    envPageCatalogItems.value = cat.items.filter((i) => i.page_id === 'environment-status')
  } catch (err) {
    loadError.value = err instanceof Error ? err : new Error('Failed to load environment status.')
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  void loadStatus()
})
</script>

<template>
  <div class="cr-env-status" data-testid="environment-status-view">
    <SettingsBreadcrumb
      section="PLATFORM CONFIGURATION"
      current="Environment & restart status"
    />

    <div class="cr-page-header">
      <div>
        <h1>Environment &amp; restart status</h1>
        <p>
          Changes waiting for a restart, environment variables overridden by stored settings,
          redundant stored defaults, and storage persistence mode.
        </p>
      </div>
      <button type="button" class="cr-btn cr-btn-sm" data-testid="env-refresh-btn" @click="loadStatus">
        <ShellIcon name="refresh" :size="14" />
        <span>Refresh</span>
      </button>
    </div>

    <SettingsRestartBanner :pending-restarts="status?.pending_restarts ?? []" />

    <ErrorBanner v-if="loadError" :error="loadError" retryable @retry="loadStatus" />

    <LoadingState v-else-if="loading" label="Loading environment and restart status..." />

    <div v-else-if="status" class="cr-env-grid">
      <!-- 1. Storage mode & memory warning -->
      <section
        class="cr-card"
        aria-labelledby="cr-env-storage-heading"
        data-testid="env-storage-card"
      >
        <div class="cr-env-card-head">
          <h2 id="cr-env-storage-heading" class="cr-env-heading">Storage mode</h2>
          <StatusBadge
            :status="status.storage_persistent ? 'durable' : 'memory'"
            :tone="status.storage_persistent ? 'success' : 'warning'"
            :label="
              status.storage_persistent
                ? `Durable (${status.storage})`
                : `Ephemeral (${status.storage})`
            "
            :dot="true"
          />
        </div>
        <p class="cr-env-sub">
          Active control-plane storage backend: <code>{{ status.storage }}</code>.
        </p>
        <div
          v-if="!status.storage_persistent || status.storage_warning"
          class="cr-banner cr-banner-warning"
          style="margin-top: 10px"
          data-testid="env-storage-warning"
        >
          <ShellIcon name="warning" :size="18" />
          <span>
            {{
              status.storage_warning ||
              'Storage is in-memory: stored settings are lost when this process exits. Set CYBERRANGE_STORAGE=sqlite and CYBERRANGE_DATA_DIR for durable settings.'
            }}
          </span>
        </div>
      </section>

      <!-- 2. Changes waiting for a restart -->
      <section
        class="cr-card"
        aria-labelledby="cr-env-restarts-heading"
        data-testid="env-pending-restarts"
      >
        <div class="cr-env-card-head">
          <h2 id="cr-env-restarts-heading" class="cr-env-heading">
            Changes waiting for a restart
          </h2>
          <StatusBadge
            :status="status.pending_restarts.length > 0 ? 'restart' : 'clean'"
            :tone="status.pending_restarts.length > 0 ? 'warning' : 'success'"
            :label="`${status.pending_restarts.length} pending`"
            :dot="false"
          />
        </div>
        <p class="cr-env-sub">
          Restart-class changes are persisted now and become effective on the next server start. The
          web UI cannot restart the server process.
        </p>

        <p
          v-if="status.pending_restarts.length === 0"
          class="cr-field-desc"
          data-testid="env-no-pending-restarts"
        >
          No changes are waiting for a restart.
        </p>
        <div v-else class="cr-table-scroll" style="margin-top: 10px">
          <table class="cr-table">
            <caption>Stored setting changes waiting for server restart</caption>
            <thead>
              <tr>
                <th scope="col">Setting</th>
                <th scope="col">Page</th>
                <th scope="col">Active effective value</th>
                <th scope="col">Pending value (next start)</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="item in status.pending_restarts"
                :key="item.key"
                :data-testid="`env-pending-row-${item.key}`"
              >
                <td>
                  <div style="font-weight: 600">{{ item.label }}</div>
                  <code class="cr-env-mono">{{ item.key }}</code>
                </td>
                <td>
                  <router-link :to="`/settings/${item.page_id}`" class="cr-env-link">
                    {{ item.page }}
                  </router-link>
                </td>
                <td><code class="cr-env-mono">{{ formatValueCell(item.effective_value) }}</code></td>
                <td><code class="cr-env-mono">{{ formatValueCell(item.pending_value) }}</code></td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <!-- 3. Overridden environment variables -->
      <section
        class="cr-card"
        aria-labelledby="cr-env-overrides-heading"
        data-testid="env-overridden-vars"
      >
        <div class="cr-env-card-head">
          <h2 id="cr-env-overrides-heading" class="cr-env-heading">
            Overridden environment variables
          </h2>
          <StatusBadge
            :status="status.overridden_env_vars.length > 0 ? 'overridden' : 'none'"
            :tone="status.overridden_env_vars.length > 0 ? 'info' : 'neutral'"
            :label="`${status.overridden_env_vars.length} overridden`"
            :dot="false"
          />
        </div>
        <p class="cr-env-sub">
          Under precedence rule D19 (Default → Environment → Settings), values stored in Settings
          take precedence over environment variables for editable non-deployment settings.
        </p>

        <p
          v-if="status.overridden_env_vars.length === 0"
          class="cr-field-desc"
          data-testid="env-no-overridden-vars"
        >
          No environment variables are currently overridden by stored Settings values.
        </p>
        <div v-else class="cr-table-scroll" style="margin-top: 10px">
          <table class="cr-table">
            <caption>Environment variables overridden by stored settings</caption>
            <thead>
              <tr>
                <th scope="col">Environment variable</th>
                <th scope="col">Setting</th>
                <th scope="col">Environment value</th>
                <th scope="col">Effective value</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="ov in status.overridden_env_vars"
                :key="`${ov.key}-${ov.variable}`"
                :data-testid="`env-override-row-${ov.variable}`"
              >
                <td><code class="cr-env-mono">{{ ov.variable }}</code></td>
                <td>
                  <router-link
                    v-if="allByKey[ov.key]"
                    :to="`/settings/${allByKey[ov.key].page_id}`"
                    class="cr-env-link"
                  >
                    {{ allByKey[ov.key].label }}
                  </router-link>
                  <code v-else class="cr-env-mono">{{ ov.key }}</code>
                </td>
                <td><code class="cr-env-mono">{{ formatValueCell(ov.environment_value) }}</code></td>
                <td><code class="cr-env-mono">{{ formatValueCell(ov.effective_value) }}</code></td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <!-- 4. Stored settings equal to default -->
      <section
        class="cr-card"
        aria-labelledby="cr-env-redundant-heading"
        data-testid="env-redundant-settings"
      >
        <div class="cr-env-card-head">
          <h2 id="cr-env-redundant-heading" class="cr-env-heading">
            Stored settings equal to default
          </h2>
          <StatusBadge
            status="neutral"
            tone="neutral"
            :label="`${status.redundant_stored_settings.length} stored`"
            :dot="false"
          />
        </div>
        <p class="cr-env-sub">
          Settings that have an explicit stored record whose value matches the built-in catalog
          default.
        </p>

        <p
          v-if="status.redundant_stored_settings.length === 0"
          class="cr-field-desc"
          data-testid="env-no-redundant-settings"
        >
          No stored settings duplicate their catalog default.
        </p>
        <ul v-else class="cr-env-redundant-list">
          <li
            v-for="key in status.redundant_stored_settings"
            :key="key"
            :data-testid="`env-redundant-item-${key}`"
          >
            <router-link
              v-if="allByKey[key]"
              :to="`/settings/${allByKey[key].page_id}`"
              class="cr-env-link"
            >
              {{ allByKey[key].label }}
            </router-link>
            <code class="cr-env-mono">({{ key }})</code>
          </li>
        </ul>
      </section>

      <!-- 5. Catalog entries assigned to Environment & restart status (e.g. retired `identity`) -->
      <section
        v-if="envPageCatalogItems.length > 0"
        class="cr-card"
        aria-labelledby="cr-env-catalog-heading"
        data-testid="env-catalog-items"
      >
        <h2 id="cr-env-catalog-heading" class="cr-env-heading" style="margin-bottom: 8px">
          Environment compatibility &amp; retired variables
        </h2>
        <SettingRow
          v-for="item in envPageCatalogItems"
          :key="item.key"
          :item="item"
          :draft="createDraftValue(item)"
          :can-manage="canManage"
        />
      </section>
    </div>
  </div>
</template>

<style scoped>
.cr-env-status {
  display: flex;
  flex-direction: column;
}
.cr-env-grid {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.cr-env-card-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 4px;
}
.cr-env-heading {
  margin: 0;
  font-size: 16px;
  font-weight: 700;
  color: var(--cr-ink);
}
.cr-env-sub {
  margin: 0 0 8px;
  font-size: 13px;
  color: var(--cr-ink-secondary);
}
.cr-env-mono {
  font-family: var(--cr-mono);
  font-size: 12px;
}
.cr-env-link {
  color: var(--cr-info-ink);
  font-weight: 600;
  text-decoration: none;
}
.cr-env-link:hover {
  text-decoration: underline;
}
.cr-env-redundant-list {
  margin: 8px 0 0;
  padding-left: 18px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 13px;
}
</style>
