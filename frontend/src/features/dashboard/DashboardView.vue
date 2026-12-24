<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, useId, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import {
  DataTable,
  EmptyState,
  ErrorBanner,
  Icon,
  LiveIndicator,
  LoadingState,
  ShellIcon,
  StatusBadge,
  formatClock,
  t,
  useAuth,
  useApprovals,
  type DataTableColumn,
} from '../../shell'
import HomeCapacityPanel from './components/home/HomeCapacityPanel.vue'
import HomeDecisionsPanel from './components/home/HomeDecisionsPanel.vue'
import HomeJobsPanel from './components/home/HomeJobsPanel.vue'
import HomePlatformHealthPanel from './components/home/HomePlatformHealthPanel.vue'
import HomeRangesPanel from './components/home/HomeRangesPanel.vue'
import HomeRunsPanel from './components/home/HomeRunsPanel.vue'
import HomeUtilizationPanel from './components/home/HomeUtilizationPanel.vue'
import type { UtilizationRange } from '../virtualization/types'
import ActiveUsersDrawer from './components/ActiveUsersDrawer.vue'
import CapacityQuotaPanel from './components/CapacityQuotaPanel.vue'
import DashboardKpiGrid from './components/DashboardKpiGrid.vue'
import ProvisionedVmsWidget from './components/ProvisionedVmsWidget.vue'
import VirtualizationCapacityWidget from './components/VirtualizationCapacityWidget.vue'
import VpnSessionsDrawer from './components/VpnSessionsDrawer.vue'
import {
  formatCount,
  formatUtcTimestamp,
} from './formatters'
import type {
  ActivityItemView,
  DashboardIntegrationView,
  OrphanedResourceView,
  OwnerInstanceRow,
  RecentScenarioView,
} from './types'
import {
  type DashboardState,
  useDashboardState,
} from './useDashboardState'

const props = withDefaults(
  defineProps<{
    stateOverride?: DashboardState
  }>(),
  {
    stateOverride: undefined,
  },
)

const route = useRoute()
const router = useRouter()
const tenantSelectId = `cr-dash-tenant-${useId()}`

const initialRouteTenant =
  typeof route.query.tenant === 'string' ? route.query.tenant : ''

const dash: DashboardState =
  props.stateOverride ??
  useDashboardState({
    initialTenantFilter: initialRouteTenant,
  })

const summary = computed(() => dash.summary.value)
const isPlatformAdminView = computed(
  () => dash.showTenantFilter.value || Boolean(summary.value?.virtualization_capacity),
)

watch(
  () => route.query.tenant,
  (nextQueryTenant) => {
    if (props.stateOverride) return
    const val = typeof nextQueryTenant === 'string' ? nextQueryTenant : ''
    if (dash.showTenantFilter.value && val !== dash.selectedTenant.value) {
      void dash.setTenantFilter(val)
    }
  },
)

async function onTenantFilterChange(event: Event) {
  const next = (event.target as HTMLSelectElement).value
  await dash.setTenantFilter(next)
  if (!props.stateOverride) {
    const nextQuery = { ...route.query }
    if (next) nextQuery.tenant = next
    else delete nextQuery.tenant
    await router.replace({ path: route.path, query: nextQuery })
  }
}

// Direction C Home (export 04): live indicator, time range, decisions and platform truth.
const auth = useAuth()
const approvals = useApprovals()
const nowMs = ref(Date.now())
let clock: ReturnType<typeof setInterval> | null = null
onMounted(() => {
  clock = setInterval(() => (nowMs.value = Date.now()), 30_000)
})
onBeforeUnmount(() => {
  if (clock) clearInterval(clock)
})

const timeRange = ref<UtilizationRange>('24h')
const TIME_RANGES: { value: UtilizationRange; label: string }[] = [
  { value: '1h', label: '1 h' },
  { value: '24h', label: '24 h' },
  { value: '7d', label: '7 d' },
  { value: '30d', label: '30 d' },
]

const liveState = computed<'live' | 'reconnecting' | 'idle'>(() => {
  const st = dash.stream.state.value
  if (st === 'open' || st === 'connecting' || st === 'reconnecting') return 'live'
  if (st === 'error') return 'reconnecting'
  return 'idle'
})
const updatedClock = computed(() => (summary.value ? formatClock(summary.value.generated_at, true) : '—'))
const liveLabel = computed(() =>
  liveState.value === 'live' ? `Live · updated ${updatedClock.value}` : liveState.value === 'reconnecting' ? 'Reconnecting…' : `Updated ${updatedClock.value}`,
)
const panelLiveLabel = computed(() =>
  liveState.value === 'live' && summary.value ? `Live · ${formatClock(summary.value.generated_at)}` : liveLabel.value,
)

const platformList = computed(() => summary.value?.virtualization_capacity?.platforms ?? null)
const platformSummaryText = computed(() => {
  const list = platformList.value
  if (!list || list.length === 0) return null
  const sim = list.filter((p) => p.simulated).length
  const live = list.length - sim
  const parts: string[] = []
  if (live) parts.push(`${live} live ${live === 1 ? 'platform' : 'platforms'}`)
  if (sim) parts.push(`${sim} simulated`)
  return parts.join(', ')
})
const scopeText = computed(() => {
  const s = summary.value
  if (!s) return null
  if (s.scope.mode === 'platform' && !s.scope.tenant) return 'all tenants'
  return `tenant ${s.scope.tenant}`
})
const homeSubtitle = computed(() =>
  ['Operations overview', scopeText.value, platformSummaryText.value].filter(Boolean).join(' · '),
)
const canLaunch = computed(() => auth.hasPermission('reservation.create') && auth.hasPermission('range.provision'))
const canSeeUtilization = computed(
  () => auth.hasPermission('virtualization.view') && Boolean(summary.value?.virtualization_capacity),
)

