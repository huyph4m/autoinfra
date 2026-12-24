<script setup lang="ts">
import { computed, onMounted, ref, useId, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import {
  EmptyState,
  ErrorBanner,
  LoadingState,
  ShellIcon,
  StatusBadge,
  formatClock,
  t,
  useAuth,
} from '../../shell'
import { fetchIpamSummary } from './ipamApi'
import AssetSummaryPanel from './components/AssetSummaryPanel.vue'
import AssetsTreePanel from './components/AssetsTreePanel.vue'
import EventsAlarmsPanel from './components/EventsAlarmsPanel.vue'
import IpamWorkspacePanel from './components/IpamWorkspacePanel.vue'
import PotentialIssuesPanel from './components/PotentialIssuesPanel.vue'
import ProvisionedVmsWidget from './components/ProvisionedVmsWidget.vue'
import UtilizationPanel from './components/UtilizationPanel.vue'
import VirtualNetworksPanel from './components/VirtualNetworksPanel.vue'
import VirtualizationCapacityWidget from './components/VirtualizationCapacityWidget.vue'
import {
  buildVirtualizationQuery,
  formatUtcTimestamp,
  parseVirtualizationQuery,
  queriesEqual,
} from './formatters'
import type { ManagedFilter, UtilizationRange, VmPowerState } from './types'
import {
  type VirtualizationState,
  useVirtualizationState,
} from './useVirtualizationState'

const props = withDefaults(
  defineProps<{
    stateOverride?: VirtualizationState
  }>(),
  {
    stateOverride: undefined,
  },
)

const route = useRoute()
const router = useRouter()
const auth = useAuth()

type VirtWorkspaceTab = 'overview' | 'networks' | 'ipam'
const WORKSPACE_TABS: readonly VirtWorkspaceTab[] = ['overview', 'networks', 'ipam']

function parseTab(raw: unknown): VirtWorkspaceTab {
  const value = Array.isArray(raw) ? raw[0] : raw
  return WORKSPACE_TABS.includes(value as VirtWorkspaceTab) ? (value as VirtWorkspaceTab) : 'overview'
}

// Tab state lives in `?tab=` so IPAM and Networks are linkable and survive reloads (export 10, §6).
const activeWorkspaceTab = ref<VirtWorkspaceTab>(parseTab(route.query.tab))
const ipamFocusedSubnetId = ref<string | null>(null)
const ipamOpenConflicts = ref<number | null>(null)

function tabQuery(tab: VirtWorkspaceTab): Record<string, string> {
  return tab === 'overview' ? {} : { tab }
}

function selectWorkspaceTab(tab: VirtWorkspaceTab) {
  activeWorkspaceTab.value = tab
}

watch(activeWorkspaceTab, (tab) => {
  if (props.stateOverride || parseTab(route.query.tab) === tab) return
  const query = { ...route.query }
  delete query.tab
  void router.replace({ path: route.path, query: { ...query, ...tabQuery(tab) } })
})

watch(
  () => route.query.tab,
  (raw) => {
    const tab = parseTab(raw)
    if (tab !== activeWorkspaceTab.value) activeWorkspaceTab.value = tab
  },
)

function onWorkspaceTabKeydown(event: KeyboardEvent) {
  const tabs = visibleWorkspaceTabs.value
  const idx = tabs.indexOf(activeWorkspaceTab.value)
  let next = -1
  if (event.key === 'ArrowRight') next = (idx + 1) % tabs.length
  else if (event.key === 'ArrowLeft') next = (idx - 1 + tabs.length) % tabs.length
  else if (event.key === 'Home') next = 0
  else if (event.key === 'End') next = tabs.length - 1
  if (next < 0) return
  event.preventDefault()
  activeWorkspaceTab.value = tabs[next]
  const target = (event.currentTarget as HTMLElement).querySelector<HTMLElement>(
    `[data-testid="virt-tab-${tabs[next]}"]`,
  )
  target?.focus()
}

function onInspectSubnetFromNetworks(subnetId: string) {
  ipamFocusedSubnetId.value = subnetId
  activeWorkspaceTab.value = 'ipam'
}

const platformFilterId = `cr-virt-plat-${useId()}`
const tenantFilterId = `cr-virt-tenant-${useId()}`

const RANGES: readonly { id: UtilizationRange; label: string }[] = [
  { id: '1h', label: '1h' },
  { id: '24h', label: '24h' },
  { id: '7d', label: '7d' },
  { id: '30d', label: '30d' },
]

const initialQuery = parseVirtualizationQuery(route.query)

const virt: VirtualizationState =
  props.stateOverride ??
  useVirtualizationState({
    initialQuery,
  })

const summary = computed(() => virt.summary.value)

const showAdminPanels = computed(
  () => Boolean(summary.value && summary.value.scope === 'platform' && virt.isPlatformAdmin.value),
)

const visibleWorkspaceTabs = computed<VirtWorkspaceTab[]>(() =>
  showAdminPanels.value ? ['overview', 'networks', 'ipam'] : ['overview', 'ipam'],
)

const platformNames = computed<Record<string, string>>(() =>
  Object.fromEntries(virt.platforms.value.map((p) => [p.id, p.name])),
)
const simulatedPlatformIds = computed(() => virt.platforms.value.filter((p) => p.simulated).map((p) => p.id))

async function loadIpamConflictCount() {
  if (!summary.value?.has_platforms) return
  try {
    const res = await fetchIpamSummary({ platform_id: virt.selectedPlatformId.value || null })
    ipamOpenConflicts.value = res.open_conflicts
  } catch {
    // The count is a hint on the tab; the IPAM panel reports its own load errors.
    ipamOpenConflicts.value = null
  }
}

watch(
  () => [summary.value?.has_platforms, virt.selectedPlatformId.value] as const,
  () => {
    if (!props.stateOverride) void loadIpamConflictCount()
  },
)
onMounted(() => {
  if (!props.stateOverride) void loadIpamConflictCount()
})

const settingsHref = computed(() =>
  virt.canManageVirtualizationSettings.value
    ? '/settings/virtualization'
    : '/settings/monitoring-polling',
)

const lastPollAt = computed(() =>
  virt.capacityPlatforms.value.reduce<string | null>(
    (acc, p) => (p.last_poll_at && (!acc || p.last_poll_at > acc) ? p.last_poll_at : acc),
    null,
  ),
)

const streamIndicator = computed(() => {
  const st = virt.stream.state.value
  const polled = lastPollAt.value ? ` · polled ${formatClock(lastPollAt.value)}` : ''
  if (st === 'open') return { cls: '', text: `Live${polled}` }
  if (st === 'connecting' || st === 'reconnecting') return { cls: 'is-reconnecting', text: `Connecting${polled}` }
  if (st === 'error') return { cls: 'is-stale', text: `Reconnecting${polled}` }
  return { cls: 'is-paused', text: `Updates paused${polled}` }
})

const scopeLabel = computed(() =>
  summary.value?.scope === 'platform' && !virt.selectedTenant.value
    ? 'Scope: Platform'
    : `Tenant: ${virt.selectedTenant.value || summary.value?.tenant}`,
)

const subtitleText = computed(() => {
  const s = summary.value
  if (!s) return t('virtualization.subtitlePlatform')
  if (s.scope === 'platform') {
    const n = virt.platforms.value.length
    if (n > 0) {
      return `Read-only monitoring of ${n} ${n === 1 ? 'platform' : 'platforms'} · IP address management for lab networks`
    }
    return t('virtualization.subtitlePlatform')
  }
  return t('virtualization.subtitleTenant', { tenant: s.tenant ?? 'tenant' })
})

async function syncUrl(mode: 'push' | 'replace' = 'push') {
  if (props.stateOverride) return
  const nextParsed = virt.urlQueryState.value
  const currentParsed = parseVirtualizationQuery(route.query)
  if (queriesEqual(currentParsed, nextParsed)) return
  const query = { ...buildVirtualizationQuery(nextParsed), ...tabQuery(activeWorkspaceTab.value) }
  if (mode === 'push') {
    await router.push({ path: route.path, query })
  } else {
    await router.replace({ path: route.path, query })
  }
}

watch(
  () => route.query,
  (nextRouteQuery) => {
    if (props.stateOverride) return
    const parsed = parseVirtualizationQuery(nextRouteQuery)
    if (!queriesEqual(parsed, virt.urlQueryState.value)) {
      void virt.applyUrlQueryState(parsed)
    }
  },
)

async function onPlatformChange(platformId: string) {
  await virt.selectPlatform(platformId)
  await syncUrl('push')
}

async function onTreeSelect(nodeId: string) {
  await virt.selectTreeNode(nodeId)
  await syncUrl('push')
}

async function onClearTreeSelection() {
  await virt.clearTreeSelection()
  await syncUrl('push')
}

async function onRangeSelect(range: UtilizationRange) {
  await virt.setRange(range)
  await syncUrl('push')
}

async function onTenantChange(tenant: string) {
  await virt.setTenantFilter(tenant)
  await syncUrl('push')
}

async function onIncludeInactiveChange(include: boolean) {
  await virt.setIncludeInactiveVms(include)
  await syncUrl('push')
}

async function onPowerStateChange(power: VmPowerState | '') {
  await virt.setPowerStateFilter(power)
  await syncUrl('push')
}

async function onManagedChange(managed: ManagedFilter) {
  await virt.setManagedFilter(managed)
  await syncUrl('push')
}

async function onVmSearchChange(q: string) {
  await virt.setVmSearch(q)
  await syncUrl('replace')
}
</script>

<template>
  <div class="cr-virt-root" data-testid="virtualization-view">
    <header class="cr-page-header cr-virt-header">
      <div class="cr-virt-heading">
        <div class="cr-virt-title-row">
          <h1>{{ t('virtualization.title') }}</h1>
          <StatusBadge
            v-if="summary"
            status="neutral"
            tone="neutral"
            :label="scopeLabel"
            :dot="false"
            data-testid="virt-scope-badge"
          />
        </div>
        <p class="cr-virt-subtitle">{{ subtitleText }}</p>
      </div>

      <div class="cr-virt-toolbar" data-testid="virt-toolbar">
        <span class="cr-live" :class="streamIndicator.cls" role="status" data-testid="virt-stream-status">
          <span class="cr-live-dot" aria-hidden="true" />{{ streamIndicator.text }}
        </span>
        <span
          v-if="virt.simulatedScope.value === 'mixed'"
          class="cr-sim-legend"
          data-testid="virt-header-simulated-badge"
        >
          <span class="cr-sim-swatch cr-hatch" aria-hidden="true" />Simulated objects are marked
        </span>
        <template v-if="showAdminPanels">
          <div class="cr-virt-inline-field">
            <label :for="platformFilterId">Platforms</label>
            <select
              :id="platformFilterId"
              class="cr-select cr-virt-select"
              :value="virt.selectedPlatformId.value"
              data-testid="virt-platform-filter"
              @change="onPlatformChange(($event.target as HTMLSelectElement).value)"
            >
              <option value="">All ({{ virt.platforms.value.length }})</option>
              <option v-for="p in virt.platforms.value" :key="p.id" :value="p.id">
                {{ p.name }}{{ p.simulated ? ' (Simulated)' : '' }}
              </option>
            </select>
          </div>

          <div
            v-if="virt.knownTenants.value.length > 0 || virt.selectedTenant.value"
            class="cr-virt-inline-field"
          >
            <label :for="tenantFilterId">Tenant</label>
            <select
              :id="tenantFilterId"
              class="cr-select cr-virt-select"
              :value="virt.selectedTenant.value"
              data-testid="virt-tenant-filter"
              @change="onTenantChange(($event.target as HTMLSelectElement).value)"
            >
              <option value="">All tenants</option>
              <option v-for="ten in virt.knownTenants.value" :key="ten" :value="ten">
                {{ ten }}
              </option>
            </select>
          </div>

          <div
            v-if="activeWorkspaceTab === 'overview'"
            class="cr-virt-range-group"
            role="group"
            aria-label="Utilization time range"
            data-testid="virt-range-selector"
          >
            <button
              v-for="r in RANGES"
              :key="r.id"
              type="button"
              class="cr-virt-range-btn"
              :class="{ 'is-active': virt.selectedRange.value === r.id }"
              :aria-pressed="virt.selectedRange.value === r.id"
              :data-testid="`virt-range-${r.id}`"
              @click="onRangeSelect(r.id)"
            >
              {{ r.label }}
            </button>
          </div>

          <button
            v-if="virt.canManage.value"
            type="button"
            class="cr-btn cr-btn-sm"
            :disabled="virt.pollingNow.value || !summary?.has_platforms"
            data-testid="virt-poll-now-btn"
            @click="virt.pollNow()"
          >
            <ShellIcon name="refresh" :size="14" />
            <span>{{ virt.pollingNow.value ? 'Polling…' : 'Poll now' }}</span>
          </button>

          <RouterLink
            v-if="virt.canManageVirtualizationSettings.value || virt.canViewSettings.value"
            :to="settingsHref"
            class="cr-btn cr-btn-sm"
            data-testid="virt-settings-link"
          >
            <ShellIcon name="settings" :size="14" />
            <span>Settings</span>
          </RouterLink>
        </template>

        <button
          v-else
          type="button"
          class="cr-btn cr-btn-sm"
          :disabled="virt.loading.value || virt.refreshing.value"
          data-testid="virt-refresh-btn"
          @click="virt.loadAll()"
        >
          <ShellIcon name="refresh" :size="14" />
          <span>{{ virt.refreshing.value ? 'Refreshing…' : 'Refresh' }}</span>
        </button>
      </div>
    </header>

    <div v-if="virt.error.value" style="margin-bottom: 16px">
      <ErrorBanner :error="virt.error.value" retryable @retry="virt.loadAll()" />
    </div>

    <LoadingState
      v-if="virt.loading.value && !summary"
      label="Loading virtualization telemetry…"
    />

    <template v-else-if="summary">
      <!-- Explicit state 1: No virtualization platforms registered -->
      <div
        v-if="!summary.has_platforms"
        class="cr-card cr-virt-state-card"
        data-testid="virt-state-no-platforms"
      >
        <EmptyState
          title="No virtualization platforms registered"
          :description="
            showAdminPanels
              ? 'Connect a vCenter in read-only monitoring mode or configure an inventory site to inspect hosts, datastores, utilization history, and provisioned VMs.'
              : 'No monitored virtualization platforms are currently shared with your tenant.'
          "
          icon="virtualization"
        >
          <template v-if="virt.canManageVirtualizationSettings.value" #actions>
            <RouterLink
              to="/settings/virtualization/new"
              class="cr-btn cr-btn-primary"
              data-testid="virt-add-platform-link"
            >
              Add a virtualization platform
            </RouterLink>
            <RouterLink to="/settings/virtualization" class="cr-btn">
              Virtualization platforms
            </RouterLink>
          </template>
        </EmptyState>
      </div>

      <!-- Explicit state 2: Monitoring switched off and no poll snapshot collected yet -->
      <div
        v-else-if="summary.status === 'monitoring_off'"
        class="cr-banner cr-banner-warning cr-virt-banner"
        role="region"
        aria-label="Virtualization monitoring switched off"
        data-testid="virt-state-monitoring-off"
      >
        <ShellIcon name="warning" :size="18" />
        <div class="cr-virt-banner-body">
          <strong>Periodic virtualization monitoring is switched off</strong>
          <span>
            Enable scheduled read-only polling in Settings or trigger an immediate poll to collect snapshot figures.
          </span>
        </div>
        <div class="cr-virt-banner-actions">
          <RouterLink
            v-if="virt.canViewSettings.value"
            to="/settings/monitoring-polling"
            class="cr-btn cr-btn-sm"
            data-testid="virt-monitoring-settings-link"
          >
            Monitoring &amp; polling →
          </RouterLink>
          <button
            v-if="virt.canManage.value"
            type="button"
            class="cr-btn cr-btn-primary cr-btn-sm"
            :disabled="virt.pollingNow.value"
            @click="virt.pollNow()"
          >
            Poll now
          </button>
        </div>
      </div>

      <!-- Explicit state 3: Platforms exist, waiting for first poll (no data yet) -->
      <div
        v-else-if="!summary.has_data"
        class="cr-banner cr-banner-info cr-virt-banner"
        role="region"
        aria-label="Waiting for first virtualization poll"
        data-testid="virt-state-no-data"
      >
        <ShellIcon name="info" :size="18" />
        <div class="cr-virt-banner-body">
          <strong>No poll data collected yet</strong>
          <span>
            Registered virtualization platforms have not completed their first read-only snapshot poll yet. Zeros are not shown as measurements.
          </span>
        </div>
        <div v-if="virt.canManage.value" class="cr-virt-banner-actions">
          <button
            type="button"
            class="cr-btn cr-btn-primary cr-btn-sm"
            :disabled="virt.pollingNow.value"
            @click="virt.pollNow()"
          >
            Poll now
          </button>
        </div>
      </div>

      <!-- Explicit state 4: Stale or unreachable platforms (admin view) -->
      <div
        v-if="showAdminPanels && virt.degradedPlatforms.value.length > 0"
        class="cr-banner cr-virt-banner"
        :class="
          virt.degradedPlatforms.value.some((p) => p.status !== 'stale')
            ? 'cr-banner-danger'
            : 'cr-banner-warning'
        "
        role="region"
        aria-label="Degraded virtualization platforms"
        data-testid="virt-state-degraded"
      >
        <ShellIcon name="warning" :size="18" />
        <div class="cr-virt-banner-body">
          <strong>
            {{ virt.degradedPlatforms.value.length }}
            {{ virt.degradedPlatforms.value.length === 1 ? 'platform requires' : 'platforms require' }}
            attention
          </strong>
          <span
            v-for="dp in virt.degradedPlatforms.value"
            :key="dp.platform_id"
            class="cr-virt-degraded-line"
          >
            <strong>{{ dp.name }}</strong> ({{ dp.status }}) — Last good poll:
            {{ formatUtcTimestamp(dp.last_good_poll_at) }}
            <template v-if="dp.last_error_code">
              · <code>{{ dp.last_error_code }}</code>
            </template>
          </span>
        </div>
      </div>

      <!-- Informational notice when snapshots exist while automatic background scheduler is off -->
      <div
        v-if="showAdminPanels && summary.has_data && !summary.monitoring_enabled"
        class="cr-banner cr-banner-info cr-virt-banner"
        role="region"
        aria-label="Background polling notice"
        data-testid="virt-notice-monitoring-paused"
      >
        <ShellIcon name="info" :size="16" />
        <div class="cr-virt-banner-body">
          <span>
            Automatic background polling is currently switched off; showing latest collected read-only snapshots.
          </span>
        </div>
        <RouterLink
          v-if="virt.canViewSettings.value"
          to="/settings/monitoring-polling"
          class="cr-btn cr-btn-sm"
          data-testid="virt-paused-settings-link"
        >
          Monitoring &amp; polling →
        </RouterLink>
      </div>

      <!-- Active hierarchy scope indicator when a tree node is selected -->
      <div
        v-if="showAdminPanels && virt.selectedNodeId.value"
        class="cr-virt-scope-bar"
        data-testid="virt-active-scope-bar"
      >
        <ShellIcon name="filter" :size="14" />
        <span>
          Scoped to: <strong>{{ virt.activeScopeLabel.value }}</strong>
        </span>
        <button
          type="button"
          class="cr-btn cr-btn-sm"
          data-testid="virt-clear-scope-btn"
          @click="onClearTreeSelection"
        >
          Clear selection
        </button>
      </div>

      <!-- Workspace tabs (export 10): Overview | Networks | IPAM (open conflicts) | Platforms → settings -->
      <div v-if="summary.has_platforms" class="cr-virt-tabs-row">
        <div
          class="cr-virt-workspace-tabs"
          role="tablist"
          aria-label="Virtualization monitoring sections"
          data-testid="virt-workspace-tabs"
          @keydown="onWorkspaceTabKeydown"
        >
          <button
            type="button"
            role="tab"
            class="cr-virt-wtab"
            :class="{ 'is-active': activeWorkspaceTab === 'overview' }"
            :aria-selected="activeWorkspaceTab === 'overview'"
            :tabindex="activeWorkspaceTab === 'overview' ? 0 : -1"
            data-testid="virt-tab-overview"
            @click="selectWorkspaceTab('overview')"
          >
            Overview
          </button>
          <button
            v-if="showAdminPanels"
            type="button"
            role="tab"
            class="cr-virt-wtab"
            :class="{ 'is-active': activeWorkspaceTab === 'networks' }"
            :aria-selected="activeWorkspaceTab === 'networks'"
            :tabindex="activeWorkspaceTab === 'networks' ? 0 : -1"
            data-testid="virt-tab-networks"
            @click="selectWorkspaceTab('networks')"
          >
            Networks
          </button>
          <button
            type="button"
            role="tab"
            class="cr-virt-wtab"
            :class="{ 'is-active': activeWorkspaceTab === 'ipam' }"
            :aria-selected="activeWorkspaceTab === 'ipam'"
            :tabindex="activeWorkspaceTab === 'ipam' ? 0 : -1"
            data-testid="virt-tab-ipam"
            @click="selectWorkspaceTab('ipam')"
          >
            IPAM
            <span
              v-if="ipamOpenConflicts"
              class="cr-virt-wtab-count is-alert"
              :aria-label="`${ipamOpenConflicts} open ${ipamOpenConflicts === 1 ? 'conflict' : 'conflicts'}`"
            >{{ ipamOpenConflicts }}</span>
          </button>
        </div>
        <RouterLink
          v-if="showAdminPanels && virt.canManageVirtualizationSettings.value"
          to="/settings/virtualization"
          class="cr-virt-wtab cr-virt-wtab-link"
          data-testid="virt-tab-platforms"
        >
          Platforms
          <span class="cr-virt-wtab-count">{{ virt.platforms.value.length }}</span>
          <ShellIcon name="arrow-right" :size="14" />
        </RouterLink>
      </div>

      <!-- Virtual Networks Tab (vSwitch, dSwitch, Port Groups, VLANs) -->
      <VirtualNetworksPanel
        v-if="summary.has_platforms && activeWorkspaceTab === 'networks'"
        :platform-id="virt.selectedPlatformId.value || null"
        :is-platform-admin="showAdminPanels"
        @inspect-subnet="onInspectSubnetFromNetworks"
      />

      <!-- IPAM & User IP Ranges Tab (SolarWinds-style Core IPAM) -->
      <div
        v-else-if="summary.has_platforms && activeWorkspaceTab === 'ipam'"
        class="cr-virt-ipam-layout"
        :class="{ 'has-inventory': showAdminPanels }"
      >
        <AssetsTreePanel
          v-if="showAdminPanels"
          :nodes="virt.kitTreeNodes.value"
          :raw-nodes="virt.treeNodes.value"
          :selected-id="virt.selectedNodeId.value"
          :expanded-ids="virt.expandedTreeIds.value"
          :simulated="virt.isSimulatedScope.value"
          :loading-host-id="virt.hostVmsLoadingId.value"
          title="Inventory"
          @select="onTreeSelect"
          @clear="onClearTreeSelection"
          @update:expanded-ids="virt.expandedTreeIds.value = $event"
        />
        <IpamWorkspacePanel
          :platform-id="virt.selectedPlatformId.value || null"
          :is-platform-admin="showAdminPanels"
          :can-manage="virt.canManage.value"
          :active-tenant="auth.state.activeTenant"
          :initial-subnet-id="ipamFocusedSubnetId"
          :platform-names="platformNames"
          :simulated-platform-ids="simulatedPlatformIds"
          @open-conflicts="ipamOpenConflicts = $event"
        />
      </div>

      <!-- Overview & Capacity Tab (default, preserves all A4.4 test IDs & layout) -->
      <template v-else>
      <!-- Platform Administrator 3-Column Workspace (Amendment A4.4) -->
      <div
        v-if="showAdminPanels && summary.has_platforms"
        class="cr-virt-three-col"
        data-testid="virt-admin-workspace"
      >
        <!-- Left column: Assets Tree + Asset Summary -->
        <div class="cr-virt-col">
          <AssetsTreePanel
            :nodes="virt.kitTreeNodes.value"
            :raw-nodes="virt.treeNodes.value"
            :selected-id="virt.selectedNodeId.value"
            :expanded-ids="virt.expandedTreeIds.value"
            :simulated="virt.isSimulatedScope.value"
            :loading-host-id="virt.hostVmsLoadingId.value"
            @select="onTreeSelect"
            @clear="onClearTreeSelection"
            @update:expanded-ids="virt.expandedTreeIds.value = $event"
          />

          <AssetSummaryPanel
            :overall="summary.overall"
            :by-platform-type="summary.by_platform_type"
            :has-data="summary.has_data"
            :simulated="virt.isSimulatedScope.value"
          />
        </div>

        <!-- Center column: Virtualization Capacity + Utilization Charts -->
        <div class="cr-virt-col">
          <VirtualizationCapacityWidget
            :platforms="virt.capacityPlatforms.value"
            :status="summary.status"
            :monitoring-enabled="summary.monitoring_enabled"
            :simulated="virt.isSimulatedScope.value"
            :expanded-platform-ids="virt.expandedHostPlatforms.value"
            :host-pages-by-platform="virt.hostPagesByPlatform.value"
            @toggle-hosts="virt.togglePlatformHosts($event)"
            @page-hosts="(pid, offset, limit) => virt.loadPlatformHostsPage(pid, offset, limit)"
          />

          <UtilizationPanel
            :utilization="virt.utilization.value"
            :range="virt.selectedRange.value"
            :simulated="virt.isSimulatedScope.value"
          />
        </div>

        <!-- Right column: Events & Alarms + Potential Issues -->
        <div class="cr-virt-col">
          <EventsAlarmsPanel
            :events-page="virt.eventsPage.value"
            :search="virt.eventSearch.value"
            :level="virt.eventLevel.value"
            :loading="virt.eventsLoading.value"
            :simulated="virt.isSimulatedScope.value"
            @update:search="virt.setEventSearch($event)"
            @update:level="virt.setEventLevel($event)"
            @page="(offset, limit) => virt.setEventPage(offset, limit)"
          />

          <PotentialIssuesPanel
            :issues="virt.issues.value"
            :expanded-codes="virt.expandedIssueCodes.value"
            :simulated="virt.isSimulatedScope.value"
            @toggle-rule="virt.toggleIssueRule($event)"
          />
        </div>
      </div>

      <!-- Full Provisioned VMs Table (shown to both Platform Admins and Tenant Users; c4 & c5) -->
      <ProvisionedVmsWidget
        v-if="summary.has_platforms"
        mode="full"
        :rollup="summary.provisioned_vms"
        :items="virt.vmsPage.value?.items ?? []"
        :total="virt.vmsPage.value?.total ?? 0"
        :limit="virt.vmLimit.value"
        :offset="virt.vmOffset.value"
        :sort="virt.vmSort.value"
        :search="virt.vmSearch.value"
        :include-inactive="virt.includeInactiveVms.value"
        :power-state="virt.selectedPowerState.value"
        :managed-filter="virt.selectedManaged.value"
        :selected-platform-id="virt.selectedPlatformId.value"
        :platforms="
          virt.platforms.value.map((p) => ({
            id: p.id,
            name: p.name,
            simulated: p.simulated,
          }))
        "
        :is-platform-admin="showAdminPanels"
        :simulated="virt.isSimulatedScope.value"
        :loading="virt.vmsLoading.value"
        :exporting-csv="virt.exportingCsv.value"
        @update:search="onVmSearchChange"
        @update:include-inactive="onIncludeInactiveChange"
        @update:power-state="onPowerStateChange"
        @update:managed-filter="onManagedChange"
        @update:selected-platform-id="onPlatformChange"
        @update:sort="virt.setVmSort($event)"
        @page="(offset, limit) => virt.setVmPage(offset, limit)"
        @export-csv="virt.exportFilteredVmsCsv()"
      />
      </template>
    </template>
  </div>
</template>

<style>
.cr-virt-root {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.cr-virt-tabs-row {
  display: flex;
  align-items: flex-end;
  gap: var(--cr-space-1);
  border-bottom: 1px solid var(--cr-border-subtle);
}

.cr-virt-workspace-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 0;
}

.cr-virt-wtab {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin-bottom: -1px;
  padding: 10px 16px;
  border: 0;
  border-bottom: 2px solid transparent;
  background: none;
  color: var(--cr-text-secondary);
  font: inherit;
  font-size: var(--cr-fs-md);
  font-weight: 500;
  text-decoration: none;
  cursor: pointer;
}

.cr-virt-wtab:hover {
  color: var(--cr-text-primary);
}

.cr-virt-wtab:focus-visible {
  outline: 2px solid var(--cr-focus-ring);
  outline-offset: -2px;
}

.cr-virt-wtab.is-active {
  color: var(--cr-text-primary);
  font-weight: 600;
  border-bottom-color: var(--cr-accent);
}

.cr-virt-wtab-count {
  padding: 0 6px;
  border-radius: 999px;
  background: var(--cr-surface-sunken);
  color: var(--cr-text-secondary);
  font-size: var(--cr-fs-xs);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
}

.cr-virt-wtab-count.is-alert {
  background: var(--cr-status-danger-bg);
  color: var(--cr-status-danger-fg);
  font-weight: 600;
}

.cr-virt-header {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--cr-space-3) var(--cr-space-6);
  margin-bottom: 0;
}

