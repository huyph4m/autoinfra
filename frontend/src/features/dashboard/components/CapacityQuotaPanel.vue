<script setup lang="ts">
import { computed } from 'vue'
import { EmptyState, StatusBadge } from '../../../shell'
import {
  buildTenantQuotaGauges,
  computePercent,
  formatCount,
  formatMemoryMb,
  formatStorageGb,
  gaugeToneForPercent,
} from '../formatters'
import type { CapacityQuotaSummaryView } from '../types'

const props = defineProps<{
  rollup: CapacityQuotaSummaryView
}>()

const tenantCards = computed(() =>
  props.rollup.tenants.map((row) => ({
    row,
    gauges: buildTenantQuotaGauges(row),
  })),
)

const siteCards = computed(() =>
  props.rollup.sites.map((site) => {
    const vcpuPct = computePercent(site.used_vcpu, site.capacity_vcpu)
    const memPct = computePercent(site.used_memory_mb, site.capacity_memory_mb)
    const stgPct = computePercent(site.used_storage_gb, site.capacity_storage_gb)
    return {
      site,
      metrics: [
        {
          key: 'vcpu',
          label: 'vCPU',
          usedText: `${formatCount(site.used_vcpu)} / ${formatCount(site.capacity_vcpu)} vCPU`,
          freeText: `${formatCount(site.free_vcpu)} free`,
          percent: vcpuPct,
          tone: gaugeToneForPercent(vcpuPct, site.capacity_vcpu > 0),
        },
        {
          key: 'memory',
          label: 'Memory',
          usedText: `${formatMemoryMb(site.used_memory_mb)} / ${formatMemoryMb(site.capacity_memory_mb)}`,
          freeText: `${formatMemoryMb(site.free_memory_mb)} free`,
          percent: memPct,
          tone: gaugeToneForPercent(memPct, site.capacity_memory_mb > 0),
        },
        {
          key: 'storage',
          label: 'Storage',
          usedText: `${formatStorageGb(site.used_storage_gb)} / ${formatStorageGb(site.capacity_storage_gb)}`,
          freeText: `${formatStorageGb(site.free_storage_gb)} free`,
          percent: stgPct,
          tone: gaugeToneForPercent(stgPct, site.capacity_storage_gb > 0),
        },
      ],
    }
  }),
)
</script>

<template>
  <section
    class="cr-card cr-dash-section"
    aria-labelledby="cr-dash-capacity-heading"
    data-testid="capacity-quota-panel"
  >
    <div class="cr-dash-section-head">
      <div>
        <h2 id="cr-dash-capacity-heading" class="cr-dash-section-title">
          Tenant Capacity &amp; Quota Utilization
        </h2>
        <p class="cr-dash-section-desc">
          Peak reserved allocation and active utilization per tenant against configured policy quotas.
        </p>
      </div>
    </div>

    <EmptyState
      v-if="tenantCards.length === 0"
      title="No tenant quota entries"
      description="Capacity and quota gauges appear here for visible tenants."
      icon="tenant"
    />

    <div v-else class="cr-dash-quota-grid">
      <div
        v-for="{ row, gauges } in tenantCards"
        :key="row.tenant"
        class="cr-dash-quota-card"
        :data-testid="`tenant-quota-${row.tenant}`"
      >
        <div class="cr-dash-quota-card-head">
          <h3 class="cr-dash-quota-tenant">{{ row.tenant }}</h3>
          <StatusBadge
            :status="row.held_reservations > 0 ? 'active' : 'neutral'"
            :tone="row.held_reservations > 0 ? 'info' : 'neutral'"
            :label="`${formatCount(row.held_reservations)} held ${row.held_reservations === 1 ? 'reservation' : 'reservations'}`"
            :dot="false"
          />
        </div>

        <div class="cr-dash-gauge-list">
          <div
            v-for="g in gauges"
            :key="g.key"
            class="cr-dash-gauge-item"
            :data-testid="`quota-gauge-${row.tenant}-${g.key}`"
          >
            <div class="cr-dash-gauge-meta">
              <span class="cr-dash-gauge-label">{{ g.label }}</span>
              <span class="cr-dash-gauge-values">
                <strong>{{ g.usedFormatted }}</strong>
                <span class="cr-dash-muted"> / {{ g.limitFormatted }}</span>
                <span v-if="g.limit !== null" class="cr-dash-pct">({{ g.percent }}%)</span>
              </span>
            </div>
            <div
              class="cr-dash-progress-track"
              role="progressbar"
              :aria-label="`${row.tenant} ${g.label} quota utilization`"
              :aria-valuenow="g.limit !== null ? g.percent : 0"
              aria-valuemin="0"
              aria-valuemax="100"
            >
              <div
                class="cr-dash-progress-fill"
                :class="`tone-${g.tone}`"
                :style="{ width: `${g.limit !== null ? g.percent : 0}%` }"
              />
            </div>
          </div>
        </div>

        <div class="cr-dash-quota-extra">
          <span>Physical DUTs: {{ formatCount(row.used.physical_duts) }}<template v-if="row.limit"> / {{ formatCount(row.limit.physical_duts) }}</template></span>
          <span>Gen. Ports: {{ formatCount(row.used.generator_ports) }}<template v-if="row.limit"> / {{ formatCount(row.limit.generator_ports) }}</template></span>
          <span>Licenses: {{ formatCount(row.used.licenses) }}<template v-if="row.limit"> / {{ formatCount(row.limit.licenses) }}</template></span>
        </div>
      </div>
    </div>

    <div
      v-if="siteCards.length > 0"
      class="cr-dash-sites-block"
      data-testid="site-capacity-section"
    >
      <h3 class="cr-dash-subsection-title">Provider Site Capacity (Platform View)</h3>
      <div class="cr-dash-quota-grid">
        <div
          v-for="{ site, metrics } in siteCards"
          :key="site.site"
          class="cr-dash-quota-card"
          :data-testid="`site-capacity-${site.site}`"
        >
          <div class="cr-dash-quota-card-head">
            <h4 class="cr-dash-quota-tenant">{{ site.site }}</h4>
            <StatusBadge status="info" tone="info" :label="site.provider" :dot="false" />
          </div>
          <div class="cr-dash-gauge-list">
            <div v-for="m in metrics" :key="m.key" class="cr-dash-gauge-item">
              <div class="cr-dash-gauge-meta">
                <span class="cr-dash-gauge-label">{{ m.label }}</span>
                <span class="cr-dash-gauge-values">
                  <strong>{{ m.usedText }}</strong>
                  <span class="cr-dash-muted"> ({{ m.freeText }})</span>
                </span>
              </div>
              <div
                class="cr-dash-progress-track"
                role="progressbar"
                :aria-label="`Site ${site.site} ${m.label} capacity`"
                :aria-valuenow="m.percent"
                aria-valuemin="0"
                aria-valuemax="100"
              >
                <div
                  class="cr-dash-progress-fill"
                  :class="`tone-${m.tone}`"
                  :style="{ width: `${m.percent}%` }"
                />
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  </section>
</template>