// Client-side pagination states for dashboard tables (keeps DOM bounded even at 10,000+ records)
const integSearch = ref('')
const integSort = ref('name')
const integLimit = ref(10)
const integOffset = ref(0)

const ownerSearch = ref('')
const ownerSort = ref('-count')
const ownerLimit = ref(10)
const ownerOffset = ref(0)

const scnSearch = ref('')
const scnSort = ref('-updated_at')
const scnLimit = ref(10)
const scnOffset = ref(0)

const orphanSearch = ref('')
const orphanSort = ref('-reconciled_at')
const orphanLimit = ref(10)
const orphanOffset = ref(0)

const activitySearch = ref('')
const activitySort = ref('-sequence')
const activityLimit = ref(10)
const activityOffset = ref(0)

const integrationColumns: DataTableColumn<DashboardIntegrationView>[] = [
  { key: 'name', label: 'Integration', sortable: true },
  {
    key: 'kind',
    label: 'Kind / Type',
    sortable: true,
    accessor: (r) => (r.connection_type ? `${r.kind} · ${r.connection_type}` : r.kind),
  },
  { key: 'status', label: 'Status', sortable: true },
  { key: 'reason', label: 'Reason', sortable: true },
  { key: 'latency_ms', label: 'Latency', sortable: true, align: 'right' },
  { key: 'last_checked_at', label: 'Last Checked', sortable: true },
]

const ownerColumns: DataTableColumn<OwnerInstanceRow>[] = [
  { key: 'owner', label: 'Owner', sortable: true },
  { key: 'count', label: 'Live Instances', sortable: true, align: 'right' },
]

const recentScenarioColumns: DataTableColumn<RecentScenarioView>[] = [
  { key: 'title', label: 'Scenario', sortable: true },
  { key: 'status', label: 'Status', sortable: true },
  { key: 'owner', label: 'Owner', sortable: true },
  { key: 'tenant', label: 'Tenant', sortable: true },
  { key: 'updated_at', label: 'Updated', sortable: true },
]

const orphanColumns: DataTableColumn<OrphanedResourceView>[] = [
  { key: 'site', label: 'Site', sortable: true },
  { key: 'name', label: 'Resource', sortable: true },
  { key: 'kind', label: 'Kind', sortable: true },
  { key: 'reservation_id', label: 'Reservation', sortable: true },
  { key: 'range_id', label: 'Range', sortable: true },
  { key: 'tenant', label: 'Tenant', sortable: true },
  { key: 'reconciled_at', label: 'Reconciled At', sortable: true },
]

const activityColumns: DataTableColumn<ActivityItemView>[] = [
  { key: 'sequence', label: '#', sortable: true, width: '72px' },
  { key: 'timestamp', label: 'Timestamp', sortable: true },
  { key: 'actor', label: 'Actor', sortable: true },
  { key: 'action', label: 'Action', sortable: true },
  {
    key: 'subject_id',
    label: 'Subject',
    sortable: true,
    accessor: (r) => `${r.subject_type}:${r.subject_id}`,
  },
  { key: 'tenant', label: 'Tenant', sortable: true },
  { key: 'outcome', label: 'Outcome', sortable: true },
]

const orphansHeadingEl = ref<HTMLElement | null>(null)
function focusOrphansSection() {
  orphansHeadingEl.value?.scrollIntoView?.({ behavior: 'smooth', block: 'start' })
  orphansHeadingEl.value?.focus?.()
}
</script>