.cr-virt-title-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--cr-space-3);
}

.cr-virt-title-row h1 {
  margin: 0;
}

.cr-virt-subtitle {
  margin: var(--cr-space-1) 0 0;
  color: var(--cr-text-secondary);
}

.cr-virt-toolbar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--cr-space-2) var(--cr-space-3);
}

.cr-sim-legend {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--cr-text-secondary);
  font-size: var(--cr-fs-sm);
}

.cr-sim-swatch {
  width: 14px;
  height: 10px;
  border: 1px solid var(--cr-status-sim-border);
  border-radius: 2px;
  background-color: var(--cr-status-sim-bg);
}

.cr-virt-inline-field {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: var(--cr-fs-sm);
  color: var(--cr-text-secondary);
}

.cr-virt-inline-field label {
  white-space: nowrap;
  margin: 0;
  color: var(--cr-text-secondary);
  font-weight: 500;
}

.cr-virt-ipam-layout {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: var(--cr-space-4);
  align-items: start;
}

.cr-virt-ipam-layout.has-inventory {
  grid-template-columns: 232px minmax(0, 1fr);
}

@media (max-width: 1100px) {
  .cr-virt-ipam-layout.has-inventory {
    grid-template-columns: minmax(0, 1fr);
  }
}

.cr-virt-select {
  width: auto;
  min-width: 140px;
  padding: 5px 10px;
  font-size: 13px;
}

