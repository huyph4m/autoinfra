<script setup lang="ts">
import { computed, ref, useId } from 'vue'
import { RouterLink } from 'vue-router'
import { MeterBar, ShellIcon, StatusBadge, type BadgeTone } from '../../../shell'
import {
  buildPlatformCapacityMeters,
  formatCount,
  formatDurationSeconds,
  formatHostState,
  formatPercent,
  formatPlatformKindLabel,
  formatUtcTimestamp,
  hostViewToCapacityRow,
} from '../formatters'
import type { CapacityHostRow, CapacityPlatformItem } from '../types'
import type { PlatformHostPageState } from '../useVirtualizationState'

const props = withDefaults(
  defineProps<{
    platforms: readonly CapacityPlatformItem[]
    status?: string
    monitoringEnabled?: boolean
    simulated?: boolean
    expandedPlatformIds?: readonly string[]
    hostPagesByPlatform?: Readonly<Record<string, PlatformHostPageState>>
    showOpenLink?: boolean
    tenantFilter?: string
  }>(),
  {
    status: 'ok',
    monitoringEnabled: true,
    simulated: false,
    expandedPlatformIds: undefined,
    hostPagesByPlatform: undefined,
    showOpenLink: false,
    tenantFilter: '',
  },
)

const emit = defineEmits<{
  'toggle-hosts': [platformId: string]
  'page-hosts': [platformId: string, offset: number, limit: number]
  'select-platform': [platformId: string]
}>()

const headingId = `cr-virt-cap-h-${useId()}`
const localExpanded = ref<Set<string>>(new Set())
const localClientPages = ref<Record<string, { offset: number; limit: number }>>({})

const anySimulated = computed(
  () => props.simulated || (props.platforms.length > 0 && props.platforms.every((p) => p.simulated)),
)

function isExpanded(platformId: string): boolean {
  if (props.expandedPlatformIds !== undefined) {
    return props.expandedPlatformIds.includes(platformId)
  }
  return localExpanded.value.has(platformId)
}

function onToggleHosts(platformId: string) {
  if (props.expandedPlatformIds === undefined) {
    const next = new Set(localExpanded.value)
    if (next.has(platformId)) next.delete(platformId)
    else next.add(platformId)
    localExpanded.value = next
  }
  emit('toggle-hosts', platformId)
}

function statusTone(status: string): BadgeTone {
  switch (status) {
    case 'ok':
    case 'connected':
      return 'success'
    case 'stale':
    case 'maintenance':
      return 'warning'
    case 'unreachable':
    case 'auth_failed':
    case 'disconnected':
    case 'not_responding':
      return 'danger'
    default:
      return 'neutral'
  }
}

function isDegradedStatus(status: string): boolean {
  return status === 'stale' || status === 'unreachable' || status === 'auth_failed'
}

function openPlatformHref(platformId?: string): string {
  const params = new URLSearchParams()
  if (platformId) params.set('platform', platformId)
  if (props.tenantFilter) params.set('tenant', props.tenantFilter)
  const qs = params.toString()
  return qs ? `/virtualization?${qs}` : '/virtualization'
}

interface ResolvedHostPage {
  rows: CapacityHostRow[]
  total: number
  limit: number
  offset: number
  loading: boolean
}

function resolveHostPage(platform: CapacityPlatformItem): ResolvedHostPage {
  const serverPage = props.hostPagesByPlatform?.[platform.platform_id]
  if (serverPage) {
    return {
      rows: serverPage.items.map(hostViewToCapacityRow),
      total: serverPage.total,
      limit: serverPage.limit,
      offset: serverPage.offset,
      loading: serverPage.loading,
    }
  }
  const allHosts = platform.hosts ?? []
  const paging = localClientPages.value[platform.platform_id] ?? { offset: 0, limit: 10 }
  return {
    rows: allHosts.slice(paging.offset, paging.offset + paging.limit),
    total: allHosts.length,
    limit: paging.limit,
    offset: paging.offset,
    loading: false,
  }
}

function changeHostPage(platform: CapacityPlatformItem, nextOffset: number, nextLimit?: number) {
  const current = resolveHostPage(platform)
  const limit = nextLimit ?? current.limit
  const offset = Math.max(0, nextOffset)
  if (props.hostPagesByPlatform) {
    emit('page-hosts', platform.platform_id, offset, limit)
  } else {
    localClientPages.value = {
      ...localClientPages.value,
      [platform.platform_id]: { offset, limit },
    }
  }
}
</script>