<template>
  <div class="cr-dash-root" data-testid="dashboard-view">
    <header class="cr-home-header">
      <div class="cr-home-titles">
        <h1>{{ t('dashboard.title') }}</h1>
        <p class="cr-home-sub">{{ homeSubtitle }}</p>
        <p v-if="summary" class="cr-home-meta">
          <span
            class="cr-home-scope"
            data-testid="dashboard-scope-badge"
          >{{
            summary.scope.mode === 'platform' && !summary.scope.tenant
              ? 'Scope: Platform'
              : `Tenant: ${summary.scope.tenant}`
          }}</span>
          <span data-testid="dashboard-generated-at">
            Snapshot {{ formatUtcTimestamp(summary.generated_at) }} · seq #{{ formatCount(summary.last_seq) }}
          </span>
        </p>
      </div>

      <div class="cr-home-controls">
        <LiveIndicator :state="liveState" :label="liveLabel" test-id="dashboard-stream-status" />

        <!-- Platform-administrator-only tenant filter (Criterion 4) -->
        <div
          v-if="dash.showTenantFilter.value"
          class="cr-home-filter"
          data-testid="dashboard-tenant-filter-wrap"
        >
          <label :for="tenantSelectId" class="cr-sr-only">{{ t('dashboard.tenantFilterLabel') }}</label>
          <Icon name="filter" :size="16" />
          <select
            :id="tenantSelectId"
            class="cr-select cr-dash-tenant-select"
            :value="dash.selectedTenant.value"
            data-testid="dashboard-tenant-filter"
            @change="onTenantFilterChange"
          >
            <option value="">{{ t('dashboard.allTenants') }}</option>
            <option
              v-for="ten in dash.availableTenants.value"
              :key="ten"
              :value="ten"
            >
              {{ ten }}
            </option>
          </select>
        </div>

        <div class="cr-segmented" role="radiogroup" aria-label="Time range" data-testid="home-time-range">
          <button
            v-for="r in TIME_RANGES"
            :key="r.value"
            type="button"
            role="radio"
            :aria-checked="timeRange === r.value"
            :tabindex="timeRange === r.value ? 0 : -1"
            @click="timeRange = r.value"
          >
            {{ r.label }}
          </button>
        </div>

        <button
          type="button"
          class="cr-btn cr-btn-ghost cr-btn-icon"
          :disabled="dash.loading.value || dash.refreshing.value"
          :aria-label="dash.refreshing.value ? 'Refreshing…' : 'Refresh'"
          :title="dash.refreshing.value ? 'Refreshing…' : 'Refresh'"
          data-testid="dashboard-refresh-btn"
          @click="dash.loadSummary()"
        >
          <Icon name="refresh" :size="16" :spin="dash.refreshing.value" />
        </button>

        <RouterLink
          v-if="canLaunch"
          to="/scenarios?status=approved"
          class="cr-btn cr-btn-primary"
          data-testid="home-launch-range"
        >
          <Icon name="rocket" :size="16" />
          Launch range
        </RouterLink>
      </div>
    </header>

    <div v-if="dash.error.value" style="margin-bottom: 18px">
      <ErrorBanner
        :error="dash.error.value"
        retryable
        @retry="dash.loadSummary()"
      />
    </div>

    <LoadingState
      v-if="dash.loading.value && !summary"
      label="Loading live operations summary…"
    />

    <template v-else-if="summary">
      <!-- Reconciliation Orphan Alert Banner -->
      <div
        v-if="summary.orphaned_resources.total > 0"
        class="cr-banner cr-banner-warning cr-dash-orphan-banner"
        role="region"
        aria-label="Reconciliation orphan alert"
        data-testid="orphan-alert-banner"
      >
        <ShellIcon name="warning" :size="19" />
        <div class="cr-dash-orphan-banner-body">
          <strong>
            {{ formatCount(summary.orphaned_resources.total) }}
            orphaned {{ summary.orphaned_resources.total === 1 ? 'resource' : 'resources' }}
            detected in last reconciliation
          </strong>
          <span v-if="summary.orphaned_resources.last_reconciled_at">
            Last reconciled {{ formatUtcTimestamp(summary.orphaned_resources.last_reconciled_at) }}.
          </span>
        </div>
        <button
          type="button"
          class="cr-btn cr-btn-sm"
          data-testid="orphan-alert-jump"
          @click="focusOrphansSection"
        >
          Inspect orphans
        </button>
      </div>

      <!-- Clean Onboarding Empty State on a fresh installation (Criterion 5) -->
      <div
        v-if="dash.isBrandNewEmpty.value"
        class="cr-card cr-dash-onboarding"
        data-testid="dashboard-onboarding-empty"
      >
        <EmptyState
          title="No scenarios or range instances provisioned yet"
          description="Author a topology in the visual designer, start from a curated template, or browse the Knowledge Center to launch your first cyber range."
          icon="dashboard"
        >
          <template #actions>
            <RouterLink to="/scenarios" class="cr-btn cr-btn-primary">
              Browse Scenarios &amp; Templates
            </RouterLink>
            <RouterLink to="/designer" class="cr-btn">
              Open Topology Designer
            </RouterLink>
            <RouterLink to="/knowledge" class="cr-btn">
              Explore Knowledge Center
            </RouterLink>
          </template>
        </EmptyState>
      </div>

      <!-- Direction C panel grid (export 04) -->
      <div class="cr-home-grid cr-home-grid-top">
        <HomeDecisionsPanel v-if="approvals.canSee.value" :now-ms="nowMs" />
        <HomeRangesPanel
          :instances="summary.instances"
          :expiring="dash.expiringInstances.value"
          :now-ms="nowMs"
          :live-label="panelLiveLabel"
          :live-state="liveState"
        />
        <HomePlatformHealthPanel :platforms="platformList" :integrations="summary.integrations.items" />
      </div>
      <div class="cr-home-grid cr-home-grid-mid" :class="{ 'is-no-chart': !canSeeUtilization }">
        <HomeCapacityPanel
          :sites="summary.capacity_and_quota.sites"
          :live-label="panelLiveLabel"
          :live-state="liveState"
        />
        <HomeUtilizationPanel v-if="canSeeUtilization" :range="timeRange" />
        <HomeJobsPanel :now-ms="nowMs" />
      </div>
      <HomeRunsPanel class="cr-home-runs" />

      <h2 class="cr-home-section-title">Operations detail</h2>

      <!-- KPI Summary Cards -->
      <DashboardKpiGrid
        :summary="summary"
        @open-vpn-drawer="dash.openDrawer('vpn')"
        @open-users-drawer="dash.openDrawer('users')"
      />

      <!-- Amendment A4.5 Widget 1: Virtualization capacity (platform administrators only) -->
      <VirtualizationCapacityWidget
        v-if="summary.virtualization_capacity"
        :capacity="summary.virtualization_capacity"
      />

      <!-- Amendment A4.5 Widget 2: Provisioned VMs (hidden only when may_view === false) -->
      <ProvisionedVmsWidget
        v-if="summary.provisioned_vms && summary.provisioned_vms.may_view"
        :vms="summary.provisioned_vms"
        :is-platform-admin="isPlatformAdminView"
        :selected-tenant="dash.selectedTenant.value"
      />

      <!-- Operational Attention Panels: Expiring within 24h & Failed Instances -->
      <div class="cr-dash-two-col">
        <section
          class="cr-card cr-dash-section"
          aria-labelledby="cr-dash-expiring-heading"
          data-testid="expiring-instances-panel"
        >
          <div class="cr-dash-section-head">
            <div>
              <h2 id="cr-dash-expiring-heading" class="cr-dash-section-title">
                Instances Expiring Within 24h
              </h2>
              <p class="cr-dash-section-desc">
                Reservations approaching window completion that may need extension or closeout.
              </p>
            </div>
            <div class="cr-dash-head-actions">
              <StatusBadge
                :status="summary.instances.expiring_within_24h > 0 ? 'expiring' : 'healthy'"
                :tone="summary.instances.expiring_within_24h > 0 ? 'warning' : 'success'"
                :label="`${formatCount(summary.instances.expiring_within_24h)} expiring`"
                data-testid="expiring-instances-count"
              />
              <RouterLink
                to="/instances?expiring_within_minutes=1440"
                class="cr-btn cr-btn-sm"
                data-testid="expiring-instances-link"
              >
                Filtered list →
              </RouterLink>
            </div>
          </div>

          <ul
            v-if="dash.expiringInstances.value.length > 0"
            class="cr-dash-compact-list"
            data-testid="expiring-instances-list"
          >
            <li
              v-for="inst in dash.expiringInstances.value"
              :key="inst.id"
              class="cr-dash-compact-item"
            >
              <div class="cr-dash-compact-main">
                <RouterLink
                  :to="`/instances/${encodeURIComponent(inst.id)}`"
                  class="cr-dash-item-link"
                >
                  {{ inst.title || inst.id }}
                </RouterLink>
                <span class="cr-dash-muted">Owner: {{ inst.owner }}</span>
              </div>
              <div class="cr-dash-compact-meta">
                <StatusBadge :status="inst.state" />
                <span class="cr-dash-ts">{{ formatUtcTimestamp(inst.expires_at) }}</span>
              </div>
            </li>
          </ul>
          <p v-else class="cr-dash-calm-note">
            <template v-if="summary.instances.expiring_within_24h === 0">
              No active instances are scheduled to expire in the next 24 hours.
            </template>
            <template v-else>
              {{ formatCount(summary.instances.expiring_within_24h) }}
              {{ summary.instances.expiring_within_24h === 1 ? 'instance expires' : 'instances expire' }}
              within 24 hours — open the filtered fleet list to inspect or extend reservations.
            </template>
          </p>
        </section>

        <section
          class="cr-card cr-dash-section"
          aria-labelledby="cr-dash-failed-heading"
          data-testid="failed-instances-panel"
        >
          <div class="cr-dash-section-head">
            <div>
              <h2 id="cr-dash-failed-heading" class="cr-dash-section-title">
                Failed &amp; Exception Instances
              </h2>
              <p class="cr-dash-section-desc">
                Instances in failed, invalid, or stopped states requiring redeploy or teardown.
              </p>
            </div>
            <div class="cr-dash-head-actions">
              <StatusBadge
                :status="summary.instances.failed > 0 ? 'failed' : 'healthy'"
                :tone="summary.instances.failed > 0 ? 'danger' : 'success'"
                :label="`${formatCount(summary.instances.failed)} failed`"
                data-testid="failed-instances-count"
              />
              <RouterLink
                to="/instances?state=failed"
                class="cr-btn cr-btn-sm"
                data-testid="failed-instances-link"
              >
                Filtered list →
              </RouterLink>
            </div>
          </div>

          <ul
            v-if="dash.failedInstances.value.length > 0"
            class="cr-dash-compact-list"
            data-testid="failed-instances-list"
          >
            <li
              v-for="inst in dash.failedInstances.value"
              :key="inst.id"
              class="cr-dash-compact-item"
            >
              <div class="cr-dash-compact-main">
                <RouterLink
                  :to="`/instances/${encodeURIComponent(inst.id)}`"
                  class="cr-dash-item-link"
                >
                  {{ inst.title || inst.id }}
                </RouterLink>
                <span class="cr-dash-muted">Owner: {{ inst.owner }}</span>
              </div>
              <div class="cr-dash-compact-meta">
                <StatusBadge :status="inst.state" />
                <span class="cr-dash-ts">{{ formatUtcTimestamp(inst.updated_at) }}</span>
              </div>
            </li>
          </ul>
          <p v-else class="cr-dash-calm-note">
            <template v-if="summary.instances.failed === 0">
              Zero failed instances across the visible fleet.
            </template>
            <template v-else>
              {{ formatCount(summary.instances.failed) }}
              {{ summary.instances.failed === 1 ? 'instance requires' : 'instances require' }}
              operator attention — open the filtered fleet list for step diagnostics.
            </template>
          </p>
        </section>
      </div>

      <!-- Capacity & Quota per Tenant (+ Site Capacity on unfiltered platform view) -->
      <CapacityQuotaPanel :rollup="summary.capacity_and_quota" />

      <!-- Integration Health Roll-up Table -->
      <section
        class="cr-card cr-dash-section"
        aria-labelledby="cr-dash-integrations-heading"
        data-testid="integration-health-panel"
      >
        <div class="cr-dash-section-head">
          <div>
            <h2 id="cr-dash-integrations-heading" class="cr-dash-section-title">
              Integration Health Roll-up
            </h2>
            <p class="cr-dash-section-desc">
              Scheduled probe status across connections and platform subsystems.
            </p>
          </div>
          <div class="cr-dash-head-actions">
            <StatusBadge status="healthy" :label="`${formatCount(summary.integrations.healthy)} healthy`" />
            <StatusBadge
              v-if="summary.integrations.degraded > 0"
              status="degraded"
              :label="`${formatCount(summary.integrations.degraded)} degraded`"
            />
            <StatusBadge
              v-if="summary.integrations.down > 0"
              status="down"
              :label="`${formatCount(summary.integrations.down)} down`"
            />
            <StatusBadge
              v-if="summary.integrations.in_maintenance > 0"
              status="neutral"
              tone="neutral"
              :label="`${formatCount(summary.integrations.in_maintenance)} maintenance`"
              :dot="false"
            />
            <RouterLink to="/admin/health" class="cr-btn cr-btn-sm">
              Open Health Board →
            </RouterLink>
          </div>
        </div>

        <DataTable
          :columns="integrationColumns"
          :items="summary.integrations.items"
          :search="integSearch"
          :sort="integSort"
          :limit="integLimit"
          :offset="integOffset"
          client-side
          searchable
          search-placeholder="Filter integrations by name, kind, status, or reason…"
          empty-title="No integrations reported"
          empty-description="Saved connections and subsystem health probes appear here."
          caption="Integration health probes"
          @update:search="integSearch = $event"
          @update:sort="integSort = $event"
          @update:limit="integLimit = $event"
          @update:offset="integOffset = $event"
        >
          <template #cell-status="{ row }">
            <div style="display: inline-flex; align-items: center; gap: 6px; flex-wrap: wrap">
              <StatusBadge :status="row.status" />
              <StatusBadge
                v-if="row.maintenance"
                status="neutral"
                tone="neutral"
                label="Maintenance"
                :dot="false"
              />
            </div>
          </template>

          <template #cell-reason="{ row }">
            <code class="cr-dash-code">{{ row.reason || 'ok' }}</code>
          </template>

          <template #cell-latency_ms="{ row }">
            <span class="cr-dash-num">{{ formatCount(row.latency_ms) }} ms</span>
          </template>

          <template #cell-last_checked_at="{ row }">
            <span class="cr-dash-ts">{{ formatUtcTimestamp(row.last_checked_at) }}</span>
          </template>
        </DataTable>
      </section>

      <!-- Two-Column Row: Recently Changed Scenarios & Instances by Owner/State -->
      <div class="cr-dash-two-col">
        <section
          class="cr-card cr-dash-section"
          aria-labelledby="cr-dash-recent-scn-heading"
          data-testid="recent-scenarios-panel"
        >
          <div class="cr-dash-section-head">
            <div>
              <h2 id="cr-dash-recent-scn-heading" class="cr-dash-section-title">
                Recently Changed Scenarios
              </h2>
              <p class="cr-dash-section-desc">
                {{ formatCount(summary.scenarios.recently_changed_count) }} updated in the last 24 hours.
              </p>
            </div>
            <RouterLink to="/scenarios" class="cr-btn cr-btn-sm">
              All Scenarios →
            </RouterLink>
          </div>

          <DataTable
            :columns="recentScenarioColumns"
            :items="summary.scenarios.recently_changed"
            :search="scnSearch"
            :sort="scnSort"
            :limit="scnLimit"
            :offset="scnOffset"
            client-side
            searchable
            search-placeholder="Filter recent scenarios…"
            empty-title="No recent scenario changes"
            empty-description="Scenarios modified within the configured window appear here."
            caption="Recently changed scenarios"
            @update:search="scnSearch = $event"
            @update:sort="scnSort = $event"
            @update:limit="scnLimit = $event"
            @update:offset="scnOffset = $event"
          >
            <template #cell-title="{ row }">
              <RouterLink
                :to="`/scenarios/${encodeURIComponent(row.id)}`"
                class="cr-dash-item-link"
              >
                {{ row.title }}
              </RouterLink>
            </template>

            <template #cell-status="{ row }">
              <StatusBadge :status="row.status" />
            </template>

            <template #cell-updated_at="{ row }">
              <span class="cr-dash-ts">{{ formatUtcTimestamp(row.updated_at) }}</span>
            </template>
          </DataTable>
        </section>

        <section
          class="cr-card cr-dash-section"
          aria-labelledby="cr-dash-owners-heading"
          data-testid="instances-breakdown-panel"
        >
          <div class="cr-dash-section-head">
            <div>
              <h2 id="cr-dash-owners-heading" class="cr-dash-section-title">
                Fleet Distribution by State &amp; Owner
              </h2>
              <p class="cr-dash-section-desc">
                {{ formatCount(summary.instances.total) }} live instances across
                {{ formatCount(dash.ownerInstanceRows.value.length) }} owners.
              </p>
            </div>
            <RouterLink to="/instances" class="cr-btn cr-btn-sm">
              All Instances →
            </RouterLink>
          </div>

          <div
            v-if="dash.stateInstanceRows.value.length > 0"
            class="cr-dash-pill-row"
            style="margin-bottom: 12px"
          >
            <RouterLink
              v-for="st in dash.stateInstanceRows.value"
              :key="st.state"
              :to="`/instances?state=${encodeURIComponent(st.state)}`"
              class="cr-dash-pill-link"
              :data-testid="`fleet-state-pill-${st.state}`"
            >
              <StatusBadge :status="st.state" :dot="false" />
              <span class="cr-dash-pill-num">{{ formatCount(st.count) }}</span>
            </RouterLink>
          </div>

          <DataTable
            :columns="ownerColumns"
            :items="dash.ownerInstanceRows.value"
            row-key="owner"
            :search="ownerSearch"
            :sort="ownerSort"
            :limit="ownerLimit"
            :offset="ownerOffset"
            client-side
            searchable
            search-placeholder="Filter owners…"
            empty-title="No active instance owners"
            empty-description="Owner counts populate automatically when instances are live."
            caption="Instances grouped by owner"
            @update:search="ownerSearch = $event"
            @update:sort="ownerSort = $event"
            @update:limit="ownerLimit = $event"
            @update:offset="ownerOffset = $event"
          >
            <template #cell-owner="{ row }">
              <RouterLink
                :to="`/instances?owner=${encodeURIComponent(row.owner)}`"
                class="cr-dash-item-link"
              >
                {{ row.owner }}
              </RouterLink>
            </template>

            <template #cell-count="{ row }">
              <span class="cr-dash-num">{{ formatCount(row.count) }}</span>
            </template>
          </DataTable>
        </section>
      </div>

      <!-- Orphaned Resources from Last Reconciliation -->
      <section
        class="cr-card cr-dash-section"
        aria-labelledby="cr-dash-orphans-heading"
        data-testid="orphaned-resources-panel"
      >
        <div class="cr-dash-section-head">
          <div>
            <h2
              id="cr-dash-orphans-heading"
              ref="orphansHeadingEl"
              tabindex="-1"
              class="cr-dash-section-title"
            >
              Orphaned Resources (Last Reconciliation)
            </h2>
            <p class="cr-dash-section-desc">
              <template v-if="summary.orphaned_resources.last_reconciled_at">
                Last reconciliation recorded at {{ formatUtcTimestamp(summary.orphaned_resources.last_reconciled_at) }}.
              </template>
              <template v-else>
                No reconciliation snapshot recorded yet.
              </template>
            </p>
          </div>
          <StatusBadge
            :status="summary.orphaned_resources.total > 0 ? 'warning' : 'healthy'"
            :tone="summary.orphaned_resources.total > 0 ? 'warning' : 'success'"
            :label="`${formatCount(summary.orphaned_resources.total)} orphaned`"
            data-testid="orphaned-resources-total"
          />
        </div>

        <DataTable
          :columns="orphanColumns"
          :items="summary.orphaned_resources.items"
          :row-key="(r) => `${r.site}:${r.resource_id}`"
          :search="orphanSearch"
          :sort="orphanSort"
          :limit="orphanLimit"
          :offset="orphanOffset"
          client-side
          searchable
          search-placeholder="Filter orphaned resources by site, resource, or reservation…"
          empty-title="Zero orphaned resources"
          empty-description="Provider inventory matches recorded reservation manifests."
          caption="Orphaned resources from last reconciliation"
          @update:search="orphanSearch = $event"
          @update:sort="orphanSort = $event"
          @update:limit="orphanLimit = $event"
          @update:offset="orphanOffset = $event"
        >
          <template #cell-name="{ row }">
            <div>
              <strong>{{ row.name }}</strong>
              <div class="cr-dash-muted" style="font-family: var(--cr-mono); font-size: 11.5px">
                {{ row.resource_id }}
              </div>
            </div>
          </template>

          <template #cell-reconciled_at="{ row }">
            <span class="cr-dash-ts">{{ formatUtcTimestamp(row.reconciled_at) }}</span>
          </template>
        </DataTable>
      </section>

      <!-- Permission-Scoped Recent Activity Feed from Audit Trail -->
      <section
        class="cr-card cr-dash-section"
        aria-labelledby="cr-dash-activity-heading"
        data-testid="recent-activity-panel"
      >
        <div class="cr-dash-section-head">
          <div>
            <h2 id="cr-dash-activity-heading" class="cr-dash-section-title">
              Recent Audit Activity
            </h2>
            <p class="cr-dash-section-desc">
              Append-only hash-chained operational events scoped to your tenant and permissions.
            </p>
          </div>
          <div v-if="summary.recent_activity.may_view" class="cr-dash-head-actions">
            <StatusBadge
              status="info"
              tone="info"
              :label="`${formatCount(summary.recent_activity.total)} total events`"
              :dot="false"
              data-testid="recent-activity-total"
            />
            <RouterLink to="/admin/audit" class="cr-btn cr-btn-sm" data-testid="recent-activity-link">
              Audit Log →
            </RouterLink>
          </div>
        </div>

        <div
          v-if="!summary.recent_activity.may_view"
          class="cr-dash-restricted-box"
          data-testid="recent-activity-restricted"
        >
          <ShellIcon name="lock" :size="18" />
          <div>
            <strong>Audit activity requires <code>audit.view</code></strong>
            <p class="cr-dash-muted" style="margin: 2px 0 0">
              Your current role can view live operational figures, while detailed audit trail entries stay restricted to authorised auditors and administrators.
            </p>
          </div>
        </div>

        <DataTable
          v-else
          :columns="activityColumns"
          :items="summary.recent_activity.items"
          row-key="id"
          :search="activitySearch"
          :sort="activitySort"
          :limit="activityLimit"
          :offset="activityOffset"
          client-side
          searchable
          search-placeholder="Filter recent activity by actor, action, subject, or outcome…"
          empty-title="No recent activity recorded"
          empty-description="State-changing operations across scenarios, instances, and administration appear here."
          caption="Recent audit activity"
          @update:search="activitySearch = $event"
          @update:sort="activitySort = $event"
          @update:limit="activityLimit = $event"
          @update:offset="activityOffset = $event"
        >
          <template #cell-sequence="{ row }">
            <span class="cr-dash-num">#{{ formatCount(row.sequence) }}</span>
          </template>

          <template #cell-timestamp="{ row }">
            <span class="cr-dash-ts">{{ formatUtcTimestamp(row.timestamp) }}</span>
          </template>

          <template #cell-action="{ row }">
            <code class="cr-dash-code">{{ row.action }}</code>
          </template>

          <template #cell-subject_id="{ row }">
            <span class="cr-dash-mono-inline">{{ row.subject_type }}:{{ row.subject_id }}</span>
          </template>

          <template #cell-outcome="{ row }">
            <StatusBadge :status="row.outcome" />
          </template>
        </DataTable>
      </section>

      <!-- Drill-Down Drawers (Criterion 3) -->
      <VpnSessionsDrawer
        :open="dash.activeDrawer.value === 'vpn'"
        :vpn="summary.vpn"
        @close="dash.closeDrawer()"
      />

      <ActiveUsersDrawer
        :open="dash.activeDrawer.value === 'users'"
        :active-users="summary.active_users"
        @close="dash.closeDrawer()"
      />
    </template>
  </div>