.cr-virt-range-group {
  display: inline-flex;
  border: 1px solid var(--cr-border-strong);
  border-radius: 8px;
  overflow: hidden;
  background: var(--cr-surface);
}

.cr-virt-range-btn {
  border: 0;
  border-right: 1px solid var(--cr-border);
  background: transparent;
  color: var(--cr-ink-secondary);
  font-size: 12.5px;
  font-weight: 600;
  padding: 6px 11px;
  cursor: pointer;
}

.cr-virt-range-btn:last-child {
  border-right: 0;
}

.cr-virt-range-btn:hover {
  background: var(--cr-surface-hover);
  color: var(--cr-ink);
}

.cr-virt-range-btn.is-active {
  background: var(--cr-accent-subtle);
  color: var(--cr-text-primary);
}

.cr-virt-banner {
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
}

.cr-virt-banner-body {
  flex: 1;
  min-width: 220px;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.cr-virt-banner-actions {
  display: flex;
  align-items: center;
  gap: 8px;
}

.cr-virt-degraded-line {
  font-size: 12.5px;
}

.cr-virt-scope-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 14px;
  border-radius: var(--cr-radius);
  background: var(--cr-surface);
  border: 1px solid var(--cr-border);
  font-size: 13px;
  color: var(--cr-ink);
}