<template>
  <section
    class="cr-card cr-virt-panel"
    :aria-labelledby="headingId"
    data-testid="virt-capacity-panel"
  >
    <div class="cr-virt-panel-head">
      <div class="cr-virt-panel-title-wrap">
        <ShellIcon name="virtualization" :size="17" />
        <h2 :id="headingId" class="cr-virt-panel-title">Virtualization capacity</h2>
        <StatusBadge
          v-if="anySimulated"
          status="simulated"
          label="Simulated"
          data-testid="virt-capacity-simulated-badge"
        />
      </div>
      <RouterLink
        v-if="showOpenLink"
        :to="openPlatformHref()"
        class="cr-btn cr-btn-sm"
        data-testid="virt-capacity-open-link"
      >
        Open virtualization →
      </RouterLink>
    </div>

    <p v-if="platforms.length === 0" class="cr-virt-empty-note" data-testid="virt-capacity-empty">
      No virtualization platform capacity records match the current scope.
    </p>

    <div v-else class="cr-virt-cap-list">
      <article
        v-for="p in platforms"
        :key="p.platform_id"
        class="cr-virt-cap-block"
        :data-testid="`capacity-platform-${p.platform_id}`"
      >
        <div class="cr-virt-cap-block-head">
          <div class="cr-virt-cap-identity">
            <strong class="cr-virt-cap-name">{{ p.name }}</strong>
            <StatusBadge
              :status="p.status"
              :tone="statusTone(p.status)"
              :data-testid="`capacity-status-${p.platform_id}`"
            />
            <span v-if="!p.simulated" class="cr-virt-kind-tag">{{ formatPlatformKindLabel(p.kind) }}</span>
            <StatusBadge
              v-if="p.simulated"
              status="simulated"
              label="Simulated"
              :data-testid="`capacity-simulated-${p.platform_id}`"
            />
          </div>
          <div class="cr-virt-cap-meta">
            <span
              class="cr-virt-poll-ts"
              :data-testid="`capacity-last-poll-${p.platform_id}`"
            >
              Last poll: {{ formatUtcTimestamp(p.last_poll_at) }}
            </span>
            <RouterLink
              v-if="showOpenLink"
              :to="openPlatformHref(p.platform_id)"
              class="cr-btn cr-btn-sm"
              :data-testid="`capacity-open-platform-${p.platform_id}`"
            >
              Open →
            </RouterLink>
          </div>
        </div>

        <div
          v-if="isDegradedStatus(p.status)"
          class="cr-banner"
          :class="p.status === 'stale' ? 'cr-banner-warning' : 'cr-banner-danger'"
          :data-testid="`capacity-last-good-poll-${p.platform_id}`"
        >
          <ShellIcon :name="p.status === 'stale' ? 'warning' : 'error'" :size="16" />
          <div>
            <strong>
              Platform is {{ p.status === 'auth_failed' ? 'authentication failed' : p.status }}.
            </strong>
            <span>
              Last good poll: {{ formatUtcTimestamp(p.last_good_poll_at) }}
              <template v-if="p.last_error_code">
                · code <code>{{ p.last_error_code }}</code>
              </template>
            </span>
          </div>
        </div>

        <p
          v-if="!p.has_data"
          class="cr-virt-empty-note"
          :data-testid="`capacity-no-data-${p.platform_id}`"
        >
          No snapshot data collected yet for {{ p.name }}. Capacity meters appear after the first read-only poll.
        </p>

        <template v-else>
          <div class="cr-virt-meters-grid">
            <MeterBar v-bind="buildPlatformCapacityMeters(p).cpu" :simulated="p.simulated" />
            <MeterBar v-bind="buildPlatformCapacityMeters(p).memory" :simulated="p.simulated" />
            <MeterBar v-bind="buildPlatformCapacityMeters(p).storage" :simulated="p.simulated" />
          </div>

          <div class="cr-virt-cap-counts" :data-testid="`capacity-counts-${p.platform_id}`">
            <span>
              <strong>Hosts:</strong> {{ formatCount(p.hosts_connected) }} of
              {{ formatCount(p.hosts_total) }} connected
            </span>
            <span>
              <strong>VMs:</strong> {{ formatCount(p.vms_running) }} running of
              {{ formatCount(p.vms_total) }}
            </span>
            <span>
              <strong>Physical cores:</strong> {{ formatCount(p.physical_cores) }}
            </span>
          </div>

          <div class="cr-virt-hosts-section">
            <button
              type="button"
              class="cr-btn cr-btn-sm cr-virt-hosts-toggle"
              :aria-expanded="isExpanded(p.platform_id)"
              :data-testid="`capacity-hosts-toggle-${p.platform_id}`"
              @click="onToggleHosts(p.platform_id)"
            >
              <ShellIcon
                :name="isExpanded(p.platform_id) ? 'chevron-down' : 'chevron-right'"
                :size="14"
              />
              <span>ESXi hosts ({{ formatCount(p.hosts_total) }})</span>
            </button>

            <div
              v-if="isExpanded(p.platform_id)"
              class="cr-virt-hosts-drawer"
              :data-testid="`capacity-hosts-panel-${p.platform_id}`"
            >
              <template
                v-for="hostPage in [resolveHostPage(p)]"
                :key="`${p.platform_id}:${hostPage.offset}:${hostPage.limit}`"
              >
                <p v-if="hostPage.loading && hostPage.rows.length === 0" class="cr-virt-empty-note">
                  Loading ESXi hosts…
                </p>
                <p v-else-if="hostPage.rows.length === 0" class="cr-virt-empty-note">
                  No ESXi hosts reported for this scope.
                </p>
                <template v-else>
                  <div
                    class="cr-table-scroll"
                    tabindex="0"
                    role="region"
                    :aria-label="`ESXi hosts for ${p.name}`"
                  >
                    <table
                      class="cr-table cr-virt-compact-table"
                      :data-testid="`capacity-hosts-table-${p.platform_id}`"
                    >
                      <caption>ESXi hosts for {{ p.name }}</caption>
                      <thead>
                        <tr>
                          <th scope="col">Host</th>
                          <th scope="col">State</th>
                          <th scope="col" style="text-align: right">Cores</th>
                          <th scope="col" style="text-align: right">CPU %</th>
                          <th scope="col" style="text-align: right">Memory %</th>
                          <th scope="col" style="text-align: right">Running VMs</th>
                          <th scope="col" style="text-align: right">Uptime</th>
                        </tr>
                      </thead>
                      <tbody>
                        <tr
                          v-for="h in hostPage.rows"
                          :key="h.name"
                          :data-testid="`capacity-host-row-${h.name}`"
                        >
                          <td>
                            <span class="cr-virt-mono">{{ h.name }}</span>
                          </td>
                          <td>
                            <StatusBadge
                              :status="formatHostState(h)"
                              :tone="statusTone(formatHostState(h))"
                            />
                          </td>
                          <td style="text-align: right">{{ formatCount(h.physical_cores) }}</td>
                          <td style="text-align: right">{{ formatPercent(h.cpu_usage_percent) }}</td>
                          <td style="text-align: right">
                            {{ formatPercent(h.memory_usage_percent) }}
                          </td>
                          <td style="text-align: right">{{ formatCount(h.running_vms) }}</td>
                          <td style="text-align: right">
                            {{ formatDurationSeconds(h.uptime_seconds) }}
                          </td>
                        </tr>
                      </tbody>
                    </table>
                  </div>

                  <div
                    v-if="hostPage.total > hostPage.limit"
                    class="cr-virt-inline-pager"
                    :data-testid="`capacity-hosts-pager-${p.platform_id}`"
                  >
                    <span :data-testid="`capacity-hosts-summary-${p.platform_id}`">
                      Showing {{ formatCount(hostPage.offset + 1) }}–{{
                        formatCount(Math.min(hostPage.total, hostPage.offset + hostPage.rows.length))
                      }}
                      of {{ formatCount(hostPage.total) }} hosts
                    </span>
                    <div class="cr-virt-pager-btns">
                      <button
                        type="button"
                        class="cr-btn cr-btn-sm"
                        :disabled="hostPage.offset <= 0"
                        :data-testid="`capacity-hosts-prev-${p.platform_id}`"
                        @click="changeHostPage(p, hostPage.offset - hostPage.limit)"
                      >
                        Previous
                      </button>
                      <button
                        type="button"
                        class="cr-btn cr-btn-sm"
                        :disabled="hostPage.offset + hostPage.limit >= hostPage.total"
                        :data-testid="`capacity-hosts-next-${p.platform_id}`"
                        @click="changeHostPage(p, hostPage.offset + hostPage.limit)"
                      >
                        Next
                      </button>
                    </div>
                  </div>
                </template>
              </template>
            </div>
          </div>
        </template>
      </article>
    </div>
  </section>
</template>
