<script setup lang="ts">
import { computed, onMounted, ref, useId, watch } from 'vue'
import { EmptyState, ErrorBanner, LoadingState, ShellIcon, StatusBadge } from '../../../shell'
import { fetchVirtualNetworks } from '../ipamApi'
import type { VirtualNetworksView } from '../ipamTypes'

const props = withDefaults(
  defineProps<{
    platformId?: string | null
    isPlatformAdmin: boolean
  }>(),
  {
    platformId: null,
  },
)

const emit = defineEmits<{
  'inspect-subnet': [subnetId: string]
}>()

const uid = useId()
const searchId = `cr-vnet-q-${uid}`
const typeFilterId = `cr-vnet-type-${uid}`
const vlanFilterId = `cr-vnet-vlan-${uid}`

const loading = ref(false)
const error = ref<{ code: string; message: string } | null>(null)
const report = ref<VirtualNetworksView | null>(null)
const search = ref('')
const switchTypeFilter = ref<'' | 'standard' | 'distributed'>('')
const vlanFilter = ref<string>('')

async function loadNetworks() {
  loading.value = true
  error.value = null
  try {
    const vlanRaw = String(vlanFilter.value ?? '').trim()
    const parsedVlan = vlanRaw ? Number(vlanRaw) : null
    report.value = await fetchVirtualNetworks({
      platform_id: props.platformId || null,
      switch_type: switchTypeFilter.value || null,
      vlan_id: parsedVlan !== null && Number.isFinite(parsedVlan) ? parsedVlan : null,
      q: search.value || undefined,
    })
  } catch (err: unknown) {
    error.value = {
      code: 'networks_load_failed',
      message: err instanceof Error ? err.message : 'Failed to load virtual networks.',
    }
  } finally {
    loading.value = false
  }
}

watch(() => props.platformId, () => {
  void loadNetworks()
})

onMounted(() => {
  void loadNetworks()
})

const hasAnyAssets = computed(
  () =>
    (report.value?.switches.length ?? 0) > 0 ||
    (report.value?.portgroups.length ?? 0) > 0 ||
    (report.value?.vlans.length ?? 0) > 0,
)
</script>