.cr-virt-three-col {
  display: grid;
  grid-template-columns: minmax(250px, 1fr) minmax(360px, 1.55fr) minmax(280px, 1.1fr);
  gap: 16px;
  align-items: start;
}

@media (max-width: 1320px) {
  .cr-virt-three-col {
    grid-template-columns: minmax(250px, 1fr) minmax(320px, 1.35fr);
  }
  .cr-virt-three-col > .cr-virt-col:nth-child(3) {
    grid-column: 1 / -1;
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 16px;
  }
}

@media (max-width: 920px) {
  .cr-virt-three-col {
    grid-template-columns: 1fr;
  }
  .cr-virt-three-col > .cr-virt-col:nth-child(3) {
    grid-template-columns: 1fr;
  }
}

.cr-virt-col {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-width: 0;
}

.cr-virt-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
  min-width: 0;
}

.cr-virt-panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}

.cr-virt-panel-title-wrap {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  color: var(--cr-ink);
}

.cr-virt-panel-title {
  margin: 0;
  font-size: 15.5px;
  font-weight: 700;
  color: var(--cr-ink);
}

.cr-virt-head-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.cr-virt-empty-note {
  margin: 0;
  padding: 12px;
  border-radius: var(--cr-radius-sm);
  background: var(--cr-surface-subtle);
  color: var(--cr-ink-muted);
  font-size: 13px;
}