</template>

<style>
.cr-dash-root {
  display: flex;
  flex-direction: column;
  gap: 20px;
  max-width: 1680px;
  margin: 0 auto;
}

.cr-dash-header {
  flex-wrap: wrap;
  margin-bottom: 0;
}

.cr-dash-title-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  margin-bottom: 4px;
}

.cr-dash-title-row h1 {
  margin: 0;
}

.cr-dash-generated {
  font-size: 12px !important;
  margin-top: 4px !important;
  font-variant-numeric: tabular-nums;
}

.cr-dash-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}

.cr-dash-filter-box {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  background: var(--cr-surface);
  border: 1px solid var(--cr-border-strong);
  border-radius: 8px;
  padding: 4px 10px;
}

.cr-dash-filter-label {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--cr-ink-secondary);
  white-space: nowrap;
  margin: 0;
}

.cr-dash-tenant-select {
  width: auto;
  min-width: 150px;
  border: 0;
  padding: 3px 6px;
  font-size: 13px;
  font-weight: 600;
  background: transparent;
}

.cr-dash-orphan-banner {
  align-items: center;
}

.cr-dash-orphan-banner-body {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.cr-dash-onboarding {
  padding: 10px 16px;
}

.cr-dash-kpi-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(295px, 1fr));
  gap: 16px;
}