<template>
  <div class="cr-vnet-root" data-testid="virtual-networks-panel">
    <div v-if="!isPlatformAdmin" class="cr-card">
      <EmptyState
        title="Platform Administrator Scope"
        description="Virtual switches, distributed switches (dSwitches), port groups, and VLAN inventories are restricted to platform administrators."
        icon="lock"
      />
    </div>

    <template v-else>
      <!-- Summary KPI row -->
      <div class="cr-vnet-kpis" data-testid="vnet-kpi-row">
        <div class="cr-card cr-kpi-card">
          <span class="cr-kpi-label">Standard vSwitches</span>
          <strong class="cr-kpi-val" data-testid="vnet-kpi-vswitch">
            {{ report?.standard_switch_count ?? 0 }}
          </strong>
        </div>
        <div class="cr-card cr-kpi-card">
          <span class="cr-kpi-label">Distributed Switches (dSwitch)</span>
          <strong class="cr-kpi-val" data-testid="vnet-kpi-dswitch">
            {{ report?.distributed_switch_count ?? 0 }}
          </strong>
        </div>
        <div class="cr-card cr-kpi-card">
          <span class="cr-kpi-label">Port Groups</span>
          <strong class="cr-kpi-val" data-testid="vnet-kpi-portgroups">
            {{ report?.portgroup_count ?? 0 }}
          </strong>
        </div>
        <div class="cr-card cr-kpi-card">
          <span class="cr-kpi-label">Monitored VLANs</span>
          <strong class="cr-kpi-val" data-testid="vnet-kpi-vlans">
            {{ report?.vlan_count ?? 0 }}
          </strong>
        </div>
      </div>

      <!-- Filter toolbar -->
      <section class="cr-card" aria-label="Filter virtual network assets">
        <form class="cr-vnet-filters" @submit.prevent="loadNetworks">
          <div class="cr-vnet-filter-field" style="flex: 2 1 200px">
            <label :for="searchId" class="cr-field-label">Search switches, port groups, subnets, tags</label>
            <input
              :id="searchId"
              v-model="search"
              type="search"
              class="cr-input"
              placeholder="e.g. dvs-mock-1, Management Network, 10.20.0.0/24…"
              data-testid="vnet-search-input"
            />
          </div>
          <div class="cr-vnet-filter-field">
            <label :for="typeFilterId" class="cr-field-label">Switch Type</label>
            <select
              :id="typeFilterId"
              v-model="switchTypeFilter"
              class="cr-select"
              data-testid="vnet-switch-type-filter"
              @change="loadNetworks"
            >
              <option value="">All switches</option>
              <option value="standard">Standard vSwitch</option>
              <option value="distributed">Distributed Switch (dSwitch)</option>
            </select>
          </div>
          <div class="cr-vnet-filter-field">
            <label :for="vlanFilterId" class="cr-field-label">VLAN ID</label>
            <input
              :id="vlanFilterId"
              v-model="vlanFilter"
              type="number"
              min="0"
              max="4094"
              class="cr-input"
              placeholder="Any"
              data-testid="vnet-vlan-filter"
            />
          </div>
          <button type="submit" class="cr-btn cr-btn-primary cr-btn-sm" data-testid="vnet-apply-filters">
            <ShellIcon name="search" :size="14" />
            <span>Filter</span>
          </button>
          <button
            type="button"
            class="cr-btn cr-btn-sm"
            data-testid="vnet-refresh-btn"
            @click="loadNetworks"
          >
            <ShellIcon name="refresh" :size="14" />
            <span>Refresh</span>
          </button>
        </form>
      </section>

      <ErrorBanner v-if="error" :error="error" retryable @retry="loadNetworks" />
      <LoadingState v-else-if="loading && !report" label="Loading virtual network assets…" />

      <div v-else-if="report && !hasAnyAssets" class="cr-card">
        <EmptyState
          title="No virtual network assets discovered"
          description="Poll a virtualization platform to collect standard vSwitches, distributed switches (dSwitches), port groups, and VLANs."
          icon="virtualization"
        />
      </div>

      <template v-else-if="report">
        <!-- Switches & Distributed Switches -->
        <section class="cr-card" aria-label="Virtual switches and distributed switches">
          <h2 class="cr-section-title">Virtual Switches &amp; Distributed Switches (vSwitch / dSwitch)</h2>
          <div class="cr-table-scroll" tabindex="0" role="region" aria-label="Virtual switches table">
            <table class="cr-table" data-testid="vnet-switches-table">
              <caption>Monitored vSwitches and vSphere Distributed Switches</caption>
              <thead>
                <tr>
                  <th scope="col">Switch</th>
                  <th scope="col">Type</th>
                  <th scope="col">Platform / DC</th>
                  <th scope="col">MTU</th>
                  <th scope="col">Uplinks</th>
                  <th scope="col">VLAN Ranges</th>
                  <th scope="col">Hosts</th>
                  <th scope="col">Port Groups</th>
                  <th scope="col">VMs</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="sw in report.switches"
                  :key="`${sw.platform_id}-${sw.datacenter}-${sw.name}`"
                  :data-testid="`vnet-switch-row-${sw.name}`"
                >
                  <td><strong>{{ sw.name }}</strong></td>
                  <td>
                    <StatusBadge
                      :status="sw.switch_type === 'distributed' ? 'active' : 'neutral'"
                      :tone="sw.switch_type === 'distributed' ? 'info' : 'neutral'"
                      :label="sw.switch_type === 'distributed' ? 'dSwitch (vDS)' : 'vSwitch'"
                    />
                  </td>
                  <td>
                    <div>{{ sw.platform_name }}</div>
                    <code style="font-size: 11px; color: var(--cr-ink-muted)">{{ sw.datacenter }}</code>
                  </td>
                  <td style="font-family: var(--cr-mono)">{{ sw.mtu }}</td>
                  <td><code>{{ sw.uplinks.join(', ') || '—' }}</code></td>
                  <td><code>{{ sw.vlan_ranges.join(', ') || '—' }}</code></td>
                  <td style="font-family: var(--cr-mono)">{{ sw.hosts.length }}</td>
                  <td style="font-family: var(--cr-mono)">{{ sw.portgroup_count }}</td>
                  <td style="font-family: var(--cr-mono)">{{ sw.connected_vms }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <!-- Port Groups -->
        <section class="cr-card" aria-label="Virtual port groups">
          <h2 class="cr-section-title">Port Groups</h2>
          <div class="cr-table-scroll" tabindex="0" role="region" aria-label="Port groups table">
            <table class="cr-table" data-testid="vnet-portgroups-table">
              <caption>Monitored standard and distributed port groups</caption>
              <thead>
                <tr>
                  <th scope="col">Port Group</th>
                  <th scope="col">Switch</th>
                  <th scope="col">VLAN / Mode</th>
                  <th scope="col">IPAM Subnet</th>
                  <th scope="col">VMs</th>
                  <th scope="col">Reservation / Tags</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="pg in report.portgroups"
                  :key="`${pg.platform_id}-${pg.switch_name}-${pg.name}`"
                  :data-testid="`vnet-pg-row-${pg.name}`"
                >
                  <td>
                    <strong>{{ pg.name }}</strong>
                    <div style="font-size: 11px; color: var(--cr-ink-muted)">{{ pg.platform_name }}</div>
                  </td>
                  <td>
                    <code>{{ pg.switch_name }}</code>
                    <span style="margin-left: 6px; font-size: 11px; color: var(--cr-ink-muted)">
                      ({{ pg.switch_type === 'distributed' ? 'dSwitch' : 'vSwitch' }})
                    </span>
                  </td>
                  <td>
                    <code v-if="pg.vlan_id !== null">VLAN {{ pg.vlan_id }}</code>
                    <code v-else-if="pg.vlan_range">Trunk {{ pg.vlan_range }}</code>
                    <span v-else>—</span>
                    <span style="margin-left: 5px; font-size: 11px; color: var(--cr-ink-muted)">
                      {{ pg.vlan_mode }}
                    </span>
                  </td>
                  <td>
                    <button
                      v-if="pg.subnet_id && pg.subnet_cidr"
                      type="button"
                      class="cr-link-btn"
                      @click="emit('inspect-subnet', pg.subnet_id)"
                    >
                      <code>{{ pg.subnet_cidr }}</code>
                    </button>
                    <code v-else-if="pg.subnet_cidr">{{ pg.subnet_cidr }}</code>
                    <span v-else style="color: var(--cr-ink-muted)">—</span>
                  </td>
                  <td style="font-family: var(--cr-mono)">{{ pg.connected_vms }}</td>
                  <td>
                    <div style="display: flex; flex-wrap: wrap; gap: 4px">
                      <span v-if="pg.reservation_id" class="cr-tag-chip is-info">
                        {{ pg.reservation_id }}
                      </span>
                      <span v-for="tg in pg.tags" :key="tg" class="cr-tag-chip">
                        {{ tg }}
                      </span>
                      <span v-if="!pg.reservation_id && pg.tags.length === 0" style="color: var(--cr-ink-muted)">—</span>
                    </div>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <!-- VLAN Inventory -->
        <section v-if="report.vlans.length > 0" class="cr-card" aria-label="Monitored VLAN inventory">
          <h2 class="cr-section-title">VLAN Inventory</h2>
          <div class="cr-table-scroll" tabindex="0" role="region" aria-label="VLAN inventory table">
            <table class="cr-table" data-testid="vnet-vlans-table">
              <caption>Aggregated VLANs across switches, port groups, and IPAM subnets</caption>
              <thead>
                <tr>
                  <th scope="col">VLAN ID</th>
                  <th scope="col">Switches</th>
                  <th scope="col">Port Groups</th>
                  <th scope="col">Subnets</th>
                  <th scope="col">Tracked IPs</th>
                  <th scope="col">Connected VMs</th>
                  <th scope="col">Tags</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  v-for="v in report.vlans"
                  :key="v.vlan_id"
                  :data-testid="`vnet-vlan-row-${v.vlan_id}`"
                >
                  <td><strong>VLAN {{ v.vlan_id }}</strong></td>
                  <td><code>{{ v.switches.join(', ') || '—' }}</code></td>
                  <td>{{ v.portgroups.join(', ') || '—' }}</td>
                  <td><code>{{ v.subnets.join(', ') || '—' }}</code></td>
                  <td style="font-family: var(--cr-mono)">{{ v.tracked_ips }}</td>
                  <td style="font-family: var(--cr-mono)">{{ v.connected_vms }}</td>
                  <td>
                    <div style="display: flex; flex-wrap: wrap; gap: 4px">
                      <span v-for="tg in v.tags" :key="tg" class="cr-tag-chip">{{ tg }}</span>
                      <span v-if="v.tags.length === 0" style="color: var(--cr-ink-muted)">—</span>
                    </div>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>
      </template>
    </template>
  </div>
</template>

<style scoped>
.cr-vnet-root {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.cr-vnet-kpis {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
  gap: 12px;
}
.cr-kpi-card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 12px 14px;
}
.cr-kpi-label {
  font-size: 12px;
  color: var(--cr-ink-secondary);
  font-weight: 600;
}
.cr-kpi-val {
  font-size: 22px;
  font-weight: 700;
  color: var(--cr-ink);
  font-family: var(--cr-mono);
}
.cr-vnet-filters {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 10px;
}
.cr-vnet-filter-field {
  flex: 1 1 150px;
  min-width: 130px;
}
.cr-section-title {
  font-size: 15px;
  font-weight: 700;
  margin: 0 0 10px;
  color: var(--cr-ink);
}
.cr-tag-chip {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--cr-neutral-bg);
  color: var(--cr-neutral-ink);
  border: 1px solid var(--cr-neutral-border);
  font-family: var(--cr-mono);
}
.cr-tag-chip.is-info {
  background: var(--cr-info-bg);
  color: var(--cr-info-ink);
  border-color: var(--cr-info-border);
}
.cr-link-btn {
  background: none;
  border: none;
  padding: 0;
  color: var(--cr-ink);
  text-decoration: underline;
  cursor: pointer;
  font-weight: 600;
}
.cr-link-btn:focus-visible {
  outline: 2px solid var(--cr-focus-ring);
  outline-offset: 2px;
}
</style>