.cr-virt-subtle-note {
  font-size: 12px;
  color: var(--cr-ink-muted);
}

.cr-virt-mono {
  font-family: var(--cr-mono);
  font-size: 12px;
}

.cr-virt-link {
  color: var(--cr-info-ink);
  font-weight: 600;
  text-decoration: none;
}

.cr-virt-link:hover {
  text-decoration: underline;
}

.cr-virt-kind-tag {
  font-size: 11.5px;
  font-weight: 600;
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--cr-neutral-bg);
  color: var(--cr-neutral-ink);
  border: 1px solid var(--cr-neutral-border);
}

/* Tree & Summary */
.cr-virt-tree-scroll {
  max-height: 360px;
  overflow-y: auto;
  padding-right: 4px;
}

.cr-virt-summary-groups {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.cr-virt-summary-group {
  padding-top: 10px;
  border-top: 1px solid var(--cr-border);
}

.cr-virt-summary-group:first-child {
  padding-top: 0;
  border-top: 0;
}

.cr-virt-summary-type-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 6px;
}

.cr-virt-summary-group-title {
  margin: 0 0 6px;
  font-size: 13px;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: var(--cr-ink-secondary);
}

.cr-virt-summary-type-head .cr-virt-summary-group-title {
  margin-bottom: 0;
}