.cr-dash-tile {
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  gap: 12px;
  min-width: 0;
}

.cr-dash-tile-head {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}

.cr-dash-tile-titles {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
}

.cr-dash-tile-label {
  margin: 0;
  font-size: 14px;
  font-weight: 650;
  color: var(--cr-ink);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.cr-dash-tile-sub {
  font-size: 12px;
  color: var(--cr-ink-muted);
  font-variant-numeric: tabular-nums;
}

.cr-dash-tile-metric {
  display: flex;
  align-items: baseline;
  min-width: 0;
}

.cr-dash-figure-link,
.cr-dash-figure-btn {
  display: inline-flex;
  align-items: baseline;
  gap: 8px;
  text-decoration: none;
  color: var(--cr-ink);
  background: transparent;
  border: 0;
  padding: 2px 4px;
  margin: -2px -4px;
  border-radius: 6px;
  cursor: pointer;
  max-width: 100%;
  font-family: inherit;
}

.cr-dash-figure-link:hover,
.cr-dash-figure-btn:hover {
  color: var(--cr-primary);
  background: var(--cr-surface-subtle);
}

.cr-dash-figure {
  font-size: 28px;
  font-weight: 750;
  line-height: 1.1;
  letter-spacing: -0.02em;
  font-variant-numeric: tabular-nums;
}

.cr-dash-figure-denom {
  font-size: 13.5px;
  font-weight: 550;
  color: var(--cr-ink-muted);
  font-variant-numeric: tabular-nums;
}

.cr-dash-compact-pill {
  font-size: 11.5px;
  font-weight: 650;
  padding: 2px 7px;
  border-radius: 999px;
  background: var(--cr-info-bg);
  color: var(--cr-info-ink);
  border: 1px solid var(--cr-info-border);
}

.cr-dash-pill-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.cr-dash-pill-link {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 7px 2px 3px;
  border-radius: 999px;
  border: 1px solid var(--cr-border);
  background: var(--cr-surface-subtle);
  text-decoration: none;
  color: var(--cr-ink);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.cr-dash-pill-link:hover {
  border-color: var(--cr-primary);
  background: var(--cr-surface-hover);
}

.cr-dash-pill-num {
  font-weight: 650;
  padding-right: 2px;
}

.cr-dash-stat-chip {
  display: inline-flex;
  align-items: center;
  padding: 3px 9px;
  border-radius: 999px;
  background: var(--cr-surface-subtle);
  border: 1px solid var(--cr-border);
  font-size: 12px;
  font-weight: 600;
  color: var(--cr-ink-secondary);
  font-variant-numeric: tabular-nums;
}

.cr-dash-two-col {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(420px, 1fr));
  gap: 16px;
}

@media (max-width: 920px) {
  .cr-dash-two-col {
    grid-template-columns: 1fr;
  }
}

.cr-dash-section {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-width: 0;
}

.cr-dash-section-head {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.cr-dash-section-title {
  margin: 0;
  font-size: 16px;
  font-weight: 700;
  color: var(--cr-ink);
}

.cr-dash-section-desc {
  margin: 3px 0 0;
  font-size: 13px;
  color: var(--cr-ink-muted);
}

.cr-dash-head-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.cr-dash-compact-list {
  list-style: none;
  padding: 0;
  margin: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.cr-dash-compact-item {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 9px 12px;
  border-radius: 8px;
  border: 1px solid var(--cr-border);
  background: var(--cr-surface-subtle);
}

.cr-dash-compact-main {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.cr-dash-compact-meta {
  display: flex;
  align-items: center;
  gap: 8px;
}

.cr-dash-item-link {
  color: var(--cr-ink);
  font-weight: 600;
  text-decoration: underline;
  text-underline-offset: 2px;
}

.cr-dash-item-link:hover {
  color: var(--cr-primary);
}

.cr-dash-calm-note {
  margin: 0;
  padding: 12px 14px;
  border-radius: 8px;
  background: var(--cr-surface-subtle);
  border: 1px solid var(--cr-border);
  color: var(--cr-ink-secondary);
  font-size: 13px;
}

.cr-dash-quota-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(300px, 1fr));
  gap: 14px;
}

.cr-dash-quota-card {
  border: 1px solid var(--cr-border);
  border-radius: 10px;
  padding: 14px 16px;
  background: var(--cr-surface-subtle);
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.cr-dash-quota-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.cr-dash-quota-tenant {
  margin: 0;
  font-size: 14.5px;
  font-weight: 700;
  color: var(--cr-ink);
}

.cr-dash-gauge-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.cr-dash-gauge-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.cr-dash-gauge-meta {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  font-size: 12.5px;
  font-variant-numeric: tabular-nums;
}

.cr-dash-gauge-label {
  font-weight: 600;
  color: var(--cr-ink-secondary);
}

.cr-dash-gauge-values {
  color: var(--cr-ink);
}

.cr-dash-pct {
  margin-left: 4px;
  font-weight: 600;
  color: var(--cr-ink-secondary);
}

.cr-dash-progress-track {
  height: 8px;
  width: 100%;
  border-radius: 999px;
  background: var(--cr-neutral-bg);
  border: 1px solid var(--cr-border);
  overflow: hidden;
}

.cr-dash-progress-fill {
  height: 100%;
  border-radius: 999px;
  transition: width 0.2s ease;
}

.cr-dash-progress-fill.tone-success {
  background: var(--cr-success-ink);
}

.cr-dash-progress-fill.tone-warning {
  background: #b87503;
}

.cr-dash-progress-fill.tone-danger {
  background: var(--cr-danger);
}

.cr-dash-progress-fill.tone-info {
  background: var(--cr-info-ink);
}

.cr-dash-quota-extra {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  padding-top: 8px;
  border-top: 1px solid var(--cr-border);
  font-size: 12px;
  color: var(--cr-ink-muted);
  font-variant-numeric: tabular-nums;
}

.cr-dash-sites-block {
  margin-top: 6px;
  padding-top: 14px;
  border-top: 1px solid var(--cr-border);
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.cr-dash-subsection-title {
  margin: 0;
  font-size: 14px;
  font-weight: 650;
  color: var(--cr-ink);
}

.cr-dash-restricted-box {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 14px 16px;
  border-radius: 10px;
  border: 1px solid var(--cr-border);
  background: var(--cr-surface-subtle);
  color: var(--cr-ink);
  font-size: 13.5px;
}

.cr-dash-code {
  font-family: var(--cr-mono);
  font-size: 12px;
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--cr-neutral-bg);
  color: var(--cr-neutral-ink);
}

.cr-dash-mono-link {
  font-family: var(--cr-mono);
  font-size: 12.5px;
  color: var(--cr-ink);
  font-weight: 600;
}

.cr-dash-mono-inline {
  font-family: var(--cr-mono);
  font-size: 12px;
}

.cr-dash-ts,
.cr-dash-num {
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  font-size: 12.5px;
}

.cr-dash-muted {
  color: var(--cr-ink-muted);
  font-size: 12.5px;
}

.cr-dash-root .cr-table-footer label,
.cr-drawer .cr-table-footer label {
  color: var(--cr-ink-secondary);
}

/* Amendment A4.5 Virtualization Capacity & Provisioned VMs Widgets (T80) */
.cr-dash-virt-title-group {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.cr-dash-virt-notice {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 11px 14px;
  border-radius: 9px;
  border: 1px solid var(--cr-border);
  background: var(--cr-surface-subtle);
  color: var(--cr-ink);
  font-size: 13px;
}

.cr-dash-virt-notice-warning {
  background: var(--cr-warning-bg);
  color: var(--cr-warning-ink);
  border-color: var(--cr-warning-border);
}

.cr-dash-virt-notice-warning .cr-dash-item-link {
  color: var(--cr-warning-ink);
}

.cr-dash-virt-notice-body {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.cr-dash-virt-platform-list {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.cr-dash-virt-platform-card {
  border: 1px solid var(--cr-border);
  border-radius: 10px;
  padding: 14px 16px;
  background: var(--cr-surface-subtle);
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.cr-dash-virt-platform-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.cr-dash-virt-platform-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.cr-dash-virt-platform-name {
  margin: 0;
  font-size: 14.5px;
  font-weight: 700;
  color: var(--cr-ink);
}

.cr-dash-virt-meters {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(250px, 1fr));
  gap: 14px;
}

.cr-dash-virt-meter-cell {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--cr-surface);
  border: 1px solid var(--cr-border);
  min-width: 0;
}

.cr-dash-virt-summary-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding-top: 4px;
  font-size: 13px;
  color: var(--cr-ink);
  font-variant-numeric: tabular-nums;
}

.cr-dash-virt-summary-stats {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.cr-dash-virt-hosts-toggle {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}

.cr-dash-virt-hosts-panel {
  margin-top: 2px;
}

.cr-dash-prov-totals {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-top: 6px;
}

.cr-dash-vm-cell {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.cr-dash-vm-name {
  font-weight: 650;
  color: var(--cr-ink);
}

.cr-dash-switch-wrap {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.cr-dash-switch-label {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--cr-ink-secondary);
}

.cr-dash-switch {
  display: inline-flex;
  align-items: center;
  background: transparent;
  border: 0;
  padding: 2px;
  cursor: pointer;
  border-radius: 999px;
}

.cr-dash-switch-track {
  position: relative;
  display: inline-block;
  width: 36px;
  height: 20px;
  border-radius: 999px;
  background: var(--cr-neutral-bg);
  border: 1.5px solid var(--cr-border-strong);
  transition: background 0.15s ease, border-color 0.15s ease;
}

.cr-dash-switch-thumb {
  position: absolute;
  top: 2px;
  left: 2px;
  width: 13px;
  height: 13px;
  border-radius: 50%;
  background: var(--cr-ink-secondary);
  transition: transform 0.15s ease, background 0.15s ease;
}

.cr-dash-switch.is-on .cr-dash-switch-track {
  background: var(--cr-primary);
  border-color: var(--cr-primary);
}

.cr-dash-switch.is-on .cr-dash-switch-thumb {
  background: var(--cr-primary-ink);
  transform: translateX(16px);
}
</style>

<style src="./home.css"></style>