.cr-virt-dl {
  margin: 0;
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.cr-virt-dl-row {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  font-size: 13px;
}

.cr-virt-dl-row dt {
  color: var(--cr-ink-secondary);
}

.cr-virt-dl-row dd {
  margin: 0;
  font-weight: 600;
  color: var(--cr-ink);
  text-align: right;
}

.cr-virt-dl-sub {
  font-weight: 400;
  font-size: 11.5px;
  color: var(--cr-ink-muted);
}

/* Capacity widget */
.cr-virt-cap-list {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.cr-virt-cap-block {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px 14px;
  border-radius: var(--cr-radius);
  border: 1px solid var(--cr-border);
  background: var(--cr-surface-subtle);
}

.cr-virt-cap-block-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}

.cr-virt-cap-identity {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.cr-virt-cap-name {
  font-size: 14px;
  color: var(--cr-ink);
}

.cr-virt-cap-meta {
  display: flex;
  align-items: center;
  gap: 8px;
}

.cr-virt-poll-ts {
  font-size: 12px;
  color: var(--cr-ink-muted);
}

.cr-virt-meters-grid {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.cr-virt-cap-counts {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 18px;
  font-size: 12.5px;
  color: var(--cr-ink-secondary);
}

.cr-virt-hosts-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.cr-virt-hosts-toggle {
  align-self: flex-start;
}

.cr-virt-hosts-drawer {
  background: var(--cr-surface);
  border: 1px solid var(--cr-border);
  border-radius: var(--cr-radius-sm);
  overflow: hidden;
}

.cr-virt-compact-table th,
.cr-virt-compact-table td {
  padding: 7px 10px;
  font-size: 12.5px;
}

/* Utilization */
.cr-virt-charts-stack {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.cr-virt-chart-box {
  padding: 10px 12px;
  border-radius: var(--cr-radius);
  border: 1px solid var(--cr-border);
  background: var(--cr-surface-subtle);
}

/* Events & alarms */
.cr-virt-counters-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.cr-virt-counter-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 4px 10px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  border: 1.5px solid transparent;
}

.cr-virt-counter-pill.is-danger {
  background: var(--cr-danger-bg);
  color: var(--cr-danger-ink);
  border-color: var(--cr-danger-border);
}

.cr-virt-counter-pill.is-warning {
  background: var(--cr-warning-bg);
  color: var(--cr-warning-ink);
  border-color: var(--cr-warning-border);
}

.cr-virt-counter-pill.is-info {
  background: var(--cr-info-bg);
  color: var(--cr-info-ink);
  border-color: var(--cr-info-border);
}

.cr-virt-counter-pill.is-active {
  border-color: currentColor;
  box-shadow: 0 0 0 1px currentColor;
}

.cr-virt-alarms-box {
  padding: 8px 10px;
  border-radius: var(--cr-radius-sm);
  border: 1px solid var(--cr-warning-border);
  background: var(--cr-surface-subtle);
}

.cr-virt-subhead {
  font-size: 12px;
  font-weight: 700;
  color: var(--cr-ink-secondary);
  margin-bottom: 6px;
}

.cr-virt-search-wrap {
  position: relative;
  display: flex;
  align-items: center;
}

.cr-virt-search-icon {
  position: absolute;
  left: 10px;
  color: var(--cr-ink-muted);
  pointer-events: none;
  display: inline-grid;
  place-items: center;
}

.cr-virt-search-input {
  padding-left: 32px;
  padding-top: 6px;
  padding-bottom: 6px;
  font-size: 13px;
}

.cr-virt-event-items {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.cr-virt-event-row {
  padding: 8px 10px;
  border-radius: var(--cr-radius-sm);
  border: 1px solid var(--cr-border);
  background: var(--cr-surface-subtle);
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.cr-virt-event-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.cr-virt-event-msg {
  font-size: 13px;
  color: var(--cr-ink);
  word-break: break-word;
}

.cr-virt-event-ts {
  font-size: 11.5px;
  color: var(--cr-ink-muted);
}

.cr-virt-inline-pager {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  padding: 6px 8px 2px;
  font-size: 12px;
  color: var(--cr-ink-muted);
}

.cr-virt-pager-btns {
  display: flex;
  align-items: center;
  gap: 6px;
}

/* Potential issues */
.cr-virt-issue-rules {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.cr-virt-issue-rule {
  border: 1px solid var(--cr-border);
  border-radius: var(--cr-radius-sm);
  background: var(--cr-surface-subtle);
  overflow: hidden;
}

.cr-virt-issue-btn {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 9px 10px;
  border: 0;
  background: transparent;
  color: var(--cr-ink);
  cursor: pointer;
  text-align: left;
  font: inherit;
}

.cr-virt-issue-btn:hover {
  background: var(--cr-surface-hover);
}

.cr-virt-issue-count {
  min-width: 24px;
  height: 22px;
  padding: 0 7px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 700;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  background: var(--cr-neutral-bg);
  color: var(--cr-neutral-ink);
}

.cr-virt-issue-count.is-error {
  background: var(--cr-danger-bg);
  color: var(--cr-danger-ink);
}

.cr-virt-issue-count.is-warning {
  background: var(--cr-warning-bg);
  color: var(--cr-warning-ink);
}

.cr-virt-issue-count.is-info {
  background: var(--cr-info-bg);
  color: var(--cr-info-ink);
}

.cr-virt-issue-label-wrap {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.cr-virt-issue-code {
  font-family: var(--cr-mono);
  font-size: 11.5px;
  font-weight: 600;
  color: var(--cr-ink);
}

.cr-virt-issue-title {
  font-size: 12.5px;
  color: var(--cr-ink-secondary);
}

.cr-virt-issue-details {
  padding: 10px 12px;
  border-top: 1px solid var(--cr-border);
  background: var(--cr-surface);
}

.cr-virt-issue-subjects {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.cr-virt-issue-subject {
  padding: 7px 9px;
  border-radius: var(--cr-radius-sm);
  background: var(--cr-surface-subtle);
  border: 1px solid var(--cr-border);
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.cr-virt-issue-subject-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 12.5px;
}

.cr-virt-issue-subject-detail {
  font-size: 12px;
  color: var(--cr-ink-secondary);
}

/* Provisioned VMs table */
.cr-virt-switch-btn {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  border: 1px solid var(--cr-border-strong);
  border-radius: 999px;
  background: var(--cr-surface);
  color: var(--cr-ink);
  padding: 4px 11px 4px 6px;
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
}

.cr-virt-switch-track {
  width: 30px;
  height: 17px;
  border-radius: 999px;
  background: var(--cr-neutral-bg);
  border: 1px solid var(--cr-border-strong);
  position: relative;
  transition: background 0.14s ease;
}

.cr-virt-switch-track.is-on {
  background: var(--cr-primary);
  border-color: var(--cr-primary);
}

.cr-virt-switch-thumb {
  position: absolute;
  top: 1px;
  left: 1px;
  width: 13px;
  height: 13px;
  border-radius: 50%;
  background: #ffffff;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.25);
  transition: transform 0.14s ease;
}

.cr-virt-switch-track.is-on .cr-virt-switch-thumb {
  transform: translateX(13px);
}

.cr-virt-vms-rollup {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 22px;
  padding: 9px 14px;
  border-radius: var(--cr-radius-sm);
  background: var(--cr-surface-subtle);
  border: 1px solid var(--cr-border);
  font-size: 13px;
  color: var(--cr-ink-secondary);
}

.cr-virt-vms-rollup strong {
  color: var(--cr-ink);
}

.cr-virt-vms-toolbar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
}

.cr-virt-vm-cell {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.cr-virt-vm-badges {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.cr-virt-folder {
  font-family: var(--cr-mono);
  font-size: 12px;
  color: var(--cr-ink-secondary);
}

.cr-virt-table-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
  padding-top: 10px;
  border-top: 1px solid var(--cr-border);
  font-size: 12.5px;
  color: var(--cr-ink-muted);
}

.cr-virt-pagesize-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  margin: 0;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--cr-ink);
}

.cr-virt-pagesize-label span {
  color: var(--cr-ink);
}
</style>
